"""What the viewers show: escape sequences from agent text are neutralized (plain frame/header, diff, print),
activity is one silent line, only real non-quiet edits make sound, a long queue is skipped ahead,
only regular local files are opened. The plain viewer runs with fake streams; Neovim only headless."""
import io
import os
import sys
import json
import random
import shutil
import subprocess
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import Sandbox, LIB

from cuckcoding import cli, common, plain, viewer  # noqa: E402

OSC = "\x1b]52;c;ZXZpbA==\x07"


def w(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class FakeSound:
    def __init__(self):
        self.played = []

    def play(self, name="key"):
        self.played.append(name)

    def handle_key(self, k):
        return False

    def status(self):
        return ""


def edit(path, content, **kw):
    r = {"ts": time.time(), "kind": "edit", "quiet": False, "agent": "main", "tool": "Write", "file": path,
         "content": content}
    r.update(kw)
    return r


def activity(summary="read x.py", **kw):
    r = {"ts": time.time(), "kind": "activity", "quiet": True, "agent": "main", "tool": "Read", "summary": summary,
         "source": "claude"}
    r.update(kw)
    return r


class PlainBase(Sandbox):
    def run_events(self, events, size=(70, 20), sound=None):
        ep = os.path.join(self.tmp, "ev.jsonl")
        w(ep, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
        frames = []
        has_edit = any(e.get("kind") != "activity" for e in events)
        end = time.time() + (60 if has_edit else 0.7)

        def getkey():  # nothing to type (activity only): the "user" quits after a moment
            return "q" if time.time() > end else None
        v = plain.run(ep, replay="5", until_idle=True, speed=1e6, out=frames.append, size=lambda: size,
                      getkey=getkey, rng=random.Random(1), sound=sound)
        return v, frames


class PlainSafetyTests(PlainBase):
    def test_frame_and_header_never_carry_raw_escape_sequences(self):
        f = os.path.join(self.tmp, "ev\x1b]0;pwned\x07il.py")
        evs = [edit(f, "print(1)\n%s\ncolor \x1b[31mred\x1b[0m \x9b2J tab\there\n" % OSC,
                    agent="sub:evil \x1b]52;c;QQ==\x07 [ab12cd]")]
        v, frames = self.run_events(evs, size=(260, 20))
        out = "".join(frames)
        # every ESC in the output starts one of OUR csi color/cursor sequences, nothing else
        import re
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", out).count("\x1b"), 0)
        self.assertNotIn("\x07", out)
        self.assertNotIn("\x9b", out)
        self.assertNotIn("\x1b]", out)
        vis = plain.strip_ansi(out)
        self.assertIn("\\x1b]52;c;ZXZpbA==\\x07", vis)  # the content, visible but harmless
        self.assertIn("\\x1b]0;pwned\\x07", vis)  # the path in the header
        self.assertIn("\\x1b]52;c;QQ==\\x07", vis.replace("…", ""))  # the agent label
        self.assertEqual(v.cur[1].count("\x1b"), 0)

    def test_header_text_is_sanitized_input_only(self):
        # header_text itself trusts its input (process() sanitizes it): make sure process() does
        v = plain.Viewer(out=lambda s: None, size=lambda: (80, 20), sleep=lambda ms: None)
        v.process(edit("/x/a\x1b[2Jb.py", "z\n", agent="a\x1bb"))
        self.assertEqual(v.cur[0], "a\\x1bb")
        self.assertNotIn("\x1b", v.cur[1])

    def test_activity_summary_with_escapes_is_neutralized(self):
        v, frames = self.run_events([activity("grep \x1b]52;c;eA==\x07 done")])
        out = "".join(frames)
        self.assertNotIn("\x1b]", out)
        self.assertNotIn("\x07", out)
        self.assertIn("\\x1b]52;c;eA==\\x07", plain.strip_ansi(out))

    def test_crlf_text_is_shown_without_carriage_returns(self):
        f = os.path.join(self.tmp, "w.txt")
        v, _ = self.run_events([edit(f, "a\r\nb\r\n")])
        self.assertEqual(v.text, "a\nb\n")


class DiffAndPrintSafetyTests(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ["CUCKCODING_HOME"] = self.data
        os.makedirs(self.data)

    def hostile_events(self):
        f = os.path.join(self.tmp, "p\x1b]0;t\x07q.py")
        return [edit(f, "line\n%s\n" % OSC, agent="sub:\x1b[2Jx"),
                {"ts": time.time(), "kind": "edit", "tool": "Edit", "file": f, "agent": "main",
                 "old": "a\x1b]0;x\x07", "new": "b\x9b31m", "cwd": self.tmp},
                activity("sum\x1b]0;z\x07")]

    def assert_clean(self, text):
        import re
        self.assertEqual(re.sub(r"\x1b\[(?:0|1|31|32|36)m", "", text).count("\x1b"), 0, repr(text))
        for bad in ("\x07", "\x9b", "\x1b]"):
            self.assertNotIn(bad, text)

    def test_print_neutralizes_agent_text(self):
        for e in self.hostile_events():
            common.append(common.events_path(), json.dumps(e) + "\n")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["print", "60"]), 0)
        self.assert_clean(out.getvalue())
        self.assertIn("\\x1b]52;c;ZXZpbA==\\x07", out.getvalue())
        self.assertIn("\\x1b]0;t\\x07", out.getvalue())  # the path
        self.assertIn("\\x1b[2Jx", out.getvalue())  # the agent label

    def test_diff_replay_neutralizes_agent_text(self):
        for e in self.hostile_events():
            common.append(common.events_path(), json.dumps(e) + "\n")
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(viewer, "ensure_watcher"), \
                mock.patch.object(viewer.time, "sleep", side_effect=KeyboardInterrupt):
            self.assertEqual(viewer._diff(["--replay", "60"]), 0)
        self.assert_clean(out.getvalue())
        self.assertIn("\\x1b]52;c;ZXZpbA==\\x07", out.getvalue())

    def test_diff_tail_of_an_old_raw_log_is_neutralized_but_keeps_our_colors(self):
        raw = common.G + "+ok" + common.Z + "\n" + "+evil " + OSC + "\n" + "\x1b]0;title\x07\n"
        with open(common.log_path(), "w", encoding="utf-8") as f:
            f.write(raw)
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(viewer, "ensure_watcher"), \
                mock.patch.object(viewer.time, "sleep", side_effect=KeyboardInterrupt):
            viewer._diff([])
        text = out.getvalue()
        self.assert_clean(text)
        self.assertIn(common.G + "+ok" + common.Z, text)
        # lines appended while diff runs go through the same filter
        self.assertEqual(viewer.safe_log_text("a\r\nb\x07"), "a\nb\\x07")


class ActivityAndSoundTests(PlainBase):
    def test_activity_is_one_line_and_never_touches_the_typed_buffer(self):
        v = plain.Viewer(out=lambda s: None, size=lambda: (80, 20), sleep=lambda ms: None, sound=FakeSound())
        v.show_text("abc\ndef", "/x/a.py")
        v.pos = 2
        v.activity(activity("read b.py"))
        self.assertEqual(v.text, "abc\ndef")
        self.assertEqual(v.pos, 2)
        self.assertEqual(len(v.acts), 1)
        self.assertNotIn("\n", v.acts[0])
        self.assertIn("read b.py", v.acts[0])
        self.assertEqual(v.sound.played, [])

    def test_activity_event_end_to_end_no_typing_no_sound(self):
        snd = FakeSound()
        v, frames = self.run_events([activity("read b.py"), activity("grep foo")], sound=snd)
        self.assertEqual(v.text, "")
        self.assertEqual(snd.played, [])
        self.assertEqual(v.processed, 0)  # nothing was typed
        shown = plain.strip_ansi("".join(frames))
        self.assertIn("read b.py", shown)
        self.assertIn("grep foo", shown)

    def test_only_real_non_quiet_edits_make_sound(self):
        f = os.path.join(self.tmp, "s.py")
        cases = [
            ("quiet", edit(f, "x = 1\n", quiet=True), False),
            ("bash", edit(f, "x = 1\n", source="claude-bash"), False),
            ("git", edit(f, "x = 1\n", source="git"), False),
            ("no kind", {"ts": time.time(), "agent": "main", "tool": "Write", "file": f, "content": "x = 1\n"}, False),
            ("jump", edit(f, "", tool="Jump", quiet=True), False),
            ("real edit", edit(f, "x = 1\n"), True),
            ("real edit by hook", edit(f, "x = 1\n", source="claude"), True),
        ]
        w(f, "x = 1\n")
        for name, ev, loud in cases:
            snd = FakeSound()
            self.run_events([ev], sound=snd)
            self.assertEqual(bool(snd.played), loud, name)


class SkipAheadTests(PlainBase):
    def test_long_queue_collapses_per_file_and_shows_a_notice(self):
        a, b = os.path.join(self.tmp, "a.py"), os.path.join(self.tmp, "b.py")
        w(a, "final a\n")
        w(b, "final b\n")
        v = plain.Viewer(out=lambda s: None, size=lambda: (80, 20), sleep=lambda ms: None)
        v.queue = [edit(a, "v%d\n" % i) for i in range(40)] + [edit(b, "only b\n")]
        self.assertEqual(v.skip_ahead(), 39)
        self.assertEqual([e["file"] for e in v.queue], [a, b])
        self.assertEqual(v.queue[0]["tool"], "Jump")
        self.assertEqual(v.queue[1]["tool"], "Write")  # a file with one edit still types
        self.assertEqual(v.notice, "skipped 39")
        self.assertIn("skipped 39", plain.strip_ansi("".join(v.frame())))

    def test_run_skips_ahead_and_ends_on_the_final_state(self):
        a = os.path.join(self.tmp, "a.py")
        w(a, "final\n")
        evs = [edit(a, "v%d\n" % i, ts=time.time() + i * 0.001) for i in range(45)]
        evs[-1]["content"] = "final\n"
        t0 = time.time()
        v, frames = self.run_events(evs)
        self.assertEqual(v.text, "final\n")
        self.assertEqual(v.skipped, 44)
        self.assertIn("skipped 44", plain.strip_ansi("".join(frames)))
        self.assertLess(time.time() - t0, 20)

    def test_queue_never_grows_past_the_cap(self):
        v = plain.Viewer(out=lambda s: None, size=lambda: (80, 20), sleep=lambda ms: None)
        v.queue = [edit(os.path.join(self.tmp, "f%d.py" % i), "x\n") for i in range(plain.QUEUE_CAP + 50)]
        self.assertEqual(v.skip_ahead(), 50)
        self.assertEqual(len(v.queue), plain.QUEUE_CAP)


class LocalFileTests(PlainBase):
    def test_only_regular_local_files_are_read(self):
        f = os.path.join(self.tmp, "ok.txt")
        w(f, "hi\r\nthere\n")
        self.assertEqual(plain.read_local_text(f), "hi\nthere\n")
        for bad in (self.tmp, "", None, 5, "\\\\server\\share\\x.txt", "//server/share/x.txt", "a\0b", "/definitely/missing"):
            self.assertIsNone(plain.read_local_text(bad), bad)

    @unittest.skipIf(os.name == "nt", "fifo")
    def test_a_fifo_does_not_block_the_viewer(self):
        fifo = os.path.join(self.tmp, "pipe")
        os.mkfifo(fifo)
        self.assertIsNone(plain.read_local_text(fifo))
        t0 = time.time()
        v, _ = self.run_events([{"ts": time.time(), "kind": "edit", "agent": "main", "tool": "Edit", "file": fifo,
                                 "old": "a", "new": "b"}])
        self.assertLess(time.time() - t0, 5)


# ---- typing.lua, headless -----------------------------------------------------------------------------
NVIM = shutil.which("nvim")


def nvim_ok():
    if not NVIM:
        return False
    try:
        out = subprocess.run([NVIM, "--version"], capture_output=True, timeout=10).stdout.decode()
        import re
        m = re.search(r"NVIM v(\d+)\.(\d+)", out)
        return bool(m) and (int(m.group(1)), int(m.group(2))) >= (0, 9)
    except Exception:
        return False


RECORDER = """#!/bin/sh
# stands in for the sound helper: says it is on, records every line it is sent
echo "state 1 0 0.5"
cat >> "$REC_LOG"
"""


@unittest.skipUnless(nvim_ok(), "needs Neovim >= 0.9")
class LuaViewerTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.ev = os.path.join(self.tmp, "ev.jsonl")
        self.dump = os.path.join(self.tmp, "dump.txt")
        self.dbg = os.path.join(self.tmp, "dbg.log")
        self.rec = os.path.join(self.tmp, "rec.log")
        self.recorder = os.path.join(self.tmp, "recorder.sh")
        w(self.recorder, RECORDER)
        os.chmod(self.recorder, 0o755)

    def env(self, **kw):
        e = dict(os.environ, CUCKCODING_EVENTS=self.ev, CUCKCODING_REPLAY="5", CUCKCODING_DUMP=self.dump,
                 CUCKCODING_HOME=self.data, CUCKCODING_DEBUG=self.dbg, CUCKCODING_SPEED="200", HOME=self.home)
        e.update(kw)
        return e

    def nvim(self, events, extra=None, env=None, timeout=40):
        w(self.ev, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
        argv = [NVIM, "--headless", "-n", "-u", os.path.join(LIB, "typing.lua")] + (extra or [])
        r = subprocess.run(argv, env=env or self.env(), capture_output=True, timeout=timeout)
        return r

    def dumped(self):
        with open(self.dump, encoding="utf-8") as f:
            return f.read()

    def dbg_text(self):
        try:
            with open(self.dbg, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return ""

    def clicks(self):
        try:
            with open(self.rec) as f:
                return [l.strip() for l in f if l.strip() and l.split()[0] not in ("quit", "mute", "vol")]
        except OSError:
            return []

    def loud_env(self):
        e = self.env(REC_LOG=self.rec, CUCKCODING_PY=self.recorder)
        e.pop("CUCKCODING_NO_SOUND", None)
        return e

    def test_activity_is_one_silent_sanitized_line(self):
        r = self.nvim([activity("read \x1b]52;c;ZQ==\x07 b.py", ts=time.time()), activity("grep foo")])
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.dumped()
        lines = d.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("Read", lines[0])
        self.assertIn("\\x1b]52;c;ZQ==\\x07", lines[0])
        self.assertNotIn("\x1b", d)
        self.assertNotIn("\x07", d)

    def test_activity_does_not_touch_a_file_being_typed(self):
        f = os.path.join(self.tmp, "t.py")
        w(f, "print('hi')\n")
        r = self.nvim([edit(f, "print('hi')\n"), activity("read other.py"), activity("grep foo")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dumped(), "print('hi')\n")

    def test_sound_only_for_real_non_quiet_edits(self):
        f = os.path.join(self.tmp, "t.py")
        w(f, "x = 1\n")
        for name, ev in (("quiet", edit(f, "x = 1\n", quiet=True)),
                         ("bash", edit(f, "x = 1\n", source="claude-bash")),
                         ("git", edit(f, "x = 1\n", source="git")),
                         ("activity", activity("read"))):
            for p in (self.rec, self.dump):
                if os.path.exists(p):
                    os.remove(p)
            r = self.nvim([ev], env=self.loud_env())
            self.assertEqual(r.returncode, 0, (name, r.stderr))
            self.assertEqual(self.clicks(), [], name)
        for p in (self.rec, self.dump):
            if os.path.exists(p):
                os.remove(p)
        # The sound helper announces itself ("state 1") asynchronously; on a loaded machine one short edit can
        # be finished before that, and clicks before it are dropped by design. Several real edits (each followed
        # by a pause in the viewer) make sure at least one is shown after the helper is up.
        r = self.nvim([edit(f, "x = %d\n" % i) for i in range(1, 7)], env=self.loud_env())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.clicks(), "a real edit must click")

    def test_long_queue_skips_ahead(self):
        f = os.path.join(self.tmp, "t.py")
        w(f, "final\n")
        evs = [edit(f, "v%d\n" % i) for i in range(40)]
        evs[-1]["content"] = "final\n"
        t0 = time.time()
        r = self.nvim(evs)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dumped(), "final\n")
        self.assertIn("skipped 39", self.dbg_text())
        self.assertLess(time.time() - t0, 30)

    def test_an_error_in_the_main_loop_is_shown_and_the_viewer_keeps_running(self):
        f = os.path.join(self.tmp, "t.py")
        w(f, "ok\n")
        r = self.nvim([edit(f, "ok\n")], env=self.env(CUCKCODING_DEBUG_FAULT="1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dumped(), "ok\n")  # the event was still shown after the loop restarted
        self.assertIn("ERROR", self.dbg_text())
        self.assertIn("injected fault", self.dbg_text())
        self.assertIn("cuckcoding: error, continuing", r.stderr.decode("utf-8", "replace"))

    def test_malformed_event_fields_do_not_kill_the_loop(self):
        f = os.path.join(self.tmp, "t.py")
        w(f, "fine\n")
        bad = [{"ts": "x", "kind": "edit", "tool": "Write", "file": 5, "content": "q"},
               {"ts": time.time(), "kind": "edit", "tool": 7, "file": f},
               {"ts": time.time(), "kind": "activity", "tool": ["a"], "summary": {"b": 1}},
               edit(f, "fine\n", agent={"x": 1})]
        r = self.nvim(bad)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dumped(), "fine\n")

    def test_edit_of_a_non_regular_or_unc_path_is_ignored(self):
        fifo = os.path.join(self.tmp, "pipe")
        os.mkfifo(fifo)
        ev = {"ts": time.time(), "kind": "edit", "quiet": False, "agent": "main", "tool": "Edit", "file": fifo,
              "old": "a", "new": "b"}
        unc = dict(ev, file="//server/share/x.txt")
        good = os.path.join(self.tmp, "g.py")
        w(good, "g\n")
        r = self.nvim([ev, unc, edit(good, "g\n")], timeout=20)  # a FIFO read would hang until the timeout
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dumped(), "g\n")

    def test_winbar_is_sanitized_and_percent_escaped(self):
        f = os.path.join(self.tmp, "x%s\x1b[2J.py")
        w(self.ev, json.dumps(edit(f, "a = 1\n" * 40, agent="sub:\x1b]0;t\x07 50%")) + "\n")
        out = os.path.join(self.tmp, "winbar.txt")
        lua = ("lua vim.defer_fn(function() local f = io.open('%s','wb'); f:write(vim.wo.winbar or ''); f:close();"
               " vim.cmd('qa!') end, 700)" % out.replace("\\", "/"))
        env = self.env(CUCKCODING_SPEED="1")
        env.pop("CUCKCODING_DUMP")
        r = subprocess.run([NVIM, "--headless", "-n", "-u", os.path.join(LIB, "typing.lua"), "-c", lua],
                           env=env, capture_output=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out, "rb") as fh:
            bar = fh.read().decode("utf-8", "replace")
        self.assertTrue(bar, "no winbar")
        self.assertNotIn("\x1b", bar)
        self.assertNotIn("\x07", bar)
        self.assertIn("\\x1b", bar)
        self.assertIn("%%", bar)  # statusline items from agent text are escaped


if __name__ == "__main__":
    unittest.main()
