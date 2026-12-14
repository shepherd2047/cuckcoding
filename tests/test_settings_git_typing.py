import os
import json
import shutil
import subprocess
import unittest

from helpers import Sandbox, LIB


class SettingsTest(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        self.cdir = os.path.join(self.home, ".claude")
        os.makedirs(self.cdir)
        self.sf = os.path.join(self.cdir, "settings.json")
        self.orig = {"theme": "dark", "hooks": {"PostToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}],
            "Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}]}}
        json.dump(self.orig, open(self.sf, "w"))

    def load(self):
        return json.load(open(self.sf))

    def test_merge_idempotent_and_uninstall(self):
        from cuckcoding import settings
        self.assertEqual(settings.install(), "added")
        d = self.load()
        self.assertEqual(d["theme"], "dark")
        self.assertEqual(len(d["hooks"]["PostToolUse"]), 2)
        self.assertIn("Stop", d["hooks"])
        self.assertTrue(os.path.exists(self.sf + ".bak-cuckcoding"))
        self.assertEqual(json.load(open(self.sf + ".bak-cuckcoding")), self.orig)
        self.assertEqual(settings.install(), "already")
        self.assertEqual(settings.install(), "already")
        self.assertEqual(len(self.load()["hooks"]["PostToolUse"]), 2)
        self.assertEqual(settings.uninstall(), "removed")
        self.assertEqual(self.load(), self.orig)

    def test_creates_and_cleans_when_no_hooks(self):
        from cuckcoding import settings
        json.dump({"theme": "dark"}, open(self.sf, "w"))
        settings.install()
        self.assertIn("hooks", self.load())
        settings.uninstall()
        self.assertEqual(self.load(), {"theme": "dark"})

    def test_missing_file_and_invalid_json(self):
        from cuckcoding import settings
        os.remove(self.sf)
        settings.install()
        self.assertEqual(len(self.load()["hooks"]["PostToolUse"]), 1)
        settings.uninstall()
        self.assertFalse(os.path.exists(self.sf))
        open(self.sf, "w").write("{broken")
        with self.assertRaises(ValueError):
            settings.install()
        self.assertEqual(open(self.sf).read(), "{broken")


class GitWatchTest(Sandbox):
    def test_polls_changes(self):
        if not shutil.which("git"):
            self.skipTest("git missing")
        from cuckcoding.gitwatch import GitWatcher
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(repo)
        g = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.email=t@t", "-c", "user.name=t"] + list(a),
                                      check=True, capture_output=True)
        g("init", "-q")
        open(os.path.join(repo, "a.txt"), "w").write("one\ntwo\nthree\n")
        g("add", "."); g("commit", "-qm", "init")
        open(os.path.join(repo, "a.txt"), "w").write("one\ntwo\nthree\nfour\n")  # dirty before start
        w = GitWatcher(repo)
        self.assertEqual(w.poll(), [])
        open(os.path.join(repo, "a.txt"), "w").write("one\nTWO\nthree\nfour\n")
        open(os.path.join(repo, "b.txt"), "w").write("new file\n")
        recs = w.poll()
        kinds = sorted(r["tool"] for r in recs)
        self.assertEqual(kinds, ["Edit", "Write"])
        e = [r for r in recs if r["tool"] == "Edit"][0]
        self.assertIn("TWO", e["new"])
        self.assertIn("two", e["old"])
        self.assertEqual(w.poll(), [])


class TypingTest(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        self.nvim = shutil.which("nvim")
        if not self.nvim:
            self.skipTest("nvim missing")

    def replay(self, ev):
        evf = os.path.join(self.tmp, "events.jsonl")
        dump = os.path.join(self.tmp, "dump.txt")
        with open(evf, "w", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        env = dict(os.environ, CUCKCODING_EVENTS=evf, CUCKCODING_REPLAY="5", CUCKCODING_SPEED="60",
                   CUCKCODING_DUMP=dump, CUCKCODING_DEBUG=os.path.join(self.tmp, "dbg.log"))
        subprocess.run([self.nvim, "--headless", "-n", "-u", os.path.join(LIB, "typing.lua")],
                       env=env, timeout=90, capture_output=True)
        self.assertTrue(os.path.exists(dump), "nvim never dumped; debug: " + (
            open(env["CUCKCODING_DEBUG"]).read() if os.path.exists(env["CUCKCODING_DEBUG"]) else "none"))
        with open(dump, encoding="utf-8", newline="") as f:  # newline="": a stray "\r" must stay visible
            out = f.read()
        self.assertNotIn("\r", out)
        return out

    def test_write_buffer_equals_content(self):
        import time
        text = "def f(x):\n    return x + 1  # héllo\n\nprint(f(2))\n"
        out = self.replay({"ts": time.time(), "agent": "t", "tool": "Write", "file": "/tmp/x.py", "content": text})
        self.assertEqual(out.rstrip("\n"), text.rstrip("\n"))

    def test_edit_buffer_equals_final_file(self):
        import time
        f = os.path.join(self.tmp, "target.py")
        final = "import os\n\ndef g():\n    return 'new value'\n\nprint(g())\n"
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(final)
        out = self.replay({"ts": time.time(), "agent": "t", "tool": "Edit", "file": f,
                           "old": "    return 'old'", "new": "    return 'new value'", "replace_all": False})
        self.assertEqual(out.rstrip("\n"), final.rstrip("\n"))

    def test_crlf_file_has_no_carriage_returns_in_buffer(self):
        import time
        f = os.path.join(self.tmp, "crlf.py")
        final = "import os\n\ndef g():\n    return 'new value'\n\nprint(g())\n"
        with open(f, "w", encoding="utf-8", newline="\r\n") as fh:  # a Windows (CRLF) file on every OS
            fh.write(final)
        out = self.replay({"ts": time.time(), "agent": "t", "tool": "Edit", "file": f,
                           "old": "    return 'old'", "new": "    return 'new value'", "replace_all": False})
        self.assertEqual(out.rstrip("\n"), final.rstrip("\n"))
        out = self.replay({"ts": time.time(), "agent": "t", "tool": "Write", "file": f, "content": final.replace("\n", "\r\n")})
        self.assertEqual(out.rstrip("\n"), final.rstrip("\n"))


if __name__ == "__main__":
    unittest.main()
