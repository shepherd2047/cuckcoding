"""Generic fallback: poll a git work tree and emit edits from file changes (any agent)."""
import os
import sys
import stat
import time
import difflib
import subprocess

from . import common

MAXSIZE = 512 * 1024
CONTEXT = 1
IGNORE_DIRS = {".git", "node_modules", "build", "dist", "target", "__pycache__", ".venv", "venv", ".next", ".gradle"}


def ignored(rel, root):
    """Skip build output / vendored dirs and cuckcoding's own data dir."""
    parts = rel.replace("\\", "/").split("/")
    if any(p in IGNORE_DIRS for p in parts[:-1]) or parts[-1] == ".git":
        return True
    full = os.path.abspath(os.path.join(root, rel))
    data = os.path.abspath(common.data_dir())
    return full == data or full.startswith(data + os.sep)


def _git(root, *args):
    return subprocess.run(["git", "-C", root] + list(args), capture_output=True, timeout=20).stdout


def dirty_files(root):
    out = _git(root, "status", "--porcelain", "-z", "--untracked-files=all")
    files = []
    parts = out.split(b"\0")
    i = 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if len(e) < 4:
            continue
        code, p = e[:2], e[3:].decode("utf-8", "replace")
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
    try:
        b = _git(root, "show", "HEAD:" + rel)
        if len(b) > MAXSIZE:
            return None
        return b.decode("utf-8", "replace") if b and b"\0" not in b else ""
    except Exception:
        return ""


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
        recs.append({"ts": ts, "agent": agent, "tool": "Edit", "file": path, "old": o, "new": n,
                     "replace_all": False, "cwd": cwd, "source": "git"})
    return recs


class GitWatcher(object):
    def __init__(self, root, agent="git"):
        self.root = os.path.abspath(root)
        self.agent = agent
        self.snap = {}
        self.first = True

    def poll(self):
        recs, now = [], time.time()
        dirty = dict(dirty_files(self.root))
        names = set(dirty) | set(self.snap)
        for rel in sorted(names):
            if ignored(rel, self.root):
                self.snap.pop(rel, None)
                continue
            path = os.path.join(self.root, rel)
            cur = read_text(path, self.root)
            if cur is None:
                self.snap.pop(rel, None)
                continue
            if rel in self.snap:
                prev = self.snap[rel]
            elif self.first:
                self.snap[rel] = cur
                continue
            else:
                prev = "" if dirty.get(rel) else match_eol(head_text(self.root, rel), cur)
                if prev is None:  # HEAD version too big to diff
                    continue
                if dirty.get(rel):  # untracked new file -> a Write
                    recs.append({"ts": now, "agent": self.agent, "tool": "Write", "file": path, "content": cur,
                                 "cwd": self.root, "source": "git"})
                    self.snap[rel] = cur
                    continue
            if cur != prev:
                recs += diff_recs(prev, cur, path, now, self.root, self.agent)
            if rel in dirty:
                self.snap[rel] = cur
            else:
                self.snap.pop(rel, None)
        self.first = False
        return recs


HOLD = 2.0     # seconds to wait for a hook/transcript event of the same change before emitting
RECENT = 10.0  # an event this recent for the same file/text counts as "already emitted"


def _lf(s):
    return (s or "").replace("\r\n", "\n")


def covered(rec, events):
    """True if one of `events` (same file) already describes this synthetic record.
    Line endings are ignored: tools report LF text even for CRLF files (Windows), the disk diff has CRLF."""
    for ev in events:
        if ev.get("file") != rec["file"]:
            continue
        if ev.get("tool") == "Write":
            c = _lf(ev.get("content"))
            if rec["tool"] == "Write" and c == _lf(rec.get("content")):
                return True
            if rec["tool"] == "Edit" and _lf(rec.get("new")) in c:
                return True
        elif ev.get("tool") == "Edit" and rec["tool"] == "Edit":
            n, rn = _lf(ev.get("new")).strip(), _lf(rec.get("new")).strip()
            if (n and n in rn) or (rn and rn in n):
                return True
    return False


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

    def accept(self, rec):
        return True

    def poll(self):
        now = time.time()
        if now >= self.next:
            self.next = now + self.interval
            try:
                for r in self.w.poll():
                    self.pending.append((now + HOLD, r))
            except Exception:
                pass
        out, keep = [], []
        for ready, r in self.pending:
            if ready > now:
                keep.append((ready, r))
                continue
            recent = [e for e in common.read_events(self.events_path)
                      if e.get("agent") != "file change" and (e.get("ts") or 0) >= r["ts"] - RECENT]
            if not covered(r, recent):
                r["ts"] = now
                out.append(r)
        self.pending = keep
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
            ["git", "-C", root, "rev-parse"], capture_output=True).returncode != 0:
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
