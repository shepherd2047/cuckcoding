"""Generic fallback: poll a git work tree and emit edits from file changes (any agent)."""
import os
import sys
import time
import difflib
import subprocess

from . import common

MAXSIZE = 1024 * 1024
CONTEXT = 1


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


def read_text(path):
    try:
        if os.path.getsize(path) > MAXSIZE:
            return None
        with open(path, "rb") as f:
            b = f.read()
        if b"\0" in b:
            return None
        return b.decode("utf-8", "replace")
    except OSError:
        return None


def head_text(root, rel):
    try:
        b = _git(root, "show", "HEAD:" + rel)
        return b.decode("utf-8", "replace") if b and b"\0" not in b else ""
    except Exception:
        return ""


def diff_recs(old, new, path, ts, cwd):
    a, b = old.splitlines(True), new.splitlines(True)
    recs = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        lo, hi = max(0, i1 - CONTEXT), min(len(a), i2 + CONTEXT)
        jlo, jhi = max(0, j1 - CONTEXT), min(len(b), j2 + CONTEXT)
        o, n = "".join(a[lo:hi]).rstrip("\n"), "".join(b[jlo:jhi]).rstrip("\n")
        recs.append({"ts": ts, "agent": "git", "tool": "Edit", "file": path, "old": o, "new": n,
                     "replace_all": False, "cwd": cwd, "source": "git"})
    return recs


class GitWatcher(object):
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.snap = {}
        self.first = True

    def poll(self):
        recs, now = [], time.time()
        dirty = dict(dirty_files(self.root))
        names = set(dirty) | set(self.snap)
        for rel in sorted(names):
            path = os.path.join(self.root, rel)
            cur = read_text(path)
            if cur is None:
                self.snap.pop(rel, None)
                continue
            if rel in self.snap:
                prev = self.snap[rel]
            elif self.first:
                self.snap[rel] = cur
                continue
            else:
                prev = "" if dirty.get(rel) else head_text(self.root, rel)
                if dirty.get(rel):  # untracked new file -> a Write
                    recs.append({"ts": now, "agent": "git", "tool": "Write", "file": path, "content": cur,
                                 "cwd": self.root, "source": "git"})
                    self.snap[rel] = cur
                    continue
            if cur != prev:
                recs += diff_recs(prev, cur, path, now, self.root)
            if rel in dirty:
                self.snap[rel] = cur
            else:
                self.snap.pop(rel, None)
        self.first = False
        return recs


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
