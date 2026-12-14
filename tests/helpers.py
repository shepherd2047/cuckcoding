import os
import sys
import json
import shutil
import tempfile
import unittest
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(ROOT, "lib")
sys.path.insert(0, LIB)


def _git_tool(name):
    """Git for Windows' bin\\<name>.exe: a bare "bash" may be WSL's System32\\bash.exe, and "sh" is not
    on PATH outside Git Bash (e.g. when windows_test.ps1 runs the tests from PowerShell)."""
    g = shutil.which("git")
    if g:
        root = os.path.dirname(os.path.dirname(g))  # ...\Git from cmd\git.exe, or ...\Git\mingw64
        for c in (os.path.join(root, "bin", name + ".exe"), os.path.join(root, "..", "bin", name + ".exe")):
            if os.path.exists(c):
                return c
    return shutil.which(name) or name


SH = _git_tool("sh") if os.name == "nt" else "sh"


def run_hook_command(cmd, **kw):
    """Run a registered hook command the way Claude Code does: sh, or Git Bash on Windows (not cmd.exe,
    which reads `2>/dev/null` as a path: "The system cannot find the path specified.")."""
    if os.name == "nt":
        return subprocess.run([_git_tool("bash"), "-c", cmd], **kw)
    return subprocess.run(cmd, shell=True, **kw)


def symlink_or_skip(test, src, dst):
    """os.symlink, or skip on Windows without the symlink privilege (Developer Mode off)."""
    try:
        os.symlink(src, dst)
    except OSError as e:
        if os.name == "nt":
            test.skipTest("symlinks need Developer Mode / admin on Windows: %s" % e)
        raise


class Sandbox(unittest.TestCase):
    """Every test gets a throwaway HOME; env vars are scrubbed so nothing real is touched."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cuckcoding-test-")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.saved = dict(os.environ)
        for k in list(os.environ):
            if k.startswith("CUCKCODING_"):
                del os.environ[k]
        os.environ["HOME"] = self.home
        os.environ["USERPROFILE"] = self.home  # Windows
        os.environ["CUCKCODING_NO_SOUND"] = "1"  # tests never make noise
        os.environ["CUCKCODING_NO_WINDOW"] = "1"  # tests never open a real terminal window
        os.environ["CUCKCODING_NO_PATH"] = "1"  # Windows: never touch the real user PATH (HKCU\\Environment)
        os.environ["CUCKCODING_REG_KEY"] = r"Software\cuckcoding-test-env"  # ...and if a test re-enables it, a scratch key
        self.data = os.path.join(self.home, ".cuckcoding")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def events(self):
        p = os.path.join(self.data, "events.jsonl")
        if not os.path.exists(p):
            return []
        with open(p, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]

    def log(self):
        p = os.path.join(self.data, "edits.log")
        if not os.path.exists(p):
            return ""
        with open(p, encoding="utf-8") as f:
            return f.read()

    def run_cc(self, *args, **kw):
        return subprocess.run(["python3", "-I", os.path.join(LIB, "cc.py")] + list(args),
                              capture_output=True, timeout=60, **kw)
