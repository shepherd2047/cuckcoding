"""Viewer ownership: one viewer per data dir (OS lock), the shared watcher is started once, brought back when
it dies, and never killed by a viewer that quits. Stand-in child processes only; the real viewer never runs."""
import io
import os
import sys
import time
import signal
import subprocess
import unittest
from contextlib import redirect_stderr
from unittest import mock

from helpers import Sandbox, LIB

from cuckcoding import common, viewer, plain  # noqa: E402

HOLD_VIEWER = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
from cuckcoding import common
h = common.try_lock(common.lock_path())
if h is None:
    sys.exit(3)
common.write_lock_pid(h)
print("locked", flush=True)
time.sleep(60)
'''

# stands in for `cc.py watch`: takes the watcher lock (or exits 0 like the real one), notes its start, waits
STANDIN = r'''
import os, sys, time
sys.path.insert(0, sys.argv[1])
from cuckcoding import common
h = common.try_lock(common.watcher_lock_path())
if h is None:
    sys.exit(0)
with open(sys.argv[2], "a") as f:
    f.write("%d\n" % os.getpid())
time.sleep(60)
'''


def wait_for(cond, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


class LockTests(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ["CUCKCODING_HOME"] = self.data
        self.kids = []
        self.marker = os.path.join(self.tmp, "watchers.txt")

    def tearDown(self):
        if viewer._spawned:
            self.kids.append(viewer._spawned[0])
        viewer._spawned = None
        viewer.release_lock()
        for p in self.kids:
            try:
                p.kill()
            except OSError:
                pass
            try:
                p.wait(timeout=5)
            except Exception:
                pass
            if p.stdout:
                p.stdout.close()
        super().tearDown()

    def hold_viewer_lock(self):
        p = subprocess.Popen([sys.executable, "-I", "-c", HOLD_VIEWER, LIB], stdout=subprocess.PIPE)
        self.kids.append(p)
        self.assertEqual(p.stdout.readline().strip(), b"locked")
        return p

    def standin_argv(self):
        return [sys.executable, "-I", "-c", STANDIN, LIB, self.marker]

    def starts(self):
        try:
            with open(self.marker) as f:
                return [l for l in f.read().split() if l]
        except OSError:
            return []

    def test_second_viewer_is_refused_with_a_message(self):
        holder = self.hold_viewer_lock()
        err = io.StringIO()
        with redirect_stderr(err), mock.patch.object(viewer, "_typing") as run, \
                mock.patch.object(viewer, "start_watcher") as sw:
            self.assertEqual(viewer.typing(["--plain"]), 1)
            self.assertEqual(viewer.diff([]), 1)
        run.assert_not_called()
        sw.assert_not_called()
        self.assertIn("already running", err.getvalue())
        self.assertIn(str(holder.pid), err.getvalue())

    def test_lock_of_a_killed_holder_never_blocks(self):
        holder = self.hold_viewer_lock()
        self.assertIsNone(common.try_lock(common.lock_path()))  # held while the holder lives
        os.kill(holder.pid, signal.SIGKILL) if hasattr(signal, "SIGKILL") else holder.kill()
        holder.wait(timeout=5)
        self.assertTrue(os.path.exists(common.lock_path()))  # the file is left behind ...
        self.assertTrue(viewer.acquire_lock())  # ... and means nothing
        viewer.release_lock()
        self.assertTrue(viewer.acquire_lock())  # and again after a clean release

    def test_viewer_lock_file_is_private(self):
        self.assertTrue(viewer.acquire_lock())
        if os.name != "nt":
            self.assertEqual(os.stat(common.lock_path()).st_mode & 0o777, 0o600)
        self.assertEqual(common.read_lock_pid(common.lock_path()), os.getpid())

    def test_watcher_survives_the_viewer_quitting(self):
        with mock.patch.object(viewer, "watcher_argv", self.standin_argv), \
                mock.patch.object(plain, "run_terminal", return_value=True):
            self.assertEqual(viewer.typing(["--plain", "--no-demo"]), 0)  # starts the watcher, "quits" at once
        self.assertTrue(wait_for(lambda: len(self.starts()) == 1))
        pid = int(self.starts()[0])
        self.assertFalse(viewer._lock)  # the viewer lock is released
        self.assertTrue(common.lock_is_held(common.watcher_lock_path()))
        time.sleep(0.3)
        os.kill(pid, 0)  # still alive after the viewer is gone

    def test_watcher_is_not_started_twice(self):
        with mock.patch.object(viewer, "watcher_argv", self.standin_argv):
            first = viewer.start_watcher()
            self.assertTrue(first)
            self.assertTrue(wait_for(lambda: len(self.starts()) == 1))
            self.assertIsNone(viewer.start_watcher())  # lock is held: nothing new
            self.assertIsNone(viewer.ensure_watcher())
            # a second viewer process racing with the first one: the surplus watcher exits at once
            extra = subprocess.Popen(self.standin_argv())
            self.kids.append(extra)
            self.assertEqual(extra.wait(timeout=10), 0)
        time.sleep(0.2)
        self.assertEqual(len(self.starts()), 1)

    def test_crashed_watcher_comes_back(self):
        with mock.patch.object(viewer, "watcher_argv", self.standin_argv):
            first = viewer.ensure_watcher()
            self.assertTrue(first)
            self.assertTrue(wait_for(lambda: len(self.starts()) == 1))
            os.kill(first, signal.SIGKILL) if hasattr(signal, "SIGKILL") else viewer._spawned[0].kill()
            viewer._spawned[0].wait(timeout=5)
            viewer._spawned = None
            self.assertFalse(common.lock_is_held(common.watcher_lock_path()))
            second = viewer.ensure_watcher()
            self.assertTrue(second and second != first)
            self.assertTrue(wait_for(lambda: len(self.starts()) == 2))

    def test_events_and_log_are_created_private(self):
        os.makedirs(self.data, mode=0o755)
        os.chmod(self.data, 0o755)
        with mock.patch.object(viewer, "watcher_argv", self.standin_argv):
            viewer.start_watcher()
        if os.name != "nt":
            for p in (common.events_path(), common.log_path()):
                self.assertEqual(os.stat(p).st_mode & 0o777, 0o600, p)
            self.assertEqual(os.stat(self.data).st_mode & 0o777, 0o700)

    def test_run_child_checks_the_watcher_while_waiting(self):
        ticks = []
        child = [sys.executable, "-c", "import time; time.sleep(1.3)"]
        with mock.patch.object(viewer, "WATCH_EVERY", 0.3), \
                mock.patch.object(viewer, "ensure_watcher", lambda: ticks.append(1)):
            self.assertEqual(viewer.run_child(child), 0)
        self.assertGreaterEqual(len(ticks), 2)

    def test_run_child_does_not_leave_the_child_behind(self):
        child = [sys.executable, "-c", "import time; time.sleep(30)"]
        made = []
        real = subprocess.Popen

        def spy(*a, **k):
            p = real(*a, **k)
            made.append(p)
            return p
        with mock.patch.object(viewer.subprocess, "Popen", spy), \
                mock.patch.object(viewer, "WATCH_EVERY", 0.2), \
                mock.patch.object(viewer, "ensure_watcher", side_effect=SystemExit(0)):
            with self.assertRaises(SystemExit):
                viewer.run_child(child)
        self.assertIsNotNone(made[0].poll())  # terminated by the finally block

    def test_real_watcher_start_stop_and_idle_exit(self):
        from cuckcoding import cli
        os.environ["CUCKCODING_WATCHER_IDLE"] = "2"
        pid = viewer.start_watcher()
        self.assertTrue(pid)
        self.assertTrue(wait_for(lambda: common.lock_is_held(common.watcher_lock_path())))
        self.assertTrue(wait_for(lambda: os.path.exists(common.pid_path())))
        self.assertIsNone(viewer.start_watcher())  # a running watcher is never doubled
        self.assertEqual(viewer.watcher_pid(), pid)
        # no viewer holds the viewer lock: the watcher leaves by itself after the idle time
        self.assertTrue(wait_for(lambda: not common.lock_is_held(common.watcher_lock_path()), 20))
        viewer._spawned[0].wait(timeout=5)
        # and `stop` stops one that is running
        os.environ["CUCKCODING_WATCHER_IDLE"] = "600"
        pid2 = viewer.start_watcher()
        self.assertTrue(wait_for(lambda: os.path.exists(common.pid_path()) and viewer.watcher_pid() == pid2))
        self.assertEqual(cli.stop_everything(say=lambda s: None), 1)
        self.assertIn(viewer._spawned[0].wait(timeout=10), (0, -15))  # the watcher handles SIGTERM itself


if __name__ == "__main__":
    unittest.main()
