"""Watcher runner + base class for adapters that follow append-only log files.

Process ownership (contract): the watcher takes the watcher lock first (a second watcher exits 0 at once),
writes its pid only after locking, and exits by itself when no viewer holds the viewer lock for
CUCKCODING_WATCHER_IDLE seconds (default 600)."""
import os
import sys
import time

from collections import OrderedDict

from . import common

LEARN_MAX = 8 * 1024 * 1024
LEARN_HEAD = 256 * 1024
SEEN_MAX = 20000
SEEN_FILE_MAX = 1024 * 1024
MAX_RECS_PER_POLL = 300
RETRY_MAX = 1000
STAT_HOT = 2.0       # idle file modified within the last hour: stat every 2 s
STAT_COLD = 15.0     # older idle file: every 15 s
SCAN_HOT = 2.0       # directory re-check interval for dirs modified within HOT_AGE
SCAN_COLD = 30.0     # ... and for older ones
HOT_AGE = 6 * 3600
DEMOTE_AFTER = 1800  # followed file without growth for this long goes back to cheap idle tracking
IDLE_DEFAULT = 600


class FollowAdapter(object):
    """Follow files incrementally. Subclasses define name, discover(), parse(), tick(), accept().

    self.files: every candidate path -> {"next": next stat time}. Followed files (in self.state) are stat'ed
    on every poll, idle ones every STAT_HOT / STAT_COLD seconds, so a huge history costs little per poll."""
    name = "?"

    def __init__(self):
        self.state = {}   # path -> {"pos", "buf", "ctx", "grew"}
        self._idle = {}   # path -> size at last look, until it changes
        self.files = {}   # path -> {"next": t}
        self._dirs = {}   # dir -> {"mt", "next", "subs", "files"}  (scan cache)
        self.first = True
        self.started = time.time()

    # -- to override -----------------------------------------------------------
    def discover(self, now):
        """Add/remove self.files entries (cheaply: it runs every poll)."""

    def extra_paths(self):
        """Paths followed from their END (known to pre-exist), e.g. the hook's watchlist."""
        return []

    def parse(self, path, lines, ctx):
        return []

    def tick(self, ctx):
        return []

    def accept(self, rec, rid=None):
        return True

    def release(self, rid):
        """An accepted record could not be written: give back its claim."""

    def replay_ok(self, path, st):
        """May a file first seen mid-run be replayed from its start? Default: only small files that were
        created after the watcher started."""
        return st.st_size <= 256 * 1024 and st.st_mtime >= self.started - 5

    def rescan(self):
        """Forget all throttling: the next poll re-lists directories and re-stats every file (tests, doctor)."""
        for e in self._dirs.values():
            e["next"] = 0
        for m in self.files.values():
            m["next"] = 0.0

    def forget(self, path):
        self.files.pop(path, None)
        self.state.pop(path, None)
        self._idle.pop(path, None)

    # -- cheap directory discovery ----------------------------------------------
    def _drop_dir(self, d):
        ent = self._dirs.pop(d, None)
        if not ent:
            return
        for f in ent["files"]:
            self.forget(f)
        for s in ent["subs"]:
            self._drop_dir(s)

    def scan_dir(self, d, now, match, depth=0, skip=(), max_depth=12):
        """Walk d for files whose name satisfies match(name). A directory is re-listed only when its mtime
        changed; a quiet subtree is looked at again every SCAN_HOT s (modified within 6 h) / SCAN_COLD s, so a
        huge history costs a handful of stats per poll. Vanished dirs/files are pruned."""
        ent = self._dirs.get(d)
        if ent is not None and now < ent["next"]:
            return
        try:
            st = os.stat(d)
        except OSError:
            self._drop_dir(d)
            return
        if ent is None or ent["mt"] != st.st_mtime_ns:
            subs, files = [], []
            try:
                with os.scandir(d) as it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                if e.name not in skip:
                                    subs.append(e.path)
                            elif match(e.name) and e.is_file():
                                files.append(e.path)
                        except OSError:
                            continue
            except OSError:
                return
            if ent is not None:
                for gone in set(ent["subs"]) - set(subs):
                    self._drop_dir(gone)
                for gone in set(ent["files"]) - set(files):
                    self.forget(gone)
            ent = self._dirs[d] = {"mt": st.st_mtime_ns, "subs": subs, "files": files, "next": 0}
            for f in files:
                self.files.setdefault(f, {"next": 0.0})
        ent["next"] = now + (SCAN_HOT if now - st.st_mtime < HOT_AGE else SCAN_COLD)
        if depth < max_depth:
            for s in ent["subs"]:
                self.scan_dir(s, now, match, depth + 1, skip, max_depth)

    # -- reading ---------------------------------------------------------------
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

    def learn(self, path, size, state):
        """A file that was idle and grew: recover context up to the old EOF, never consuming the new append."""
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

    # -- the poll --------------------------------------------------------------
    def poll(self):
        out = []
        now = time.time()
        try:
            self.discover(now)
        except Exception as e:
            log_error("%s discover: %s" % (self.name, e))
        cand = [(f, False) for f in list(self.files)]
        try:
            cand += [(f, True) for f in self.extra_paths() if f not in self.files]
        except Exception as e:
            log_error("%s extra paths: %s" % (self.name, e))
        for f, extra in cand:
            try:
                out += self._poll_file(f, extra, now)
            except Exception as e:
                log_error("%s: %s: %s" % (self.name, os.path.basename(f), e))
        for f in [f for f in self.state if f not in self.files and not os.path.exists(f)]:
            self.forget(f)
        self.first = False
        return out

    def _poll_file(self, f, extra, now):
        s = self.state.get(f)
        meta = self.files.get(f)
        if s is None and meta is not None and now < meta["next"]:
            return []
        try:
            st = os.stat(f)
        except OSError:
            self.forget(f)
            return []
        if meta is not None:
            meta["next"] = now + (STAT_HOT if now - st.st_mtime < 3600 else STAT_COLD)
        if s is None:
            size = self._idle.get(f)
            if size == st.st_size:
                return []
            if size is None and (self.first or extra or not self.replay_ok(f, st)):
                self._idle[f] = st.st_size  # pre-existing: never replay old history
                return []
            self._idle.pop(f, None)
            s = self.state[f] = {"pos": 0, "buf": b"", "ctx": {}, "grew": now}
            if size and size < st.st_size:
                try:
                    self.learn(f, size, s)
                except OSError:
                    del self.state[f]
                    self._idle[f] = size
                    return []
        out = []
        if st.st_size < s["pos"]:  # truncated / rotated
            s["pos"], s["buf"] = 0, b""
        if st.st_size > s["pos"]:
            s["grew"] = now
            s["pos"], ls, s["buf"] = self._read(f, s["pos"], s["buf"])
            try:
                out += self.parse(f, ls, s["ctx"])
            except Exception as e:
                log_error("%s: %s: %s" % (self.name, os.path.basename(f), e))
        out += self.tick(s["ctx"])
        if now - s["grew"] > DEMOTE_AFTER and not s["ctx"].get("pending") and not s["ctx"].get("pend"):
            self.state.pop(f, None)
            self._idle[f] = s["pos"]
        return out


def log_error(msg):
    try:
        common.append(common.log_path(), "%s  cuckcoding error: %s\n" % (time.strftime("%H:%M:%S"),
                                                                       common.sanitize(str(msg)[:200], "")))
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
    """Follow the NEWEST work trees listed in watch_dirs (the viewer appends; at most MAX_GIT_DIRS run at a
    time: when a newer dir shows up the oldest running one is dropped)."""
    try:
        with open(common.watch_dirs_path(), encoding="utf-8") as f:
            wanted = [x.strip() for x in f if x.strip()]
    except OSError:
        return
    newest = []
    for d in reversed(wanted):
        if d not in newest:
            newest.append(d)
        if len(newest) >= MAX_GIT_DIRS:
            break
    for d in list(known):
        if d not in newest:
            ad = known.pop(d)
            if ad in adapters:
                adapters.remove(ad)
    for d in reversed(newest):
        if d in known or not os.path.isdir(d):
            continue
        try:
            from .gitwatch import GitAdapter
            ad = GitAdapter(d)
            known[d] = ad
            adapters.append(ad)
        except Exception as e:
            log_error("git adapter %s: %s" % (d, e))


def _idle_seconds():
    try:
        return float(os.environ.get("CUCKCODING_WATCHER_IDLE", IDLE_DEFAULT))
    except ValueError:
        return IDLE_DEFAULT


def run(adapters=None, once=False, interval=0.5, idle=None):
    """Main loop: poll adapters (each isolated), dedupe by id, emit events. With `idle` (seconds) the loop
    returns once no viewer has held the viewer lock for that long."""
    if adapters is None:
        adapters = build_adapters(common.enabled_adapters())
    seen = load_seen()
    git_dirs = {}
    retry = []          # accepted records whose write failed: tried again next cycle
    last_prune = 0.0
    last_viewer = last_check = time.time()
    while True:
        try:
            now = time.time()
            if idle is not None and not os.path.exists(common.watcher_lock_path()):
                return  # the data dir was deleted under us (uninstall, removed test home): nothing left to serve
            if now - last_prune > 600:
                last_prune = now
                common.prune_claims()
            if idle is not None and now - last_check >= min(5.0, max(0.2, idle / 4.0)):
                last_check = now
                if common.lock_is_held(common.lock_path()):
                    last_viewer = now
                elif now - last_viewer >= idle:
                    return
            sync_git_dirs(adapters, git_dirs)
            batch = retry
            retry = []
            for a in list(adapters):
                try:
                    raw = a.poll()
                except Exception as e:
                    log_error("%s: %s" % (getattr(a, "name", a.__class__.__name__), e))
                    continue
                accept = getattr(a, "accept", None)
                for r in raw:
                    try:
                        rid = r.get("id")
                        if rid and rid in seen:
                            continue
                        if accept is not None and not accept(r, rid):
                            continue
                        batch.append((a, r))
                    except Exception as e:
                        log_error("record: %s" % e)
            if len(batch) > MAX_RECS_PER_POLL:
                log_error("%d events at once; showing the last %d" % (len(batch), MAX_RECS_PER_POLL))
                batch = batch[-MAX_RECS_PER_POLL:]
            if batch:
                if common.emit([r for _a, r in batch]):
                    ids = [r["id"] for _a, r in batch if r.get("id")]
                    for i in ids:
                        seen[i] = True
                    if ids:
                        common.append(common.seen_path(), "".join(i + "\n" for i in ids), limit=SEEN_FILE_MAX)
                else:
                    retry = batch[-RETRY_MAX:]
                    for a, r in batch[:-RETRY_MAX]:
                        rel = getattr(a, "release", None)
                        if rel and r.get("id"):
                            rel(r["id"])
            while len(seen) > SEEN_MAX:
                seen.popitem(last=False)
        except Exception as e:
            log_error(e)
        if once:
            return
        time.sleep(interval)


def _remove_pid(pid_file):
    try:
        with open(pid_file, encoding="utf-8") as f:
            mine = f.read().strip() == str(os.getpid())
        if mine:
            os.remove(pid_file)
    except OSError:
        pass


def main(args):
    """`cc.py watch`: one watcher per data dir (OS lock), pid file only after locking, exits when idle."""
    lock = common.try_lock(common.watcher_lock_path())
    if lock is None:
        return 0  # a watcher already runs
    pid_file = common.pid_path()
    try:
        common.write_lock_pid(lock)
        common.ensure_private_dir(os.path.dirname(pid_file) or ".")
        with common.open_private(pid_file, "w") as f:
            f.write(str(os.getpid()))
    except Exception as e:
        log_error("pid file: %s" % e)
    try:
        import signal
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    except Exception:
        pass
    try:
        run(idle=_idle_seconds())
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        _remove_pid(pid_file)
        common.unlock(lock)
    return 0
