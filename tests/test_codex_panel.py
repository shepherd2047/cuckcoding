import os
import shutil
import subprocess
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import helpers  # noqa: F401  (puts lib/ on sys.path)
from cuckcoding import codex_panel


class CodexPanelTest(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.directory = Path(state.name)
        self.file = self.directory / ".zshrc"
        self.before = b'# existing startup config without a trailing newline'
        self.file.write_bytes(self.before)
        self.file.chmod(0o640)
        for target, value in (
            ("sys.platform", "darwin"),
            ("codex_owner", lambda pid: 1234),
            ("startup_file", lambda: self.file),
            ("common.data_dir", lambda: str(self.directory)),
        ):
            patcher = patch("cuckcoding.codex_panel." + target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_launches_only_once_from_the_armed_interactive_terminal(self):
        self.assertEqual(codex_panel.prepare(), 0)
        self.assertEqual(codex_panel.prepare(), 0)
        self.assertEqual(self.file.read_bytes().count(codex_panel.START), 1)
        with patch("cuckcoding.cli.main", return_value=0) as play, \
             patch("cuckcoding.codex_panel.sys.stdin.isatty", return_value=True), \
             patch("cuckcoding.codex_panel.sys.stdout.isatty", return_value=True):
            codex_panel.launch(str(self.file), "1234", "9999999999", "9876")
            play.assert_not_called()
            codex_panel.launch(str(self.file), "1234", "9999999999", "1234")
            codex_panel.launch(str(self.file), "1234", "9999999999", "1234")
            play.assert_called_once_with(["demo", "--then-watch"])
        self.assertEqual(self.file.read_bytes(), self.before)
        self.assertEqual(os.stat(self.file).st_mode & 0o777, 0o640)

    def test_expired_hook_is_removed_without_playback(self):
        codex_panel.prepare()
        with patch("cuckcoding.cli.main") as play, \
             patch("cuckcoding.codex_panel.sys.stdin.isatty", return_value=True), \
             patch("cuckcoding.codex_panel.sys.stdout.isatty", return_value=True):
            codex_panel.launch(str(self.file), "1234", "0", "1234")
            play.assert_not_called()
        self.assertEqual(self.file.read_bytes(), self.before)

    def test_the_shell_snippet_checks_the_deadline_itself(self):
        zsh = shutil.which("zsh") or shutil.which("bash")
        if not zsh:
            self.skipTest("needs zsh or bash")
        now = int(time.time())
        owner = os.getpid()  # `$PPID` of the shell started below
        for deadline, expected in ((now + 60, "RAN"), (now - 1, "")):
            line = codex_panel.guard_line(owner, deadline, str(self.directory), "echo RAN")
            line = line.replace("-t 0 && -t 1 && ", "")  # no terminal in a test
            r = subprocess.run([zsh, "-c", line], capture_output=True, text=True, timeout=20)
            self.assertEqual(r.stdout.split()[0] if r.stdout.split() else "", expected, (deadline, r.stdout, r.stderr))

    def test_prepare_writes_the_deadline_into_the_snippet(self):
        codex_panel.prepare()
        text = self.file.read_text()
        self.assertIn("$(date +%s) -lt ", text)

    def test_a_claim_left_by_a_crashed_tab_is_aged_out(self):
        codex_panel.prepare()
        claim = self.directory / "codex-panel-demo.claim"
        claim.write_bytes(b"")
        with patch("cuckcoding.cli.main", return_value=0) as play, \
             patch("cuckcoding.codex_panel.sys.stdin.isatty", return_value=True), \
             patch("cuckcoding.codex_panel.sys.stdout.isatty", return_value=True):
            codex_panel.launch(str(self.file), "1234", "9999999999", "1234")  # fresh claim: another tab is busy
            play.assert_not_called()
            old = time.time() - codex_panel.CLAIM_MAX_AGE - 5
            os.utime(claim, (old, old))
            codex_panel.launch(str(self.file), "1234", "9999999999", "1234")
            play.assert_called_once_with(["demo", "--then-watch"])
        self.assertFalse(claim.exists())

    def test_a_concurrent_edit_is_not_overwritten(self):
        codex_panel.prepare()
        real_read, calls = codex_panel.read, []

        def racy_read(path):
            calls.append(1)
            if len(calls) == 2:  # between our first read and the rename an editor saves the file
                path.write_bytes(real_read(path) + b"\n# added by an editor\n")
            return real_read(path)
        with patch("cuckcoding.codex_panel.read", racy_read):
            codex_panel.disarm(self.file)
        text = self.file.read_bytes()
        self.assertIn(b"# added by an editor", text)  # the editor's save survived
        self.assertNotIn(codex_panel.START, text)  # and the block is gone


if __name__ == "__main__":
    unittest.main()
