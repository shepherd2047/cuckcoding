import os
import sys
import time
import signal
import shutil
import tempfile
import subprocess
import unittest

from helpers import Sandbox
from cuckcoding import sound  # noqa: E402


class FakeProc:
    """poll() is None until killed; records calls."""
    def __init__(self, cmd=None):
        self.alive = True
        self.killed = 0
        self.waited = 0

    def poll(self):
        return None if self.alive else -9

    def kill(self):
        self.killed += 1
        self.alive = False

    def wait(self, timeout=None):
        self.waited += 1
        return -9


class StubbornProc(FakeProc):
    """wait() times out once before the child dies."""
    def wait(self, timeout=None):
        self.waited += 1
        if self.waited == 1:
            raise subprocess.TimeoutExpired("x", timeout)
        return -9


class CapTest(Sandbox):
    def setUp(self):
        super().setUp()
        self.t = [0.0]
        self.made = []
        self.real = []

    def tearDown(self):
        for c in self.real:
            try:
                c.kill()
                c.wait(timeout=5)
            except Exception:
                pass
        super().tearDown()

    def player(self, proc=FakeProc, spawn=None):
        def fake(cmd):
            p = proc(cmd)
            self.made.append(p)
            return p
        pl = sound.Player("mac", which=lambda n: "/bin/x", spawn=spawn or fake,
                          clock=lambda: self.t[0], watchdog=False)
        pl.rhythm.accent = lambda name, now: 1.0  # no rhythm gating in these tests
        self.addCleanup(pl.close)
        return pl

    def assertAllAccounted(self, pl):
        for p in self.made:
            self.assertTrue(p.waited > 0 or p.poll() is None and p in pl.procs, "dropped un-reaped handle")

    def test_cap_50_rapid_plays(self):
        pl = self.player()
        results = [pl.play("key") for _ in range(50)]
        self.assertEqual(results[:8], [True] * 8)
        self.assertEqual(results[8:], [False] * 42)
        self.assertEqual(len(self.made), 8)
        self.assertEqual(sum(1 for p in self.made if p.poll() is None), 8)
        self.assertEqual(len(pl.procs), 8)

    def test_old_players_killed_and_reaped(self):
        pl = self.player()
        for _ in range(5):
            self.assertTrue(pl.play("key"))
        self.t[0] = 2.9
        pl._reap()
        self.assertEqual(len(pl.procs), 5)
        self.assertTrue(all(p.killed == 0 for p in self.made))
        self.t[0] = 3.1
        self.assertTrue(pl.play("key"))  # reaps the five old ones, then spawns
        self.assertEqual(len(pl.procs), 1)
        for p in self.made[:5]:
            self.assertEqual((p.killed, p.waited), (1, 1))
        self.assertAllAccounted(pl)

    def test_unreapable_handle_kept_and_counts(self):
        pl = self.player(proc=StubbornProc)
        pl.play("key")
        self.t[0] = 5
        pl._reap()  # first wait times out, retry kills again and succeeds
        self.assertEqual(pl.procs, [])
        p = self.made[0]
        self.assertEqual(p.killed, 2)

        class Immortal(FakeProc):
            def kill(self):
                self.killed += 1

            def wait(self, timeout=None):
                self.waited += 1
                raise subprocess.TimeoutExpired("x", timeout)
        pl2 = self.player(proc=Immortal)
        pl2.play("key")
        self.t[0] = 20
        pl2._reap()
        self.assertEqual(len(pl2.procs), 1)  # still tracked, counts against the cap
        for _ in range(10):
            pl2.play("key")
        self.assertLessEqual(len(pl2.procs), sound.MAX_PLAYERS)
        for p in pl2.procs:
            p.alive = False  # let cleanup finish

    def test_close_reaps_everything(self):
        pl = self.player()
        for _ in range(6):
            pl.play("key")
        pl.close()
        self.assertEqual(pl.procs, [])
        for p in self.made:
            self.assertEqual((p.killed, p.waited), (1, 1))
        self.assertFalse(pl.play("key"))  # closed players never spawn

    def test_watchdog_once_without_new_play(self):
        pl = self.player()
        for _ in range(4):
            pl.play("key")
        pl.watchdog_once()
        self.assertEqual(len(pl.procs), 4)
        self.t[0] = 10
        pl.watchdog_once()
        self.assertEqual(pl.procs, [])
        self.assertTrue(all(p.waited == 1 for p in self.made))

    def test_watchdog_thread_stops_on_close(self):
        pl = sound.Player("mac", which=lambda n: "/bin/x", spawn=FakeProc, clock=lambda: self.t[0],
                          watchdog=True, watchdog_interval=0.02)
        pl.rhythm.accent = lambda name, now: 1.0
        self.addCleanup(pl.close)
        self.assertTrue(pl.play("key"))
        self.assertIsNotNone(pl._thread)
        self.t[0] = 10
        deadline = time.time() + 5
        while pl.procs and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(pl.procs, [])
        pl.close()
        pl._thread.join(5)
        self.assertFalse(pl._thread.is_alive())

    def test_real_children_never_exceed_cap_and_die_on_close(self):
        cmd = [sys.executable, "-c", "import time;time.sleep(30)"]
        pids, peak = [], [0]

        def spawn(_):
            c = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            self.real.append(c)
            pids.append(c.pid)
            return c
        pl = self.player(spawn=spawn)
        for i in range(30):
            pl.play("key")
            peak[0] = max(peak[0], sum(1 for c in self.real if c.poll() is None))
            self.assertLessEqual(peak[0], sound.MAX_PLAYERS)
        self.assertEqual(len(pids), 8)
        self.t[0] = 4  # age them out, new ones replace
        pl.play("key")
        peak[0] = max(peak[0], sum(1 for c in self.real if c.poll() is None))
        self.assertLessEqual(peak[0], sound.MAX_PLAYERS)
        pl.close()
        for pid in pids:
            with self.assertRaises(OSError):
                os.kill(pid, 0)  # reaped, so gone (not even a zombie)


def children(pid):
    r = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split()]


def gone(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return True
    return False


def wait_for(cond, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


@unittest.skipIf(os.name == "nt", "POSIX process tree checks")
class HelperProcessTest(Sandbox):
    """A real helper subprocess with a fake hanging `afplay`/`paplay`/`aplay` first on PATH."""

    def setUp(self):
        super().setUp()
        self.bin = tempfile.mkdtemp(prefix="cc-fakebin-")
        for name in ("afplay", "paplay", "aplay"):
            p = os.path.join(self.bin, name)
            with open(p, "w") as f:
                f.write('#!/bin/sh\nexec "%s" -c "import time;time.sleep(60)"\n' % sys.executable)
            os.chmod(p, 0o755)
        self.env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
                        CUCKCODING_HOME=self.bin)
        self.env.pop("CUCKCODING_NO_SOUND", None)
        self.pids = []

    def tearDown(self):
        for pid in self.pids:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        for c in getattr(self, "procs_", []):
            try:
                c.kill()
                c.wait(timeout=5)
            except Exception:
                pass
            for st in (c.stdin, c.stdout):
                try:
                    st and st.close()
                except Exception:
                    pass
        shutil.rmtree(self.bin, ignore_errors=True)
        super().tearDown()

    def start(self):
        h = subprocess.Popen([sys.executable, "-I", os.path.join(sound.HERE, "sound.py")],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=self.env)
        self.procs_ = [h]
        self.pids.append(h.pid)
        self.assertTrue(h.stdout.readline().startswith(b"state 1"))
        return h

    def burst(self, h, n):
        for _ in range(n):
            h.stdin.write(b"backspace\n")
            h.stdin.flush()
            time.sleep(0.12)  # > rhythm gap, so bunching on a loaded machine does not drop strokes

    def burst_until(self, h, want, limit=2.0):
        """Send strokes spaced well above MIN_GAP until `want` players run. Strokes the loaded
        helper reads back-to-back are legitimately dropped by the rhythm gate, so a fixed count
        is not enough under load. Stays below MAX_AGE so no player ages out meanwhile."""
        end = time.time() + limit
        while len(children(h.pid)) < want and time.time() < end:
            h.stdin.write(b"backspace\n")
            h.stdin.flush()
            time.sleep(0.12)

    def spawned(self, h, want=1):
        self.assertTrue(wait_for(lambda: len(children(h.pid)) >= want, 5))
        kids = children(h.pid)
        self.pids.extend(kids)
        return kids

    def test_cap_in_real_helper(self):
        h = self.start()
        self.burst(h, 14)
        kids = self.spawned(h, 8)
        self.assertEqual(len(kids), sound.MAX_PLAYERS)
        h.stdin.close()
        h.wait(timeout=10)

    def test_old_players_killed_without_new_requests_and_no_zombies(self):
        h = self.start()
        self.burst_until(h, 4)
        kids = self.spawned(h, 4)
        self.assertTrue(wait_for(lambda: not children(h.pid), sound.MAX_AGE + 8))
        for pid in kids:
            self.assertTrue(gone(pid))  # reaped, not even a zombie
        h.stdin.write(b"quit\n")
        h.stdin.flush()
        h.wait(timeout=10)

    def check_exit(self, h, kids):
        self.assertTrue(wait_for(lambda: h.poll() is not None, 10))
        self.assertTrue(wait_for(lambda: all(gone(p) for p in kids), 5))
        self.assertEqual([p for p in kids if not gone(p)], [])

    def test_quit_kills_players(self):
        h = self.start()
        self.burst(h, 6)
        kids = self.spawned(h, 3)
        h.stdin.write(b"quit\n")
        h.stdin.flush()
        self.check_exit(h, kids)

    def test_stdin_eof_kills_players(self):
        h = self.start()
        self.burst(h, 6)
        kids = self.spawned(h, 3)
        h.stdin.close()
        self.check_exit(h, kids)

    def test_signals_kill_players(self):
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            h = self.start()
            self.burst(h, 6)
            kids = self.spawned(h, 3)
            h.send_signal(sig)
            self.check_exit(h, kids)
            self.assertEqual(h.returncode, 0)

    def test_parent_death_with_open_stdin(self):
        fifo = os.path.join(self.bin, "in.fifo")
        os.mkfifo(fifo)
        keep = os.open(fifo, os.O_RDWR)  # stdin never reaches EOF
        self.addCleanup(os.close, keep)
        code = ("import subprocess,sys,time\n"
                "h=subprocess.Popen([sys.executable,'-I',%r],stdin=open(%r,'rb'),stdout=subprocess.DEVNULL,"
                "stderr=subprocess.DEVNULL)\nprint(h.pid,flush=True)\ntime.sleep(60)\n"
                % (os.path.join(sound.HERE, "sound.py"), fifo))
        mid = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, env=self.env)
        self.procs_ = [mid]
        self.pids.append(mid.pid)
        hpid = int(mid.stdout.readline())
        self.pids.append(hpid)
        for _ in range(6):
            os.write(keep, b"backspace\n")
            time.sleep(0.12)
        self.assertTrue(wait_for(lambda: len(children(hpid)) >= 3, 5))
        kids = children(hpid)
        self.pids.extend(kids)
        mid.kill()
        mid.wait(timeout=5)
        self.assertTrue(wait_for(lambda: gone(hpid), 10))
        self.assertTrue(wait_for(lambda: all(gone(p) for p in kids), 5))


if __name__ == "__main__":
    unittest.main()
