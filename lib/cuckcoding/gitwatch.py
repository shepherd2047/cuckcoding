"""Generic fallback: poll a git work tree and emit edits from file changes (any agent)."""
import os
import sys
import json
import stat
import time
import difflib
import subprocess

from . import common

MAXSIZE = 512 * 1024
CONTEXT = 1
IGNORE_DIRS = {".git", "node_modules", "build", "dist", "target", "__pycache__", ".venv", "venv", ".next", ".gradle",
               "DerivedData", ".build", ".dd", "Pods", "Carthage", ".cache"}


_LOGGED = {}


def log_error(msg, every=60.0):
    """One line into the data dir's hook-errors.log (same file the Claude hook uses); the same message is
    written at most once per `every` seconds. Never raises."""
    try:
        now = time.time()
        if now - _LOGGED.get(msg, 0) < every:
            return
        _LOGGED[msg] = now
        if len(_LOGGED) > 200:
            _LOGGED.clear()
        path = getattr(common, "hook_errors_path", None)
        path = path() if path else os.path.join(common.data_dir(), "hook-errors.log")
        line = "%s  gitwatch: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), " ".join(str(msg).split())[:300])
        common.ensure_private_dir(os.path.dirname(path))
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8", "replace"))
        finally:
            os.close(fd)
    except BaseException:
        pass


def ignored(rel, root, tracked=False):
    """Skip build output / vendored dirs and cuckcoding's own data dir. `tracked` (True, or a container of
    tracked paths) keeps a git-tracked source directory that merely is named build/ or target/ (L-7)."""
    norm = rel.replace("\\", "/")
    parts = norm.split("/")
    if parts[-1] == ".git" or ".git" in parts[:-1]:
        return True
    if any(p in IGNORE_DIRS for p in parts[:-1]):
        t = tracked(rel) if callable(tracked) else (rel in tracked if isinstance(tracked, (set, frozenset, dict)) else tracked)
        if not t:
            return True
    full = os.path.abspath(os.path.join(root, rel))
    data = os.path.abspath(common.data_dir())
    return full == data or full.startswith(data + os.sep)


def _git(root, *args, **kw):
    r = subprocess.run(["git", "--no-optional-locks", "-C", root] + list(args), capture_output=True,
                       timeout=kw.get("timeout", 5), stdin=subprocess.DEVNULL)
    if r.returncode != 0 and kw.get("check", True):
        raise RuntimeError("git %s: rc %d %s" % (args[0], r.returncode, r.stderr[:100].decode("utf-8", "replace")))
    return r.stdout


def dirty_files(root):
    """[(rel, untracked)] from git status; raises on git failure (the caller logs it)."""
    out = _git(root, "status", "--porcelain", "-z", "--untracked-files=all")
    files = []
    parts = out.split(b"\0")
    i = 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if len(e) < 4:
            continue
        code, p = e[:2], os.fsdecode(e[3:])
        if code[:1] in (b"R", b"C"):
            i += 1  # skip the original name
        files.append((p, code == b"??"))
    return files


def read_text(path, root=None):
    """Text of a regular file <= MAXSIZE; never follows symlinks (leaf or, with root, any parent)."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAXSIZE:
            return None
        if root is not None:
            r = os.path.realpath(root)
            if not (os.path.realpath(path) + os.sep).startswith(r + os.sep):
                return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as f:
            b = f.read(MAXSIZE + 1)
        if len(b) > MAXSIZE or b"\0" in b:
            return None
        return b.decode("utf-8", "replace")
    except OSError:
        return None


def match_eol(stored, disk):
    """Git stores text with LF but checks it out with CRLF under core.autocrlf (the Windows default), so a
    version read from git can differ from the untouched file only in line endings. Give `stored` the line
    endings of `disk` so only real changes show."""
    if stored and disk:
        if "\r\n" in disk and "\r\n" not in stored:
            return stored.replace("\n", "\r\n")
        if "\r\n" not in disk and "\r\n" in stored:
            return stored.replace("\r\n", "\n")
    return stored


def head_text(root, rel):
    """HEAD version of a file: "" when HEAD does not have it (a new file), None when unknown (too big,
    binary, git failed): the caller must then skip, never diff against a different base."""
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-C", root, "show", "HEAD:" + rel], capture_output=True,
                           timeout=5, stdin=subprocess.DEVNULL)
    except Exception as e:
        log_error("git show HEAD:%s failed: %s" % (rel, e))
        return None
    if r.returncode != 0:
        return ""
    b = r.stdout
    if len(b) > MAXSIZE or b"\0" in b:
        return None
    return b.decode("utf-8", "replace")


MAX_MATRIX = 1500000  # lines_a * lines_b above which we do not run SequenceMatcher


def _opcodes(a, b):
    """Opcodes for line lists; trims common head/tail first and falls back to one coarse hunk when big."""
    p = 0
    while p < len(a) and p < len(b) and a[p] == b[p]:
        p += 1
    s = 0
    while s < len(a) - p and s < len(b) - p and a[len(a) - 1 - s] == b[len(b) - 1 - s]:
        s += 1
    a2, b2 = a[p:len(a) - s], b[p:len(b) - s]
    if not a2 and not b2:
        return []
    if len(a2) * len(b2) > MAX_MATRIX:
        return [("replace", p, p + len(a2), p, p + len(b2))]
    ops = difflib.SequenceMatcher(None, a2, b2, autojunk=False).get_opcodes()
    return [(t, i1 + p, i2 + p, j1 + p, j2 + p) for t, i1, i2, j1, j2 in ops]


def diff_recs(old, new, path, ts, cwd, agent="git"):
    a, b = old.splitlines(True), new.splitlines(True)
    recs = []
    for tag, i1, i2, j1, j2 in _opcodes(a, b):
        if tag == "equal":
            continue
        lo, hi = max(0, i1 - CONTEXT), min(len(a), i2 + CONTEXT)
        jlo, jhi = max(0, j1 - CONTEXT), min(len(b), j2 + CONTEXT)
        o, n = "".join(a[lo:hi]).rstrip("\n"), "".join(b[jlo:jhi]).rstrip("\n")
        recs.append({"ts": ts, "kind": "edit", "quiet": True, "agent": agent, "tool": "Edit", "file": path,
                     "old": o, "new": n, "replace_all": False, "cwd": cwd, "source": "git"})
    return recs


def write_rec(path, content, ts, cwd, agent, source="git"):
    return {"ts": ts, "kind": "edit", "quiet": True, "agent": agent, "tool": "Write", "file": path,
            "content": content, "cwd": cwd, "source": source}


MAX_POLL_BYTES = 8 * 1024 * 1024  # file bytes GitWatcher reads per poll; the rest waits for the next one
FRESH = 3.0                       # a file modified this recently is re-read even when mtime/size look equal


def _stat(path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return (st.st_mtime_ns, st.st_size)


def _maybe_stale(st, now):
    """Same size + same mtime can still be a rewrite when the mtime granularity is coarse (whole seconds,
    FAT's 2 s) or the file was touched within the last moments (L-6)."""
    return st[0] % 1000000000 == 0 or abs(now - st[0] / 1e9) < FRESH


class GitWatcher(object):
    def __init__(self, root, agent="git"):
        self.root = os.path.abspath(root)
        self.agent = agent
        self.snap = {}     # rel -> text at last sight
        self.stats = {}    # rel -> (mtime_ns, size) at last read
        self.unbased = set()  # first-poll files not read yet (budget): baselined silently later
        self.first = True
        self.reads = 0

    def _read(self, rel):
        self.reads += 1
        return read_text(os.path.join(self.root, rel), self.root)

    def poll(self):
        recs, now = [], time.time()
        try:
            dirty = dict(dirty_files(self.root))
        except Exception as e:
            log_error("git status failed in %s: %s" % (self.root, e))
            return []
        budget = MAX_POLL_BYTES
        for rel in sorted(set(dirty) | set(self.snap) | self.unbased):
            if ignored(rel, self.root, tracked=(rel in dirty and not dirty[rel])):
                self.snap.pop(rel, None)
                self.stats.pop(rel, None)
                self.unbased.discard(rel)
                continue
            path = os.path.join(self.root, rel)
            st = _stat(path)
            if st is None or st[1] > MAXSIZE:
                self.snap.pop(rel, None)
                self.stats.pop(rel, None)
                self.unbased.discard(rel)
                continue
            if rel in self.snap and self.stats.get(rel) == st and not _maybe_stale(st, now):
                if rel not in dirty:  # committed / reverted to the same text: forget it, nothing changed
                    self.snap.pop(rel, None)
                    self.stats.pop(rel, None)
                continue
            if budget <= 0:
                if self.first:
                    self.unbased.add(rel)
                continue
            budget -= max(st[1], 1)
            cur = self._read(rel)
            if cur is None:
                self.snap.pop(rel, None)
                self.stats.pop(rel, None)
                self.unbased.discard(rel)
                continue
            if rel in self.unbased:
                self.unbased.discard(rel)
                self.snap[rel], self.stats[rel] = cur, st
                continue
            if rel in self.snap:
                prev = self.snap[rel]
            elif self.first:
                self.snap[rel], self.stats[rel] = cur, st
                continue
            else:
                prev = "" if dirty.get(rel) else head_text(self.root, rel)
                if prev is None:  # HEAD version unknown / too big to diff: say so, never diff against a guess
                    log_error("skipped %s: no usable HEAD text" % rel)
                    continue
                if prev == "":  # untracked or new in the index -> a Write
                    recs.append(write_rec(path, cur, now, self.root, self.agent))
                    self.snap[rel], self.stats[rel] = cur, st
                    continue
                prev = match_eol(prev, cur)
            if cur != prev:
                recs += diff_recs(prev, cur, path, now, self.root, self.agent)
            if rel in dirty:
                self.snap[rel], self.stats[rel] = cur, st
            else:
                self.snap.pop(rel, None)
                self.stats.pop(rel, None)
        self.first = False
        return recs


HOLD = 2.0     # seconds to wait for a hook/transcript event of the same change before emitting
RECENT = 10.0  # an event this recent for the same file/text counts as "already emitted"
MIN_COVER = 12  # a Write explains a disk hunk only if the hunk's new text is at least this long


def _lf(s):
    return (s or "").replace("\r\n", "\n")


def _core(old, new):
    """(old, new) without the common leading / trailing lines (the context lines of a disk hunk)."""
    a, b = _lf(old).split("\n"), _lf(new).split("\n")
    p = 0
    while p < len(a) and p < len(b) and a[p] == b[p]:
        p += 1
    s = 0
    while s < len(a) - p and s < len(b) - p and a[len(a) - 1 - s] == b[len(b) - 1 - s]:
        s += 1
    return "\n".join(a[p:len(a) - s]).strip(), "\n".join(b[p:len(b) - s]).strip()


def covered(rec, events):
    """True if one of `events` (same file) already describes this synthetic record.
    Exact comparison, no substring containment (M-12): an Edit matches when its changed lines (context
    stripped, line endings ignored) are equal; a Write matches an equal Write, or explains an Edit whose new
    text (>= MIN_COVER chars) it contains while its old text is gone. The same event id always matches."""
    rid = rec.get("id")
    for ev in events:
        if ev.get("file") != rec["file"]:
            continue
        if rid and ev.get("id") == rid:
            return True
        if ev.get("tool") == "Write":
            c = _lf(ev.get("content"))
            if rec["tool"] == "Write":
                if c == _lf(rec.get("content")):
                    return True
            elif rec["tool"] == "Edit":
                o, n = _core(rec.get("old"), rec.get("new"))
                if len(n) >= MIN_COVER and n in c and (not o or o not in c):
                    return True
        elif ev.get("tool") == "Edit" and rec["tool"] == "Edit":
            if _core(ev.get("old"), ev.get("new")) == _core(rec.get("old"), rec.get("new")):
                o, n = _core(rec.get("old"), rec.get("new"))
                if o != n:
                    return True
    return False


TAIL_BYTES = 400000


def tail_events(path, since_ts):
    """Events with ts >= since_ts from the last TAIL_BYTES of events.jsonl (one bounded read)."""
    try:
        with open(path or common.events_path(), "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - TAIL_BYTES))
            txt = f.read().decode("utf-8", "replace")
        lines = txt.splitlines()
        if size > TAIL_BYTES and lines:
            lines = lines[1:]  # the first line is cut
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            e = json.loads(ln)
        except Exception:
            continue
        if isinstance(e, dict) and (e.get("ts") or 0) >= since_ts:
            out.append(e)
    return out


class GitAdapter(object):
    """Catches file changes made behind the hook's back (e.g. an agent's shell commands).

    Wraps GitWatcher; holds each change HOLD seconds and drops it if a Write/Edit event for the same text
    was emitted by another source in the meantime."""
    name = "file-change"

    def __init__(self, root, events_path=None, interval=1.0):
        self.w = GitWatcher(root, agent="file change")
        self.events_path = events_path
        self.interval = interval
        self.next = 0.0
        self.pending = []  # (ready_time, rec)

    def accept(self, rec, rid=None):
        return True

    def poll(self):
        now = time.time()
        if now >= self.next:
            self.next = now + self.interval
            try:
                for r in self.w.poll():
                    self.pending.append((now + HOLD, r))
            except Exception as e:
                log_error("file-change poll failed: %s" % e)
        ready = [(t, r) for t, r in self.pending if t <= now]
        if not ready:
            return []
        self.pending = [(t, r) for t, r in self.pending if t > now]
        since = min(r["ts"] for _t, r in ready) - RECENT
        recent = [e for e in tail_events(self.events_path, since) if e.get("agent") != "file change"]  # once per poll
        out = []
        for _t, r in ready:
            if not covered(r, [e for e in recent if (e.get("ts") or 0) >= r["ts"] - RECENT]):
                r["ts"] = now
                out.append(r)
        return out


def main(args):
    if not args or args[0] in ("-h", "--help"):
        print("usage: cuckcoding watch-git <dir> [--interval SECONDS]")
        return 2
    root = args[0]
    interval = 1.0
    if "--interval" in args:
        interval = float(args[args.index("--interval") + 1])
    if not os.path.isdir(os.path.join(root, ".git")) and subprocess.run(
            ["git", "-C", root, "rev-parse"], capture_output=True, stdin=subprocess.DEVNULL).returncode != 0:
        print("cuckcoding: %s is not a git work tree" % root, file=sys.stderr)
        return 1
    w = GitWatcher(root)
    print("cuckcoding: watching %s for changes (Ctrl-C to stop)" % w.root, file=sys.stderr)
    try:
        while True:
            try:
                common.emit(w.poll())
            except Exception as e:
                print("cuckcoding: %s" % e, file=sys.stderr)
            time.sleep(interval)
    except KeyboardInterrupt:
        pass
    return 0
