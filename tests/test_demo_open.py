import os
import sys
import json
import shutil
import subprocess
import unittest

from helpers import Sandbox, LIB

from cuckcoding import demo, opener  # noqa: E402


class DemoTests(Sandbox):
    def test_events_and_files_consistent(self):
        d = os.path.join(self.tmp, "dd")
        os.makedirs(d)
        events, files = demo.build(d)
        self.assertEqual([e["tool"] for e in events], ["Write", "Bash", "Bash", "Edit", "Edit"])
        self.assertTrue(all(e["agent"] == "cuckcoding demo" for e in events))
        start, end = events[1:3]  # one terminal scene between the Write and the edits
        self.assertEqual((start["kind"], start["scene"], start["phase"], start["shell"]),
                         ("activity", "terminal", "start", "bash"))
        self.assertEqual((end["scene"], end["phase"], end["ref"], end["id"]),
                         ("terminal", "end", start["id"], start["id"] + ":out"))
        self.assertTrue(start["command"] and start["summary"] and end["output"] and end["summary"])
        events = [e for e in events if e["kind"] == "edit"]
        text = events[0]["content"]
        self.assertIn('return f"Hello, {name}!"', text)
        for edit in events[1:]:
            self.assertEqual(text.count(edit["old"]), 1)
            text = text.replace(edit["old"], edit["new"])
            self.assertEqual(edit["after"], text)
        self.assertIn('return f"你好，{name}！你在看我写代码。"', events[1]["after"])
        self.assertIn('print(greet("World"))', events[1]["after"])
        self.assertIn('print(greet("Mu"))', text)
        with open(files[0], encoding="utf-8") as f:
            self.assertEqual(f.read(), text)

    def test_scripted_duration_within_the_demo_limits(self):
        import io
        import time
        from cuckcoding import plain
        d = os.path.join(self.tmp, "dd")
        os.makedirs(d)
        events, _ = demo.build(d)
        ep = os.path.join(d, "events.jsonl")
        open(ep, "w", encoding="utf-8").write("".join(json.dumps(e) + "\n" for e in events))
        clock = [1000.0]

        def fake_sleep(s):
            clock[0] += s
        real = plain.time
        plain.time = type("T", (), {"monotonic": staticmethod(lambda: clock[0]), "time": staticmethod(time.time),
                                    "sleep": fake_sleep})
        try:
            import random
            for seed in range(5):
                clock[0] = 1000.0
                plain.run(ep, replay="5", until_idle=True, speed=demo.SPEED, out=io.StringIO().write,
                          size=lambda: (80, 24), sleep=fake_sleep, getkey=lambda: None, rng=random.Random(seed))
                t = clock[0] - 1000.0
                print("plain demo seconds", seed, round(t, 2))
                self.assertTrue(demo.MIN_SECONDS <= t <= demo.MAX_SECONDS, t)
        finally:
            plain.time = real

    def test_prepare_cleanup_only_own_files(self):
        os.environ["TMPDIR"] = self.tmp
        import tempfile
        tempfile.tempdir = None
        try:
            d, ep = demo.prepare()
            self.assertTrue(os.path.exists(ep))
            self.assertTrue(os.path.exists(os.path.join(d, "hello.py")))
            open(os.path.join(d, "foreign.txt"), "w").write("keep me")
            demo.cleanup(d)
            self.assertTrue(os.path.exists(os.path.join(d, "foreign.txt")))
            self.assertFalse(os.path.exists(os.path.join(d, "hello.py")))
            os.remove(os.path.join(d, "foreign.txt"))
            demo.cleanup(d)
            self.assertFalse(os.path.exists(d))
            d, ep = demo.prepare()
            demo.cleanup(d)
            self.assertFalse(os.path.exists(d))
        finally:
            tempfile.tempdir = None

    def test_marker_and_flags_with_fake_nvim(self):
        log = os.path.join(self.tmp, "nvim.log")
        if os.name == "nt":  # Windows cannot run a #! script: same fake as a batch file
            fake = os.path.join(self.tmp, "fakenvim.cmd")
            with open(fake, "w") as f:
                f.write('@echo off\nif "%%~1"=="--version" (echo NVIM v0.10.0& exit /b 0)\n'
                        '>> "%s" echo banner=%%CUCKCODING_BANNER%% dump=%%CUCKCODING_DUMP%% replay=%%CUCKCODING_REPLAY%%\n'
                        'if defined CUCKCODING_DUMP echo x> "%%CUCKCODING_DUMP%%"\nexit /b 0\n' % log)
        else:
            fake = os.path.join(self.tmp, "fakenvim")
            open(fake, "w").write('#!/bin/sh\n[ "$1" = "--version" ] && { echo "NVIM v0.10.0"; exit 0; }\necho "banner=$CUCKCODING_BANNER dump=$CUCKCODING_DUMP replay=$CUCKCODING_REPLAY" >> "%s"\n'
                                  '[ -n "$CUCKCODING_DUMP" ] && echo x > "$CUCKCODING_DUMP"\nexit 0\n' % log)
            os.chmod(fake, 0o755)
        env = dict(os.environ, CUCKCODING_NVIM=fake, TMPDIR=self.tmp, CUCKCODING_HOME=self.data)

        def run(*a):
            return subprocess.run([sys.executable, "-I", os.path.join(LIB, "cc.py")] + list(a), env=env,
                                  capture_output=True, timeout=60)
        run()
        lines = open(log).read().splitlines()
        self.assertEqual(len(lines), 2)  # demo phase + normal phase
        self.assertIn("dump=" + self.tmp, lines[0])  # the demo's throwaway dir under TMPDIR
        self.assertIn("Demo over", lines[1])
        self.assertTrue(os.path.exists(os.path.join(self.data, "first_run_done")))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "cuckcoding-demo")))
        os.remove(log)
        run()  # second start: no demo
        self.assertEqual(len(open(log).read().splitlines()), 1)
        os.remove(log)
        run("demo")  # forced
        self.assertEqual(len(open(log).read().splitlines()), 2)
        os.remove(log)
        os.remove(os.path.join(self.data, "first_run_done"))
        run("--no-demo")
        self.assertEqual(len(open(log).read().splitlines()), 1)

    @unittest.skipUnless(shutil.which("nvim"), "nvim missing")
    def test_demo_in_real_nvim_narrow_panel(self):
        d = os.path.join(self.tmp, "dd")
        os.makedirs(d)
        events, files = demo.build(d)
        ep = os.path.join(d, "events.jsonl")
        open(ep, "w", encoding="utf-8").write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
        dump = os.path.join(d, "dump.txt")
        dbg = os.path.join(d, "dbg.log")
        env = dict(os.environ, CUCKCODING_EVENTS=ep, CUCKCODING_REPLAY="5", CUCKCODING_SPEED="60",
                   CUCKCODING_DUMP=dump, CUCKCODING_DEBUG=dbg)
        subprocess.run(["nvim", "--headless", "-n", "--cmd", "set columns=60 lines=20", "-u", os.path.join(LIB, "typing.lua")],
                       env=env, timeout=120, capture_output=True)
        self.assertTrue(os.path.exists(dump))
        self.assertNotIn("ERROR", open(dbg).read())
        with open(dump, encoding="utf-8", newline="") as f:  # newline="": a "\r" (^M) in the buffer must show up
            out = f.read()
        self.assertNotIn("\r", out)
        with open(files[0], encoding="utf-8") as f:
            self.assertEqual(out.rstrip("\n"), f.read().rstrip("\n"))


class OpenTests(Sandbox):
    def test_macos_command(self):
        c = opener.build_commands("darwin", "/a b/cuckcoding")
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0][0], "osascript")
        self.assertIn('do script "\'/a b/cuckcoding\'"', c[0][2])
        self.assertIn("activate", c[0][4])

    def test_windows_commands(self):
        c = opener.build_commands("win32", r"C:\x\cuckcoding.cmd", which=lambda n: "wt.exe" if n == "wt" else None)
        self.assertEqual(c[0], ["wt", "new-tab", "cmd", "/k", r"C:\x\cuckcoding.cmd"])
        self.assertEqual(c[1], ["cmd", "/c", "start", "cuckcoding viewer", "cmd", "/k", r"C:\x\cuckcoding.cmd"])
        self.assertIn('start "cuckcoding viewer" cmd', subprocess.list2cmdline(c[1]))  # quoted = title, not program
        c = opener.build_commands("win32", "cuckcoding", which=lambda n: None)
        self.assertEqual(c[0][:3], ["cmd", "/c", "start"])

    def test_linux_commands_and_fallback(self):
        c = opener.build_commands("linux", "/x/cc", which=lambda n: n if n in ("konsole", "xterm") else None)
        self.assertEqual(c, [["konsole", "-e", "/x/cc"], ["xterm", "-e", "/x/cc"]])
        self.assertEqual(opener.build_commands("linux", "/x/cc", which=lambda n: None), [])
        self.assertEqual(opener.main([], platform="linux", runner=lambda a: 1), 1)  # prints manual steps
        self.assertEqual(opener.main([], platform="darwin", runner=lambda a: 0), 0)


if __name__ == "__main__":
    unittest.main()
