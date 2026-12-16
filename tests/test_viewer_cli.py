"""cli.py: stop / stop --all only touch verified cuckcoding processes, clear removes every cache, doctor's
verdict follows the live self-test, the uninstall link test is exact. Child processes are plain sleepers."""
import io
import os
import sys
import json
import time
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import Sandbox, LIB

from cuckcoding import cli, common, settings  # noqa: E402

SLEEP = "import time; time.sleep(60)"
# a process whose command line really contains `cc.py watch`: argv after -c code are plain arguments
WATCHER_LOCK = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
from cuckcoding import common
h = common.try_lock(common.watcher_lock_path())
open(common.pid_path(), "w").write(str(__import__("os").getpid()))
print("up", flush=True)
time.sleep(60)
'''


def alive(p):
    return p.poll() is None


class StopTests(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ["CUCKCODING_HOME"] = self.data
        os.makedirs(self.data, exist_ok=True)
        self.kids = []

    def tearDown(self):
        for p in self.kids:
            if alive(p):
                p.kill()
            p.wait(timeout=5)
            if p.stdout:
                p.stdout.close()
        super().tearDown()

    def sleeper(self, *extra):
        p = subprocess.Popen([sys.executable, "-c", SLEEP] + list(extra))
        self.kids.append(p)
        return p

    def test_stale_pid_files_never_kill_an_unrelated_process(self):
        other = self.sleeper()  # an innocent process that happens to own a pid our files name
        with open(common.pid_path(), "w") as f:
            f.write(str(other.pid))
        with open(common.lock_path(), "w") as f:
            f.write("%d\n" % other.pid)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["stop"]), 0)
        time.sleep(0.3)
        self.assertTrue(alive(other))
        self.assertIn("stopped 0", out.getvalue())

    def test_stop_stops_the_real_watcher_named_in_our_files(self):
        p = subprocess.Popen([sys.executable, "-I", "-c", WATCHER_LOCK, LIB, "cc.py", "watch"], stdout=subprocess.PIPE)
        self.kids.append(p)
        self.assertEqual(p.stdout.readline().strip(), b"up")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.stop_everything(), 1)
        self.assertEqual(p.wait(timeout=10), -15)  # SIGTERM
        self.assertIn(str(p.pid), out.getvalue())

    def test_stop_all_matches_only_our_own_command_lines(self):
        lib = cli._install_keys()[0]
        mk = lambda: self.sleeper()  # noqa: E731
        ours_watch, ours_lua, ours_sound = mk(), mk(), mk()
        bystanders = {
            "editor on the project": (mk(), "vim /Users/x/projects/cuckcoding/README.md"),
            "editor on typing.lua": (mk(), "vim %s/typing.lua" % lib),
            "claude with the word": (mk(), "claude --add-dir /Users/x/projects/cuckcoding"),
            "shell command": (mk(), "sh -c echo cuckcoding cc.py watch is nice"),
            "other install's watcher": (mk(), "python3 -I /opt/other-cuckcoding/lib/cc.py watch"),
            "our cc.py but not watch": (mk(), "python3 -I %s/cc.py hook" % lib),
            "grep for us": (mk(), "grep -r cc.py watch %s" % lib),
        }
        table = [(ours_watch.pid, "python3 -I %s/cc.py watch" % lib),
                 (ours_lua.pid, "/opt/homebrew/bin/nvim -n -u %s/typing.lua" % lib),
                 (ours_sound.pid, "python3 -I %s/cuckcoding/sound.py" % lib)]
        table += [(p.pid, cmd) for p, cmd in bystanders.values()]
        lines = []
        with mock.patch.object(cli, "_procs", lambda: table):
            n = cli.stop_everything(True, say=lines.append)
        self.assertEqual(n, 3)
        for p in (ours_watch, ours_lua, ours_sound):
            self.assertEqual(p.wait(timeout=10), -15)
        time.sleep(0.2)
        for name, (p, _) in bystanders.items():
            self.assertTrue(alive(p), name)
        self.assertEqual(len(lines), 3)  # the victims were printed first
        self.assertTrue(all("stopping" in l for l in lines))

    def test_stop_all_never_kills_ancestors(self):
        lib = cli._install_keys()[0]
        me = (os.getpid(), "python3 -I %s/cc.py watch" % lib)
        parent = (os.getppid(), "python3 -I %s/cc.py watch" % lib)
        with mock.patch.object(cli, "_procs", lambda: [me, parent]), mock.patch.object(common, "kill_pid") as kill:
            self.assertEqual(cli.stop_everything(True, say=lambda s: None), 0)
        kill.assert_not_called()

    def test_is_our_process_needs_python_or_nvim_and_our_path(self):
        keys = ["/a/lib"]
        yes = ["python3 -I /a/lib/cc.py watch", "/usr/bin/python3.12 -I /a/lib/cuckcoding/sound.py",
               "nvim -n -u /a/lib/typing.lua", "/opt/homebrew/bin/nvim --embed -n -u /a/lib/typing.lua"]
        no = ["vim /a/lib/typing.lua", "python3 /b/lib/cc.py watch", "python3 /a/lib/cc.py doctor",
              "sh -c cuckcoding", "nvim /a/lib/typing.lua", "python3 -c cuckcoding"]
        for c in yes:
            self.assertTrue(cli.is_our_process(c, keys), c)
        for c in no:
            self.assertFalse(cli.is_our_process(c, keys), c)


class ClearAndDoctorTests(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ["CUCKCODING_HOME"] = self.data
        os.makedirs(self.data, exist_ok=True)

    def w(self, name, text="x\n"):
        p = os.path.join(self.data, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        return p

    def test_clear_removes_everything_cuckcoding_owns_but_not_settings(self):
        gone = ["events.jsonl", "events.jsonl.1", "edits.log", "edits.log.1", "seen.ids", "watchlist", "watch_dirs",
                "hook-errors.log", "hook-status.json", "claims/abc", "shellcache/0123abc", "shellsnap/s1.json",
                "shellindex/i", "codex-panel-demo.claim"]
        kept = ["sound.json", "adapters", "manifest.json", "first_run_done", ".cuckcoding"]
        for n in gone + kept:
            self.w(n)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["clear"]), 0)
        for n in gone:
            p = os.path.join(self.data, n)
            if n in ("events.jsonl", "edits.log"):  # truncated: a viewer may be tailing them
                self.assertEqual(os.path.getsize(p), 0, n)
            else:
                self.assertFalse(os.path.exists(p), n)
        for d in ("claims", "shellcache", "shellsnap", "shellindex"):
            self.assertFalse(os.path.exists(os.path.join(self.data, d)), d)
        for n in kept:
            self.assertTrue(os.path.exists(os.path.join(self.data, n)), n)

    def run_doctor(self, selftest_result):
        out = io.StringIO()
        with mock.patch("cuckcoding.selftest.run", return_value=selftest_result), redirect_stdout(out):
            rc = cli.cmd_doctor()
        return rc, out.getvalue()

    def test_doctor_fails_when_the_self_test_fails(self):
        rc, out = self.run_doctor((False, ["hook path: edit x0, activity x0 (want 1 and 1)"]))
        self.assertEqual(rc, 1)
        self.assertIn("[FAIL] pipeline self-test", out)
        self.assertNotIn("doctor: all good", out)
        self.assertIn("hook path: edit x0", out)

    def test_doctor_fails_for_the_older_list_shape_too(self):
        rc, out = self.run_doctor([(True, "hook path: ok"), (False, "transcript path: edit x2")])
        self.assertEqual(rc, 1)
        self.assertNotIn("doctor: all good", out)

    def test_doctor_passes_when_the_self_test_passes(self):
        rc, out = self.run_doctor((True, ["hook path: edit x1, activity x1"]))
        self.assertTrue(out.rstrip().endswith("doctor: all good"), out)
        self.assertEqual(rc, 0)

    def test_doctor_reports_hook_status_and_recent_errors(self):
        self.w("hook-status.json", json.dumps({"ts": time.time() - 5, "ms": 123, "event": "PostToolUse", "tool": "Write"}))
        self.w("hook-errors.log", "old\nboom one\nboom \x1b]52;c;eA==\x07 two\n")
        rc, out = self.run_doctor((True, []))
        self.assertIn("last hook run", out)
        self.assertIn("123 ms", out)
        self.assertIn("PostToolUse Write", out)
        self.assertIn("boom one", out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)

    def test_doctor_tolerates_missing_or_broken_status(self):
        self.w("hook-status.json", "{not json")
        rc, out = self.run_doctor((True, []))
        self.assertNotIn("Traceback", out)
        self.assertIn("doctor:", out)

    def test_doctor_uses_the_python_the_hook_command_uses(self):
        msgs = {"warn": [], "fail": []}
        ok = lambda m: None  # noqa: E731
        with mock.patch.object(settings, "python_cmd", return_value="python3"), \
                mock.patch.object(cli.shutil, "which", return_value="/somewhere/else/python3"), \
                mock.patch.object(cli.os.path, "samefile", return_value=False):
            argv = cli.hook_python(ok, msgs["warn"].append, msgs["fail"].append)
        self.assertEqual(argv, ["/somewhere/else/python3"])
        self.assertEqual(len(msgs["warn"]), 1)
        self.assertIn("different python", msgs["warn"][0])
        with mock.patch.object(settings, "python_cmd", return_value="python3"), \
                mock.patch.object(cli.shutil, "which", return_value=None):
            cli.hook_python(ok, msgs["warn"].append, msgs["fail"].append)
        self.assertEqual(len(msgs["fail"]), 1)  # no python3 on PATH: the real hook cannot run


class UninstallHelperTests(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ["CUCKCODING_HOME"] = self.data
        self.app = os.path.join(self.data, "app")
        os.makedirs(os.path.join(self.app, "bin"))
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)

    def test_link_test_requires_our_target(self):
        mine = os.path.join(self.app, "bin", "cuckcoding")
        open(mine, "w").close()
        ours = os.path.join(self.bin, "cuckcoding")
        os.symlink(mine, ours)
        self.assertTrue(cli.is_our_link(ours))
        foreign = os.path.join(self.bin, "other")
        elsewhere = os.path.join(self.tmp, "elsewhere")
        open(elsewhere, "w").close()
        os.symlink(elsewhere, foreign)
        self.assertFalse(cli.is_our_link(foreign))
        # a regular file that merely mentions our data dir is not ours (the old test removed it)
        reg = os.path.join(self.bin, "reg")
        with open(reg, "w") as f:
            f.write("#!/bin/sh\n# %s\n" % self.data)
        self.assertFalse(cli.is_our_link(reg))
        # a symlink into the data dir that is not the launcher
        sneaky = os.path.join(self.bin, "sneaky")
        os.symlink(os.path.join(self.data, "edits.log"), sneaky)
        self.assertFalse(cli.is_our_link(sneaky))
        self.assertFalse(cli.is_our_link(os.path.join(self.bin, "missing")))

    def test_after_exit_uses_no_shell_and_refuses_odd_paths(self):
        with mock.patch.object(cli.subprocess, "Popen") as popen:
            self.assertFalse(cli._after_exit(["rmdir", "/s", "/q", 'C:\\a"& calc & "']))
            popen.assert_not_called()
            self.assertTrue(cli._after_exit(["rmdir", "/s", "/q", "C:\\Users\\a b\\.cuckcoding"]))
            args, kw = popen.call_args
            self.assertIsInstance(args[0], list)
            self.assertFalse(kw.get("shell"))


if __name__ == "__main__":
    unittest.main()
