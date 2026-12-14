import os
import json
import random
import time
import unittest

from helpers import Sandbox

from cuckcoding import plain, demo  # noqa: E402


def w(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class PlainViewerTests(Sandbox):
    def run_events(self, events, size=(60, 20)):
        ep = os.path.join(self.tmp, "ev.jsonl")
        w(ep, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
        frames = []
        v = plain.run(ep, replay="5", until_idle=True, speed=1e6, out=frames.append, size=lambda: size,
                      getkey=lambda: None, rng=random.Random(1))
        return v, frames

    def test_write_and_edit_end_in_intended_text(self):
        f = os.path.join(self.tmp, "a.py")
        final = 'def f(x):\n    return x + 1  # a very long comment ' + "word " * 30 + "\n"
        w(f, final)
        now = time.time()
        evs = [{"ts": now, "agent": "claude", "tool": "Write", "file": f, "content": final.replace("x + 1", "x")},
               {"ts": now + 1, "agent": "subagent: general-purpose", "tool": "Edit", "file": f, "old": "return x  #", "new": "return x + 1  #"}]
        v, frames = self.run_events(evs)
        self.assertEqual(v.text, final)
        text = "".join(frames)
        self.assertIn("claude", plain.strip_ansi(text))
        self.assertIn("\x1b[41", text)  # old text shown red
        self.assertIn("\x1b[7m", text)  # visible cursor

    def test_width_60_and_header(self):
        evs, files = demo.build(self.tmp)
        v, frames = self.run_events(evs, size=(60, 20))
        self.assertEqual(v.text, open(files[0], encoding="utf-8").read())
        # Reconstructing from the final file would reveal Mu before the greeting changes.
        replay = plain.strip_ansi("".join(frames))
        self.assertLess(replay.index("你在看我写代码。"), replay.index('greet("Mu")'))
        seen_header = False
        for fr in frames:
            for line in fr.split("\r\n"):
                vis = plain.strip_ansi(line).replace("\x1b[H", "")
                self.assertLessEqual(sum(plain.cwidth(c) for c in vis), 60, repr(vis))
                if "hello.py" in vis and "cuckcoding demo" in vis or "hello.py" in vis and "…" in vis:
                    seen_header = True
        self.assertTrue(seen_header)
        self.assertLessEqual(len(frames[-1].split("\r\n")), 20)

    def test_typo_is_typed_then_removed(self):
        steps = plain.build_steps("the quick brown fox jumps over the lazy dog " * 20, True, random.Random(3))
        self.assertTrue(any(s[0] is None for s in steps))
        out = ""
        for ch, _ in steps:
            out = out[:-1] if ch is None else out + ch
        self.assertEqual(out, "the quick brown fox jumps over the lazy dog " * 20)

    def test_colorize(self):
        c = plain.colorize('def f(): return "x"  # hi')
        self.assertEqual(c[0], plain.C_KW)
        self.assertEqual(c[-1], plain.C_COM)

    def test_quit_key(self):
        keys = iter(["q"])
        ep = os.path.join(self.tmp, "none.jsonl")
        v = plain.run(ep, speed=1e6, out=lambda s: None, size=lambda: (60, 20), getkey=lambda: next(keys, None))
        self.assertTrue(v.quit)


if __name__ == "__main__":
    unittest.main()
