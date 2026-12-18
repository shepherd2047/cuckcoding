"""Shared helpers: paths, event schema, diff rendering, output.

Event record (one JSON object per line in events.jsonl):
  {"ts": float, "agent": str, "tool": "Write"|"Edit", "file": abs path,
   "content": str}                        # Write
   "old": str, "new": str, "replace_all": bool   # Edit
Extra keys (source, cwd) are allowed and ignored by the viewer.

Every non-edit tool call is an activity record: {"kind": "activity", "quiet": true, "tool", "summary", ...}.
A shell command additionally carries a "terminal scene" (see terminal.py); an older viewer still shows its
one-line summary:
  start: {"scene": "terminal", "phase": "start", "shell": "bash"|"powershell", "command": str, "id": <tool_use id>}
  end:   {"scene": "terminal", "phase": "end", "ref": <start id>, "id": "<start id>:out", "output": str,
          "truncated": int (omitted lines), "failed": bool, "interrupted": bool,
          "exit": int (only when known), "ms": int (only when known), "background": true (only when so)}
command and output are redacted and capped before they are written (terminal.clean_command / clean_output).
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
    """Claude Code's config dir: CUCKCODING_CLAUDE_DIR (tests), then CLAUDE_CONFIG_DIR (Claude Code's own), else ~/.claude."""
    return (os.environ.get("CUCKCODING_CLAUDE_DIR") or os.environ.get("CLAUDE_CONFIG_DIR")
            or os.path.join(home(), ".claude"))


def watchlist_path():
    """Extra transcript files to follow (one absolute path per line; written by the hook)."""
    return os.path.join(data_dir(), "watchlist")


def hook_errors_path():
    return os.path.join(data_dir(), "hook-errors.log")


def hook_debug_path():
    return os.path.join(data_dir(), "hook-payload-keys.log")


def claims_dir():
    return os.path.join(data_dir(), "claims")


def lock_path():
    """Viewer single-instance lock."""
    return os.path.join(data_dir(), "viewer.lock")


def watcher_lock_path():
    """Watcher single-instance lock."""
    return os.path.join(data_dir(), "watcher.lock")


def hook_status_path():
    """Last hook run: {"ts","ms","event","tool"} (read by doctor)."""
    return os.path.join(data_dir(), "hook-status.json")


def codex_dir():
    return os.environ.get("CUCKCODING_CODEX_DIR") or os.path.join(home(), ".codex")


# ---- sanitize ------------------------------------------------------------
_BIDI = set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A))


def sanitize(s, keep="\n\t"):
    """Make agent-written text safe for a terminal / log: every C0 control not in `keep`, DEL, C1
    (U+0080..U+009F) and the bidi controls (U+202A..U+202E, U+2066..U+2069) become visible ASCII text
    (`\\xNN` / `\\uNNNN`). A `\\r` directly before `\\n` is dropped silently. Use keep="" for one-liners."""
    if s is None:
        return ""
    if not isinstance(s, str):
        s = str(s)
    s = s.replace("\r\n", "\n")
    out = []
    for ch in s:
        o = ord(ch)
        if ch in keep:
            out.append(ch)
        elif o < 0x20 or o == 0x7F or 0x80 <= o <= 0x9F:
            out.append("\\x%02x" % o)
        elif o in _BIDI:
            out.append("\\u%04x" % o)
        else:
            out.append(ch)
    return "".join(out)


# ---- locks (the lock dies with the process: no stale locks) ---------------
class _Lock(object):
    def __init__(self, fd, path):
        self.fd, self.path = fd, path


_LOCK_OFFSET = 1 << 20  # Windows: lock a byte far from where pids are written


def try_lock(path):
    """Exclusive NON-blocking OS lock on `path` (created 0600). Returns a handle (keep it) or None when held."""
    d = os.path.dirname(path) or "."
    try:
        ensure_private_dir(d) if os.path.abspath(d) == os.path.abspath(data_dir()) else os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    except OSError:
        return None
    try:
        if hasattr(os, "set_inheritable"):
            os.set_inheritable(fd, False)
        if IS_WIN:
            import msvcrt
            os.lseek(fd, _LOCK_OFFSET, 0)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            os.lseek(fd, 0, 0)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, IOError, ImportError):
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    if not IS_WIN:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
    return _Lock(fd, path)


def unlock(handle):
    if not handle:
        return
    try:
        if IS_WIN:
            import msvcrt
            os.lseek(handle.fd, _LOCK_OFFSET, 0)
            msvcrt.locking(handle.fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fd, fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        os.close(handle.fd)
    except OSError:
        pass


def lock_is_held(path):
    """Does some live process hold the lock on `path`? (try + release)"""
    if not os.path.exists(path):
        return False
    h = try_lock(path)
    if h is None:
        return True
    unlock(h)
    return False


def write_lock_pid(handle, pid=None):
    """Store a pid in a lock file we hold (informational; liveness is the lock, not this number)."""
    try:
        os.ftruncate(handle.fd, 0)
        os.lseek(handle.fd, 0, 0)
        os.write(handle.fd, (str(pid or os.getpid()) + "\n").encode())
    except OSError:
        pass


def read_lock_pid(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return int((f.read().strip() or "0").split()[0])
    except (OSError, ValueError, IndexError):
        return 0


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


def pid_cmdline(pid):
    """Command line of a live process, or None when it cannot be read (then callers trust pid_alive)."""
    import subprocess
    try:
        if IS_WIN:
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "(Get-CimInstance Win32_Process -Filter 'ProcessId=%d').CommandLine" % pid],
                                 capture_output=True, timeout=30).stdout.decode("utf-8", "replace")
        else:
            out = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True,
                                 timeout=10).stdout.decode("utf-8", "replace")
        return out.strip().replace("\\", "/") or None
    except Exception:
        return None


def pid_is(pid, *needles):
    """Is `pid` alive AND (when we can tell) really one of our processes (its command line has every needle)?
    A recycled pid belonging to something else is not ours: never trust it, never kill it."""
    if not pid or not pid_alive(pid):
        return False
    cmd = pid_cmdline(pid)
    return cmd is None or all(n in cmd for n in needles)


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
    """Colored text block for one event record (what the diff view and edits.log show).
    Agent, path, summary and content are sanitized: they are untrusted text."""
    tool = sanitize(rec.get("tool", "?"), "")
    agent = sanitize(rec.get("agent", "?"), "")
    stamp = time.strftime("%H:%M:%S", time.localtime(rec.get("ts") or time.time()))
    if rec.get("kind") == "activity":
        head = "%s  %s  %s  %s\n" % (stamp, agent, tool, sanitize(rec.get("summary") or "", ""))
        if rec.get("scene") == "terminal" and rec.get("phase") == "end" and isinstance(rec.get("output"), str):
            head += "".join("    " + l + "\n" for l in lines(sanitize(rec["output"])))  # already redacted + capped
        return head
    p = rec.get("file") or ""
    name = sanitize(short(p, rec.get("cwd") or ""), "")
    if tool == "Write":
        ls = lines(sanitize(rec.get("content")))
        body = [G + "+" + l + Z for l in ls[:150]]
        if len(ls) > 150:
            body.append("... %d more lines" % (len(ls) - 150))
    elif tool == "NotebookEdit":
        body = ["cell %s mode=%s" % (sanitize(rec.get("cell_id", "?"), ""), sanitize(rec.get("mode", "replace"), ""))]
        body += [G + "+" + l + Z for l in lines(sanitize(rec.get("new_source")))]
    else:
        body = udiff(sanitize(rec.get("old")), sanitize(rec.get("new")), sanitize(os.path.basename(p) or name, ""))
        if rec.get("replace_all"):
            body.append("(replace_all)")
    if len(body) > 200:
        body = body[:200] + ["... %d more lines" % (len(body) - 200)]
    hdr = "%s  %s  %s  %s" % (stamp, agent, name, tool)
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


_rotate_logged = set()


def _log_rotate_failure(path, err):
    """Rotation failed (e.g. Windows cannot rename an open file): say so once per process, in a small file."""
    if path in _rotate_logged:
        return
    _rotate_logged.add(path)
    try:
        p = os.path.join(data_dir(), "rotate-errors.log")
        if os.path.exists(p) and os.path.getsize(p) > 64 * 1024:
            return
        fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, ("%s  cannot rotate %s: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), path, err)).encode("utf-8", "replace"))
        finally:
            os.close(fd)
    except Exception:
        pass


def _rotate(path, limit):
    """Move an oversized file to path.1, under a lock so two writers cannot both rotate (M-20)."""
    try:
        if os.path.getsize(path) <= limit:
            return
    except OSError:
        return
    h = try_lock(path + ".rotate.lock")
    if h is None:
        return  # another process is rotating right now
    try:
        if os.path.getsize(path) > limit:
            try:
                os.replace(path, path + ".1")
            except OSError as e:
                _log_rotate_failure(path, e)
    except OSError:
        pass
    finally:
        unlock(h)


def append(path, text, limit=None):
    """Append text as ONE write() on an O_APPEND fd (UTF-8): a record is never interleaved with another
    writer's, however long it is. Rotates files over `limit` (default MAX_LOG) under a lock."""
    d = os.path.dirname(path) or "."
    if os.path.abspath(d) == os.path.abspath(data_dir()):
        ensure_private_dir(d)
    else:
        os.makedirs(d, exist_ok=True)
    _rotate(path, limit or MAX_LOG)
    data = text if isinstance(text, bytes) else text.encode("utf-8", "replace")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        n = os.write(fd, data)
        while n < len(data):  # short write (disk pressure, signal): finish the rest
            n += os.write(fd, data[n:])
    finally:
        os.close(fd)
    if not IS_WIN:
        try:
            if os.stat(path).st_mode & 0o077:
                os.chmod(path, 0o600)
        except OSError:
            pass


# ---- cross-process "who emits this call?" claims -------------------------------
def claim(key):
    """True for exactly one caller (any process) per key: an O_EXCL marker file decides. Used so the hook and
    the transcript follower emit one event per tool call, whoever is first."""
    import hashlib
    d = claims_dir()
    ensure_private_dir(d)
    p = os.path.join(d, hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:32])
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        return True
    except FileExistsError:
        return False
    except OSError:
        return True  # cannot claim (read-only dir...): better a duplicate than a missed event


def claimed(key):
    """Has somebody claimed this key (and not given it back)?"""
    import hashlib
    return isinstance(key, str) and os.path.exists(
        os.path.join(claims_dir(), hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:32]))


def unclaim(key):
    import hashlib
    try:
        os.remove(os.path.join(claims_dir(), hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:32]))
    except OSError:
        pass


def claim_content_n(key):
    """Like claim() for calls that carry no tool_use_id: the n-th arrival of the same content from the hook
    pairs with the n-th arrival of the same content from the transcript. `key` = content hash + "|H" (hook) or
    "|T" (transcript). Returns n when this arrival is the first of its pair, else -1."""
    base, kind = key.rsplit("|", 1)
    for n in range(10000):
        if claim("slot|%s|%s|%d" % (base, kind, n)):
            return n if claim("emit|%s|%d" % (base, n)) else -1
    return 0


def claim_content(key):
    return claim_content_n(key) >= 0


CLAIMS_MAX = 20000


def prune_claims(max_age=2 * 3600):
    """Drop old claim markers; if still more than CLAIMS_MAX, drop the oldest."""
    try:
        now = time.time()
        keep = []
        with os.scandir(claims_dir()) as it:
            for e in it:
                try:
                    m = e.stat().st_mtime
                    if now - m > max_age:
                        os.remove(e.path)
                    else:
                        keep.append((m, e.path))
                except OSError:
                    pass
        if len(keep) > CLAIMS_MAX:
            keep.sort()
            for _m, pth in keep[:len(keep) - CLAIMS_MAX]:
                try:
                    os.remove(pth)
                except OSError:
                    pass
    except OSError:
        pass


def prune_claims_sometimes(every=600):
    """Cheap hook-side bound: prune at most every `every` seconds (a marker file's mtime decides)."""
    m = os.path.join(data_dir(), "claims.pruned")
    try:
        if time.time() - os.stat(m).st_mtime < every:
            return
    except OSError:
        pass
    try:
        with open_private(m, "w") as f:
            f.write("")
    except OSError:
        pass
    prune_claims()


def content_key(session_id, tool, tool_input):
    """Stable hash of a tool call's content (fallback identity when the payload has no tool_use_id)."""
    import hashlib
    try:
        canon = json.dumps(tool_input, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:
        canon = repr(tool_input)
    return hashlib.sha1(("%s\0%s\0%s" % (session_id or "", tool, canon)).encode("utf-8", "replace")).hexdigest()


MARKER = ".cuckcoding-marker"
HIDDEN = "(content hidden: sensitive file)"
HIDDEN_SECRET = "(content hidden: looks like a secret)"

_SENSITIVE_RE = re.compile(
    r"^(\.env(\..*)?|.*\.env|\.envrc|.*\.(pem|key|p12|pfx|kdbx|kdb|jks|keystore|ppk|gpg|asc|tfvars|tfstate)"
    r"|.*\.tfvars\.json|id_(rsa|ed25519|ecdsa|dsa).*|credentials.*|secrets?.*|\.npmrc|\.yarnrc\.yml|\.netrc|_netrc"
    r"|\.pgpass|\.pypirc|\.htpasswd|\.git-credentials|\.dockercfg|kubeconfig.*|.*\.kubeconfig"
    r"|service[-_]?account.*\.json|.*-sa-key.*\.json|application_default_credentials\.json|client_secret.*\.json"
    r"|\.?(auth|access|api|bearer|oauth|refresh|session|github|gh|npm)?[-_]?(token|tokens)([-_.][\w.-]*)?"
    r"|\.?[\w.-]*[-_.](token|tokens)|.*apikey.*|.*api[-_]key.*|\.?(password|passwords|passwd)([-_.][\w.-]*)?)$",
    re.S)
_CODE_EXT = (".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".c", ".h", ".cpp", ".rb", ".php",
             ".lua", ".sh", ".md", ".rst", ".html", ".css", ".swift", ".kt", ".cs", ".ps1", ".bat")
_SENSITIVE_DIRS = (".ssh", ".aws", ".gnupg", ".kube", ".docker/config.json", ".config/gcloud", ".azure")


def is_sensitive(path):
    """Secrets-looking file names / locations: never store their content."""
    norm = (path or "").replace("\\", "/")
    low = norm.lower()
    b = low.rsplit("/", 1)[-1]
    if not b:
        return False
    if _SENSITIVE_RE.match(b):
        if b.endswith(_CODE_EXT) and not re.match(r"^(\.env|credentials|secrets?)", b):
            return False  # token.py / api_key_test.js are source code, not secrets
        return True
    parts = "/" + low
    for d in _SENSITIVE_DIRS:
        if ("/" + d + "/") in parts or parts.endswith("/" + d):
            return True
    return False


_CONTENT_SECRET_RE = re.compile(
    r"(-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
    r"|\b(?:AKIA|ASIA|AGPA|AIDA|AROA)[0-9A-Z]{16}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\bglpat-[A-Za-z0-9_\-]{16,}"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|\bsk-(?:ant-|proj-|live-)?[A-Za-z0-9_\-]{20,}"
    r"|\b[sr]k_live_[A-Za-z0-9]{16,}"
    r"|\bAIza[0-9A-Za-z_\-]{30,}"
    r"|\bnpm_[A-Za-z0-9]{30,}"
    r"|\bya29\.[A-Za-z0-9_\-]{20,}"
    r"|\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"
    r"|\b[a-z][a-z0-9+.\-]*://[^/\s:@]+:[^/\s@]{3,}@)")


def looks_secret(text):
    """Does this text contain something that looks like a credential (private key, cloud/API token...)?"""
    return bool(text) and isinstance(text, str) and _CONTENT_SECRET_RE.search(text) is not None


def redact(rec):
    """Hide content of sensitive files (by name) and of text that looks like a secret (by content)."""
    if is_sensitive(rec.get("file")):
        r = dict(rec)
        if r.get("tool") == "Write":
            r["content"] = HIDDEN
        elif r.get("tool") == "NotebookEdit":
            r["new_source"] = HIDDEN
        else:
            r["old"], r["new"] = "", HIDDEN
        return r
    r = rec
    for k in ("content", "old", "new", "new_source"):
        v = rec.get(k)
        if isinstance(v, str) and looks_secret(v):
            if r is rec:
                r = dict(rec)
            r[k] = HIDDEN_SECRET
    if rec.get("kind") == "activity" and isinstance(rec.get("summary"), str):
        sm = _one_line(rec["summary"])
        if sm != rec["summary"]:
            r = dict(r) if r is rec else r
            r["summary"] = sm
    if rec.get("scene") == "terminal":  # whoever built the record: command and output never leave uncleaned
        from . import terminal
        r = terminal.clean_rec(dict(r) if r is rec else r)
    return r


def write_marker(d):
    try:
        ensure_private_dir(d)
        with open_private(os.path.join(d, MARKER), "w") as f:
            f.write("cuckcoding owns this directory\n")
    except OSError:
        pass


def safe_to_remove(d):
    """rmtree guard: only dirs that carry our marker, or the data dir default name (L-3: a directory that
    is merely named `app` is not ours)."""
    d = os.path.abspath(d)
    if os.path.abspath(home()) == d or os.path.dirname(d) == d:
        return False
    return os.path.exists(os.path.join(d, MARKER)) or os.path.basename(d) == ".cuckcoding"


EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SUMMARY_MAX = 160
_SECRET_RE = re.compile(
    r"(?i)(\b(?:sk|pk|rk|ghp|gho|ghs|ghu|github_pat|xox[abprs]|AKIA|AIza|glpat|npm|ya29)[-_][A-Za-z0-9_\-]{16,}"
    r"|\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"
    r"|\b[A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|AUTH)[A-Z0-9_]*=\S+"
    r"|(?:--?(?:password|token|secret|api-?key)[= ])\S+"
    r"|://[^/\s:@]+:[^/\s@]+@)")


# Wider net for shell commands and their output (multi-line text): whole private-key blocks, `NAME=value` and
# `NAME: value` where the name looks like a credential (env assignments, `cat .env`-style lines, JSON / YAML
# keys) and HTTP auth headers. _SECRET_RE / _CONTENT_SECRET_RE then catch tokens by their shape.
REDACTED = "<redacted>"
_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----.*?"
    r"(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)", re.S)
_SECRET_NAME = (r"(?:TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|(?<=_)PWD|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|SIGNING_?KEY"
                r"|ENCRYPTION_?KEY|AUTH|CREDENTIALS?|COOKIE|SESSION_?ID|DSN|DATABASE_URL|CONNECTION_?STRING)")
_SECRET_VALUE = r"""(?!<redacted>)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s"']\S*)"""
_ASSIGN_RE = re.compile(
    r"(?i)((?<![A-Z0-9])[A-Z0-9_.\-]*" + _SECRET_NAME + r"[A-Z0-9_]*[\"']?[ \t]*=[ \t]*)" + _SECRET_VALUE
    + r"|((?<![A-Z0-9])[A-Z0-9_.\-]*(?:TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY)"
    + r"[\"']?[ \t]*:[ \t]*)" + _SECRET_VALUE
    + r"|(\b(?:Proxy-)?Authorization[ \t]*:[ \t]*|\b(?:Set-)?Cookie[ \t]*:[ \t]*)(?!<redacted>)[^\s\"'][^\r\n\"']*")


def redact_text(s):
    """Replace everything that looks like a credential in (multi-line) text with <redacted>. The name of an
    assignment stays readable (`API_KEY=<redacted>`), its value goes. Running it twice changes nothing."""
    s = s if isinstance(s, str) else ("" if s is None else str(s))
    if not s:
        return s
    s = _KEY_BLOCK_RE.sub(REDACTED, s)
    s = _ASSIGN_RE.sub(lambda m: (m.group(1) or m.group(2) or m.group(3)) + REDACTED, s)
    s = _SECRET_RE.sub(lambda m: m.group(0) if m.group(0).endswith("=" + REDACTED) else REDACTED, s)
    return _CONTENT_SECRET_RE.sub(REDACTED, s)


def _one_line(s, n=SUMMARY_MAX):
    s = redact_text(str(s or ""))
    s = sanitize(s, "")
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 1] + "\u2026"


def summarize_tool(tool, ti):
    """One short line describing any tool call: command / path / pattern / url / description."""
    ti = ti if isinstance(ti, dict) else {}
    pick = ("command", "file_path", "notebook_path", "pattern", "url", "query", "skill", "description", "path",
            "prompt", "name", "task_id", "action", "text", "message", "content", "subject")
    parts = []
    for k in pick:
        v = ti.get(k)
        if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
            v = " ".join(v)  # argv-style command (Codex)
        if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip():
            parts.append(str(v))
            break
    if tool in ("Grep", "Glob") and ti.get("path") and parts and parts[0] != str(ti["path"]):
        parts.append("in " + str(ti["path"]))
    if not parts:
        for k, v in ti.items():
            if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip():
                parts.append("%s=%s" % (k, v))
                if len(parts) >= 2:
                    break
    if not parts and ti:
        parts.append("(%s)" % ", ".join(sorted(str(k) for k in ti)[:6]))
    return _one_line(" ".join(parts))


def activity_rec(tool, ti, agent, ts, cwd="", source="claude", summary=None):
    return {"ts": ts, "kind": "activity", "quiet": True, "agent": agent, "tool": tool or "?", "cwd": cwd,
            "summary": summary if summary is not None else summarize_tool(tool, ti), "source": source}


def events_from_tool(tool, ti, agent, ts, cwd="", source="claude"):
    """EVERY tool call -> records: edit-type tools with a file give typing events (loud), anything else
    (Bash, Read, Grep, mcp__*, unknown tools, an Edit without file_path...) one quiet activity record."""
    ti = ti if isinstance(ti, dict) else {}
    if tool in EDIT_TOOLS:
        recs = recs_from_tool(tool, ti, agent, ts, cwd, source)
        recs = [r for r in recs if r.get("file")]
        if recs:
            return recs
    return [activity_rec(tool, ti, agent, ts, cwd, source)]


def finish(r):
    """Fill the schema defaults every event carries: kind ('edit'|'activity') and quiet."""
    if "kind" not in r:
        r["kind"] = "edit"
    if "quiet" not in r:
        r["quiet"] = r["kind"] != "edit"
    return r


def emit(recs):
    """Write every record to events.jsonl (typing events and quiet activity, NotebookEdit included) and the
    rendered, sanitized text to edits.log. Returns False when events.jsonl could not be written."""
    if not recs:
        return True
    ok = True
    good, blocks = [], []
    for r in recs:
        try:
            x = finish(redact(dict(r)))
            blocks.append(render_block(x))
        except Exception:
            continue  # a record that cannot be rendered must not take the batch down
        good.append(x)
    recs = good
    ev = [r for r in recs if r.get("kind") == "activity" or r.get("tool") in ("Write", "Edit", "NotebookEdit")]
    try:
        if ev:
            append(events_path(), "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in ev))
    except Exception:
        ok = False
    try:
        append(log_path(), "".join(blocks))
    except Exception:
        pass
    return ok


def _txt(v):
    return v if isinstance(v, str) else ("" if v is None else str(v))


def recs_from_tool(tool, ti, agent, ts, cwd="", source="claude"):
    """Turn a Claude Code style tool call (Write/Edit/MultiEdit/NotebookEdit) into records. Odd inputs (a
    non-string path, null text) never raise: a call without a usable path simply yields no edit record."""
    p = ti.get("file_path") if isinstance(ti.get("file_path"), str) and ti.get("file_path") else ti.get("notebook_path")
    p = p if isinstance(p, str) else ""
    cwd = cwd if isinstance(cwd, str) else ""
    base = {"ts": ts, "agent": agent, "file": p, "cwd": cwd, "source": source}
    if tool == "Write":
        return [dict(base, tool="Write", content=_txt(ti.get("content")))]
    if tool == "NotebookEdit":
        return [dict(base, tool="NotebookEdit", cell_id=_txt(ti.get("cell_id", "?")),
                     mode=_txt(ti.get("edit_mode", "replace")), new_source=_txt(ti.get("new_source")))]
    if tool in ("Edit", "MultiEdit"):
        eds = ti.get("edits") if isinstance(ti.get("edits"), list) else [ti]
        return [dict(base, tool="Edit", old=_txt(e.get("old_string")), new=_txt(e.get("new_string")),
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
    """Adapters: CUCKCODING_ADAPTERS if set, else the union of the <data>/adapters file (written at install)
    and auto-detection, so a Codex installed later is picked up too (L-2)."""
    env = os.environ.get("CUCKCODING_ADAPTERS")
    if env:
        return [x for x in re.split(r"[,\s]+", env) if x]
    out = []
    try:
        with open(adapters_path(), encoding="utf-8") as f:
            out = [x.strip() for x in f if x.strip()]
    except OSError:
        pass
    for name, d in (("claude", claude_dir()), ("codex", codex_dir())):
        if name not in out and os.path.isdir(d):
            out.append(name)
    return out
