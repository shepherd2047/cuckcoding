import os
import time
import tempfile
import unittest
from unittest import mock

from helpers import Sandbox


class SelfTest(Sandbox):
    def test_passes_fast_and_cleans_up(self):
        from cuckcoding import selftest
        before = set(os.listdir(tempfile.gettempdir()))
        t = time.time()
        ok, lines = selftest.run()
        self.assertTrue(ok, lines)
        self.assertLess(time.time() - t, 10)
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(l.startswith("ok") for l in lines), lines)
        left = [n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith("cuckcoding-doctor-")]
        self.assertEqual(left, [])
        self.assertFalse(os.path.exists(self.data), "the self-test must not touch the real data dir")

    def test_reports_failure_when_the_hook_is_broken(self):
        from cuckcoding import selftest
        empty = os.path.join(self.tmp, "nolib")
        os.makedirs(empty)
        with mock.patch.object(selftest, "LIB", empty):
            ok, lines = selftest.run()
        self.assertFalse(ok)
        self.assertTrue(any(l.startswith("FAIL") for l in lines))


if __name__ == "__main__":
    unittest.main()
