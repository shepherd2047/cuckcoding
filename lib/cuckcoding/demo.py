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
SPEED = 1.6 # demo-only pace multiplier on the human rhythm (1 = normal); the typo stays visible
MAX_SECONDS = 18
MIN_SECONDS = 12

HELLO_WRITE = '''# my_app.py
author = "you"
def my_feature():  # you wrote this
    return "hello"
'''

FINAL = "# demo over. this is what it'll look like when your agent edits your code. go ask it for something."

# (file key, tool, old, new). Edits are applied in order to compute the final on-disk state.
EDITS = [
    ("app", "Edit", 'author = "you"', 'author = "you (technically)"'),
    ("app", "Edit", "def my_feature():  # you wrote this", "def our_feature():  # we wrote this"),
    ("app", "Edit", 'author = "you (technically)"', 'author = "agent, with input from yuo"'),
    ("app", "Edit", 'from yuo"', 'from you"'),
    ("app", "Edit", 'def our_feature():  # we wrote this\n    return "hello"',
     'def feature():  # i wrote this\n    return "hello, from me"'),
    ("app", "Edit", 'return "hello, from me"', 'return "hello, from me"\n\n' + FINAL),
]


def build(dirpath, now=None):
    """Write final on-disk files into dirpath; return (events list, [file paths])."""
    now = time.time() if now is None else now
    paths = {"app": os.path.join(dirpath, "my_app.py")}
    state = {"app": HELLO_WRITE}
    events = [{"ts": now, "agent": AGENT, "tool": "Write", "file": paths["app"], "content": HELLO_WRITE}]
    for i, (key, tool, old, new) in enumerate(EDITS, 1):
        assert state[key].count(old) == 1, old
        state[key] = state[key].replace(old, new)
        events.append({"ts": now + i, "agent": AGENT, "tool": "Edit", "file": paths[key],
                       "old": old, "new": new, "replace_all": False})
    for k, p in paths.items():
        with open(p, "w", encoding="utf-8") as f:
            f.write(state[k])
    return events, list(paths.values())


def prepare():
    """Create the temp dir (always one we made ourselves), files and events file. Returns (dir, events_path)."""
    d = os.path.join(tempfile.gettempdir(), "cuckcoding-demo")
    try:
        os.makedirs(d)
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
    for n in ("my_app.py", "events.jsonl", "dump.txt"):
        try:
            os.remove(os.path.join(d, n))
        except OSError:
            pass
    try:
        os.rmdir(d)  # only succeeds when empty: never deletes foreign files
    except OSError:
        pass
