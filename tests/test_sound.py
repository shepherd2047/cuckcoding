import os
import sys
import json
import wave
import math
import struct
import tempfile
import unittest

from helpers import Sandbox, ROOT

sys.path.insert(0, os.path.join(ROOT, "tools"))
import gen_sounds  # noqa: E402
from cuckcoding import sound, plain  # noqa: E402


class FakeProc:
    def __init__(self, cmd):
        self.cmd = cmd

    def poll(self):
        return 0


class SoundTest(Sandbox):
    def player(self, plat="mac", t=None, which=lambda n: "/usr/bin/" + n):
        spawned = []
        clock = (lambda: t[0]) if t else (lambda: 0.0)
        p = sound.Player(plat, which=which, spawn=lambda c: spawned.append(c) or FakeProc(c), clock=clock)
        return p, spawned

    def test_generator_valid_wavs(self):
        d = tempfile.mkdtemp(dir=self.tmp)
        names = gen_sounds.main(d)
        self.assertEqual(len(names), 7)
        for n in names:
            with wave.open(os.path.join(d, n + ".wav")) as w:
                self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, 22050))
                ms = w.getnframes() * 1000 / w.getframerate()
                self.assertTrue(15 <= ms <= 40, (n, ms))
                data = struct.unpack("<%dh" % w.getnframes(), w.readframes(w.getnframes()))
            peak = 20 * math.log10(max(abs(x) for x in data) / 32767)
            self.assertAlmostEqual(peak, gen_sounds.PEAK_DBFS, delta=0.3)
        for n in sound.KEYS + sound.SPECIAL:  # the committed files exist
            self.assertTrue(os.path.exists(os.path.join(sound.SOUNDS, n + ".wav")), n)

    def test_mute_persists(self):
        p, _ = self.player()
        self.assertFalse(p.muted)
        self.assertTrue(p.toggle())
        with open(os.path.join(self.data, "sound.json")) as f:
            self.assertEqual(json.load(f)["muted"], True)
        p2, spawned = self.player()
        self.assertTrue(p2.muted)
        self.assertFalse(p2.play("key"))
        self.assertEqual(spawned, [])
        self.assertTrue(p2.handle_key("m"))
        self.assertFalse(p2.muted)
        self.assertEqual(p2.status(), "🔊")

    def test_volume_keys(self):
        p, _ = self.player()
        v = p.volume
        p.handle_key("-")
        self.assertAlmostEqual(p.volume, v - 0.1)
        for _ in range(30):
            p.handle_key("+")
        self.assertEqual(p.volume, 1.0)
        self.assertEqual(sound.load()["volume"], 1.0)

    def test_player_cmd_per_os(self):
        has = lambda *names: (lambda n: "/x/" + n if n in names else None)
        self.assertEqual(sound.player_cmd("mac", "a.wav", 0.35, has("afplay")), ["afplay", "-v", "0.35", "a.wav"])
        self.assertEqual(sound.player_cmd("linux", "a.wav", 0.5, has("paplay", "aplay"))[:2], ["paplay", "--volume=32768"])
        self.assertEqual(sound.player_cmd("linux", "a.wav", 0.5, has("aplay")), ["aplay", "-q", "a.wav"])
        self.assertIsNone(sound.player_cmd("linux", "a.wav", 0.5, has()))
        self.assertIsNone(sound.player_cmd("mac", "a.wav", 0.5, has()))

    def test_no_player_is_silent(self):
        p, spawned = self.player("linux", which=lambda n: None)
        self.assertFalse(p.available)
        self.assertEqual(p.status(), "")
        self.assertFalse(p.handle_key("m"))
        self.assertFalse(p.play("key"))
        self.assertEqual(spawned, [])

    def test_play_builds_command_and_throttles(self):
        t = [100.0]
        p, spawned = self.player("mac", t)
        self.assertTrue(p.play("space"))
        self.assertTrue(spawned[0][0] == "afplay" and spawned[0][3].endswith("space.wav"))
        self.assertFalse(p.play("key"))  # same instant: throttled
        t[0] += 0.05
        self.assertTrue(p.play("backspace"))
        self.assertTrue(spawned[1][3].endswith("backspace.wav"))
        n = 0
        for _ in range(100):  # 100 keys in one second at 1 ms spacing
            t[0] += 0.01
            n += p.play("key")
        self.assertLessEqual(n, 27)
        self.assertTrue(all(c[3].split(os.sep)[-1][:3] == "key" for c in spawned[2:]))
        vols = {float(c[2]) for c in spawned[2:]}
        self.assertTrue(all(0.4 <= v <= 0.6 for v in vols) and len(vols) > 1)

    def test_viewer_header_and_keys(self):
        p, _ = self.player()
        v = plain.Viewer(out=lambda s: None, size=lambda: (80, 24), getkey=iter(["m"]).__next__, sound=p)
        self.assertIn("🔊", v.frame()[0])
        v.check_keys()
        self.assertTrue(p.muted)
        self.assertIn("🔇 muted", v.frame()[0])
        silent = plain.Viewer(out=lambda s: None, size=lambda: (80, 24))
        self.assertNotIn("🔊", silent.frame()[0])


if __name__ == "__main__":
    unittest.main()
