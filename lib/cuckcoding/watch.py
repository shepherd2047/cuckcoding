"""Watcher runner + base class for adapters that follow append-only log files."""
import os
import sys
import time

from collections import OrderedDict

from . import common

LEARN_MAX = 8 * 1024 * 1024   # bigger existing transcripts are not replayed at startup
LEARN_HEAD = 256 * 1024
SEEN_MAX = 20000
MAX_RECS_PER_POLL = 300


class FollowAdapter(object):
    """Follow files incrementally. Subclasses define name, files(), parse(), tick(), accept()."""
    name = "?"

    def __init__(self):
        self.state = {}   # path -> {"pos", "buf", "ctx"}
        self.first = True

    def files(self):
        return []

    def parse(self, path, lines, ctx):
        return []

    def tick(self, ctx):
        return []

    def accept(self, rec):
        return True

    def _read(self, path, pos, buf):
        with open(path, "rb") as fh:
            fh.seek(pos)
            data = fh.read(8 * 1024 * 1024)
        if not data:
            return pos, [], buf
        newpos = pos + len(data)
        parts = (buf + data).split(b"\n")
        left = parts.pop()
        if len(left) > 16 * 1024 * 1024:
            left = b""
        return newpos, [p.decode("utf-8", "replace") for p in parts], left

    def poll(self):
        out = []
        for f, st in self.files():
            s = self.state.get(f)
            if s is None:
                s = self.state[f] = {"pos": 0, "buf": b"", "ctx": {}}
                if self.first:
                    # existing file at startup: learn context (cwd etc.) but emit nothing
                    try:
                        if st.st_size > LEARN_MAX:
                            # huge transcript: learn from the head only, then skip to the end (no replay flood)
                            with open(f, "rb") as fh:
                                head = fh.read(LEARN_HEAD)
                            ls = head.split(b"\n")[:-1]
                            self.parse(f, [p.decode("utf-8", "replace") for p in ls], s["ctx"])
                            s["ctx"].pop("pending", None)
                            s["pos"], s["buf"] = st.st_size, b""
                        else:
                            pos, ls, left = self._read(f, 0, b"")
                            self.parse(f, ls, s["ctx"])
                            s["ctx"].pop("pending", None)
                            s["pos"], s["buf"] = pos, left
                    except Exception:
                        s["pos"] = st.st_size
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
