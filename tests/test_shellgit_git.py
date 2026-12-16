import os
import json
import time
import subprocess
import unittest
from unittest import mock

from helpers import Sandbox

from cuckcoding import gitwatch, common  # noqa: E402


def git(root, *a):
    subprocess.run(["git", "-C", root, "-c", "user.email=t@t", "-c", "user.name=t"] + list(a),
                   check=True, capture_output=True)


class CoveredTests(unittest.TestCase):
    def edit(self, old, new, f="/x/a.py"):
        return {"tool": "Edit", "file": f, "old": old, "new": new}

    def test_one_char_edit_does_not_suppress_real_edit(self):
        ev = [self.edit("a", "x")]
        real = self.edit("def f():\n    return 1\n    return x + 1", "def f():\n    return 1\n    return x + 2")
        self.assertFalse(gitwatch.covered(real, ev))
        ev = [self.edit("{", "}")]
        self.assertFalse(gitwatch.covered(self.edit("a = {", "a = {\n}"), ev))

    def test_same_change_with_context_is_covered(self):
        ev = [self.edit("two", "TWO")]
        self.assertTrue(gitwatch.covered(self.edit("one\ntwo\nthree", "one\nTWO\nthree"), ev))

    def test_other_file_and_crlf(self):
        ev = [self.edit("two", "TWO", "/x/b.py")]
        self.assertFalse(gitwatch.covered(self.edit("two", "TWO"), ev))
        ev = [self.edit("two", "TWO")]
        self.assertTrue(gitwatch.covered(self.edit("one\r\ntwo\r\n", "one\r\nTWO\r\n"), ev))

    def test_write_event(self):
        w = {"tool": "Write", "file": "/x/a.py", "content": "alpha = 1\nbeta = 2\n"}
        self.assertTrue(gitwatch.covered({"tool": "Write", "file": "/x/a.py", "content": "alpha = 1\r\nbeta = 2\r\n"}, [w]))
        self.assertFalse(gitwatch.covered({"tool": "Write", "file": "/x/a.py", "content": "alpha = 1\n"}, [w]))
        self.assertTrue(gitwatch.covered(self.edit("beta = 1", "alpha = 1\nbeta = 2"), [w]))
        self.assertFalse(gitwatch.covered(self.edit("q", "b"), [w]))  # too short to be explained by a Write

    def test_id_match(self):
        self.assertTrue(gitwatch.covered(dict(self.edit("a", "b"), id="k1"), [dict(self.edit("zz", "yy"), id="k1")]))


class WatcherTests(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        os.makedirs(self.data)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q")
        for i in range(3):
            self.w("f%d.py" % i, "a = %d\nb = 2\n" % i)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "i")
        self.ev = os.path.join(self.tmp, "events.jsonl")

    def w(self, rel, text):
        p = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        return p

    def test_records_are_quiet_edits(self):
        w = gitwatch.GitWatcher(self.repo)
        w.poll()
        self.w("f0.py", "a = 9\nb = 2\n")
        self.w("new.py", "x\n")
        recs = w.poll()
        self.assertEqual(len(recs), 2)
        for r in recs:
            self.assertIs(r["quiet"], True)
            self.assertEqual(r["kind"], "edit")

    def test_unchanged_dirty_files_not_reread(self):
        for i in range(3):
            self.w("f%d.py" % i, "a = 1%d\nb = 2\n" % i)
        w = gitwatch.GitWatcher(self.repo)
        w.poll()
        base = w.reads
        self.assertEqual(base, 3)
        time.sleep(3.1)  # leave the "fresh mtime" window
        w.poll()
        w.poll()
        self.assertEqual(w.reads, base)
        self.w("f1.py", "a = 77\nb = 2\n")
        recs = w.poll()
        self.assertEqual(w.reads, base + 1)
        self.assertEqual(len(recs), 1)

    def test_bytes_per_poll_capped(self):
        for i in range(3):
            self.w("f%d.py" % i, "a = 1%d\nb = 2\n" % i)
        with mock.patch.object(gitwatch, "MAX_POLL_BYTES", 1):
            w = gitwatch.GitWatcher(self.repo)
            w.poll()
            self.assertEqual(w.reads, 1)
            # files not baselined yet must not be reported as edits later
            self.w("f2.py", "a = 12\nb = 2\n")
            w.poll()
            w.poll()
            w.poll()
        w2 = w.poll()
        self.assertEqual([r for r in w2 if r["tool"] == "Write"], [])

    def test_git_status_uses_no_optional_locks_and_failure_is_logged(self):
        calls = []
        real = subprocess.run

        def spy(cmd, *a, **k):
            calls.append(list(cmd))
            return real(cmd, *a, **k)
        with mock.patch.object(subprocess, "run", spy):
            gitwatch.GitWatcher(self.repo).poll()
        self.assertIn("--no-optional-locks", calls[0])
        w = gitwatch.GitWatcher(os.path.join(self.tmp, "nowhere"))
        self.assertEqual(w.poll(), [])
        with open(common.hook_errors_path()) as f:
            self.assertIn("git status failed", f.read())

    def test_tracked_build_dir_watched(self):
        os.makedirs(os.path.join(self.repo, "build"))
        self.w("build/gen.py", "a = 1\n")
        git(self.repo, "add", "-f", "build/gen.py")
        git(self.repo, "commit", "-qm", "b")
        w = gitwatch.GitWatcher(self.repo)
        w.poll()
        self.w("build/gen.py", "a = 2\n")
        self.w("build/junk.py", "j = 1\n")
        recs = w.poll()
        self.assertEqual([os.path.basename(r["file"]) for r in recs], ["gen.py"])


class AdapterTests(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        os.makedirs(self.data)
        self.ev = os.path.join(self.tmp, "events.jsonl")
        open(self.ev, "w").close()

    def test_300_pending_read_events_once_per_poll(self):
        a = gitwatch.GitAdapter(self.tmp, events_path=self.ev, interval=3600)
        a.next = time.time() + 3600
        now = time.time()
        a.pending = [(now - 1, {"ts": now, "tool": "Edit", "file": "/f/%d.py" % i, "old": "a%d" % i,
                                "new": "b%d" % i, "agent": "file change"}) for i in range(300)]
        with mock.patch.object(gitwatch, "tail_events", wraps=gitwatch.tail_events) as m, \
                mock.patch.object(common, "read_events") as m2:
            out = a.poll()
        self.assertEqual(len(out), 300)
        self.assertEqual(m.call_count, 1)
        self.assertEqual(m2.call_count, 0)

    def test_no_read_when_nothing_ready(self):
        a = gitwatch.GitAdapter(self.tmp, events_path=self.ev, interval=3600)
        a.next = time.time() + 3600
        a.pending = [(time.time() + 50, {"ts": time.time(), "tool": "Edit", "file": "/f", "old": "a", "new": "b"})]
        with mock.patch.object(gitwatch, "tail_events") as m:
            self.assertEqual(a.poll(), [])
        self.assertEqual(m.call_count, 0)

    def test_tail_events_bounded_and_filtered(self):
        with open(self.ev, "w") as f:
            f.write("not json\n")
            f.write(json.dumps({"ts": 1, "x": 1}) + "\n")
            f.write(json.dumps({"ts": time.time(), "x": 2}) + "\n")
        self.assertEqual([e["x"] for e in gitwatch.tail_events(self.ev, time.time() - 5)], [2])


if __name__ == "__main__":
    unittest.main()
