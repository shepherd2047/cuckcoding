"""Built-in demo: a scripted, harmless sequence of edits replayed through the normal typing engine.

Files live in a throwaway temp dir that this module creates and removes. Nothing in them is ever executed.
"""
import os
import json
import time
import tempfile

AGENT = "cuckcoding demo"
BANNER = "Demo over. Waiting for your agent to edit something. I'll watch."
_set_speed = False
SPEED = 1.0
MAX_SECONDS = 18
MIN_SECONDS = 12

HELLO_WRITE = '''def greet(name):
    return f"Hello, {name}!"


if __name__ == "__main__":
    print(greet("World"))
'''

EDITS = [
    ('    return f"Hello, {name}!"', '    return f"你好，{name}！你在看我写代码。"'),
    ('    print(greet("World"))', '    print(greet("Mu"))'),
]


def build(dirpath, now=None):
    """Write final on-disk files into dirpath; return (events list, [file paths])."""
    now = time.time() if now is None else now
    path = os.path.join(dirpath, "hello.py")
    text = HELLO_WRITE
    events = [{"ts": now, "kind": "edit", "quiet": False, "agent": AGENT, "tool": "Write", "file": path,
               "content": text}]
    for i, (old, new) in enumerate(EDITS, 1):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
        # The file on disk already says "Mu". Replay each edit against its own snapshot.
        events.append({"ts": now + i, "kind": "edit", "quiet": False, "agent": AGENT, "tool": "Edit", "file": path,
                       "old": old, "new": new, "replace_all": False, "after": text})
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return events, [path]


def prepare():
    """Create the temp dir (always one we made ourselves), files and events file. Returns (dir, events_path)."""
    d = os.path.join(tempfile.gettempdir(), "cuckcoding-demo")
    try:
        os.makedirs(d, mode=0o700)
    except OSError:
        d = tempfile.mkdtemp(prefix="cuckcoding-demo-")
    events, _ = build(d)
    global _set_speed
    if not os.environ.get("CUCKCODING_SPEED"):  # the in-process (plain) viewer reads this; cleanup() undoes it
        os.environ["CUCKCODING_SPEED"] = str(SPEED)
        _set_speed = True
    ep = os.path.join(d, "events.jsonl")
    with open(ep, "w", encoding="utf-8") as f:
        f.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
    return d, ep


def env_speed():
    """Speed for a child viewer process (Neovim): the demo pace unless the user set one."""
    return os.environ.get("CUCKCODING_SPEED") or str(SPEED)


def cleanup(d):
    """Remove only what prepare() created."""
    global _set_speed
    if _set_speed:
        os.environ.pop("CUCKCODING_SPEED", None)
        _set_speed = False
    for n in ("hello.py", "events.jsonl", "dump.txt"):
        try:
            os.remove(os.path.join(d, n))
        except OSError:
            pass
    try:
        os.rmdir(d)  # only succeeds when empty: never deletes foreign files
    except OSError:
        pass
