"""`cuckcoding doctor` live self-test: one synthetic edit and one synthetic activity go through the hook path
(a subprocess of lib/hook.py fed a payload on stdin), a temp transcript followed by the adapter, and both
together (each in its own temp data dir); each must come out exactly once. Never starts a viewer, a watcher
or a sound; everything lives in a temp dir that is removed afterwards.

    ok, lines = selftest.run()      # ok: bool; lines: human readable result per path
"""
import os
import sys
import json
import shutil
import tempfile
import subprocess

from . import common

LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SID = "doctor-session"


def _env(tmp):
    env = dict(os.environ, CUCKCODING_HOME=tmp, CUCKCODING_CLAUDE_DIR=os.path.join(tmp, "claude"),
               CUCKCODING_NO_SOUND="1")
    for k in ("CUCKCODING_EVENTS", "CUCKCODING_LOG", "CLAUDE_CONFIG_DIR", "CUCKCODING_ADAPTERS"):
        env.pop(k, None)
    return env


def _calls(tmp):
    f = os.path.join(tmp, "doctor-file.txt")
    return [("Write", "toolu_doctor_edit", {"file_path": f, "content": "hi\n"}),
            ("Read", "toolu_doctor_act", {"file_path": f})]


def _hook(tmp):
    for tool, tid, ti in _calls(tmp):
        for ev in ("PreToolUse", "PostToolUse"):
            d = {"hook_event_name": ev, "tool_name": tool, "tool_use_id": tid, "session_id": SID, "cwd": tmp,
                 "tool_input": ti}
            subprocess.run([sys.executable, os.path.join(LIB, "hook.py")], input=json.dumps(d).encode(),
                           env=_env(tmp), timeout=20, capture_output=True)


_CHILD = r'''
import os, sys, json, time
sys.path.insert(0, sys.argv[1])
from cuckcoding import watch
from cuckcoding.claude_watch import ClaudeAdapter
tmp, calls = sys.argv[2], json.loads(sys.argv[3])
ad = ClaudeAdapter()
watch.run([ad], once=True)  # first poll: nothing that exists is replayed
p = os.path.join(tmp, "claude", "projects", "doctor", "%s.jsonl" % sys.argv[4])
os.makedirs(os.path.dirname(p), exist_ok=True)
with open(p, "w") as f:
    for tool, tid, ti in calls:
        f.write(json.dumps({"type": "assistant", "sessionId": sys.argv[4], "cwd": tmp, "timestamp": "2026-01-01T00:00:00Z",
                            "message": {"content": [{"type": "tool_use", "id": tid, "name": tool, "input": ti}]}}) + "\n")
        f.write(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}}) + "\n")
for _ in range(3):
    ad.rescan()
    watch.run([ad], once=True)
'''


def _transcript(tmp):
    subprocess.run([sys.executable, "-I", "-c", _CHILD, LIB, tmp, json.dumps(_calls(tmp)), SID],
                   env=_env(tmp), timeout=30, capture_output=True)


def _count(tmp):
    evs = common.read_events(os.path.join(tmp, "events.jsonl"))
    edits = [e for e in evs if e.get("kind") == "edit" and e.get("tool") == "Write"]
    acts = [e for e in evs if e.get("kind") == "activity" and e.get("tool") == "Read" and e.get("quiet") is True]
    return len(edits), len(acts)


def run():
    """(ok, [message per path]). Takes about a second."""
    res = []
    for name, steps in (("hook path", (_hook,)), ("transcript path", (_transcript,)),
                        ("hook + transcript", (_hook, _transcript))):
        tmp = tempfile.mkdtemp(prefix="cuckcoding-doctor-")
        try:
            for st in steps:
                st(tmp)
            e, a = _count(tmp)
            res.append((e == 1 and a == 1, "%s: edit x%d, activity x%d (want 1 and 1)" % (name, e, a)))
        except Exception as ex:
            res.append((False, "%s: %s" % (name, ex)))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return all(ok for ok, _m in res), ["%s %s" % ("ok  " if ok else "FAIL", m) for ok, m in res]
