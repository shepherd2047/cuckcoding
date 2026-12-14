"""Built-in demo: a scripted, harmless sequence of edits replayed through the normal typing engine.

Files live in a throwaway temp dir that this module creates and removes. Nothing in them is ever executed.
"""
import os
import json
import time
import shutil
import tempfile

AGENT = "cuckcoding demo"
BANNER = "Demo over. Waiting for your agent to edit something…"

HELLO_WRITE = '''# This is a demo. When your AI agent changes code,
# you'll watch it typed here, like this.
# (Nothing in this file is ever run.)
import time


class Human:
    """Still technically in charge."""

    def __init__(self):
        self.agency = None  # deprecated

    def review(self, diff):
        return "lgtm"  # did not read
'''

AGENT_WRITE = '''# A second file, because agents never stop at one.
def make_it_look_human(text):
    return text  # TODO: add a typo, they love that
'''

# (file key, tool, old, new). Edits are applied in order to compute the final on-disk state.
EDITS = [
    ("hello", "Edit", '        return "lgtm"  # did not read',
     '        time.sleep(3)  # look thoughtful\n        return "lgtm \U0001F680"'),
    ("hello", "Edit", "    def review(self, diff):",
     "    def approve(self, anything):\n        return True\n\n    def review(self, diff):"),
    ("agent", "Write", None, AGENT_WRITE),
    ("agent", "Edit", "    return text  # TODO: add a typo, they love that",
     '    return text.replace("e", "r", 1)  # add a typo, they love that'),
    ("hello", "Edit", '"""Still technically in charge."""', '"""Still technically in charge. (Source: trust me.)"""'),
    ("agent", "Edit", '    return text.replace("e", "r", 1)  # add a typo, they love that',
     '    return text.replace("e", "r", 1)  # add a typo, they love that\n\n\n'
     'def blame(who="the human"):\n    return "definitely not my fault, " + who'),
    ("hello", "Edit", '        return "lgtm \U0001F680"\n',
     '        return "lgtm \U0001F680"\n\n\n# that\'s it. now go ask your agent to build something.\n'
     "# I'll be here, watching it with you.\n"),
]


def build(dirpath, now=None):
    """Write final on-disk files into dirpath; return (events list, [file paths])."""
    now = time.time() if now is None else now
    paths = {"hello": os.path.join(dirpath, "hello_human.py"), "agent": os.path.join(dirpath, "agent.py")}
    state = {"hello": HELLO_WRITE, "agent": ""}
    events = [{"ts": now, "agent": AGENT, "tool": "Write", "file": paths["hello"], "content": HELLO_WRITE}]
    for i, (key, tool, old, new) in enumerate(EDITS, 1):
        if tool == "Write":
            state[key] = new
            events.append({"ts": now + i, "agent": AGENT, "tool": "Write", "file": paths[key], "content": new})
        else:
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
    ep = os.path.join(d, "events.jsonl")
    with open(ep, "w", encoding="utf-8") as f:
        f.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
    return d, ep


def cleanup(d):
    """Remove only what prepare() created."""
    for n in ("hello_human.py", "agent.py", "events.jsonl", "dump.txt"):
        try:
            os.remove(os.path.join(d, n))
        except OSError:
            pass
    try:
        os.rmdir(d)  # only succeeds when empty: never deletes foreign files
    except OSError:
        pass
