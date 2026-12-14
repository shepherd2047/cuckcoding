import os
import sys
import datetime
import re
import json
import time
import subprocess
import unittest

from helpers import Sandbox, LIB


class HookTest(Sandbox):
    def fire(self, payload):
        return subprocess.run([sys.executable, os.path.join(LIB, "hook.py")], input=json.dumps(payload).encode(),
                              capture_output=True, timeout=30)

    def test_edit_write_multiedit_notebook(self):
        r = self.fire({"tool_name": "Edit", "cwd": "/proj", "tool_input": {
            "file_path": "/proj/a.py", "old_string": "x = 1", "new_string": "x = 2"}})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout + r.stderr, b"")
        self.fire({"tool_name": "Write", "cwd": "/proj", "tool_input": {"file_path": "/proj/b.py", "content": "a\nb\n"}})
        self.fire({"tool_name": "MultiEdit", "cwd": "/proj", "tool_input": {"file_path": "/proj/c.py", "edits": [
            {"old_string": "1", "new_string": "2"}, {"old_string": "3", "new_string": "4", "replace_all": True}]}})
        self.fire({"tool_name": "NotebookEdit", "cwd": "/proj", "tool_input": {
            "notebook_path": "/proj/n.ipynb", "cell_id": "c1", "new_source": "print(1)"}})
        ev = self.events()
        self.assertEqual([e["tool"] for e in ev], ["Edit", "Write", "Edit", "Edit"])
        self.assertEqual((ev[0]["old"], ev[0]["new"], ev[0]["agent"]), ("x = 1", "x = 2", "main"))
        self.assertEqual(ev[1]["content"], "a\nb\n")
        self.assertTrue(ev[3]["replace_all"])
        log = re.sub(r"\x1b\[[0-9;]*m", "", self.log())
        self.assertIn("a.py  Edit", log)
        self.assertIn("-x = 1", log)
        self.assertIn("+x = 2", log)
        self.assertIn("n.ipynb  NotebookEdit", log)

    def test_garbage_is_silent(self):
        r = subprocess.run([sys.executable, os.path.join(LIB, "hook.py")], input=b"not json", capture_output=True, timeout=30)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout + r.stderr, b"")

    def test_subagent_label(self):
        self.fire({"tool_name": "Write", "agent_id": "abc", "tool_input": {"file_path": "/p/x", "content": "1"}})
        self.assertEqual(self.events()[0]["agent"], "agent")


class SubagentWatcherTest(Sandbox):
    def test_follows_subagent_transcript(self):
        from cuckcoding import watch
        from cuckcoding.claude_watch import ClaudeAdapter
        claude = os.path.join(self.home, ".claude")
        sub = os.path.join(claude, "projects", "proj1", "sess1", "subagents")
        os.makedirs(sub)
        f = os.path.join(sub, "agent-abc123.jsonl")
        with open(f, "w") as fh:
            fh.write(json.dumps({"type": "user"}) + "\n")
        with open(os.path.join(sub, "agent-abc123.meta.json"), "w") as fh:
            json.dump({"description": "refactor things"}, fh)
        ad = ClaudeAdapter()
        watch.run([ad], once=True)  # first poll: existing file, skipped
        self.assertEqual(self.events(), [])

        def tu(i, name, inp):
            return json.dumps({"type": "assistant", "timestamp": "2026-01-01T00:00:00Z", "cwd": "/w", "agentId": "abc123",
                               "message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": inp}]}}) + "\n"
        with open(f, "a") as fh:
            fh.write(tu("t1", "Edit", {"file_path": "/w/a.py", "old_string": "a", "new_string": "b"}))
            fh.write(tu("t2", "Write", {"file_path": "/w/new.py", "content": "print(1)\n"}))
            fh.write(tu("t3", "Read", {"file_path": "/w/a.py"}))
        watch.run([ad], once=True)
        watch.run([ad], once=True)  # no duplicates
        ev = self.events()
        self.assertEqual([e["tool"] for e in ev], ["Edit", "Write"])
        self.assertTrue(ev[0]["agent"].startswith("sub:refactor things"))
        self.assertEqual(ev[0]["old"], "a")

    def test_dedupes_against_hook(self):
        from cuckcoding import watch, common
        from cuckcoding.claude_watch import ClaudeAdapter
        sub = os.path.join(self.home, ".claude", "projects", "p", "s", "subagents")
        os.makedirs(sub)
        f = os.path.join(sub, "agent-zzz.jsonl")
        open(f, "w").write("\n")
        ad = ClaudeAdapter()
        watch.run([ad], once=True)
        # the hook already logged this edit
        common.emit([{"ts": time.time(), "agent": "main", "tool": "Edit", "file": "/w/a.py", "old": "a", "new": "b"}])
        n = len(self.events())
        with open(f, "a") as fh:
            fh.write(json.dumps({"type": "assistant", "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(), "message": {"content": [
                {"type": "tool_use", "id": "q1", "name": "Edit", "input": {"file_path": "/w/a.py", "old_string": "a", "new_string": "b"}}]}}) + "\n")
        watch.run([ad], once=True)
        self.assertEqual(len(self.events()), n)


if __name__ == "__main__":
    unittest.main()
