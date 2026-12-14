"""Catch file changes made by Claude Code's Bash tool, with hooks (no polling).

PreToolUse(Bash):  snapshot the files under the hook's cwd (stat for all, content blobs for the ones we may
                   need to show a "before" for) and store it under the tool_use_id.
PostToolUse(Bash): list again, find what changed / is new, and emit Edit / Write events labelled with the agent.

Everything here degrades silently: too big, too slow, git missing, any error -> emit nothing. Never raises out
of pre()/post(), never prints.
"""
import os
import re
import json
import stat
import time
import hashlib
import subprocess

from . import common
from .gitwatch import IGNORE_DIRS, MAXSIZE, diff_recs, covered, ignored, match_eol

MAX_FILES = 5000          # more candidate files than this: do not walk (git: only dirty files are tracked)
MAX_ENTRIES = 20000       # directory entries visited by the non-git walk before giving up
PRE_BUDGET = 0.15        # seconds spent hashing/caching in PreToolUse
CACHE_MAX = 50 * 1024 * 1024
SNAP_MAX_AGE = 3600
MAX_CHANGED = 50
RECENT = 10.0
NOT_TEXT = "-"
SENSITIVE = "s"


def _dirs():
    d = common.data_dir()
    return (os.path.join(d, "shellsnap"), os.path.join(d, "shellcache"), os.path.join(d, "shellindex"))


def _sid(d):
    s = d.get("tool_use_id") or (str(d.get("session_id") or "") + "-last")
    return re.sub(r"[^A-Za-z0-9_.-]", "_", s)[:120] or "x"


def _git(root, *args):
    r = subprocess.run(["git", "-C", root] + list(args), capture_output=True, timeout=2, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout


def _git_root(cwd):
    try:
        rc, out = _git(cwd, "rev-parse", "--show-toplevel")
        root = out.decode("utf-8", "replace").strip()
        return os.path.normpath(root) if rc == 0 and root and os.path.isdir(root) else None
    except Exception:
        return None


def _stat(path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return (st.st_mtime_ns, st.st_size)


def _read(path):
    """Bytes of a small regular text file (no symlinks), else None."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAXSIZE:
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            b = f.read(MAXSIZE + 1)
        return None if len(b) > MAXSIZE or b"\0" in b else b
    except OSError:
        return None


def _list_git(root):
    """({rel: (mtime_ns, size)}, dirty set) for tracked + modified + untracked files."""
    rc, out = _git(root, "ls-files", "-z", "-m", "-o", "--exclude-standard")
    if rc != 0:
        raise RuntimeError("git ls-files")
    dirty = set(p for p in out.decode("utf-8", "replace").split("\0") if p)
    rels = set(dirty)
    rc, out = _git(root, "ls-files", "-z")
    if rc == 0 and out.count(b"\0") <= MAX_FILES:
        rels |= set(p for p in out.decode("utf-8", "replace").split("\0") if p)
    files = {}
    for rel in rels:
        if ignored(rel, root):
            continue
        s = _stat(os.path.join(root, rel))
        if s:
            files[rel] = s
    if len(files) > MAX_FILES * 2:
        raise RuntimeError("too many files")
    return files, dirty


def _list_walk(root):
    files, seen = {}, 0
    dataabs = os.path.abspath(common.data_dir())
    for dp, dns, fns in os.walk(root, followlinks=False):
        dns[:] = [x for x in dns if x not in IGNORE_DIRS and os.path.abspath(os.path.join(dp, x)) != dataabs]
        for fn in fns:
            seen += 1
            if seen > MAX_ENTRIES or len(files) > MAX_FILES:
                raise RuntimeError("directory too big")
            full = os.path.join(dp, fn)
            s = _stat(full)
            if s:
                files[os.path.relpath(full, root)] = s
    return files


def _blob(h):
    return os.path.join(_dirs()[1], h)


def _store_blob(b):
    h = hashlib.sha1(b).hexdigest()
    p = _blob(h)
    if not os.path.exists(p):
        common.ensure_private_dir(_dirs()[1])
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(b)
    return h


def _prune_cache():
    try:
        items = []
        total = 0
        with os.scandir(_dirs()[1]) as it:
            for e in it:
                st = e.stat()
                items.append((st.st_mtime, st.st_size, e.path))
                total += st.st_size
        if total <= CACHE_MAX:
            return
        items.sort()
        for _m, size, p in items:
            if total <= CACHE_MAX * 0.8:
                break
            try:
                os.remove(p)
                total -= size
            except OSError:
                pass
    except OSError:
        pass


def _private_json_write(path, obj):
    common.ensure_private_dir(os.path.dirname(path))
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def pre(d):
    cwd = d.get("cwd") or ""
    if not os.path.isdir(cwd):
        return
    snapdir, _cache, idxdir = _dirs()
    now = time.time()
    try:  # forget snapshots of commands that never reported back
        for n in os.listdir(snapdir):
            p = os.path.join(snapdir, n)
            if now - os.stat(p).st_mtime > SNAP_MAX_AGE:
                os.remove(p)
    except OSError:
        pass
    root = _git_root(cwd)
    try:
        if root:
            files, dirty = _list_git(root)
        else:
            root, dirty = os.path.normpath(cwd), None
            files = _list_walk(root)
    except Exception:
        return
    idxp = None
    index = {}
    if dirty is None:
        idxp = os.path.join(idxdir, hashlib.sha1(root.encode("utf-8", "replace")).hexdigest() + ".json")
        index = _load_json(idxp) or {}
    deadline = time.time() + PRE_BUDGET
    out, wrote = {}, False
    for rel, (m, s) in files.items():
        h = None
        need = dirty is None or rel in dirty
        if common.is_sensitive(rel):
            h = SENSITIVE
        elif s > MAXSIZE:
            h = NOT_TEXT
        elif need and time.time() < deadline:
            old = index.get(rel)
            if old and old[0] == m and old[1] == s and old[2] and (old[2] in (NOT_TEXT,) or os.path.exists(_blob(old[2]))):
                h = old[2]
            else:
                b = _read(os.path.join(root, rel))
                if b is None:
                    h = NOT_TEXT
                else:
                    h = _store_blob(b)
                    wrote = True
        out[rel] = [m, s, h]
    _private_json_write(os.path.join(snapdir, _sid(d) + ".json"),
                        {"root": root, "git": dirty is not None, "files": out, "t": now})
    if idxp:
        _private_json_write(idxp, out)
    if wrote:
        _prune_cache()


def _tail_events(path, ts):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 200000))
            txt = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    out = []
    for ln in txt.splitlines():
        try:
            e = json.loads(ln)
        except Exception:
            continue
        if isinstance(e, dict) and (e.get("ts") or 0) >= ts - RECENT:
            out.append(e)
    return out


def post(d):
    sp = os.path.join(_dirs()[0], _sid(d) + ".json")
    snap = _load_json(sp)
    try:
        os.remove(sp)
    except OSError:
        pass
    if not isinstance(snap, dict):
        return
    root, git, before = snap.get("root"), bool(snap.get("git")), snap.get("files") or {}
    if not root or not os.path.isdir(root):
        return
    try:
        cur = _list_git(root)[0] if git else _list_walk(root)
    except Exception:
        return
    changed = []
    for rel, c in cur.items():
        p = before.get(rel)
        if p and p[0] == c[0] and p[1] == c[1]:
            continue
        changed.append((rel, p))
    if not changed or len(changed) > MAX_CHANGED:
        changed = changed[:MAX_CHANGED]
    agent = d.get("agent_type") or ("agent" if d.get("agent_id") else "main")
    ts = time.time()
    recs = []
    for rel, p in sorted(changed):
        path = os.path.join(root, rel)
        if common.is_sensitive(rel):
            recs.append({"ts": ts, "agent": agent, "tool": "Edit", "file": path, "old": "", "new": "x",
                         "replace_all": False, "cwd": root, "source": "claude-hook-bash"})
            continue
        b = _read(path)
        if b is None:
            continue
        after = b.decode("utf-8", "replace")
        old = None
        if p is None:
            tracked = False
            if git:
                try:
                    tracked = _git(root, "cat-file", "-e", ":" + rel)[0] == 0
                except Exception:
                    tracked = False
            if not tracked:
                recs.append({"ts": ts, "agent": agent, "tool": "Write", "file": path, "content": after,
                             "cwd": root, "source": "claude-hook-bash"})
                continue
            old = match_eol(_index_text(root, rel), after)
        elif p[2] in (NOT_TEXT, SENSITIVE):
            continue
        elif p[2] is None:  # clean in git at PreToolUse: the index has it (LF; the file may be CRLF)
            old = match_eol(_index_text(root, rel), after) if git else None
        else:
            try:
                with open(_blob(p[2]), "rb") as f:
                    old = f.read().decode("utf-8", "replace")
                os.utime(_blob(p[2]), None)
            except OSError:
                old = None
        if old is None or old == after:
            continue
        for r in diff_recs(old, after, path, ts, root, agent):
            r["source"] = "claude-hook-bash"
            recs.append(r)
    if not recs:
        return
    recent = [dict(e, file=os.path.realpath(e.get("file") or "")) for e in _tail_events(common.events_path(), ts)]
    recs = [r for r in recs if not covered(dict(r, file=os.path.realpath(r["file"])), recent)]
    common.emit(recs[:200])


def _index_text(root, rel):
    try:
        rc, out = _git(root, "show", ":" + rel)
        if rc != 0 or len(out) > MAXSIZE or b"\0" in out:
            return None
        return out.decode("utf-8", "replace")
    except Exception:
        return None


def handle(d):
    """Dispatch a Bash PreToolUse / PostToolUse hook payload. Never raises."""
    try:
        ev = d.get("hook_event_name")
        if ev == "PreToolUse":
            pre(d)
        elif ev == "PostToolUse":
            post(d)
    except BaseException:
        pass
