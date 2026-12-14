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
        self.data = os.path.join(self.home, ".cuckcoding")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def events(self):
        p = os.path.join(self.data, "events.jsonl")
        if not os.path.exists(p):
            return []
        return [json.loads(l) for l in open(p) if l.strip()]

    def log(self):
        p = os.path.join(self.data, "edits.log")
        return open(p).read() if os.path.exists(p) else ""

    def run_cc(self, *args, **kw):
        return subprocess.run(["python3", "-I", os.path.join(LIB, "cc.py")] + list(args),
                              capture_output=True, timeout=60, **kw)
