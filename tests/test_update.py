import io
import os
import sys
import json
import shutil
import hashlib
import tarfile
import unittest
import subprocess

from helpers import Sandbox, ROOT

PKG_MANAGERS = ("brew", "apt-get", "dnf", "pacman", "sudo", "winget")
TOP = "cuckcoding-main"


def tree_digest(path):
    h = hashlib.sha256()
    for d, dirs, files in os.walk(path):
        dirs[:] = sorted(x for x in dirs if x != "__pycache__")
        for n in sorted(files):
            if n.endswith(".pyc"):
                continue
            p = os.path.join(d, n)
            h.update(os.path.relpath(p, path).encode() + b"\0")
            with open(p, "rb") as f:
                h.update(f.read())
    return h.hexdigest()


@unittest.skipIf(os.name == "nt", "POSIX installer path (install.sh); the Windows path is not covered here")
class UpdateTests(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        self.cdir = os.path.join(self.home, ".claude")
        os.makedirs(self.cdir)
        self.sf = os.path.join(self.cdir, "settings.json")
        self.stubdir = os.path.join(self.tmp, "stubs")
        self.stublog = os.path.join(self.tmp, "stub-calls.log")
        os.makedirs(self.stubdir)
        open(self.stublog, "w").close()
        for name in PKG_MANAGERS:
            p = os.path.join(self.stubdir, name)
            with open(p, "w") as f:
                f.write('#!/bin/sh\necho "%s $*" >> "%s"\nexit 1\n' % (name, self.stublog))
            os.chmod(p, 0o755)
        self.scratch = os.path.join(self.tmp, "scratch")  # TMPDIR of the child: nothing may be left in it
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.scratch)
        os.makedirs(self.work)
        self.bindir = os.path.join(self.home, ".local", "bin")
        self.app = os.path.join(self.data, "app")
        self.env = dict(os.environ, PATH=self.stubdir + os.pathsep + os.environ.get("PATH", ""),
                        CUCKCODING_HOME=self.data, CLAUDE_CONFIG_DIR=self.cdir, CUCKCODING_CLAUDE_DIR=self.cdir,
                        CUCKCODING_BIN_DIR=self.bindir, TMPDIR=self.scratch)
        self.install_current()

    def tearDown(self):
        with open(self.stublog) as f:
            calls = f.read()
        left = [n for n in os.listdir(self.scratch) if n.startswith("cuckcoding-update")]
        Sandbox.tearDown(self)
        self.assertEqual(calls, "", "a package manager was called: " + calls)
        self.assertEqual(left, [], "update left temp files behind")

    # ---- helpers -------------------------------------------------------------------------
    def install_current(self):
        """Put the repo's current files in the temp app dir the way the installer would (fast: no setup, no doctor)."""
        os.makedirs(self.app)
        for d in ("bin", "lib"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(self.app, d), ignore=shutil.ignore_patterns("__pycache__"))
        with open(os.path.join(self.app, ".cuckcoding-marker"), "w") as f:
            f.write("cuckcoding owns this directory\n")

    def copy_tree(self, name):
        dst = os.path.join(self.work, name, TOP)
        os.makedirs(dst)
        for d in ("bin", "lib"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(dst, d), ignore=shutil.ignore_patterns("__pycache__"))
        for f in ("install.sh", "install.ps1"):
            shutil.copy(os.path.join(ROOT, f), dst)
        return dst

    def tar(self, tree, name, extra=()):
        out = os.path.join(self.work, name + ".tgz")
        with tarfile.open(out, "w:gz") as tf:
            tf.add(tree, arcname=TOP)
            for info, data in extra:
                tf.addfile(info, io.BytesIO(data) if data is not None else None)
        return out

    def tarball(self, name, version=None, extra_file=None):
        tree = self.copy_tree(name)
        if version:
            p = os.path.join(tree, "lib", "cuckcoding", "__init__.py")
            with open(p) as f:
                s = f.read()
            with open(p, "w") as f:
                f.write(s.replace('"0.1.0"', '"%s"' % version) if '"0.1.0"' in s else s + '\n__version__ = "%s"\n' % version)
        if extra_file:
            with open(os.path.join(tree, "lib", extra_file), "w") as f:
                f.write("# differs\n")
        return self.tar(tree, name)

    def cc(self, *args, url=None, **envx):
        env = dict(self.env, **envx)
        if url:
            env["CUCKCODING_TARBALL_URL"] = "file://" + url
        return subprocess.run([sys.executable, "-I", os.path.join(self.app, "lib", "cc.py")] + list(args),
                              env=env, capture_output=True, timeout=100, stdin=subprocess.DEVNULL)

    def installed_version(self):
        r = subprocess.run([sys.executable, "-I", os.path.join(self.app, "lib", "cc.py"), "version"],
                           env=self.env, capture_output=True, timeout=30)
        return r.stdout.decode().strip()

    def out(self, r):
        return r.stdout.decode("utf-8", "replace")

    def err(self, r):
        return r.stderr.decode("utf-8", "replace")

    # ---- tests ---------------------------------------------------------------------------
    def test_update_installs_and_doctor_passes(self):
        with open(self.sf, "w") as f:
            f.write("{}\n")
        url = self.tarball("new", version="9.9.9")
        r = self.cc("update", url=url)
        self.assertEqual(r.returncode, 0, self.out(r) + self.err(r))
        self.assertEqual(self.installed_version(), "9.9.9")
        self.assertIn("updated 0.1.0 -> 9.9.9", self.out(r))
        self.assertIn("press q", self.out(r))
        self.assertIn("restart", self.out(r))
        self.assertTrue(os.path.exists(os.path.join(self.app, ".cuckcoding-marker")))
        d = self.cc("doctor")
        self.assertEqual(d.returncode, 0, self.out(d))
        self.assertIn("doctor: all good", self.out(d))
        self.assertTrue(os.path.islink(os.path.join(self.bindir, "cuckcoding")))

    def test_check_reports_and_does_not_modify(self):
        before = tree_digest(self.app)
        same = self.tarball("same")
        r = self.cc("update", "--check", url=same)
        self.assertEqual(r.returncode, 0, self.err(r))
        self.assertIn("up to date", self.out(r))
        newer = self.tarball("newer", version="9.9.9")
        r = self.cc("update", "--check", url=newer)
        self.assertEqual(r.returncode, 0, self.err(r))
        self.assertIn("update available", self.out(r))
        self.assertIn("0.1.0 -> 9.9.9", self.out(r))
        # same version number, different files
        diff = self.tarball("diff", extra_file="extra_module.py")
        r = self.cc("update", "--check", url=diff)
        self.assertIn("update available", self.out(r))
        self.assertIn("same version", self.out(r))
        self.assertEqual(tree_digest(self.app), before)
        self.assertFalse(os.path.exists(self.sf))
        # after updating to the differing build, --check against it says up to date
        r = self.cc("update", url=diff)
        self.assertEqual(r.returncode, 0, self.out(r) + self.err(r))
        self.assertIn("reinstalled", self.out(r))
        self.assertTrue(os.path.exists(os.path.join(self.app, "lib", "extra_module.py")))
        r = self.cc("update", "--check", url=diff)
        self.assertIn("up to date", self.out(r))
        r = self.cc("update", "--check", url=same)
        self.assertIn("update available", self.out(r))

    def test_sha256_mismatch_aborts(self):
        url = self.tarball("new", version="9.9.9")
        before = tree_digest(self.app)
        r = self.cc("update", url=url, CUCKCODING_SHA256="0" * 64)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("SHA-256 mismatch", self.err(r))
        self.assertEqual(len(self.err(r).strip().splitlines()), 1, self.err(r))
        self.assertEqual(tree_digest(self.app), before)
        # the right hash installs
        with open(url, "rb") as f:
            good = hashlib.sha256(f.read()).hexdigest()
        r = self.cc("update", url=url, CUCKCODING_SHA256=good.upper())
        self.assertEqual(r.returncode, 0, self.out(r) + self.err(r))
        self.assertEqual(self.installed_version(), "9.9.9")

    def test_unsafe_members_rejected(self):
        before = tree_digest(self.app)
        evil = os.path.join(self.tmp, "evil.txt")
        cases = []
        tree = self.copy_tree("t1")
        ti = tarfile.TarInfo(TOP + "/../../evil.txt")
        ti.size = 4
        cases.append(("dotdot", self.tar(tree, "dotdot", [(ti, b"evil")])))
        ti = tarfile.TarInfo("/etc/cuckcoding-evil")
        ti.size = 4
        cases.append(("absolute", self.tar(self.copy_tree("t2"), "absolute", [(ti, b"evil")])))
        ti = tarfile.TarInfo(TOP + "/lib/link")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "../../../.."
        cases.append(("symlink", self.tar(self.copy_tree("t3"), "symlink", [(ti, None)])))
        ti = tarfile.TarInfo(TOP + "/lib/hard")
        ti.type = tarfile.LNKTYPE
        ti.linkname = TOP + "/install.sh"
        cases.append(("hardlink", self.tar(self.copy_tree("t4"), "hardlink", [(ti, None)])))
        for name, path in cases:
            r = self.cc("update", url=path)
            self.assertNotEqual(r.returncode, 0, name)
            self.assertEqual(len(self.err(r).strip().splitlines()), 1, name + ": " + self.err(r))
            self.assertIn("update failed", self.err(r), name)
            self.assertEqual(tree_digest(self.app), before, name)
            self.assertFalse(os.path.exists(evil), name)
            self.assertFalse(os.path.exists("/etc/cuckcoding-evil"), name)

    def test_not_a_cuckcoding_archive(self):
        junk = os.path.join(self.work, "junk.tgz")
        with tarfile.open(junk, "w:gz") as tf:
            ti = tarfile.TarInfo(TOP + "/readme.txt")
            ti.size = 2
            tf.addfile(ti, io.BytesIO(b"hi"))
        before = tree_digest(self.app)
        r = self.cc("update", url=junk)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not a cuckcoding source tree", self.err(r))
        self.assertEqual(tree_digest(self.app), before)
        text = os.path.join(self.work, "plain.txt")
        with open(text, "w") as f:
            f.write("not an archive")
        r = self.cc("update", url=text)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(self.err(r).strip().splitlines()), 1, self.err(r))

    def test_unreachable_url(self):
        before = tree_digest(self.app)
        r = self.cc("update", url=os.path.join(self.work, "missing.tgz"))
        self.assertNotEqual(r.returncode, 0)
        lines = self.err(r).strip().splitlines()
        self.assertEqual(len(lines), 1, self.err(r))
        self.assertTrue(lines[0].startswith("cuckcoding: update failed: could not download"), lines[0])
        self.assertEqual(tree_digest(self.app), before)
        r = self.cc("update", CUCKCODING_TARBALL_URL="http://127.0.0.1:9/x.tgz")  # nothing listens on the discard port
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(self.err(r).strip().splitlines()), 1, self.err(r))
        r = self.cc("update", CUCKCODING_TARBALL_URL="ftp://example.invalid/x.tgz")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("unsupported download URL", self.err(r))

    def test_unrelated_hook_survives(self):
        mine = {"theme": "dark", "hooks": {"PostToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}]}}
        with open(self.sf, "w") as f:
            json.dump(mine, f)
        url = self.tarball("new", version="9.9.9")
        for _ in range(2):  # and a second run changes nothing
            r = self.cc("update", url=url)
            self.assertEqual(r.returncode, 0, self.out(r) + self.err(r))
            with open(self.sf) as f:
                d = json.load(f)
            self.assertEqual(d["theme"], "dark")
            cmds = [h["command"] for g in d["hooks"]["PostToolUse"] for h in g["hooks"]]
            self.assertIn("echo mine", cmds)
            self.assertEqual(len([c for c in cmds if "hook.py" in c]), 1, cmds)
        self.assertTrue(os.path.exists(self.sf + ".bak-cuckcoding") or os.path.exists(os.path.join(self.cdir, "settings.json.bak-cuckcoding")))

    def test_ref_and_usage(self):
        from cuckcoding import update
        self.assertIn("/archive/v1.2.tar.gz", update.tarball_url("v1.2"))
        r = self.cc("update", "--bogus")
        self.assertEqual(r.returncode, 2)
        r = self.cc("--help")
        self.assertIn("update [--check] [--ref REF]", self.out(r))
        r = self.cc("update", "--ref", "--check")  # a ref may not look like a flag
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
