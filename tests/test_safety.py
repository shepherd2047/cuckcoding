import os
import sys
import json
import stat
import subprocess
import unittest

from helpers import Sandbox, ROOT, SH, run_hook_command, symlink_or_skip


PKG_MANAGERS = ("brew", "apt-get", "dnf", "pacman", "sudo", "winget")


class SafetyBase(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        self.cdir = os.path.join(self.home, ".claude")
        os.makedirs(self.cdir)
        self.sf = os.path.join(self.cdir, "settings.json")
        # Hermetic about package managers (M-16): stub brew/apt-get/dnf/pacman/sudo/winget first on PATH;
        # each records its call and fails. tearDown fails the test if any was called.
        self.stubdir = os.path.join(self.tmp, "stubs")
        self.stublog = os.path.join(self.tmp, "stub-calls.log")
        os.makedirs(self.stubdir)
        open(self.stublog, "w").close()
        if os.name != "nt":
            for name in PKG_MANAGERS:
                p = os.path.join(self.stubdir, name)
                with open(p, "w") as f:
                    f.write('#!/bin/sh\necho "%s $*" >> "%s"\nexit 1\n' % (name, self.stublog))
                os.chmod(p, 0o755)
        os.environ["PATH"] = self.stubdir + os.pathsep + os.environ.get("PATH", "")
        os.environ["CUCKCODING_HOME"] = self.data
        os.environ["CLAUDE_CONFIG_DIR"] = self.cdir

    def tearDown(self):
        with open(self.stublog) as f:
            calls = f.read()
        Sandbox.tearDown(self)
        self.assertEqual(calls, "", "a package manager was called: " + calls)

    def write(self, text, mode="w"):
        with open(self.sf, mode) as f:
            f.write(text)

    def raw(self):
        with open(self.sf, "rb") as f:
            return f.read()


class SettingsSafety(SafetyBase):
    def test_hook_command_is_failsafe(self):
        from cuckcoding import settings
        c = settings.hook_command()
        self.assertTrue(c.endswith('2>/dev/null || true'), c)
        # app dir gone: the registered command still exits 0 and prints nothing
        r = run_hook_command(c.replace("python3", sys.executable), capture_output=True, input=b"{}", timeout=30)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout + r.stderr, b"")

    def test_stale_path_refreshed(self):
        from cuckcoding import settings
        stale = 'python3 "/old/place/.cuckcoding/app/lib/hook.py"'
        self.write(json.dumps({"hooks": {"PostToolUse": [
            {"matcher": "Write", "hooks": [{"type": "command", "command": stale, "timeout": 5}]}]}}))
        self.assertEqual(settings.install(), "updated")
        d = json.loads(self.raw())
        cmds = [h["command"] for g in d["hooks"]["PostToolUse"] for h in g["hooks"]]
        self.assertEqual(cmds, [settings.hook_command()])
        self.assertEqual(settings.install(), "already")

    def test_is_ours_exact(self):
        from cuckcoding import settings
        self.assertTrue(settings.is_ours(settings.hook_command()))
        self.assertFalse(settings.is_ours('python3 "/x/cuckcoding-notes/hook.py"'))
        self.assertFalse(settings.is_ours("echo cuckcoding hook.py"))
        self.assertFalse(settings.is_ours(None))
        self.write(json.dumps({"hooks": {"PostToolUse": [{"hooks": [
            {"type": "command", "command": 'python3 "/home/u/cuckcoding-fork/lib/hook.py"'}]}]}}))
        before = self.raw()
        from cuckcoding import settings as s
        self.assertEqual(s.uninstall(), "absent")
        self.assertEqual(self.raw(), before)

    def test_style_preserved_roundtrip(self):
        from cuckcoding import settings
        samples = [
            b'{"theme":"dark","env":{"A":"1"}}',
            b'{"theme": "dark"}\n',
            b'{\r\n\t"theme": "dark",\r\n\t"x": 1\r\n}\r\n',
            b'{\n    "theme": "dark"\n}\n',
            b'{\n  "theme": "d\\u00e9"\n}',
        ]
        for s in samples:
            os.makedirs(self.data, exist_ok=True)
            self.write(s, "wb")
            self.assertEqual(settings.install(), "added")
            self.assertNotEqual(self.raw(), s)
            json.loads(self.raw().decode())
            if b"\r\n" in s:
                self.assertNotIn(b"\n", self.raw().replace(b"\r\n", b""))
            self.assertEqual(settings.uninstall(), "removed")
            self.assertEqual(self.raw(), s, s)
            if os.path.exists(settings.BACKUP_SUFFIX):
                os.remove(settings.BACKUP_SUFFIX)

    def test_odd_shapes(self):
        from cuckcoding import settings
        for txt in ("[1, 2]", '"str"', "42", "null"):
            self.write(txt)
            with self.assertRaises(ValueError):
                settings.install()
            self.assertEqual(self.raw().decode(), txt)
            self.assertEqual(settings.uninstall(), "unreadable")
        for obj in ({"hooks": None}, {"hooks": {"PostToolUse": None}},
                    {"hooks": {"PostToolUse": [1, "x", None, {"hooks": None}, {"hooks": [3, {"command": 5}]}]}}):
            self.write(json.dumps(obj))
            self.assertEqual(settings.install(), "added")
            d = json.loads(self.raw())
            self.assertTrue(settings._find(d))
            self.assertEqual(settings.uninstall(), "removed")
        for obj in ({"hooks": [1]}, {"hooks": {"PostToolUse": "x"}}):
            self.write(json.dumps(obj))
            before = self.raw()
            with self.assertRaises(ValueError):
                settings.install()
            self.assertEqual(self.raw(), before)

    def test_symlink_and_mode_kept(self):
        from cuckcoding import settings
        real = os.path.join(self.home, "dotfiles", "settings.json")
        os.makedirs(os.path.dirname(real))
        with open(real, "w") as f:
            f.write('{"theme": "dark"}\n')
        os.chmod(real, 0o640)
        symlink_or_skip(self, real, self.sf)
        settings.install()
        self.assertTrue(os.path.islink(self.sf))
        self.assertTrue(settings._find(json.load(open(real))))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(real).st_mode), 0o640)
        left = [n for n in os.listdir(os.path.dirname(real)) if n.endswith(".tmp")]
        self.assertEqual(left, [])

    def test_concurrent_change_is_reapplied(self):
        from cuckcoding import settings
        self.write('{"theme": "dark"}\n')
        orig = settings._write_atomic
        state = {"n": 0}

        def racing(real, payload, mode):
            tmp = orig(real, payload, mode)
            if state["n"] == 0:  # Claude Code writes the file after we read it
                state["n"] = 1
                with open(real, "w") as f:
                    f.write('{"theme": "dark", "model": "x"}\n')
            return tmp
        settings._write_atomic = racing
        try:
            settings.install()
        finally:
            settings._write_atomic = orig
        d = json.loads(self.raw())
        self.assertEqual(d.get("model"), "x")
        self.assertTrue(settings._find(d))


class PrivacyTests(SafetyBase):
    def test_modes_and_sensitive(self):
        from cuckcoding import common
        for p in (".env", ".env.local", "a/b/server.pem", "k.key", "id_rsa", "id_rsa.pub", "id_ed25519",
                  "x.p12", "credentials.json", "secrets.yaml", "C:\\u\\.env"):
            self.assertTrue(common.is_sensitive(p), p)
        for p in ("main.py", "environment.py", "keys.md", "README.md"):
            self.assertFalse(common.is_sensitive(p), p)
        common.emit([
            {"ts": 1.0, "agent": "main", "tool": "Write", "file": "/p/.env", "content": "SECRET=hunter2\n"},
            {"ts": 1.0, "agent": "main", "tool": "Edit", "file": "/p/x.pem", "old": "AAA", "new": "BBB"},
            {"ts": 1.0, "agent": "main", "tool": "Write", "file": "/p/ok.txt", "content": "fine\n"}])
        ev = self.events()
        self.assertEqual(len(ev), 3)
        blob = open(os.path.join(self.data, "events.jsonl")).read() + self.log()
        for secret in ("hunter2", "AAA", "BBB"):
            self.assertNotIn(secret, blob)
        self.assertIn("(content hidden: sensitive file)", blob)
        self.assertIn("fine", blob)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(self.data).st_mode), 0o700)
            for n in ("events.jsonl", "edits.log"):
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.data, n)).st_mode), 0o600)


class RemovalGuards(SafetyBase):
    def test_uninstall_refuses_foreign_dir(self):
        stuff = os.path.join(self.home, "precious")
        os.makedirs(stuff)
        open(os.path.join(stuff, "keep.txt"), "w").write("x")
        env = dict(os.environ, CUCKCODING_HOME=stuff)
        r = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "lib", "cc.py"), "uninstall"],
                           env=env, capture_output=True, timeout=60)
        self.assertTrue(os.path.exists(os.path.join(stuff, "keep.txt")), r.stdout)
        self.assertIn(b"not removing", r.stdout)

    def test_uninstall_removes_marked_dir(self):
        from cuckcoding import common
        stuff = os.path.join(self.home, "custom-data")
        os.makedirs(stuff)
        common.write_marker(stuff)
        env = dict(os.environ, CUCKCODING_HOME=stuff)
        subprocess.run([sys.executable, "-I", os.path.join(ROOT, "lib", "cc.py"), "uninstall"],
                       env=env, capture_output=True, timeout=60)
        self.assertFalse(os.path.exists(stuff))

    def test_install_sh_guards(self):
        precious = os.path.join(self.home, "precious-app")
        os.makedirs(precious)
        open(os.path.join(precious, "keep.txt"), "w").write("x")
        env = dict(os.environ, CUCKCODING_APP=precious, CUCKCODING_SRC=ROOT, CUCKCODING_BIN_DIR=os.path.join(self.home, "b"))
        r = subprocess.run([SH, os.path.join(ROOT, "install.sh"), "--yes", "--no-deps"], env=env,
                           capture_output=True, timeout=120)
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(os.path.exists(os.path.join(precious, "keep.txt")))

    def test_install_sh_piped_does_not_use_cwd_and_truncation(self):
        # piped through stdin from a dir that looks like a checkout: must not use it as source
        env = dict(os.environ, CUCKCODING_TARBALL_URL="file:///nonexistent.tgz",
                   CUCKCODING_BIN_DIR=os.path.join(self.home, "b"))
        with open(os.path.join(ROOT, "install.sh"), "rb") as f:
            script = f.read()
        r = subprocess.run([SH, "-s", "--", "--no-deps"], input=script, cwd=ROOT, env=env,
                           capture_output=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(b"downloading", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".cuckcoding", "app")))
        # truncated download: never reaches main, installs nothing
        r = subprocess.run([SH, "-s", "--", "--no-deps"], input=script[:len(script) // 2], cwd=ROOT, env=env,
                           capture_output=True, timeout=60)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".cuckcoding", "app")))
        self.assertNotEqual(r.returncode, 0)

    def test_install_sh_refuses_unmarked_dir_named_app(self):
        # L-3: a directory merely named "app" is not ours
        proj = os.path.join(self.home, "project", "app")
        os.makedirs(proj)
        open(os.path.join(proj, "keep.txt"), "w").write("x")
        env = dict(os.environ, CUCKCODING_APP=proj, CUCKCODING_SRC=ROOT, CUCKCODING_BIN_DIR=os.path.join(self.home, "b"))
        r = subprocess.run([SH, os.path.join(ROOT, "install.sh"), "--yes", "--no-deps"], env=env,
                           capture_output=True, timeout=120)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(b"refusing to replace", r.stdout)
        self.assertTrue(os.path.exists(os.path.join(proj, "keep.txt")))

    @unittest.skipIf(os.name == "nt", "needs tar and file:// through curl")
    def test_install_sh_sha256_pin(self):
        import shutil
        if not shutil.which("curl") or not shutil.which("tar"):
            self.skipTest("curl and tar needed")
        tgz = os.path.join(self.home, "src.tgz")
        subprocess.run(["tar", "-czf", tgz, "-C", ROOT, "bin", "lib"], check=True, timeout=60)
        with open(os.path.join(ROOT, "install.sh"), "rb") as f:
            script = f.read()
        env = dict(os.environ, CUCKCODING_TARBALL_URL="file://" + tgz, CUCKCODING_SHA256="0" * 64,
                   CUCKCODING_BIN_DIR=os.path.join(self.home, "b"))
        r = subprocess.run([SH, "-s", "--", "--yes", "--no-deps"], input=script, cwd=self.home, env=env,
                           capture_output=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(b"SHA-256 mismatch", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.data, "app")))

    def test_install_sh_keeps_foreign_binary(self):
        b = os.path.join(self.home, "b")
        os.makedirs(b)
        open(os.path.join(b, "cuckcoding"), "w").write("#!/bin/sh\necho other tool\n")
        env = dict(os.environ, CUCKCODING_SRC=ROOT, CUCKCODING_BIN_DIR=b)
        r = subprocess.run([SH, os.path.join(ROOT, "install.sh"), "--yes", "--no-deps"], env=env,
                           capture_output=True, timeout=120)
        self.assertIn(b"other tool", open(os.path.join(b, "cuckcoding"), "rb").read())
        self.assertIn(b"already exists", r.stdout)


class WatchBounds(Sandbox):
    def test_seen_bounded_in_order(self):
        from cuckcoding import watch
        from collections import OrderedDict
        self.assertIsInstance(watch.load_seen(), OrderedDict)
        os.makedirs(self.data)
        with open(os.path.join(self.data, "seen.ids"), "w") as f:
            f.write("".join("id%d\n" % i for i in range(watch.SEEN_MAX + 10)))
        s = watch.load_seen()
        self.assertEqual(len(s), watch.SEEN_MAX)
        self.assertNotIn("id0", s)
        self.assertIn("id%d" % (watch.SEEN_MAX + 9), s)

    def test_gitwatch_limits(self):
        from cuckcoding import gitwatch
        big = os.path.join(self.home, "big.txt")
        open(big, "w").write("x" * (gitwatch.MAXSIZE + 1))
        self.assertIsNone(gitwatch.read_text(big))
        link = os.path.join(self.home, "ln.txt")
        small = os.path.join(self.home, "small.txt")
        open(small, "w").write("hi")
        a = "".join("line %d\n" % i for i in range(4000))
        b = "".join("other %d\n" % i for i in range(4000))
        recs = gitwatch.diff_recs(a, b, "/p/f", 1.0, "/p")
        self.assertEqual(len(recs), 1)
        symlink_or_skip(self, small, link)  # last: may skip on Windows
        self.assertIsNone(gitwatch.read_text(link))


if __name__ == "__main__":
    unittest.main()
