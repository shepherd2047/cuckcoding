"""Merge / remove the cuckcoding hook in Claude Code's settings.json (idempotent, style-preserving, race-safe)."""
import os
import re
import json
import stat
import time
import shutil
import tempfile

from . import common

MATCHER = "*"  # every tool: the hook decides what matters
# Only the two events whose payloads are verified in the Claude Code hooks docs to carry tool_name, tool_input
# and tool_use_id; failures and denials are seen through the transcript's tool_result.
EVENTS = (("PreToolUse", MATCHER), ("PostToolUse", MATCHER))
BACKUP_SUFFIX = ".bak-cuckcoding"
RETRIES = 6


def settings_file():
    return os.path.join(common.claude_dir(), "settings.json")


def python_cmd():
    """Interpreter prefix for the hook command, right for this OS."""
    env = os.environ.get("CUCKCODING_PYTHON")
    if env:
        return env
    if common.IS_WIN:
        return "py -3" if shutil.which("py") else "python"
    return "python3"


def hook_path():
    return os.path.join(common.app_dir(), "lib", "hook.py")


def hook_command():
    """Fail-safe: whatever goes wrong (app dir gone, python missing) the command exits 0 and prints nothing.
    Claude Code on Windows runs hook commands through Git Bash, where `2>/dev/null || true` works too."""
    p = hook_path()
    if common.IS_WIN:
        p = p.replace("\\", "/")
    return '%s "%s" 2>/dev/null || true' % (python_cmd(), p)


_HOOK_RE = re.compile(r'"([^"]*[/\\]hook\.py)"')
_STALE_RE = re.compile(r'[/\\]\.cuckcoding[/\\]app[/\\]lib[/\\]hook\.py$')


def _cmd_path(cmd):
    m = _HOOK_RE.search(cmd) if isinstance(cmd, str) else None
    return m.group(1) if m else None


def _norm(p):
    p = p.replace("\\", "/")
    return p.lower() if common.IS_WIN else p


def is_ours(cmd):
    """Exactly: the command runs THIS installation's hook.py (any wrapper around it)."""
    p = _cmd_path(cmd)
    return p is not None and _norm(p) == _norm(hook_path())


def is_stale(cmd):
    """A cuckcoding entry we wrote earlier whose path no longer matches (moved/reinstalled app dir)."""
    if is_ours(cmd):
        return False
    p = _cmd_path(cmd)
    if p is None:
        return False
    if _STALE_RE.search(p):
        return True
    try:  # another install's app dir (it carries our marker)
        if p.replace("\\", "/").endswith("/lib/hook.py") and \
                os.path.exists(os.path.join(os.path.dirname(os.path.dirname(p)), common.MARKER)):
            return True
    except Exception:
        pass
    m = (_manifest().get("settings") or {}).get("command")
    return bool(m) and cmd == m


# ---- reading / writing with style preservation ---------------------------
class _Style(object):
    def __init__(self, text=None):
        self.bom = False
        self.nl = "\n"
        self.trailing = True
        self.indent = 2
        self.key_sep = ": "
        self.item_sep = ", "
        self.ascii = False
        if not text or not text.strip():
            return
        self.bom = text.startswith("﻿")
        t = text.lstrip("﻿")
        self.nl = "\r\n" if "\r\n" in t else "\n"
        self.trailing = t.endswith("\n")
        body = t.strip()
        self.ascii = ("\\u" in t) and all(ord(c) < 128 for c in t)
        m = re.match(r'^\{\s*"[^"\\]*"( ?):( ?)', body)
        if m:
            self.key_sep = m.group(1) + ":" + m.group(2)
        if "\n" in body:
            self.item_sep = ","
            m = re.search(r'\n([ \t]+)\S', body)
            self.indent = m.group(1) if m else ""
        else:
            self.indent = None
            m = re.search(r'"( ?),( ?)"', body)
            self.item_sep = (m.group(1) + "," + m.group(2)) if m else ","

    def dump(self, data):
        s = json.dumps(data, indent=self.indent, separators=(self.item_sep, self.key_sep),
                       ensure_ascii=self.ascii)
        if self.nl != "\n":
            s = s.replace("\n", self.nl)
        if self.trailing:
            s += self.nl
        return (("﻿" if self.bom else "") + s).encode("utf-8")


def _real(path):
    return os.path.realpath(path)


def _sig(st):
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _parse(text, path):
    if not text.strip():
        return {}
    data = json.loads(text.lstrip("﻿"))
    if not isinstance(data, dict):
        raise ValueError("%s: top level is not a JSON object; not touching it" % path)
    return data


def _load(path):
    """Parsed settings dict, or None when the file does not exist. Raises ValueError if unusable."""
    real = _real(path)
    if not os.path.exists(real):
        return None
    with open(real, "rb") as f:
        text = f.read().decode("utf-8")
    return _parse(text, path)


def _write_atomic(real, payload, mode):
    d = os.path.dirname(real) or "."
    fd, tmp = tempfile.mkstemp(prefix=".settings-cuckcoding-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        if mode is not None and not common.IS_WIN:
            os.chmod(tmp, mode)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return tmp


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def _modify(path, fn):
    """Read-modify-write settings.json. fn(data, existed) mutates data and returns (status, action) where
    action is 'none' | 'write' | 'delete'. If the file changed between our read and the replace (Claude Code
    writing concurrently), re-read and re-apply, a few times."""
    real = _real(path)
    last = None
    for attempt in range(RETRIES):
        existed = os.path.exists(real)
        st = os.stat(real) if existed else None
        text = ""
        if existed:
            with open(real, "rb") as f:
                text = f.read().decode("utf-8")
        data = _parse(text, path)
        style = _Style(text)
        status, action = fn(data, existed)
        if action == "none":
            return status
        tmp = None
        if action == "write":
            bak = path + BACKUP_SUFFIX
            if existed and not os.path.exists(bak):
                try:
                    shutil.copy2(real, bak)
                except OSError:
                    pass
            tmp = _write_atomic(real, style.dump(data), stat.S_IMODE(st.st_mode) if st else 0o600)
        now = os.stat(real) if os.path.exists(real) else None
        if (st is None) != (now is None) or (st is not None and _sig(st) != _sig(now)):
            if tmp:
                _rm(tmp)
            time.sleep(0.05 * (attempt + 1))
            last = "the file kept changing while we updated it"
            continue
        try:
            if action == "delete":
                os.remove(real)
            else:
                os.replace(tmp, real)
            return status
        except OSError as e:
            if tmp:
                _rm(tmp)
            last = str(e)
            time.sleep(0.05 * (attempt + 1))
    raise ValueError("could not update %s (%s); nothing was changed" % (path, last))


# ---- tolerant traversal -----------------------------------------------------
def _post_list(data, event="PostToolUse"):
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return []
    post = hooks.get(event)
    return post if isinstance(post, list) else []


def _entries(data, event="PostToolUse"):
    for grp in _post_list(data, event):
        if isinstance(grp, dict) and isinstance(grp.get("hooks"), list):
            for h in grp["hooks"]:
                if isinstance(h, dict):
                    yield grp, h


def _find(data):
    return any(is_ours(h.get("command")) for _g, h in _entries(data))


def registered_events(data):
    """Events in which our hook is registered under a matcher covering every tool ('*' or empty)."""
    out = []
    for ev, _m in EVENTS:
        if any(is_ours(h.get("command")) and g.get("matcher") in (None, "", "*") for g, h in _entries(data, ev)):
            out.append(ev)
    return out


def _manifest():
    try:
        with open(common.manifest_path(), encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except Exception:
        return {}


def _save_manifest(m):
    common.ensure_private_dir(common.data_dir())
    with common.open_private(common.manifest_path(), "w") as f:
        json.dump(m, f, indent=2)


def install():
    """Returns 'added', 'updated' (stale command refreshed), 'already', 'no-claude'; raises ValueError if the
    settings file is unusable (nothing is changed then)."""
    path = settings_file()
    if not os.path.isdir(common.claude_dir()):
        return "no-claude"
    info = {}
    cmd = hook_command()

    def fn(data, existed):
        hooks = data.get("hooks")
        if "hooks" in data and hooks is not None and not isinstance(hooks, dict):
            raise ValueError("%s: \"hooks\" is not an object; not touching it" % path)
        if isinstance(hooks, dict):
            for ev, _m in EVENTS:
                lst = hooks.get(ev)
                if ev in hooks and lst is not None and not isinstance(lst, list):
                    raise ValueError("%s: \"hooks.%s\" is not a list; not touching it" % (path, ev))
        info.clear()
        info["created_file"] = not existed
        info["created_hooks"] = not isinstance(hooks, dict)
        existing = changed = False
        for ev, matcher in EVENTS:
            mine = [(g, h) for g, h in _entries(data, ev)
                    if is_ours(h.get("command")) or is_stale(h.get("command"))]
            kept = 0
            for g, h in mine:
                existing = True
                pure = all(isinstance(x, dict) and (is_ours(x.get("command")) or is_stale(x.get("command")))
                           for x in g["hooks"])
                if not pure and g.get("matcher") not in (None, "", matcher):
                    # shared with a foreign hook and too narrow: never rewrite their matcher, move ours out
                    g["hooks"] = [x for x in g["hooks"] if x is not h]
                    changed = True
                    continue
                kept += 1
                if h.get("command") != cmd:
                    h["command"] = cmd
                    changed = True
                if pure and g.get("matcher") != matcher:
                    g["matcher"] = matcher
                    changed = True
            if kept:
                continue
            if not isinstance(data.get("hooks"), dict):
                data["hooks"] = {}
            lst = data["hooks"].get(ev)
            info["created_" + ev.lower()] = not isinstance(lst, list)
            if not isinstance(lst, list):
                lst = data["hooks"][ev] = []
            lst.append({"matcher": matcher, "hooks": [{"type": "command", "command": cmd, "timeout": 5}]})
            changed = True
        if not changed:
            return "already", "none"
        return ("updated" if existing else "added"), "write"

    status = _modify(path, fn)
    if status in ("added", "updated"):
        m = _manifest()
        old = m.get("settings") if isinstance(m.get("settings"), dict) else {}
        if status == "added":
            old = dict(info, file=path)
        else:  # an older install gaining new events: remember only the containers we created now
            for k, v in info.items():
                if k.startswith("created_") and k not in ("created_file", "created_hooks"):
                    old.setdefault(k, v)
        old["command"] = cmd
        m["settings"] = old
        _save_manifest(m)
    return status


def uninstall():
    """Remove exactly our hook entries (also stale ones from another app dir, in ANY hook event); prune
    containers we created. The backup is kept. Returns status string."""
    path = settings_file()
    info = _manifest().get("settings") or {}
    if not isinstance(info, dict):
        info = {}
    mcmd = info.get("command")

    def mine(c):
        return is_ours(c) or is_stale(c) or (bool(mcmd) and c == mcmd)

    def all_events(data):
        hooks = data.get("hooks")
        return [ev for ev, lst in hooks.items() if isinstance(lst, list)] if isinstance(hooks, dict) else []

    def fn(data, existed):
        evs = all_events(data) if existed else []
        if not any(mine(h.get("command")) for ev in evs for _g, h in _entries(data, ev)):
            return "absent", "none"
        for ev in evs:
            post = _post_list(data, ev)
            for grp in list(post):
                if not (isinstance(grp, dict) and isinstance(grp.get("hooks"), list)):
                    continue
                before = len(grp["hooks"])
                grp["hooks"] = [h for h in grp["hooks"] if not (isinstance(h, dict) and mine(h.get("command")))]
                if len(grp["hooks"]) != before and not grp["hooks"] and set(grp) <= {"matcher", "hooks"}:
                    post.remove(grp)
            if not post and info.get("created_" + ev.lower(), True):
                del data["hooks"][ev]
        if isinstance(data.get("hooks"), dict) and not data["hooks"] and info.get("created_hooks", True):
            del data["hooks"]
        if info.get("created_file") and not data:
            return "removed", "delete"
        return "removed", "write"

    try:
        return _modify(path, fn)
    except (ValueError, OSError):
        return "unreadable"
