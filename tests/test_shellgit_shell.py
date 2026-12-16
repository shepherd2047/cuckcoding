import os
import time
import json
import threading
import subprocess
import unittest
from unittest import mock

from helpers import Sandbox, symlink_or_skip

from cuckcoding import shellwatch, gitwatch, common  # noqa: E402


def git(cwd, *a):
    subprocess.run(["git", "-C", cwd, "-c", "user.email=t@t", "-c", "user.name=t"] + list(a),
                   check=True, capture_output=True)


class Base(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        os.makedirs(self.data)
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(self.proj)
        self.n = 0

    def w(self, rel, text, mode="w"):
        p = os.path.join(self.proj, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, mode) as f:
            f.write(text)
        return p

    def make_git(self, files=None):
        git(self.proj, "init", "-q")
        for rel, text in (files or {"a.txt": "one\ntwo\nthree\n"}).items():
            self.w(rel, text)
        git(self.proj, "add", ".")
        git(self.proj, "commit", "-qm", "init")

    def cmd(self, fn, cwd=None, event_post="PostToolUse"):
        """pre hook, then `fn()` (the "command"), then post hook, all in-process."""
        self.n += 1
        d = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "t%d" % self.n,
             "cwd": cwd or self.proj, "session_id": "s"}
        shellwatch.handle(d)
        fn()
        shellwatch.handle(dict(d, hook_event_name=event_post))

    def errlog(self):
        p = common.hook_errors_path()
        return open(p).read() if os.path.exists(p) else ""


class BurstTests(Base):
    def test_clone_like_burst_is_one_quiet_summary(self):
        self.make_git()

        def fn():
            for i in range(150):
                self.w("vendor/pkg%d/f%d.py" % (i % 10, i), "x = %d\n" % i)
        self.cmd(fn)
        ev = self.events()
        self.assertEqual([e for e in ev if e.get("tool") == "Write"], [])
        acts = [e for e in ev if e.get("kind") == "activity"]
        self.assertEqual(len(acts), 1, ev)
        self.assertTrue(acts[0]["quiet"])
        self.assertEqual(acts[0]["tool"], "Bash")
        self.assertIn("created 150 files under vendor/ (not replayed)", acts[0]["summary"])
        self.assertNotIn("\n", acts[0]["summary"])

    def test_two_files_in_new_dirs_is_bulk_single_new_file_is_write(self):
        self.make_git()
        self.cmd(lambda: self.w("newdir/only.txt", "hi\n"))
        self.assertEqual([(e["tool"], e["quiet"]) for e in self.edits()], [("Write", True)])
        self.cmd(lambda: (self.w("d2/a.txt", "1\n"), self.w("d2/b.txt", "2\n")))
        self.assertEqual(len(self.edits()), 1)  # no new Write
        self.assertEqual(len([e for e in self.events() if e["kind"] == "activity"]), 1)

    def test_in_place_edit_is_one_quiet_edit(self):
        self.make_git()
        self.cmd(lambda: self.w("a.txt", "one\nTWO\nthree\n"))
        ev = self.edits()
        self.assertEqual(len(ev), 1)
        self.assertTrue(ev[0]["quiet"])
        self.assertEqual(ev[0]["tool"], "Edit")
        self.assertIn("two", ev[0]["old"])
        self.assertIn("TWO", ev[0]["new"])

    def test_redirect_creating_small_file_is_one_edit(self):
        self.make_git()
        self.cmd(lambda: self.w("small.txt", "x\n"))
        ev = self.edits()
        self.assertEqual([(e["tool"], e["quiet"], e["content"]) for e in ev], [("Write", True, "x\n")])

    def test_unicode_and_space_names(self):
        self.make_git({"dir x/héllo wörld.txt": "a\nb\n"})
        self.cmd(lambda: self.w("dir x/héllo wörld.txt", "a\nB\n"))
        ev = self.edits()
        self.assertEqual(len(ev), 1, ev)
        self.assertTrue(ev[0]["file"].endswith("héllo wörld.txt"))
        self.cmd(lambda: self.w("ünï cödé.txt", "new\n"))
        self.assertEqual(len(self.edits()), 2)

    def test_binary_and_huge_files_skipped_without_crash(self):
        self.make_git()

        def fn():
            self.w("b.bin", b"\0\1\2\3", "wb")
            self.w("huge.txt", "y" * (gitwatch.MAXSIZE + 10))
            self.w("a.txt", "one\ntwo\nthree\nfour\n")
        self.cmd(fn)
        self.assertEqual([os.path.basename(e["file"]) for e in self.edits()], ["a.txt"])

    def test_symlink_not_followed_out_of_tree(self):
        outside = os.path.join(self.tmp, "outside.txt")
        with open(outside, "w") as f:
            f.write("secret\n")
        self.make_git()
        symlink_or_skip(self, outside, os.path.join(self.proj, "link.txt"))

        def fn():
            with open(outside, "w") as f:
                f.write("changed\n")
        self.cmd(fn)
        self.assertEqual(self.edits(), [])

    def test_non_git_cwd(self):
        self.w("n.txt", "alpha\nbeta\n")
        self.cmd(lambda: self.w("n.txt", "alpha\nbeta\ngamma\n"))
        ev = self.edits()
        self.assertEqual(len(ev), 1)
        self.assertIn("gamma", ev[0]["new"])

    def test_home_dir_not_walked(self):
        with open(os.path.join(self.home, "f.txt"), "w") as f:
            f.write("a\n")
        self.cmd(lambda: self.w("zzz", ""), cwd=self.home)
        self.assertIn("too broad", self.errlog())
        self.assertEqual(os.listdir(os.path.join(self.data, "shellsnap")) if os.path.isdir(os.path.join(self.data, "shellsnap")) else [], [])

    def test_failure_event_consumes_snapshot(self):
        self.make_git()
        self.cmd(lambda: self.w("a.txt", "one\ntwo\nthree\nfour\n"), event_post="PostToolUseFailure")
        self.assertEqual(len(self.edits()), 1)
        self.assertEqual(os.listdir(os.path.join(self.data, "shellsnap")), [])

    def test_stale_snapshot_aged_out(self):
        self.make_git()
        d = {"hook_event_name": "PreToolUse", "tool_use_id": "old", "cwd": self.proj}
        shellwatch.handle(d)
        sp = os.path.join(self.data, "shellsnap", "old.json")
        self.assertTrue(os.path.exists(sp))
        os.utime(sp, (time.time() - 7200,) * 2)
        shellwatch.handle(dict(d, tool_use_id="new"))
        self.assertFalse(os.path.exists(sp))


class GitOpsTests(Base):
    def test_git_add_and_checkout_inside_call(self):
        self.make_git()

        def fn():
            self.w("a.txt", "one\nTWO\nthree\n")
            git(self.proj, "add", "a.txt")
        self.cmd(fn)
        ev = self.edits()
        self.assertEqual(len(ev), 1, ev)
        self.assertIn("two", ev[0]["old"])
        self.assertIn("TWO", ev[0]["new"])

        def fn2():
            self.w("a.txt", "one\nTWO\nTHREE\n")
            git(self.proj, "commit", "-qam", "c")
        self.cmd(fn2)
        ev = self.edits()
        self.assertEqual(len(ev), 2, ev)
        self.assertIn("three", ev[1]["old"])
        self.assertIn("THREE", ev[1]["new"])

        def fn3():  # checkout back to an old version inside the call
            git(self.proj, "checkout", "-q", "HEAD~1", "--", "a.txt")
        self.cmd(fn3)
        ev = self.edits()
        self.assertEqual(len(ev), 3)
        self.assertIn("THREE", ev[2]["old"])

    def test_commit_a_and_stash_pop(self):
        self.make_git()

        def fn():
            self.w("a.txt", "one\ntwo\nthree\nfour\n")
            git(self.proj, "stash", "-q")
            git(self.proj, "stash", "pop", "-q")
        self.cmd(fn)
        self.assertEqual(len(self.edits()), 1)

    def test_budget_exhausted_no_silent_wrong_diff(self):
        self.make_git()
        self.w("a.txt", "one\ntwo\nthree\nUNCOMMITTED\n")  # dirty before the call
        with mock.patch.object(shellwatch, "PRE_BUDGET", 0):
            self.cmd(lambda: self.w("a.txt", "one\ntwo\nthree\nUNCOMMITTED\nagent\n"))
        # no diff against the index (which would show UNCOMMITTED as the agent's edit)
        for e in self.edits():
            self.assertNotIn("UNCOMMITTED", e.get("new", "") + e.get("old", ""))
        self.assertEqual(self.edits(), [])
        self.assertIn("before-text unknown", self.errlog())

    def test_dirty_file_diff_base_is_pre_state(self):
        self.make_git()
        self.w("a.txt", "one\ntwo\nthree\nUNCOMMITTED\n")
        self.cmd(lambda: self.w("a.txt", "one\ntwo\nthree\nUNCOMMITTED\nagent\n"))
        ev = self.edits()
        self.assertEqual(len(ev), 1)
        self.assertIn("agent", ev[0]["new"])
        self.assertNotIn("UNCOMMITTED\nagent", ev[0]["old"])

    def test_tracked_build_dir_is_shown_untracked_is_not(self):
        self.make_git({"build/gen.py": "a = 1\n", "src/x.py": "x\n"})
        self.cmd(lambda: (self.w("build/gen.py", "a = 2\n"), self.w("build/out.o.txt", "junk\n")))
        self.assertEqual([os.path.basename(e["file"]) for e in self.edits()], ["gen.py"])

    def test_ignored_dirs_list(self):
        for n in ("DerivedData", ".build", ".dd", "Pods", ".gradle", "Carthage", "target", ".venv", "__pycache__",
                  ".next", ".cache", "node_modules"):
            self.assertIn(n, gitwatch.IGNORE_DIRS)
            self.assertTrue(gitwatch.ignored(n + "/x.txt", self.proj), n)
            self.assertFalse(gitwatch.ignored(n + "/x.txt", self.proj, tracked={n + "/x.txt"}), n)

    def test_max_changed_sorted_and_logged(self):
        self.make_git({"f%02d.txt" % i: "a\n" for i in range(8)})
        with mock.patch.object(shellwatch, "MAX_CHANGED", 3):
            self.cmd(lambda: [self.w("f%02d.txt" % i, "b\n") for i in range(8)])
        self.assertEqual([os.path.basename(e["file"]) for e in self.edits()], ["f00.txt", "f01.txt", "f02.txt"])
        self.assertIn("only the first 3", self.errlog())
        acts = [e for e in self.events() if e["kind"] == "activity"]
        self.assertEqual(len(acts), 1)

    def test_same_size_rewrite_with_coarse_mtime(self):
        self.make_git()
        p = os.path.join(self.proj, "a.txt")
        st = os.stat(p)

        def fn():
            self.w("a.txt", "one\nTWO\nthree\n")  # same size
            os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.cmd(fn)
        self.assertEqual(len(self.edits()), 1)


class BlobTests(Base):
    def test_concurrent_pre_hooks_same_dirty_file(self):
        self.make_git()
        self.w("a.txt", "one\ndirty\n")
        errs = []

        def run(i):
            try:
                shellwatch.pre({"tool_use_id": "c%d" % i, "cwd": self.proj})
            except BaseException as e:  # pre() itself must not raise either
                errs.append(e)
        ths = [threading.Thread(target=run, args=(i,)) for i in range(6)]
        [t.start() for t in ths]
        [t.join(30) for t in ths]
        self.assertEqual(errs, [])
        names = os.listdir(os.path.join(self.data, "shellsnap"))
        self.assertEqual(sorted(names), sorted("c%d.json" % i for i in range(6)))
        self.assertFalse([n for n in os.listdir(os.path.join(self.data, "shellcache")) if n.endswith(".tmp")])

    def test_store_blob_file_exists_is_success(self):
        h = shellwatch._store_blob(b"abc\n")
        real = os.replace

        def boom(a, b):
            raise FileExistsError()
        with mock.patch.object(os, "replace", boom):
            self.assertEqual(shellwatch._store_blob(b"abc\n"), h)  # reuse
            os.remove(shellwatch._blob(h))
            self.assertEqual(shellwatch._store_blob(b"abc\n"), h)  # race lost: still success
        self.assertIsNotNone(real)

    def test_truncated_blob_not_trusted(self):
        self.make_git()
        self.w("a.txt", "one\ntwo\nthree\nDIRTY LINE\n")
        d = {"hook_event_name": "PreToolUse", "tool_use_id": "tr", "cwd": self.proj}
        shellwatch.handle(d)
        cache = os.path.join(self.data, "shellcache")
        for n in os.listdir(cache):
            with open(os.path.join(cache, n), "r+b") as f:
                f.truncate(5)
        self.w("a.txt", "one\ntwo\nthree\nDIRTY LINE\nmore\n")
        shellwatch.handle(dict(d, hook_event_name="PostToolUse"))
        self.assertEqual(self.edits(), [])
        self.assertIn("corrupt", self.errlog())

    def test_truncated_blob_not_reused_by_pre(self):
        h = shellwatch._store_blob(b"hello world\n")
        with open(shellwatch._blob(h), "r+b") as f:
            f.truncate(3)
        self.assertEqual(shellwatch._store_blob(b"hello world\n"), h)
        self.assertEqual(os.path.getsize(shellwatch._blob(h)), 12)

    def test_prune_by_age_and_size(self):
        old = shellwatch._store_blob(b"old blob\n")
        new = shellwatch._store_blob(b"new blob\n")
        t = time.time() - 3 * 86400
        os.utime(shellwatch._blob(old), (t, t))
        shellwatch._prune_cache()
        self.assertFalse(os.path.exists(shellwatch._blob(old)))
        self.assertTrue(os.path.exists(shellwatch._blob(new)))
        with mock.patch.object(shellwatch, "CACHE_MAX", 3):
            shellwatch._prune_cache()
        self.assertFalse(os.path.exists(shellwatch._blob(new)))

    def test_prune_is_rate_limited_when_not_forced(self):
        shellwatch._store_blob(b"x\n")
        shellwatch._prune_cache()
        old = shellwatch._store_blob(b"old2\n")
        t = time.time() - 3 * 86400
        os.utime(shellwatch._blob(old), (t, t))
        shellwatch._prune_cache(force=False)
        self.assertTrue(os.path.exists(shellwatch._blob(old)))

    def test_sensitive_never_stored(self):
        self.make_git({".env": "TOKEN=abc\n", "cfg.txt": "a\n"})
        self.w(".env", "TOKEN=zzz-hunter2\n")
        self.w("cfg.txt", "key = AKIAABCDEFGHIJKLMNOP\n")
        self.w("pk.txt", "-----BEGIN RSA PRIVATE KEY-----\nabc\n")
        shellwatch.pre({"tool_use_id": "s", "cwd": self.proj})
        cache = os.path.join(self.data, "shellcache")
        blobs = os.listdir(cache) if os.path.isdir(cache) else []
        for n in blobs:
            data = open(os.path.join(cache, n), "rb").read()
            self.assertNotIn(b"hunter2", data)
            self.assertNotIn(b"AKIA", data)
            self.assertNotIn(b"PRIVATE", data)

    def test_sensitive_edit_is_hidden_and_quiet(self):
        self.make_git({"cfg.txt": "a\n"})
        self.w("cfg.txt", "key = AKIAABCDEFGHIJKLMNOP\n")
        self.cmd(lambda: self.w("cfg.txt", "key = AKIAABCDEFGHIJKLMNOQ\nmore\n"))
        raw = open(os.path.join(self.data, "events.jsonl")).read()
        self.assertNotIn("AKIA", raw)


if __name__ == "__main__":
    unittest.main()
