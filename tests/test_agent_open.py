"""`cuckcoding open` refuses inside agent shells; installers never open a window."""
import os
import re
import subprocess
import sys
import unittest

from helpers import ROOT, LIB, Sandbox  # noqa: F401

from cuckcoding import opener  # noqa: E402

CC = os.path.join(LIB, "cc.py")


class AgentDetect(unittest.TestCase):
    def test_agent_env(self):
        self.assertTrue(opener.agent_env({"CLAUDECODE": "1"}))
        self.assertTrue(opener.agent_env({"CLAUDE_CODE_ENTRYPOINT": "claude-desktop"}))
        self.assertTrue(opener.agent_env({"AI_AGENT": "claude-code"}))
        self.assertTrue(opener.agent_env({"CODEX_SANDBOX": "seatbelt"}))
        self.assertTrue(opener.agent_env({"CODEX_THREAD_ID": "abc"}))
        self.assertFalse(opener.agent_env({"PATH": "/usr/bin", "CODEX_X": ""}))
        self.assertFalse(opener.agent_env({}))


class AgentOpenCli(Sandbox):
    def run_cc(self, env_extra, *args):
        env = {k: v for k, v in os.environ.items()
               if not (k in opener.AGENT_VARS or k.startswith(("CLAUDE", "CODEX_")))}
        env.update(env_extra)
        # a fake osascript/terminal would be needed to see a real window; PATH is emptied of launchers
        env["PATH"] = os.path.dirname(sys.executable)
        return subprocess.run([sys.executable, "-I", CC, "open"] + list(args), env=env,
                              capture_output=True, text=True, timeout=60)

    def test_agent_shell_does_not_open(self):
        for var in ({"CLAUDECODE": "1"}, {"CODEX_SANDBOX": "x"}):
            r = self.run_cc(var)
            self.assertEqual(r.returncode, 0)
            self.assertIn("cuckcoding demo --then-watch", r.stdout)
            self.assertIn("terminal panel", r.stdout)

    def test_window_flag_overrides(self):
        r = self.run_cc({"CLAUDECODE": "1"}, "--window")
        self.assertNotIn("looks like an AI agent", r.stdout)  # went on to try (and, with no launcher, fail)


class InstallersNeverOpen(unittest.TestCase):
    def test_no_open_call(self):
        for name in ("install.sh", "install.ps1"):
            txt = open(os.path.join(ROOT, name), encoding="utf-8").read()
            code = "\n".join(l for l in txt.splitlines() if not l.lstrip().startswith(("#", "echo", "Write-Host")))
            self.assertFalse(re.search(r"cc\.py['\"]?\)?\s+open\b", code), name)
            self.assertNotIn("new window?", txt, name)
            self.assertIn("cuckcoding demo --then-watch", txt, name)


if __name__ == "__main__":
    unittest.main()
