"""Shared helpers: paths, event schema, diff rendering, output.

Event record (one JSON object per line in events.jsonl):
  {"ts": float, "agent": str, "tool": "Write"|"Edit", "file": abs path,
   "content": str}                        # Write
   "old": str, "new": str, "replace_all": bool   # Edit
Extra keys (source, cwd) are allowed and ignored by the viewer.
"""
import os
import re
import json
import time
import difflib

G, R, C, B, Z = "\033[32m", "\033[31m", "\033[36m", "\033[1m", "\033[0m"
MAX_LOG = 5 * 1024 * 1024


# ---- paths (all overridable by env vars) ---------------------------------
def home():
    return os.path.expanduser("~")


def data_dir():
    return os.environ.get("CUCKCODING_HOME") or os.path.join(home(), ".cuckcoding")


def app_dir():
    return os.environ.get("CUCKCODING_APP") or os.path.join(data_dir(), "app")


def events_path():
    return os.environ.get("CUCKCODING_EVENTS") or os.path.join(data_dir(), "events.jsonl")


def log_path():
    return os.environ.get("CUCKCODING_LOG") or os.path.join(data_dir(), "edits.log")


def pid_path():
    return os.environ.get("CUCKCODING_PID") or os.path.join(data_dir(), "pid")


def seen_path():
    return os.path.join(data_dir(), "seen.ids")


def watch_dirs_path():
    """Git work trees the watcher should also follow (one absolute path per line; written by the viewer)."""
    return os.path.join(data_dir(), "watch_dirs")


def adapters_path():
    return os.path.join(data_dir(), "adapters")


def manifest_path():
    return os.path.join(data_dir(), "manifest.json")


def claude_dir():
    return os.environ.get("CUCKCODING_CLAUDE_DIR") or os.path.join(home(), ".claude")


def codex_dir():
    return os.environ.get("CUCKCODING_CODEX_DIR") or os.path.join(home(), ".codex")


# ---- text helpers --------------------------------------------------------
def lines(s):
    return (s or "").splitlines()


IS_WIN = os.name == "nt"


def _under(p, d):
    """Return the part of p below dir d (either slash style), or None."""
    d = d.rstrip("/\\")
    if not d:
        return None
    a, b = (p.lower(), d.lower()) if IS_WIN else (p, d)
    for sep in ("/", "\\"):
        if a.startswith(b + sep):
            return p[len(d) + 1:]
    return None


def short(p, cwd=""):
    if cwd:
        r = _under(p, cwd)
        if r is not None:
            return r
    h = home()
    if p == h:
        return "~"
    r = _under(p, h)
    return "~/" + r if r is not None else p


def pid_alive(pid):
    """Is a process with this pid running? No os.kill(pid, 0) on Windows (it would kill)."""
    import subprocess
    try:
        if IS_WIN:
            out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH", "/FO", "CSV"],
                                 capture_output=True, timeout=15).stdout.decode("utf-8", "replace")
            return ('"%d"' % pid) in out
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def kill_pid(pid):
    import subprocess
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=15)
        else:
            import signal
            os.kill(pid, signal.SIGTERM)
    except Exception:
        pass


def colorize(l):
    if l.startswith("@@"):
        return C + l + Z
    if l.startswith("+++") or l.startswith("---"):
        return B + l + Z
    if l.startswith("+"):
        return G + l + Z
    if l.startswith("-"):
        return R + l + Z
    return l


def udiff(a, b, name):
    return [colorize(l) for l in difflib.unified_diff(
        lines(a), lines(b), "a/" + name, "b/" + name, n=2, lineterm="")]


def render_block(rec):
    """Colored text block for one event record (what the diff view shows)."""
    tool = rec.get("tool", "?")
    p = rec.get("file") or ""
    name = short(p, rec.get("cwd") or "")
    if tool == "Write":
        ls = lines(rec.get("content"))
        body = [G + "+" + l + Z for l in ls[:150]]
        if len(ls) > 150:
            body.append("... %d more lines" % (len(ls) - 150))
    elif tool == "NotebookEdit":
        body = ["cell %s mode=%s" % (rec.get("cell_id", "?"), rec.get("mode", "replace"))]
        body += [G + "+" + l + Z for l in lines(rec.get("new_source"))]
    else:
        body = udiff(rec.get("old"), rec.get("new"), os.path.basename(p) or name)
        if rec.get("replace_all"):
            body.append("(replace_all)")
    if len(body) > 200:
        body = body[:200] + ["... %d more lines" % (len(body) - 200)]
    hdr = "%s  %s  %s  %s" % (time.strftime("%H:%M:%S", time.localtime(rec.get("ts") or time.time())),
                              rec.get("agent", "?"), name, tool)
    return B + hdr + Z + "\n" + "\n".join(body) + "\n\n"


# ---- output --------------------------------------------------------------
def ensure_private_dir(d):
    """Create d (0700 on unix; Windows uses the profile's default ACL)."""
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        if not IS_WIN:
            os.chmod(d, 0o700)
    except OSError:
        pass


def open_private(path, mode="a"):
    """open() for text that creates the file 0600 (unix)."""
    return open(path, mode, encoding="utf-8", newline="", opener=lambda p, f: os.open(p, f, 0o600))


def append(path, text):
    d = os.path.dirname(path) or "."
    if os.path.abspath(d) == os.path.abspath(data_dir()):
        ensure_private_dir(d)
    else:
        os.makedirs(d, exist_ok=True)
    try:
        if os.path.getsize(path) > MAX_LOG:
            os.replace(path, path + ".1")
    except OSError:
        pass
    with open_private(path, "a") as f:
        f.write(text)
    if not IS_WIN:
        try:
            if os.stat(path).st_mode & 0o077:
                os.chmod(path, 0o600)
        except OSError:
            pass


MARKER = ".cuckcoding-marker"
HIDDEN = "(content hidden: sensitive file)"
_SENSITIVE = ("*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "credentials*", "secrets*")


_SENSITIVE_RE = re.compile(r"^(\.env(\..*)?|.*\.(pem|key|p12|pfx)|id_rsa.*|id_ed25519.*|credentials.*|secrets.*)$",
                           re.S)


def is_sensitive(path):
    """Secrets-looking file names: never store their content."""
    b = (path or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return _SENSITIVE_RE.match(b) is not None


def redact(rec):
    if not is_sensitive(rec.get("file")):
        return rec
    r = dict(rec)
    if r.get("tool") == "Write":
        r["content"] = HIDDEN
    elif r.get("tool") == "NotebookEdit":
        r["new_source"] = HIDDEN
    else:
        r["old"], r["new"] = "", HIDDEN
    return r


def write_marker(d):
    try:
        ensure_private_dir(d)
        with open_private(os.path.join(d, MARKER), "w") as f:
            f.write("cuckcoding owns this directory\n")
    except OSError:
        pass


def safe_to_remove(d):
    """rmtree guard: only dirs we created (marker) or the default names."""
    d = os.path.abspath(d)
    if os.path.abspath(home()) == d or os.path.dirname(d) == d:
        return False
    return os.path.exists(os.path.join(d, MARKER)) or os.path.basename(d) in (".cuckcoding", "app")


def emit(recs):
    """Write records to events.jsonl (Write/Edit only) and rendered blocks to edits.log."""
    if not recs:
        return
    recs = [redact(r) for r in recs]
    ev = [r for r in recs if r.get("tool") in ("Write", "Edit")]
    try:
        if ev:
            append(events_path(), "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in ev))
    except Exception:
        pass
    try:
        append(log_path(), "".join(render_block(r) for r in recs))
    except Exception:
        pass


def recs_from_tool(tool, ti, agent, ts, cwd="", source="claude"):
    """Turn a Claude Code style tool call (Write/Edit/MultiEdit/NotebookEdit) into records."""
    p = ti.get("file_path") or ti.get("notebook_path") or ""
    base = {"ts": ts, "agent": agent, "file": p, "cwd": cwd, "source": source}
    if tool == "Write":
        return [dict(base, tool="Write", content=ti.get("content") or "")]
    if tool == "NotebookEdit":
        return [dict(base, tool="NotebookEdit", cell_id=ti.get("cell_id", "?"),
                     mode=ti.get("edit_mode", "replace"), new_source=ti.get("new_source") or "")]
    if tool in ("Edit", "MultiEdit"):
        eds = ti.get("edits") if isinstance(ti.get("edits"), list) else [ti]
        return [dict(base, tool="Edit", old=e.get("old_string") or "", new=e.get("new_string") or "",
                     replace_all=bool(e.get("replace_all"))) for e in eds if isinstance(e, dict)]
    return []


def read_events(path=None):
    out = []
    try:
        with open(path or events_path(), encoding="utf-8", errors="replace") as f:
            for ln in f:
                try:
                    d = json.loads(ln)
                except Exception:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        pass
    return out


def enabled_adapters():
    """Adapters listed in <data>/adapters, else auto-detect from CUCKCODING_ADAPTERS or dirs."""
    env = os.environ.get("CUCKCODING_ADAPTERS")
    if env:
        return [x for x in re.split(r"[,\s]+", env) if x]
    try:
        with open(adapters_path(), encoding="utf-8") as f:
            return [x.strip() for x in f if x.strip()]
    except OSError:
        pass
    out = []
    if os.path.isdir(claude_dir()):
        out.append("claude")
    if os.path.isdir(codex_dir()):
        out.append("codex")
    return out
