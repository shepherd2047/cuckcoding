"""common.py shared API: sanitize, locks, secrets, atomic append + rotation, adapters detection, marker guard."""
import os
import sys
import json
import time
import signal
import subprocess
import unittest
from unittest import mock

from helpers import Sandbox, LIB


class SanitizeTest(unittest.TestCase):
    def setUp(self):
        from cuckcoding import common
        self.s = common.sanitize

    def test_controls_become_visible_text(self):
        self.assertEqual(self.s("a\x1b]52;c;QQ==\x07b"), "a\\x1b]52;c;QQ==\\x07b")
        self.assertEqual(self.s("x\x00y\x7fz"), "x\\x00y\\x7fz")
        self.assertEqual(self.s("c1\x85\x9b\x9f"), "c1\\x85\\x9b\\x9f")
        self.assertEqual(self.s("rtl\u202e\u202a\u2066\u2069"), "rtl\\u202e\\u202a\\u2066\\u2069")

    def test_newline_tab_kept_and_crlf_normalized(self):
        self.assertEqual(self.s("a\tb\nc\r\nd"), "a\tb\nc\nd")
        self.assertEqual(self.s("lone\rcr"), "lone\\x0dcr")

    def test_keep_empty_for_one_liners(self):
        self.assertEqual(self.s("a\nb\tc", keep=""), "a\\x0ab\\x09c")

    def test_plain_unicode_untouched_and_none(self):
        self.assertEqual(self.s("héllo ✓ ファイル"), "héllo ✓ ファイル")
        self.assertEqual(self.s(None), "")


class RenderBlockTest(Sandbox):
    def test_edits_log_is_sanitized_for_agent_path_summary_content(self):
        from cuckcoding import common
        evil = "\x1b]52;c;ZXZpbA==\x07"
        os.makedirs(self.data)
        os.environ["CUCKCODING_HOME"] = self.data
        common.emit([
            {"ts": time.time(), "agent": "sub:" + evil, "tool": "Write", "file": "/w/" + evil + ".txt", "cwd": "/w",
             "content": "hi " + evil + "\n"},
            {"ts": time.time(), "agent": "main", "tool": "Edit", "file": "/w/a", "cwd": "/w", "old": "a" + evil, "new": "b\x9b"},
            {"ts": time.time(), "kind": "activity", "quiet": True, "agent": "main", "tool": "Bash" + evil,
             "summary": "echo " + evil, "cwd": "/w"},
            {"ts": time.time(), "agent": "main", "tool": "NotebookEdit", "file": "/w/n.ipynb", "cell_id": evil,
             "new_source": evil},
        ])
        log = self.log()
        for bad in ("\x1b]", "\x07", "\x9b"):
            self.assertNotIn(bad, log)
        self.assertIn("\\x1b]52;c;ZXZpbA==\\x07", log)
        # events.jsonl keeps the raw text (Neovim renders it safely): JSON-escaped, never raw control bytes
        raw = open(os.path.join(self.data, "events.jsonl"), "rb").read()
        self.assertNotIn(b"\x1b", raw)


class SecretsTest(Sandbox):
    def test_names(self):
        from cuckcoding.common import is_sensitive as s
        for n in (".env", ".env.local", "prod.env", ".envrc", ".npmrc", ".netrc", ".pgpass", "x/.pypirc", "main.tfvars",
                  "prod.tfvars.json", "kubeconfig", "kubeconfig-prod", "service-account.json", "service-account-key.json",
                  "my.kdbx", "token", "github_token", ".github_token", "api_key.txt", "id_rsa", "id_ed25519.pub",
                  "server.pem", "k.key", "credentials", "credentials.json", "secrets.yml", "/home/u/.ssh/config",
                  "/home/u/.aws/anything", "/home/u/.kube/config", "C:\\Users\\u\\.npmrc", "refresh_token.json"):
            self.assertTrue(s(n), n)
        for n in ("app.py", "README.md", "environment.ts", "tokenizer.py", "token.py", "api_key_test.js", "envelope.txt",
                  "package.json", "/w/src/main.rs", "kubernetes.yml", ""):
            self.assertFalse(s(n), n)

    def test_content(self):
        from cuckcoding.common import looks_secret as c
        for t in ("-----BEGIN RSA PRIVATE KEY-----\nabc", "-----BEGIN OPENSSH PRIVATE KEY-----", "k=AKIAIOSFODNN7EXAMPLE",
                  "ghp_" + "a" * 36, "github_pat_" + "A" * 30, "xoxb-1234567890-abcdefghij", "sk-ant-api03-" + "x" * 30,
                  "AIza" + "B" * 35, "sk_live_" + "1" * 20, "https://user:hunter22@host/x",
                  "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmno"):
            self.assertTrue(c(t), t)
        for t in ("hello world", "def f(): return 1", "http://example.com/path", "the key is under the mat", ""):
            self.assertFalse(c(t), t)

    def test_redact_by_name_and_by_content(self):
        from cuckcoding import common
        r = common.redact({"tool": "Write", "file": "/w/.npmrc", "content": "//registry:_authToken=abc"})
        self.assertEqual(r["content"], common.HIDDEN)
        r = common.redact({"tool": "Edit", "file": "/w/prod.tfvars", "old": "a", "new": "b"})
        self.assertEqual((r["old"], r["new"]), ("", common.HIDDEN))
        r = common.redact({"tool": "Write", "file": "/w/notes.md", "content": "key AKIAIOSFODNN7EXAMPLE here"})
        self.assertEqual(r["content"], common.HIDDEN_SECRET)
        r = common.redact({"tool": "Edit", "file": "/w/a.py", "old": "x", "new": "t = 'ghp_" + "z" * 36 + "'"})
        self.assertEqual((r["old"], r["new"]), ("x", common.HIDDEN_SECRET))
        ok = {"tool": "Write", "file": "/w/a.py", "content": "print(1)"}
        self.assertEqual(common.redact(ok), ok)

    def test_nothing_secret_reaches_the_files(self):
        from cuckcoding import common
        os.environ["CUCKCODING_HOME"] = self.data
        common.emit([{"ts": 1.0, "agent": "main", "tool": "Write", "file": "/w/.env", "cwd": "/w", "content": "TOKEN=sekret123"},
                     {"ts": 1.0, "agent": "main", "tool": "Write", "file": "/w/a.txt", "cwd": "/w",
                      "content": "-----BEGIN PRIVATE KEY-----\nMIIE"},
                     {"ts": 1.0, "kind": "activity", "agent": "main", "tool": "Bash", "cwd": "/w",
                      "summary": "curl -H 'x' https://u:pw12345@h/ AKIAIOSFODNN7EXAMPLE"}])
        both = open(os.path.join(self.data, "events.jsonl")).read() + self.log()
        for secret in ("sekret123", "MIIE", "pw12345", "AKIAIOSFODNN7EXAMPLE"):
            self.assertNotIn(secret, both)


HOLDER = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
from cuckcoding import common
h = common.try_lock(sys.argv[2])
print("held" if h else "refused", flush=True)
time.sleep(60)
'''


class LockTest(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        os.makedirs(self.data)
        self.p = os.path.join(self.data, "x.lock")
        self.procs = []

    def tearDown(self):
        for pr in self.procs:
            if pr.poll() is None:
                pr.kill()
            pr.wait()
            pr.stdout.close()
        Sandbox.tearDown(self)

    def holder(self):
        pr = subprocess.Popen([sys.executable, "-c", HOLDER, LIB, self.p], stdout=subprocess.PIPE)
        self.procs.append(pr)
        return pr, pr.stdout.readline().decode().strip()

    def test_second_lock_refused_and_release(self):
        from cuckcoding import common
        a = common.try_lock(self.p)
        self.assertIsNotNone(a)
        self.assertIsNone(common.try_lock(self.p))
        self.assertTrue(common.lock_is_held(self.p))
        common.unlock(a)
        self.assertFalse(common.lock_is_held(self.p))
        b = common.try_lock(self.p)
        self.assertIsNotNone(b)
        common.unlock(b)

    def test_file_mode_and_missing_file(self):
        from cuckcoding import common
        self.assertFalse(common.lock_is_held(os.path.join(self.data, "nope.lock")))
        h = common.try_lock(self.p)
        if os.name != "nt":
            self.assertEqual(os.stat(self.p).st_mode & 0o777, 0o600)
        common.unlock(h)

    def test_lock_dies_with_holder_process(self):
        from cuckcoding import common
        pr, said = self.holder()
        self.assertEqual(said, "held")
        self.assertTrue(common.lock_is_held(self.p))
        self.assertIsNone(common.try_lock(self.p))
        pr.kill()  # SIGKILL: no cleanup code runs
        pr.wait()
        self.assertFalse(common.lock_is_held(self.p))
        h = common.try_lock(self.p)
        self.assertIsNotNone(h)
        common.unlock(h)

    def test_lock_not_inherited_by_children(self):
        from cuckcoding import common
        h = common.try_lock(self.p)
        child = subprocess.run([sys.executable, "-c", "import time; time.sleep(0.2)"], timeout=20)
        self.assertEqual(child.returncode, 0)
        common.unlock(h)
        # a child that outlives the lock holder must not keep the lock alive
        h = common.try_lock(self.p)
        pr = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.procs.append(type("P", (), {"poll": pr.poll, "kill": pr.kill, "wait": pr.wait,
                                         "stdout": open(os.devnull)})())
        common.unlock(h)
        self.assertFalse(common.lock_is_held(self.p))

    def test_pid_helpers(self):
        from cuckcoding import common
        h = common.try_lock(self.p)
        common.write_lock_pid(h)
        self.assertEqual(common.read_lock_pid(self.p), os.getpid())
        common.unlock(h)

    def test_paths(self):
        from cuckcoding import common
        self.assertTrue(common.watcher_lock_path().endswith("watcher.lock"))
        self.assertTrue(common.lock_path().endswith("viewer.lock"))


class AppendTest(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        os.environ["CUCKCODING_HOME"] = self.data
        os.makedirs(self.data)

    def test_rotation_moves_to_dot1_under_lock(self):
        from cuckcoding import common
        p = os.path.join(self.data, "events.jsonl")
        common.append(p, "x" * 200 + "\n", limit=1000)
        self.assertFalse(os.path.exists(p + ".1"))
        with open(p, "a") as f:
            f.write("y" * 2000 + "\n")
        common.append(p, "new\n", limit=1000)
        self.assertEqual(open(p).read(), "new\n")
        self.assertEqual(len(open(p + ".1").read()), 200 + 1 + 2000 + 1)

    def test_rotation_skipped_while_another_process_rotates(self):
        from cuckcoding import common
        p = os.path.join(self.data, "edits.log")
        with open(p, "w") as f:
            f.write("z" * 2000)
        h = common.try_lock(p + ".rotate.lock")
        common.append(p, "more\n", limit=1000)
        self.assertFalse(os.path.exists(p + ".1"))  # the other rotator owns it; we just append
        common.unlock(h)
        common.append(p, "more\n", limit=1000)
        self.assertTrue(os.path.exists(p + ".1"))

    def test_failed_rotation_is_logged_once_and_append_still_works(self):
        from cuckcoding import common
        p = os.path.join(self.data, "edits.log")
        with open(p, "w") as f:
            f.write("z" * 2000)
        common._rotate_logged.discard(p)
        with mock.patch("os.replace", side_effect=PermissionError("in use")):
            common.append(p, "a\n", limit=1000)
            common.append(p, "b\n", limit=1000)
        self.assertTrue(open(p).read().endswith("a\nb\n"))
        log = open(os.path.join(self.data, "rotate-errors.log")).read()
        self.assertEqual(log.count("cannot rotate"), 1)
        self.assertIn("in use", log)

    def test_claims_are_bounded(self):
        from cuckcoding import common
        for i in range(30):
            common.claim("k%d" % i)
        old = time.time() - 5 * 3600
        for n in os.listdir(common.claims_dir())[:10]:
            os.utime(os.path.join(common.claims_dir(), n), (old, old))
        with mock.patch.object(common, "CLAIMS_MAX", 12):
            common.prune_claims()
        self.assertEqual(len(os.listdir(common.claims_dir())), 12)


class DetectTest(Sandbox):
    def test_codex_installed_later_is_picked_up_L2(self):
        from cuckcoding import common
        os.makedirs(os.path.join(self.home, ".claude"))
        os.makedirs(self.data)
        with open(os.path.join(self.data, "adapters"), "w") as f:
            f.write("claude\n")
        self.assertEqual(common.enabled_adapters(), ["claude"])
        os.makedirs(os.path.join(self.home, ".codex"))
        self.assertEqual(common.enabled_adapters(), ["claude", "codex"])

    def test_env_override_wins(self):
        from cuckcoding import common
        os.environ["CUCKCODING_ADAPTERS"] = "codex"
        self.assertEqual(common.enabled_adapters(), ["codex"])

    def test_safe_to_remove_needs_marker_L3(self):
        from cuckcoding import common
        app = os.path.join(self.tmp, "myproject", "app")
        os.makedirs(app)
        self.assertFalse(common.safe_to_remove(app))
        common.write_marker(app)
        self.assertTrue(common.safe_to_remove(app))
        self.assertFalse(common.safe_to_remove(self.home))
        self.assertFalse(common.safe_to_remove(os.path.dirname(self.home) or "/"))


if __name__ == "__main__":
    unittest.main()
