"""Watcher runner + base class for adapters that follow append-only log files."""
import os
import sys
import time

from collections import OrderedDict

from . import common

MAXAGE = 6 * 3600  # only used when discovering a previously unknown transcript
LEARN_MAX = 8 * 1024 * 1024
LEARN_HEAD = 256 * 1024
SEEN_MAX = 20000
MAX_RECS_PER_POLL = 300


class FollowAdapter(object):
    """Follow files incrementally. Subclasses define name, paths(), parse(), tick(), accept()."""
    name = "?"

    def __init__(self):
        self.state = {}   # path -> {"pos", "buf", "ctx"}
        self._idle = {}   # path -> original size, until the first change
        self.first = True

    def paths(self):
        return []

    def parse(self, path, lines, ctx):
        return []

    def tick(self, ctx):
        return []

    def accept(self, rec):
        return True

    def _read(self, path, pos, buf, limit=LEARN_MAX):
        with open(path, "rb") as fh:
            fh.seek(pos)
            data = fh.read(limit)
        if not data:
            return pos, [], buf
        newpos = pos + len(data)
        parts = (buf + data).split(b"\n")
        left = parts.pop()
        if len(left) > 16 * 1024 * 1024:
            left = b""
        return newpos, [p.decode("utf-8", "replace") for p in parts], left

    def _learn(self, path, size, state):
        """Recover context up to the original EOF, never consuming the new append."""
        limit = LEARN_HEAD if size > LEARN_MAX else size
        _, lines, tail = self._read(path, 0, b"", limit)
        state["pos"] = size
        if limit == size:
            state["buf"] = tail
        try:
            self.parse(path, lines, state["ctx"])
        except Exception as e:
            log_error("%s: %s: %s" % (self.name, os.path.basename(path), e))
        finally:
            state["ctx"].pop("pending", None)

    def poll(self):
        out, idle = [], {}
        cutoff = time.time() - MAXAGE
        for f in self.paths():
            try:
                st = os.stat(f)
            except OSError:
                continue
            s = self.state.get(f)
            if s is None:
                # Windows can leave mtime unchanged until the writer closes its
                # handle. Once discovered, follow byte offsets regardless of age.
                size = self._idle.get(f)
                if size == st.st_size or (size is None and (self.first or st.st_mtime < cutoff)):
                    idle[f] = st.st_size
                    continue
                s = self.state[f] = {"pos": 0, "buf": b"", "ctx": {}}
                if size and size < st.st_size:
                    try:
                        self._learn(f, size, s)
                    except OSError:
                        del self.state[f]
                        idle[f] = size
                        continue
            if st.st_size < s["pos"]:
                s["pos"], s["buf"] = 0, b""
            if st.st_size > s["pos"]:
                try:
                    s["pos"], ls, s["buf"] = self._read(f, s["pos"], s["buf"])
                    out += self.parse(f, ls, s["ctx"])
                except Exception as e:
                    log_error("%s: %s: %s" % (self.name, os.path.basename(f), e))
            out += self.tick(s["ctx"])
        self._idle = idle
        self.first = False
        return out


def log_error(msg):
    try:
        common.append(common.log_path(), "%s  cuckcoding error: %s\n" % (time.strftime("%H:%M:%S"), str(msg)[:200]))
    except Exception:
        pass


def load_seen():
    try:
        with open(common.seen_path(), encoding="utf-8") as f:
            seen = OrderedDict()
            for x in f:
                x = x.strip()
                if x:
                    seen[x] = True
                    if len(seen) > SEEN_MAX:
                        seen.popitem(last=False)
            return seen
    except OSError:
        return OrderedDict()


def build_adapters(names):
    ads = []
    for n in names:
        try:
            if n == "claude":
                from .claude_watch import ClaudeAdapter
                ads.append(ClaudeAdapter())
            elif n == "codex":
                from .codex import CodexAdapter
                ads.append(CodexAdapter())
        except Exception as e:
            log_error("adapter %s: %s" % (n, e))
    return ads


MAX_GIT_DIRS = 3


def sync_git_dirs(adapters, known):
    """Start a GitAdapter for each work tree listed in watch_dirs (added by the viewer); never more than a few."""
    try:
        with open(common.watch_dirs_path(), encoding="utf-8") as f:
            wanted = [x.strip() for x in f if x.strip()]
    except OSError:
        return
    for d in wanted:
        if d in known or len(known) >= MAX_GIT_DIRS:
            continue
        known[d] = True
        if os.path.isdir(d):
            try:
                from .gitwatch import GitAdapter
                adapters.append(GitAdapter(d))
            except Exception as e:
                log_error("git adapter %s: %s" % (d, e))


def run(adapters=None, once=False, interval=0.5):
    """Main loop: poll adapters, dedupe by id, emit events."""
    if adapters is None:
        adapters = build_adapters(common.enabled_adapters())
    seen = load_seen()
    git_dirs = {}
    while True:
        try:
            sync_git_dirs(adapters, git_dirs)
            recs, ids = [], []
            for a in adapters:
                for r in a.poll():
                    rid = r.pop("id", None)
                    if rid:
                        if rid in seen:
                            continue
                        seen[rid] = True
                        ids.append(rid)
                    if not a.accept(r):
                        continue
                    recs.append(r)
            if len(recs) > MAX_RECS_PER_POLL:
                log_error("%d events at once; showing the last %d" % (len(recs), MAX_RECS_PER_POLL))
                recs = recs[-MAX_RECS_PER_POLL:]
            if recs:
                common.emit(recs)
            if ids:
                common.append(common.seen_path(), "".join(i + "\n" for i in ids))
            while len(seen) > SEEN_MAX:
                seen.popitem(last=False)
        except Exception as e:
            log_error(e)
        if once:
            return
        time.sleep(interval)


def main(args):
    try:
        run()
    except KeyboardInterrupt:
        pass
    return 0
