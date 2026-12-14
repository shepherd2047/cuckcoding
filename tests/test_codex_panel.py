import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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
