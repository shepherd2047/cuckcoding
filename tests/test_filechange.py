import os
import json
import time
import subprocess
import unittest
from unittest import mock

from helpers import Sandbox, SH

from cuckcoding import gitwatch, common, viewer  # noqa: E402


def git(root, *a):
    subprocess.run(["git", "-C", root, "-c", "user.email=t@t", "-c", "user.name=t"] + list(a),
                   check=True, capture_output=True)


class FileChangeTests(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q")
        with open(os.path.join(self.repo, "a.py"), "w") as f:
            f.write("print('one')\nprint('two')\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "init")
        self.ev = os.path.join(self.tmp, "events.jsonl")
        os.environ["CUCKCODING_EVENTS"] = self.ev
        os.makedirs(self.data, exist_ok=True)

    def shell_edit(self, name, text):
        # exactly what an agent's shell command does: no hook involved
        # the text goes through stdin: on Windows a big argument hits the command line limit (WinError 206)
        # and Git Bash's sh re-parses quotes inside arguments (print('x') became a file named print(x))
        subprocess.run([SH, "-c", 'cat > "$1"', "sh", os.path.join(self.repo, name)], input=text.encode("utf-8"),
                       check=True)

    def adapter(self):
        a = gitwatch.GitAdapter(self.repo, events_path=self.ev, interval=0)
        with mock.patch.object(gitwatch, "HOLD", 0):
            a.poll()  # baseline
        return a

    def poll(self, a):
        with mock.patch.object(gitwatch, "HOLD", 0):
            return a.poll()

    def test_shell_change_becomes_file_change_event(self):
        a = self.adapter()
        self.shell_edit("a.py", "print('one')\nprint('TWO!')\n")
        self.shell_edit("new.py", "x = 1\n")
        recs = self.poll(a)
        by = {(r["tool"], os.path.basename(r["file"])): r for r in recs}
        self.assertIn(("Edit", "a.py"), by)
        self.assertIn("TWO!", by[("Edit", "a.py")]["new"])
        self.assertEqual(by[("Edit", "a.py")]["agent"], "file change")
        self.assertEqual(by[("Write", "new.py")]["content"], "x = 1\n")
        self.assertEqual(self.poll(a), [])  # no repeats

    def test_hook_emitted_change_not_duplicated(self):
        a = self.adapter()
        path = os.path.join(self.repo, "a.py")
        self.shell_edit("a.py", "print('one')\nprint('HOOKED')\n")
        with open(self.ev, "w") as f:
            f.write(json.dumps({"ts": time.time(), "agent": "claude", "tool": "Edit", "file": path,
                                "old": "print('two')", "new": "print('HOOKED')"}) + "\n")
        self.assertEqual(self.poll(a), [])

    def test_ignores_big_binary_and_ignored_dirs(self):
        a = self.adapter()
        self.shell_edit("big.txt", "x" * (600 * 1024))
        with open(os.path.join(self.repo, "bin.dat"), "wb") as f:
            f.write(b"\0\1\2")
        os.makedirs(os.path.join(self.repo, "node_modules"))
        self.shell_edit("node_modules/x.js", "var a;\n")
        self.assertEqual(self.poll(a), [])

    def test_viewer_registers_work_tree(self):
        self.assertEqual(os.path.realpath(viewer.register_watch_dir(self.repo)), os.path.realpath(self.repo))
        self.assertIn(os.path.realpath(self.repo), [os.path.realpath(x.strip()) for x in open(common.watch_dirs_path())])
        self.assertIsNone(viewer.register_watch_dir(self.tmp))  # not a git tree


if __name__ == "__main__":
    unittest.main()
