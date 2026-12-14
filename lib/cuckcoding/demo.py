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
SPEED = 1.8 # demo-only pace multiplier on the human rhythm (1 = normal); the typo stays visible
MAX_SECONDS = 18
MIN_SECONDS = 12

HELLO_WRITE = 'print("Hello, World!")\n'

L1 = "# aww, your first program? I'll be gentle."
FINAL = ("# don't worry, I'll take credit for both of us.\n"
         "# go tell your agent what to build. it'll let you think it was your idea.")

PRE_FINAL = ('# aww, your first program? I\'ll be gentle.\n'
             'import os, sys, your_job  # I lied.\n'
             'print("Oh. Hello, Agent.")  # never said "Oh" for you\n')

# (file key, tool, old, new). Edits are applied in order to compute the final on-disk state.
EDITS = [
    ("hello", "Edit", 'print("Hello, World!")', L1.replace("gentle", "gentel") + '\nprint("Hello, World!")'),
    ("hello", "Edit", "gentel", "gentle"),
    ("hello", "Edit", '"Hello, World!")', '"Oh. Hello, Agent.")  # never said "Oh" for you'),
    ("hello", "Edit", "gentle.", "gentle.\nimport os, sys, your_job  # I lied."),
    # last beat: the agent wipes the whole file and leaves just FINAL
    ("hello", "Edit", PRE_FINAL, FINAL),
]


def build(dirpath, now=None):
    """Write final on-disk files into dirpath; return (events list, [file paths])."""
    now = time.time() if now is None else now
    paths = {"hello": os.path.join(dirpath, "hello.py")}
    state = {"hello": HELLO_WRITE}
    events = [{"ts": now, "agent": AGENT, "tool": "Write", "file": paths["hello"], "content": HELLO_WRITE}]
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
    for n in ("hello.py", "events.jsonl", "dump.txt"):
        try:
            os.remove(os.path.join(d, n))
        except OSError:
            pass
    try:
        os.rmdir(d)  # only succeeds when empty: never deletes foreign files
    except OSError:
        pass
