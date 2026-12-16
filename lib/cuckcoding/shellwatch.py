"""Catch file changes made by Claude Code's Bash tool, with hooks (no polling).

PreToolUse(Bash):  snapshot the work tree around the hook's cwd: stat of every file, the "before" text of every
                   dirty file (content blob, private, aged out after a day) and, in a git repo, the index blob id
                   of every clean tracked file (`git ls-files -s` at THIS moment, so `git add` / `checkout` /
                   `commit -a` inside the command cannot change what we call "before").
PostToolUse / PostToolUseFailure (Bash): list again, find what changed / is new, emit quiet Edit records, and
                   for a clone / install / build (many new files, or new files under a new directory) ONE quiet
                   activity record instead of replaying them.

Everything here degrades to "emit nothing", but never silently: failures and skipped files are one line each in
<data>/hook-errors.log. Never raises out of handle(), never prints.

Verified against https://code.claude.com/docs/en/hooks (2026-12): a failed tool call fires PostToolUseFailure
(with tool_use_id, error "Exit code N", is_interrupt), not PostToolUse; settings.py registers it and handle()
treats it like PostToolUse. NOT documented / assumed: for run_in_background Bash the hooks fire when the call
returns, so later changes of the background process are not seen here (the opt-in `watch-git` adapter covers
them); a pre snapshot that is never consumed (killed session) is deleted after SNAP_MAX_AGE.
"""
import os
import re
import json
import stat
import time
import hashlib
import subprocess

from . import common
from . import gitwatch
from .gitwatch import IGNORE_DIRS, MAXSIZE, diff_recs, write_rec, covered, ignored, match_eol, log_error

MAX_FILES = 5000          # more files than this in one git tree: only the dirty ones are followed
MAX_ENTRIES = 20000       # directory entries visited by the non-git walk before giving up
PRE_BUDGET = 0.15         # seconds spent reading/hashing file contents in PreToolUse
POST_BUDGET = 2.5         # seconds for the whole PostToolUse work (the hook timeout is 5)
GIT_TIMEOUT = 1.5
CACHE_MAX = 50 * 1024 * 1024
BLOB_MAX_AGE = 24 * 3600
SNAP_MAX_AGE = 3600
PRUNE_EVERY = 60.0        # seconds between blob prunes (stamp file), so the hook stays cheap
MAX_CHANGED = 50
MAX_NEW_FILES = 3         # more new files than this = a clone/install/build: one quiet summary, no Writes
RECENT = 10.0
FRESH = 3.0
NOT_TEXT = "-"
SENSITIVE = "s"
GIT_PREFIX = "g:"
SOURCE = "claude-hook-bash"


def _log(msg):
    log_error("shellwatch: " + msg)


def _dirs():
    d = common.data_dir()
    return (os.path.join(d, "shellsnap"), os.path.join(d, "shellcache"), os.path.join(d, "shellindex"))


def _sid(d):
    s = d.get("tool_use_id") or (str(d.get("session_id") or "") + "-last")
    return re.sub(r"[^A-Za-z0-9_.-]", "_", s)[:120] or "x"


def _git(root, *args):
    r = subprocess.run(["git", "--no-optional-locks", "-C", root] + list(args), capture_output=True,
                       timeout=GIT_TIMEOUT, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout


def _git_root(cwd):
    try:
        rc, out = _git(cwd, "rev-parse", "--show-toplevel")
        root = os.fsdecode(out).strip()
        return os.path.normpath(root) if rc == 0 and root and os.path.isdir(root) else None
    except Exception as e:
        _log("git rev-parse in %s failed: %s" % (cwd, e))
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
    """Bytes of a small regular file (no symlinks), else None (too big, binary, unreadable)."""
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


def _coarse(m, t):
    """mtime that cannot tell two rewrites apart: whole seconds, or modified right around the snapshot (L-6)."""
    return m % 1000000000 == 0 or abs(t - m / 1e9) < FRESH


def _git_blob_id(b):
    return hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()


def _display(rel):
    """A path that survives JSON / UTF-8 (undecodable bytes -> U+FFFD)."""
    return rel.encode("utf-8", "replace").decode("utf-8")


# ---- listing -------------------------------------------------------------------------------------------------

def _list_git(root):
    """(files {rel: (mtime_ns, size)}, dirty set, untracked set, index {rel: blob id}, big)."""
    rc, out = _git(root, "ls-files", "-s", "-z")
    if rc != 0:
        raise RuntimeError("git ls-files -s")
    idx = {}
    for ent in out.split(b"\0"):
        meta, _t, path = ent.partition(b"\t")
        bits = meta.split()
        if path and len(bits) == 3 and bits[0] != b"160000":  # 160000 = submodule
            idx[os.fsdecode(path)] = bits[1].decode("ascii", "replace")
    rc, out = _git(root, "ls-files", "-t", "-z", "-m", "-o", "--exclude-standard")
    if rc != 0:
        raise RuntimeError("git ls-files -m -o")
    dirty, untracked = set(), set()
    for ent in out.split(b"\0"):
        if len(ent) < 3:
            continue
        rel = os.fsdecode(ent[2:])
        dirty.add(rel)
        if ent[:1] == b"?":
            untracked.add(rel)
    big = len(idx) > MAX_FILES
    rels = set(dirty) if big else dirty | set(idx)
    if big:
        _log("%s has %d tracked files (> %d): only files that are dirty at the start are followed"
             % (root, len(idx), MAX_FILES))
    files = {}
    for rel in rels:
        if ignored(rel, root, tracked=idx):
            continue
        s = _stat(os.path.join(root, rel))
        if s:
            files[rel] = s
    if len(files) > MAX_FILES * 2:
        raise RuntimeError("too many files")
    return files, dirty, untracked, idx, big


def _skip_walk(root):
    """Directories we never walk: home, the filesystem root, and their parents (M-17)."""
    r = os.path.realpath(root)
    h = os.path.realpath(common.home())
    if r == h or h.startswith(r.rstrip(os.sep) + os.sep) or os.path.dirname(r) == r:
        return True
    return False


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


# ---- blob store ----------------------------------------------------------------------------------------------

def _blob(h):
    return os.path.join(_dirs()[1], h)


def _store_blob(b):
    """Content-addressed, private, race-free: temp name + os.replace; an existing blob of the right size is
    fine (FileExistsError / a concurrent writer is success)."""
    h = hashlib.sha1(b).hexdigest()
    p = _blob(h)
    try:
        if os.path.getsize(p) == len(b):
            os.utime(p, None)
            return h
    except OSError:
        pass
    common.ensure_private_dir(_dirs()[1])
    tmp = "%s.%d.%x.tmp" % (p, os.getpid(), time.time_ns() & 0xffffff)
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(b)
        os.replace(tmp, p)
    except FileExistsError:
        pass
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return h


def _blob_ok(h, size=None):
    try:
        return size is None or os.path.getsize(_blob(h)) == size
    except OSError:
        return False


def _load_blob(h):
    """Text of blob `h`, or None if it is missing, truncated or does not hash to its name."""
    try:
        with open(_blob(h), "rb") as f:
            b = f.read(MAXSIZE + 1)
    except OSError:
        return None
    if hashlib.sha1(b).hexdigest() != h:
        _log("blob %s is corrupt (truncated?): ignored" % h[:10])
        return None
    try:
        os.utime(_blob(h), None)
    except OSError:
        pass
    return b.decode("utf-8", "replace")


def _prune_cache(force=True):
    """Delete blobs older than BLOB_MAX_AGE, then the oldest until the total is under CACHE_MAX * 0.8. With
    force=False it runs at most once per PRUNE_EVERY seconds (a stamp file), so the hook stays cheap."""
    cdir = _dirs()[1]
    try:
        stamp = cdir + ".pruned"
        now = time.time()
        if not force:
            try:
                if now - os.stat(stamp).st_mtime < PRUNE_EVERY:
                    return
            except OSError:
                pass
        items, total = [], 0
        with os.scandir(cdir) as it:
            for e in it:
                st = e.stat()
                if now - st.st_mtime > BLOB_MAX_AGE or (e.name.endswith(".tmp") and now - st.st_mtime > 600):
                    try:
                        os.remove(e.path)
                    except OSError:
                        pass
                    continue
                items.append((st.st_mtime, st.st_size, e.path))
                total += st.st_size
        if total > CACHE_MAX:
            items.sort()
            for _m, size, p in items:
                if total <= CACHE_MAX * 0.8:
                    break
                try:
                    os.remove(p)
                    total -= size
                except OSError:
                    pass
        with open(stamp, "w"):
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


# ---- PreToolUse ----------------------------------------------------------------------------------------------

def _hash_file(root, rel, m, s, index):
    """h for one file whose before-text we want: blob id, NOT_TEXT, SENSITIVE, or None (budget)."""
    old = index.get(rel)
    if old and old[0] == m and old[1] == s and old[2] and (old[2] in (NOT_TEXT, SENSITIVE) or _blob_ok(old[2], s)):
        if old[2] not in (NOT_TEXT, SENSITIVE):
            try:
                os.utime(_blob(old[2]), None)
            except OSError:
                pass
        return old[2]
    b = _read(os.path.join(root, rel))
    if b is None:
        return NOT_TEXT
    if common.looks_secret(b.decode("utf-8", "replace")):
        return SENSITIVE  # M-10: never store it
    return _store_blob(b)


def pre(d):
    cwd = d.get("cwd") or ""
    if not os.path.isdir(cwd):
        return
    snapdir, _cache, idxdir = _dirs()
    now = time.time()
    try:  # forget snapshots of commands that never reported back (killed session, background call)
        for n in os.listdir(snapdir):
            p = os.path.join(snapdir, n)
            if now - os.stat(p).st_mtime > SNAP_MAX_AGE:
                os.remove(p)
    except OSError:
        pass
    root = _git_root(cwd)
    idx, dirty, big = {}, None, False
    try:
        if root:
            files, dirty, _untracked, idx, big = _list_git(root)
        else:
            root = os.path.normpath(cwd)
            if _skip_walk(root):
                _log("not a git repo and too broad to walk (%s): not tracked" % root)
                return
            files = _list_walk(root)
    except Exception as e:
        _log("listing %s failed: %s" % (root, e))
        return
    idxp, index = None, {}
    if dirty is None:
        idxp = os.path.join(idxdir, hashlib.sha1(root.encode("utf-8", "replace")).hexdigest() + ".json")
        index = _load_json(idxp) or {}
    # who needs a before-text: every file outside git, only the dirty ones in git; dirty / recent first
    order = sorted(files, key=lambda r: (0 if (dirty is None or r in dirty) else 1, -files[r][0]))
    deadline = time.time() + PRE_BUDGET
    out, unknown = {}, 0
    for rel in order:
        m, s = files[rel]
        h = None
        if common.is_sensitive(rel):
            h = SENSITIVE
        elif s > MAXSIZE:
            h = NOT_TEXT
        elif dirty is not None and rel not in dirty and rel in idx:
            h = GIT_PREFIX + idx[rel]
        elif time.time() < deadline:
            h = _hash_file(root, rel, m, s, index)
        else:
            unknown += 1
        out[rel] = [m, s, h]
    if unknown:
        _log("pre budget used up: %d files in %s have no before-text and will be skipped" % (unknown, root))
    _private_json_write(os.path.join(snapdir, _sid(d) + ".json"),
                        {"root": root, "git": dirty is not None, "big": big, "files": out, "t": now})
    if idxp:
        _private_json_write(idxp, dict(out))
    _prune_cache(force=False)


# ---- PostToolUse ---------------------------------------------------------------------------------------------

def _tail_events(path, ts):
    return gitwatch.tail_events(path, ts - RECENT)


def _before_text(root, rel, p):
    """Before-text of a file from its pre record, or None when unknown (never a different base)."""
    h = p[2] if p else None
    if h is None or h in (NOT_TEXT, SENSITIVE):
        return None
    if h.startswith(GIT_PREFIX):
        try:
            rc, out = _git(root, "cat-file", "blob", h[len(GIT_PREFIX):])
        except Exception as e:
            _log("git cat-file for %s failed: %s" % (rel, e))
            return None
        if rc != 0 or len(out) > MAXSIZE or b"\0" in out:
            return None
        return out.decode("utf-8", "replace")
    return _load_blob(h)


def _common_dir(rels):
    """Top directory shared by the new files ("tiptour-macos/"), or "./" when they are spread out."""
    parts = [r.replace("\\", "/").split("/")[:-1] for r in rels]
    pre = []
    for items in zip(*parts):
        if len(set(items)) != 1:
            break
        pre.append(items[0])
    if not pre and parts and all(p for p in parts):
        pre = [parts[0][0]] if len(set(p[0] for p in parts)) == 1 else []
    return "/".join(pre) + "/" if pre else "./"


def _ancestors(rels):
    out = set()
    for r in rels:
        d = os.path.dirname(r.replace("\\", "/"))
        while d and d not in out:
            out.add(d)
            d = os.path.dirname(d)
    return out


def _is_bulk(news, before):
    if len(news) > MAX_NEW_FILES:
        return True
    known = _ancestors(before)
    fresh = [r for r in news if os.path.dirname(r.replace("\\", "/")) not in known
             and os.path.dirname(r.replace("\\", "/")) != ""]
    return len(fresh) >= 2


def post(d):
    sp = os.path.join(_dirs()[0], _sid(d) + ".json")
    snap = _load_json(sp)
    try:
        os.remove(sp)
    except OSError:
        pass
    if not isinstance(snap, dict):
        return
    t0 = time.time()
    deadline = t0 + POST_BUDGET
    root, git, big = snap.get("root"), bool(snap.get("git")), bool(snap.get("big"))
    before, snap_t = snap.get("files") or {}, snap.get("t") or t0
    if not root or not os.path.isdir(root):
        return
    try:
        if git:
            cur, _dirty, untracked, _idx, _big = _list_git(root)
        else:
            cur, untracked = _list_walk(root), set()
    except Exception as e:
        _log("post listing of %s failed: %s" % (root, e))
        return
    changed, news = [], []
    for rel in sorted(cur):
        c, p = cur[rel], before.get(rel)
        if p is None:
            if big and rel not in untracked:
                _log("skipped %s: tracked file in a big repo that was clean at the start (no before-text)" % _display(rel))
                continue
            news.append(rel)
            continue
        if p[0] == c[0] and p[1] == c[1]:
            if not _coarse(c[0], snap_t) or p[2] in (None, NOT_TEXT, SENSITIVE) or time.time() > deadline:
                continue
            b = _read(os.path.join(root, rel))  # same size and mtime, but the mtime cannot tell: look at the bytes
            if b is None:
                continue
            same = _git_blob_id(b) == p[2][len(GIT_PREFIX):] if p[2].startswith(GIT_PREFIX) \
                else hashlib.sha1(b).hexdigest() == p[2]
            if same:
                continue
        changed.append(rel)
    bulk = bool(news) and _is_bulk(news, before)
    summary_parts = []
    if bulk:
        summary_parts.append("created %d files under %s (not replayed)"
                             % (len(news), common.sanitize(_display(_common_dir(news)), keep="")))
        news = []
    todo = [(r, False) for r in news] + [(r, True) for r in changed]  # (rel, existed before)
    todo.sort()
    if len(todo) > MAX_CHANGED:
        _log("%d changed files in %s: only the first %d (sorted) are replayed" % (len(todo), root, MAX_CHANGED))
        summary_parts.append("%d more changed files not replayed" % (len(todo) - MAX_CHANGED))
        todo = todo[:MAX_CHANGED]
    agent = d.get("agent_type") or (_agent_label(d) if d.get("agent_id") else "main")
    ts = time.time()
    recs = []
    for rel, existed in todo:
        if time.time() > deadline:
            _log("post budget used up: %d files in %s not examined" % (len(todo) - len(recs), root))
            break
        path = os.path.join(root, rel)
        shown = os.path.join(root, _display(rel))
        p = before.get(rel)
        if common.is_sensitive(rel) or (p and p[2] == SENSITIVE):
            recs.append({"ts": ts, "kind": "edit", "quiet": True, "agent": agent, "tool": "Edit", "file": shown,
                         "old": "", "new": common.HIDDEN, "replace_all": False, "cwd": root, "source": SOURCE})
            continue
        b = _read(path)
        if b is None:
            continue
        after = b.decode("utf-8", "replace")
        if not existed:
            recs.append(write_rec(shown, after, ts, root, agent, SOURCE))
            continue
        old = _before_text(root, rel, p)
        if old is None:
            if p and p[2] is None:
                _log("skipped %s: before-text unknown (pre budget)" % _display(rel))
            elif p and p[2] not in (NOT_TEXT, SENSITIVE):
                _log("skipped %s: before-text unavailable" % _display(rel))
            continue
        old = match_eol(old, after)
        if old == after:
            continue
        for r in diff_recs(old, after, shown, ts, root, agent):
            r["source"] = SOURCE
            recs.append(r)
    summary = [common.activity_rec("Bash", {}, agent, ts, root, SOURCE, "; ".join(summary_parts))] \
        if summary_parts else []
    if recs:
        recent = [dict(e, file=os.path.realpath(e.get("file") or "")) for e in _tail_events(common.events_path(), ts)]
        recs = [r for r in recs if not covered(dict(r, file=os.path.realpath(r["file"])), recent)]
    if recs or summary:
        common.emit(recs[:200] + summary)


def _agent_label(d):
    from .claude_watch import hook_agent
    return hook_agent(d)


def handle(d):
    """Dispatch a Bash PreToolUse / PostToolUse / PostToolUseFailure hook payload. Never raises."""
    try:
        ev = d.get("hook_event_name")
        if ev == "PreToolUse":
            pre(d)
        elif ev in ("PostToolUse", "PostToolUseFailure"):  # a failed command can still have changed files
            post(d)
    except BaseException as e:
        _log("%s failed: %r" % (d.get("hook_event_name") if isinstance(d, dict) else "?", e))
