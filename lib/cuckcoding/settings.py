"""Merge / remove the cuckcoding hook in Claude Code's settings.json (idempotent)."""
import os
import re
import json
import shutil

from . import common

MATCHER = "Edit|Write|MultiEdit|NotebookEdit"
BACKUP_SUFFIX = ".bak-cuckcoding"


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


def hook_command():
    p = os.path.join(common.app_dir(), "lib", "hook.py")
    if common.IS_WIN:
        p = p.replace("\\", "/")
    return '%s "%s"' % (python_cmd(), p)


def is_ours(cmd):
    return isinstance(cmd, str) and "cuckcoding" in cmd.lower() and re.search(r'hook\.(py|sh)"?\s*$', cmd) is not None


def _load(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        txt = f.read()
    return json.loads(txt) if txt.strip() else {}


def _save(path, data):
    tmp = path + ".tmp-cuckcoding"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def _find(data):
    for grp in ((data.get("hooks") or {}).get("PostToolUse") or []):
        for h in (grp.get("hooks") or []):
            if is_ours(h.get("command")):
                return True
    return False


def _manifest():
    try:
        with open(common.manifest_path()) as f:
            return json.load(f)
    except Exception:
        return {}


def _save_manifest(m):
    os.makedirs(common.data_dir(), exist_ok=True)
    with open(common.manifest_path(), "w") as f:
        json.dump(m, f, indent=2)


def install():
    """Returns a status string: 'added', 'already', or raises ValueError on unreadable settings."""
    path = settings_file()
    if not os.path.isdir(common.claude_dir()):
        return "no-claude"
    try:
        data = _load(path)
    except ValueError as e:
        raise ValueError("%s is not valid JSON (%s); not touching it" % (path, e))
    created_file = data is None
    data = data or {}
    if _find(data):
        return "already"
    bak = path + BACKUP_SUFFIX
    if not created_file and not os.path.exists(bak):
        shutil.copy2(path, bak)
    created_hooks = "hooks" not in data
    hooks = data.setdefault("hooks", {})
    created_post = "PostToolUse" not in hooks
    hooks.setdefault("PostToolUse", []).append({
        "matcher": MATCHER,
        "hooks": [{"type": "command", "command": hook_command(), "timeout": 5}],
    })
    _save(path, data)
    m = _manifest()
    m["settings"] = {"file": path, "created_file": created_file, "created_hooks": created_hooks,
                     "created_posttooluse": created_post}
    _save_manifest(m)
    return "added"


def uninstall():
    """Remove exactly our hook entries; prune containers we created. Returns status string."""
    path = settings_file()
    try:
        data = _load(path)
    except ValueError:
        return "unreadable"
    if data is None or not _find(data):
        return "absent"
    info = _manifest().get("settings") or {}
    post = data["hooks"]["PostToolUse"]
    for grp in list(post):
        grp["hooks"] = [h for h in (grp.get("hooks") or []) if not is_ours(h.get("command"))]
        if not grp["hooks"] and set(grp) <= {"matcher", "hooks"}:
            post.remove(grp)
    if not post and info.get("created_posttooluse", True):
        del data["hooks"]["PostToolUse"]
    if not data["hooks"] and info.get("created_hooks", True):
        del data["hooks"]
    if info.get("created_file") and not data:
        os.remove(path)
    else:
        _save(path, data)
    bak = path + BACKUP_SUFFIX
    if os.path.exists(bak):
        os.remove(bak)
    return "removed"
