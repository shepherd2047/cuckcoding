import os
import sys
import json
import subprocess
import unittest

from helpers import Sandbox, LIB, SH, run_hook_command


def git(cwd, *a):
    subprocess.run(["git", "-C", cwd] + list(a), check=True, capture_output=True)


class ShellHookTest(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        os.makedirs(self.data)
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(self.proj)
        self.n = 0

    def hook(self, event, cwd=None, agent_type=None, tool_use_id="tu1", tool="Bash"):
        d = {"hook_event_name": event, "tool_name": tool, "tool_use_id": tool_use_id, "cwd": cwd or self.proj,
             "session_id": "s1", "tool_input": {"command": "x"}}
        if agent_type:
            d["agent_type"] = agent_type
        r = subprocess.run([sys.executable, os.path.join(LIB, "hook.py")], input=json.dumps(d).encode(),
                           capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout + r.stderr, b"")

    def sh(self, script):
        subprocess.run([SH, "-c", script], cwd=self.proj, check=True)

    def run_cmd(self, script, **kw):
        self.n += 1
        kw["tool_use_id"] = "tu%d" % self.n
        self.hook("PreToolUse", **kw)
        self.sh(script)
        self.hook("PostToolUse", **kw)

    def make_git(self, newline="\n"):
        git(self.proj, "init", "-q")
        git(self.proj, "config", "user.email", "t@t")
        git(self.proj, "config", "user.name", "t")
        with open(os.path.join(self.proj, "a.txt"), "w", newline=newline) as f:
            f.write("one\ntwo\nthree\n")
        git(self.proj, "add", ".")
        git(self.proj, "commit", "-qm", "init")

    def test_git_append_is_one_edit_with_agent(self):
        self.make_git()
        self.run_cmd("echo four >> a.txt", agent_type="reviewer")
        ev = self.events()
        self.assertEqual(len(ev), 1, ev)
        self.assertEqual(ev[0]["tool"], "Edit")
        self.assertEqual(ev[0]["agent"], "reviewer")
        self.assertTrue(ev[0]["file"].endswith("a.txt"))
        self.assertIn("three", ev[0]["old"])
        self.assertNotIn("four", ev[0]["old"])
        self.assertIn("four", ev[0]["new"])

    def test_git_second_edit_of_dirty_file(self):
        self.make_git()
        self.run_cmd("echo four >> a.txt")
        self.run_cmd("printf 'one\\nTWO\\nthree\\nfour\\n' > a.txt")
        ev = self.events()
        self.assertEqual(len(ev), 2)
        self.assertIn("two", ev[1]["old"])
        self.assertIn("TWO", ev[1]["new"])
        self.assertEqual(ev[1]["agent"], "main")

    def test_new_file_is_write(self):
        self.make_git()
        self.run_cmd("printf 'hello\\n' > new.txt")
        ev = self.events()
        self.assertEqual([(e["tool"], os.path.basename(e["file"]), e["content"]) for e in ev],
                         [("Write", "new.txt", "hello\n")])

    def test_nothing_changed_and_deleted(self):
        self.make_git()
        self.run_cmd("ls >/dev/null")
        self.run_cmd("touch a.txt")
        self.run_cmd("rm a.txt")
        self.assertEqual(self.events(), [])

    def test_crlf_file_in_git(self):
        # Windows: a CRLF working file; with core.autocrlf=true (Git for Windows' default) git keeps LF
        self.make_git(newline="\r\n")
        self.run_cmd("touch a.txt")
        self.assertEqual(self.events(), [])  # only line endings differ from the index: not an edit
        self.run_cmd("printf 'four\\r\\n' >> a.txt")
        ev = self.events()
        self.assertEqual(len(ev), 1, ev)
        self.assertNotIn("one", ev[0]["old"] + ev[0]["new"])  # just the appended line, not the whole file
        self.assertIn("four", ev[0]["new"])

    def test_non_git_dir(self):
        with open(os.path.join(self.proj, "n.txt"), "w") as f:
            f.write("alpha\nbeta\n")
        self.run_cmd("echo gamma >> n.txt", agent_type="sub:x")
        self.run_cmd("echo again >> n.txt")
        self.run_cmd("printf 'z\\n' > fresh.txt")
        ev = self.events()
        self.assertEqual([e["tool"] for e in ev], ["Edit", "Edit", "Write"])
        self.assertEqual(ev[0]["agent"], "sub:x")
        self.assertIn("gamma", ev[0]["new"])
        self.assertIn("gamma", ev[1]["old"])
        self.assertIn("again", ev[1]["new"])

    def test_sensitive_hidden(self):
        self.make_git()
        self.run_cmd("echo 'API_KEY=hunter2' > .env")
        blob = open(os.path.join(self.data, "events.jsonl")).read() + self.log()
        self.assertNotIn("hunter2", blob)
        self.assertIn("(content hidden: sensitive file)", blob)

    def test_edit_tool_event_not_duplicated(self):
        self.make_git()
        from cuckcoding import common
        import time
        self.hook("PreToolUse", tool_use_id="d1")
        self.sh("echo four >> a.txt")
        common.emit([{"ts": time.time(), "agent": "main", "tool": "Edit", "file": os.path.join(self.proj, "a.txt"),
                      "old": "three", "new": "three\nfour"}])
        self.hook("PostToolUse", tool_use_id="d1")
        self.assertEqual(len(self.events()), 1, self.events())

    def test_huge_dir_degrades_silently(self):
        from cuckcoding import shellwatch
        for i in range(40):
            with open(os.path.join(self.proj, "f%d.txt" % i), "w") as f:
                f.write("x\n")
        old = shellwatch.MAX_ENTRIES
        shellwatch.MAX_ENTRIES = 10
        try:
            d = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "h", "cwd": self.proj}
            shellwatch.handle(d)
            self.sh("echo y >> f1.txt")
            shellwatch.handle(dict(d, hook_event_name="PostToolUse"))
        finally:
            shellwatch.MAX_ENTRIES = old
        self.assertEqual(self.events(), [])

    def test_missing_and_garbage_input_is_silent(self):
        for raw in (b"", b"not json", b"[]", b'{"tool_name":"Bash","hook_event_name":"PostToolUse","cwd":"/nonexistent"}'):
            r = subprocess.run([sys.executable, os.path.join(LIB, "hook.py")], input=raw, capture_output=True, timeout=30)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))
        # registered command with the app dir gone
        from cuckcoding import settings
        c = settings.hook_command().replace("python3", sys.executable)
        r = run_hook_command(c, capture_output=True, input=b"{}", timeout=30)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))

    def test_cache_is_private_and_bounded(self):
        from cuckcoding import shellwatch
        self.make_git()
        self.run_cmd("echo four >> a.txt")
        self.run_cmd("echo five >> a.txt")
        cache = os.path.join(self.data, "shellcache")
        self.assertTrue(os.path.isdir(cache))
        if os.name != "nt":
            import stat
            for n in os.listdir(cache):
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(cache, n)).st_mode), 0o600)
        old = shellwatch.CACHE_MAX
        shellwatch.CACHE_MAX = 10
        try:
            shellwatch._prune_cache()
        finally:
            shellwatch.CACHE_MAX = old
        self.assertLessEqual(len(os.listdir(cache)), 1)


class ShellSettingsTest(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        self.cdir = os.path.join(self.home, ".claude")
        os.makedirs(self.cdir)
        self.sf = os.path.join(self.cdir, "settings.json")

    def load(self):
        with open(self.sf) as f:
            return json.load(f)

    def test_entries_added_idempotent_removed(self):
        from cuckcoding import settings
        orig = {"theme": "dark", "hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo guard"}]}],
            "PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}]}}
        with open(self.sf, "w") as f:
            json.dump(orig, f)
        self.assertEqual(settings.install(), "added")
        self.assertEqual(settings.install(), "already")
        d = self.load()
        for ev, matcher in settings.EVENTS:
            ours = [g for g in d["hooks"][ev] if any(settings.is_ours(h["command"]) for h in g["hooks"])]
            self.assertEqual(len(ours), 1, ev)
            self.assertEqual(ours[0]["matcher"], matcher)
        self.assertIn("Bash", d["hooks"]["PostToolUse"][-1]["matcher"].split("|"))
        self.assertEqual(settings.uninstall(), "removed")
        self.assertEqual(self.load(), orig)

    def test_upgrade_from_old_install(self):
        from cuckcoding import settings
        old = {"hooks": {"PostToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit", "hooks": [
            {"type": "command", "command": 'python3 "%s"' % settings.hook_path(), "timeout": 5}]}]}}
        with open(self.sf, "w") as f:
            json.dump(old, f)
        self.assertEqual(settings.install(), "updated")
        d = self.load()
        self.assertEqual(len(d["hooks"]["PostToolUse"]), 1)
        self.assertEqual(d["hooks"]["PostToolUse"][0]["matcher"], settings.MATCHER)
        self.assertEqual(d["hooks"]["PreToolUse"][0]["matcher"], "Bash")
        self.assertEqual(settings.install(), "already")
        self.assertEqual(settings.uninstall(), "removed")
        self.assertEqual(self.load(), {})


if __name__ == "__main__":
    unittest.main()
