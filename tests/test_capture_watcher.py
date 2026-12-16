"""watch.py: process ownership (H-3), isolation and ordering of emit (M-8), git dirs (M-18); hook status (M-17)."""
import os
import sys
import json
import time
import subprocess
import unittest
from unittest import mock

from helpers import Sandbox, LIB

CC = os.path.join(LIB, "cc.py")


class WatcherProcessTest(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        os.makedirs(self.data)
        os.environ["CUCKCODING_HOME"] = self.data
        os.environ["CUCKCODING_ADAPTERS"] = "none"  # nothing to follow: only the process behaviour is tested
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
        Sandbox.tearDown(self)

    def start(self, **env):
        p = subprocess.Popen([sys.executable, "-I", CC, "watch"], env=dict(os.environ, **env),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def wait_for(self, cond, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def test_refuses_to_start_twice_and_writes_pid_only_after_locking(self):
        from cuckcoding import common
        held = common.try_lock(common.watcher_lock_path())  # "a watcher is already running"
        p = self.start()
        self.assertEqual(p.wait(timeout=20), 0)
        self.assertFalse(os.path.exists(common.pid_path()))
        common.unlock(held)
        q = self.start(CUCKCODING_WATCHER_IDLE="600")
        self.assertTrue(self.wait_for(lambda: os.path.exists(common.pid_path())))
        self.assertEqual(open(common.pid_path()).read().strip(), str(q.pid))
        self.assertTrue(common.lock_is_held(common.watcher_lock_path()))
        r = self.start()
        self.assertEqual(r.wait(timeout=20), 0)  # the second one leaves at once
        self.assertIsNone(q.poll())
        self.assertEqual(open(common.pid_path()).read().strip(), str(q.pid))
        q.terminate()
        q.wait(timeout=20)
        self.assertFalse(common.lock_is_held(common.watcher_lock_path()))
        self.assertFalse(os.path.exists(common.pid_path()))  # removed on exit

    def test_exits_when_idle_and_stays_while_a_viewer_holds_its_lock(self):
        from cuckcoding import common
        viewer = common.try_lock(common.lock_path())
        p = self.start(CUCKCODING_WATCHER_IDLE="1")
        self.assertTrue(self.wait_for(lambda: os.path.exists(common.pid_path())))
        time.sleep(2.5)
        self.assertIsNone(p.poll(), "must not exit while a viewer is open")
        common.unlock(viewer)
        t = time.time()
        self.assertEqual(p.wait(timeout=20), 0)
        self.assertLess(time.time() - t, 10)
        self.assertFalse(os.path.exists(common.pid_path()))
        self.assertFalse(common.lock_is_held(common.watcher_lock_path()))

    def test_exits_by_itself_when_its_data_dir_is_deleted(self):
        import shutil
        from cuckcoding import common
        p = self.start(CUCKCODING_WATCHER_IDLE="600")  # long idle time: only the deletion can end it
        self.assertTrue(self.wait_for(lambda: os.path.exists(common.pid_path())))
        shutil.rmtree(self.data)
        t = time.time()
        self.assertEqual(p.wait(timeout=20), 0)
        self.assertLess(time.time() - t, 10)

    def test_crashed_watcher_leaves_no_stale_lock(self):
        from cuckcoding import common
        p = self.start(CUCKCODING_WATCHER_IDLE="600")
        self.assertTrue(self.wait_for(lambda: common.lock_is_held(common.watcher_lock_path())))
        p.kill()
        p.wait()
        self.assertFalse(common.lock_is_held(common.watcher_lock_path()))  # stale pid file does not matter


class FakeAdapter(object):
    name = "fake"

    def __init__(self, recs=None, boom=False):
        self.recs, self.boom, self.released = recs or [], boom, []

    def poll(self):
        if self.boom:
            raise RuntimeError("adapter exploded")
        r, self.recs = self.recs, []
        return r

    def accept(self, rec, rid=None):
        return True

    def release(self, rid):
        self.released.append(rid)


def act(i, agent="main"):
    return {"ts": time.time(), "kind": "activity", "quiet": True, "agent": agent, "tool": "Read", "cwd": "/w",
            "summary": "s%s" % i, "source": "t", "id": "id-%s" % i}


class RunLoopTest(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        os.environ["CUCKCODING_HOME"] = self.data
        os.makedirs(self.data)
        from cuckcoding import watch
        self.watch = watch

    def test_one_failing_adapter_does_not_discard_the_others_M8(self):
        a, b = FakeAdapter([act(1)]), FakeAdapter(boom=True)
        c = FakeAdapter([act(2)])
        self.watch.run([a, b, c], once=True)
        self.assertEqual(sorted(e["id"] for e in self.events()), ["id-1", "id-2"])
        self.assertIn("adapter exploded", self.log())

    def test_seen_only_after_successful_emit_and_retry_M8(self):
        from cuckcoding import common
        a = FakeAdapter([act(1)])
        real = common.emit
        with mock.patch.object(common, "emit", return_value=False):
            ad_run = self.watch.run  # emit fails (disk full): nothing is marked seen
            ad_run([a], once=True)
        self.assertFalse(os.path.exists(common.seen_path()))
        self.assertEqual(self.events(), [])
        # once=True returns, but a long-lived loop retries the same records next cycle
        calls = []

        def flaky(recs):
            calls.append(len(recs))
            return real(recs) if len(calls) > 1 else False
        a2 = FakeAdapter([act(2)])
        n = [0]

        def sleeper(_):
            n[0] += 1
            if n[0] > 1:
                raise KeyboardInterrupt
        with mock.patch.object(common, "emit", side_effect=flaky), mock.patch("time.sleep", side_effect=sleeper):
            try:
                self.watch.run([a2], interval=0)
            except KeyboardInterrupt:
                pass
        self.assertEqual([e["id"] for e in self.events()], ["id-2"])
        self.assertIn("id-2", open(common.seen_path()).read())

    def test_seen_ids_dedupe_across_restarts(self):
        self.watch.run([FakeAdapter([act(1)])], once=True)
        self.watch.run([FakeAdapter([act(1), act(2)])], once=True)
        self.assertEqual([e["id"] for e in self.events()], ["id-1", "id-2"])

    def test_sync_git_dirs_follows_the_newest_dirs_M18(self):
        from cuckcoding import common
        dirs = []
        for i in range(5):
            d = os.path.join(self.tmp, "repo%d" % i)
            os.makedirs(d)
            dirs.append(d)
        made = []

        class G(object):
            def __init__(self, d):
                self.d = d
                made.append(d)
        known, adapters = {}, []
        with mock.patch("cuckcoding.gitwatch.GitAdapter", G):
            with open(common.watch_dirs_path(), "w") as f:
                f.write("\n".join(dirs[:3]) + "\n")
            self.watch.sync_git_dirs(adapters, known)
            self.assertEqual(sorted(known), sorted(dirs[:3]))
            with open(common.watch_dirs_path(), "a") as f:
                f.write(dirs[3] + "\n" + dirs[4] + "\n")
            self.watch.sync_git_dirs(adapters, known)
        self.assertEqual(sorted(known), sorted(dirs[2:]))  # the oldest two were dropped for the newest two
        self.assertEqual(sorted(a.d for a in adapters), sorted(dirs[2:]))


class FollowRobustnessTest(Sandbox):
    """One bad line must not lose the lines around it (M-8)."""

    def test_bad_records_in_a_chunk_do_not_drop_the_rest(self):
        from cuckcoding import watch
        from cuckcoding.claude_watch import ClaudeAdapter
        os.environ["CUCKCODING_HOME"] = self.data
        proj = os.path.join(self.home, ".claude", "projects", "p")
        os.makedirs(proj)
        ad = ClaudeAdapter()
        ad.rescan()
        watch.run([ad], once=True)

        def L(tid, name, inp, **kw):
            d = {"type": "assistant", "cwd": kw.get("cwd", "/w"), "message": {"content": [
                {"type": "tool_use", "id": tid, "name": name, "input": inp}]}}
            return json.dumps(d) + "\n" + json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": tid}]}}) + "\n"
        with open(os.path.join(proj, "s.jsonl"), "w") as f:
            f.write(L("t1", "Write", {"file_path": 5, "content": "x"}))          # non-string path
            f.write(L("t2", "Edit", {"file_path": "/w/a", "old_string": None, "new_string": 7}))
            f.write(L("t3", "Bash", {"command": ["not", "a", "string"]}, cwd=12))   # odd cwd
            f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read"}]}}) + "\n")  # no id
            f.write(L("t4", "Read", {"file_path": "/w/ok"}))
        ad.rescan()
        watch.run([ad], once=True)
        ids = [e["id"] for e in self.events()]
        self.assertIn("t4", ids)
        self.assertIn("t3", ids)


class HookStatusTest(Sandbox):
    def test_status_file_after_each_run_M17(self):
        os.makedirs(self.data)
        os.environ["CUCKCODING_HOME"] = self.data
        d = {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_use_id": "toolu_1", "cwd": "/w",
             "tool_input": {"file_path": "/w/a"}}
        before = time.time()
        r = subprocess.run([sys.executable, os.path.join(LIB, "hook.py")], input=json.dumps(d).encode(),
                           capture_output=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))
        with open(os.path.join(self.data, "hook-status.json")) as f:
            st = json.load(f)
        self.assertEqual(sorted(st), ["event", "ms", "tool", "ts"])
        self.assertEqual((st["event"], st["tool"]), ("PreToolUse", "Read"))
        self.assertGreaterEqual(st["ts"], before - 1)
        self.assertGreaterEqual(st["ms"], 0)
        # a run on garbage input still records itself, and logs the error
        subprocess.run([sys.executable, os.path.join(LIB, "hook.py")], input=b"garbage", capture_output=True, timeout=30)
        with open(os.path.join(self.data, "hook-status.json")) as f:
            self.assertEqual(json.load(f)["event"], "")
        with open(os.path.join(self.data, "hook-errors.log")) as f:
            self.assertIn("JSONDecodeError", f.read())


if __name__ == "__main__":
    unittest.main()
