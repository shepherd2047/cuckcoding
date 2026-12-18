"""Terminal scene: a shell command (Bash / PowerShell) becomes a start record and an end record, redacted and
capped, exactly once whichever path sees it; both viewers act it out and never block on a missing end.

Every payload here is synthetic. Its SHAPE follows real Claude Code payloads (keys only were looked at):
PostToolUse carries tool_response {"stdout", "stderr", "interrupted", ...} and duration_ms, PostToolUseFailure
carries error "Exit code N\\n<output>" and is_interrupt, a transcript tool_result carries content / is_error and
the line may carry toolUseResult."""
import os
import json
import random
import shutil
import subprocess
import time
import unittest

from helpers import Sandbox, LIB
from test_pipeline import Base

from cuckcoding import common, plain, terminal  # noqa: E402

SECRETS = ("hunter2pass", "abcdefghijklmnopqrstuv", "s3cr3tvalue", "MIIEvQIBADANBgkq", "dbpassw0rd", "sk-live-0123456789abcdefghij")
LEAKY_COMMAND = ("export API_TOKEN=s3cr3tvalue && curl -H 'Authorization: Bearer abcdefghijklmnopqrstuv' "
                 "https://admin:dbpassw0rd@example.com/x --password hunter2pass")
LEAKY_OUTPUT = ("NAME_TOKEN=s3cr3tvalue\nDB_PASSWORD=\"hunter2pass\"\nplain line stays\n"
                "-----BEGIN RSA PRIVATE KEY-----\nMIIEvQIBADANBgkq\nMIIEvQIBADANBgkq\n-----END RSA PRIVATE KEY-----\n"
                "url postgres://admin:dbpassw0rd@db/x\nAuthorization: Bearer abcdefghijklmnopqrstuv\n"
                "\"api_key\": \"sk-live-0123456789abcdefghij\"\n")


def response(stdout="", stderr="", **kw):
    r = {"stdout": stdout, "stderr": stderr, "interrupted": False, "isImage": False, "noOutputExpected": False}
    r.update(kw)
    return r


def t_use(tid, name, inp, ts="2026-01-01T00:00:00Z", cwd="/w/proj"):
    return json.dumps({"type": "assistant", "sessionId": "s1", "cwd": cwd, "timestamp": ts,
                       "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}}) + "\n"


def t_result(tid, content="", error=False, result=None, ts="2026-01-01T00:00:02Z"):
    b = {"type": "tool_result", "tool_use_id": tid, "content": content, "is_error": error}
    d = {"type": "user", "timestamp": ts, "message": {"role": "user", "content": [b]}}
    if result is not None:
        d["toolUseResult"] = result
    return json.dumps(d) + "\n"


class TermBase(Base):
    def transcript(self, text, name="t.jsonl", mode="w"):
        time.sleep(0.05)  # a new file in the same clock tick as the last directory listing is found late (Windows)
        self.write(os.path.join(self.proj, name), text, mode)
        self.poll(3)

    def pair(self, tid):
        evs = {e["id"]: e for e in self.events()}
        return evs.get(tid), evs.get(tid + ":out")

    def run_cmd(self, tid="toolu_c1", tool="Bash", command="make test", resp=None, **kw):
        self.hook("PreToolUse", tool, {"command": command}, tid=tid, cwd="/w/proj")
        self.hook("PostToolUse", tool, {"command": command}, tid=tid, cwd="/w/proj",
                  tool_response=response("ok\n") if resp is None else resp, **kw)
        return self.pair(tid)


class HookRecords(TermBase):
    def test_pre_and_post_give_a_start_and_an_end_record(self):
        self.hook("PreToolUse", "Bash", {"command": "make test", "description": "run"}, tid="toolu_c1", cwd="/w/proj")
        self.assertEqual([e["id"] for e in self.events()], ["toolu_c1"])  # the start is there while it runs
        self.hook("PostToolUse", "Bash", {"command": "make test", "description": "run"}, tid="toolu_c1", cwd="/w/proj",
                  tool_response=response("2 passed\n", "warning: slow\n"), duration_ms=1234)
        evs = self.events()
        self.assertEqual([e["id"] for e in evs], ["toolu_c1", "toolu_c1:out"])
        start, end = evs
        self.assertEqual({k: start[k] for k in ("kind", "quiet", "tool", "scene", "phase", "shell", "command", "summary",
                                                "cwd", "agent")},
                         {"kind": "activity", "quiet": True, "tool": "Bash", "scene": "terminal", "phase": "start",
                          "shell": "bash", "command": "make test", "summary": "make test", "cwd": "/w/proj",
                          "agent": "main"})
        self.assertEqual({k: end[k] for k in ("kind", "quiet", "tool", "scene", "phase", "shell", "ref", "output",
                                              "truncated", "failed", "interrupted", "ms", "summary")},
                         {"kind": "activity", "quiet": True, "tool": "Bash", "scene": "terminal", "phase": "end",
                          "shell": "bash", "ref": "toolu_c1", "output": "2 passed\nwarning: slow", "truncated": 0,
                          "failed": False, "interrupted": False, "ms": 1234, "summary": "=> ok (1.2s)"})
        self.assertNotIn("exit", end)  # PostToolUse does not state an exit code: none is invented
        self.assertNotIn("command", end)

    def test_powershell_is_a_scene_too(self):
        start, end = self.run_cmd(tool="PowerShell", command="Get-ChildItem", resp=response("a.txt\r\nb.txt\r\n"))
        self.assertEqual((start["shell"], end["shell"], end["output"]), ("powershell", "powershell", "a.txt\nb.txt"))

    def test_failure_payload_gives_exit_code_and_failed(self):
        self.hook("PreToolUse", "Bash", {"command": "make"}, tid="toolu_f")
        self.hook("PostToolUseFailure", "Bash", {"command": "make"}, tid="toolu_f", error="Exit code 2\nboom\nmore",
                  is_interrupt=False, duration_ms=400)
        _start, end = self.pair("toolu_f")
        self.assertEqual((end["exit"], end["failed"], end["interrupted"], end["output"], end["summary"]),
                         (2, True, False, "boom\nmore", "=> exit 2 (0.4s)"))

    def test_interrupted_and_background(self):
        _s, end = self.run_cmd("toolu_i", resp=response("partial", interrupted=True))
        self.assertEqual((end["interrupted"], end["summary"]), (True, "=> interrupted"))
        _s, end = self.run_cmd("toolu_bg", resp=response("", backgroundTaskId="b1"))
        self.assertEqual((end.get("background"), end["summary"]), (True, "=> running in background"))
        self.hook("PostToolUseFailure", "Bash", {"command": "sleep 9"}, tid="toolu_i2", error="stopped", is_interrupt=True)
        _s, end = self.pair("toolu_i2")
        self.assertEqual((end["interrupted"], end["failed"]), (True, True))
        self.assertNotIn("exit", end)

    def test_post_without_pre_still_gives_both_records_once(self):
        for _ in range(2):  # the hook was installed mid-call; a repeated Post adds nothing
            self.hook("PostToolUse", "Bash", {"command": "ls"}, tid="toolu_late", tool_response=response("x"))
        self.assertEqual([e["id"] for e in self.events()], ["toolu_late", "toolu_late:out"])

    def test_without_a_tool_use_id_it_stays_one_plain_line(self):
        self.hook("PreToolUse", "Bash", {"command": "make"}, tid=None)
        self.hook("PostToolUse", "Bash", {"command": "make"}, tid=None, tool_response=response("out"))
        evs = self.events()
        self.assertEqual(len(evs), 1)
        self.assertNotIn("scene", evs[0])
        self.assertEqual(evs[0]["summary"], "make")

    def test_odd_payloads_never_raise(self):
        for i, resp in enumerate((None, "just text", 5, [], {"stdout": None}, {"stdout": 7, "stderr": ["x"]})):
            start, end = self.run_cmd("toolu_odd%d" % i, resp=resp, duration_ms="soon")
            self.assertEqual((start["phase"], end["phase"]), ("start", "end"))
            self.assertIsInstance(end["output"], str)
            self.assertNotIn("ms", end)
        self.hook("PreToolUse", "Bash", {"command": ["argv", "style"]}, tid="toolu_argv")
        self.assertIsInstance(self.pair("toolu_argv")[0]["command"], str)

    def test_other_tools_and_shell_edits_are_untouched(self):
        self.hook("PreToolUse", "Read", {"file_path": "/w/a.py"}, tid="toolu_r")
        self.hook("PostToolUse", "Read", {"file_path": "/w/a.py"}, tid="toolu_r", tool_response={"file": {}})
        self.hook("PreToolUse", "mcp__terminal__run_in_terminal", {"command": "echo hi"}, tid="toolu_m")
        evs = self.events()
        self.assertEqual([e["id"] for e in evs], ["toolu_r", "toolu_m"])
        self.assertTrue(all("scene" not in e for e in evs))
        rec = common.activity_rec("shell", {"command": ["bash", "-lc", "ls"]}, "codex", 1.0, "/w", "codex")
        self.assertNotIn("scene", rec)  # the Codex adapter's records are what they were
        self.assertEqual(rec["summary"], "bash -lc ls")


class Dedup(TermBase):
    CMD = {"command": "npm test"}

    def lines(self, tid="toolu_d"):
        return t_use(tid, "Bash", self.CMD) + t_result(tid, "3 passing", result=response("3 passing\n"))

    def assert_one_of_each(self, tid="toolu_d"):
        self.assertEqual(sorted(e["id"] for e in self.events()), [tid, tid + ":out"])

    def test_transcript_only(self):
        self.transcript(self.lines())
        self.assert_one_of_each()
        start, end = self.pair("toolu_d")
        self.assertEqual((start["command"], start["cwd"], end["output"], end["ms"], end["summary"]),
                         ("npm test", "/w/proj", "3 passing", 2000, "=> ok (2.0s)"))

    def test_hook_then_transcript(self):
        self.run_cmd("toolu_d", command="npm test")
        self.transcript(self.lines())
        self.assert_one_of_each()
        self.assertEqual({e["source"] for e in self.events()}, {"claude-hook"})

    def test_transcript_then_hook(self):
        self.transcript(self.lines())
        self.run_cmd("toolu_d", command="npm test")
        self.assert_one_of_each()
        self.assertEqual({e["source"] for e in self.events()}, {"claude-transcript"})

    def test_interleaved_transcript_start_hook_end(self):
        self.transcript(t_use("toolu_d", "Bash", self.CMD))  # the tool_use line is written before the tool runs
        self.assertEqual([e["id"] for e in self.events()], ["toolu_d"])
        self.hook("PreToolUse", "Bash", self.CMD, tid="toolu_d")
        self.hook("PostToolUse", "Bash", self.CMD, tid="toolu_d", tool_response=response("3 passing\n"))
        self.transcript(t_result("toolu_d", "3 passing", result=response("3 passing\n")), mode="a")
        self.assert_one_of_each()
        self.assertEqual([e["source"] for e in self.events()], ["claude-transcript", "claude-hook"])

    def test_transcript_failure_and_plain_content(self):
        self.transcript(t_use("toolu_e", "Bash", {"command": "make"}) + t_result("toolu_e", "Exit code 3\nno rule", error=True,
                                                                               result="Error: Exit code 3\nno rule")
                        + t_use("toolu_p", "PowerShell", {"command": "dir"}) + t_result("toolu_p", [{"type": "text", "text": "a\r\nb"}])
                        + t_use("toolu_x", "Bash", {"command": "sleep 99"})
                        + t_result("toolu_x", "[Request interrupted by user for tool use]", error=True))
        _s, end = self.pair("toolu_e")
        self.assertEqual((end["exit"], end["failed"], end["output"]), (3, True, "no rule"))
        start, end = self.pair("toolu_p")
        self.assertEqual((start["shell"], end["output"], end["failed"]), ("powershell", "a\nb", False))
        _s, end = self.pair("toolu_x")
        self.assertEqual((end["interrupted"], end["failed"]), (True, True))
        self.assertNotIn("exit", end)

    def test_hook_without_id_then_transcript_gives_no_end_record(self):
        self.hook("PreToolUse", "Bash", self.CMD, tid=None, cwd="/w/proj")
        self.transcript(self.lines())
        evs = self.events()
        self.assertEqual(len(evs), 1)  # today's one line; no pairing is guessed for the result
        self.assertNotIn("scene", evs[0])


class Redaction(TermBase):
    def assert_no_secret(self, *more):
        blob = json.dumps(self.events(), ensure_ascii=False) + self.log()
        for s in SECRETS + more:
            self.assertNotIn(s, blob)
        return blob

    def test_command_and_output_are_redacted_on_both_paths(self):
        self.run_cmd("toolu_h", command=LEAKY_COMMAND, resp=response(LEAKY_OUTPUT, "stderr DB_PASSWORD=hunter2pass\n"))
        self.transcript(t_use("toolu_t", "Bash", {"command": LEAKY_COMMAND})
                        + t_result("toolu_t", LEAKY_OUTPUT, result=response(LEAKY_OUTPUT))
                        + t_use("toolu_te", "PowerShell", {"command": LEAKY_COMMAND})
                        + t_result("toolu_te", "Exit code 1\n" + LEAKY_OUTPUT, error=True))
        blob = self.assert_no_secret()
        self.assertEqual(len(self.events()), 6)
        for tid in ("toolu_h", "toolu_t", "toolu_te"):
            start, end = self.pair(tid)
            self.assertIn("API_TOKEN=<redacted>", start["command"])  # the name stays readable, the value goes
            self.assertIn("curl", start["command"])
            self.assertIn("NAME_TOKEN=<redacted>", end["output"])
            self.assertIn("plain line stays", end["output"])
            self.assertNotIn("BEGIN RSA", end["output"])
        self.assertIn("plain line stays", self.log())  # the diff log shows the (redacted) output too
        self.assertIn("<redacted>", blob)

    def test_output_of_a_command_that_reads_a_sensitive_file_is_hidden_whole(self):
        cases = ("cat .env", "type C:\\Users\\x\\.ssh\\id_rsa", "head -3 ~/.aws/credentials", "cat config/secrets.yaml | grep x",
                 "env | sort", "printenv", "Get-ChildItem Env:")
        for i, cmd in enumerate(cases):
            _s, end = self.run_cmd("toolu_s%d" % i, command=cmd, resp=response("COLOR=blue\nHARMLESS_LOOKING=s3cr3tvalue\n"))
            self.assertEqual(end["output"], terminal.HIDDEN_OUTPUT, cmd)
        self.transcript(t_use("toolu_st", "Bash", {"command": "cat .env"}) + t_result("toolu_st", "HARMLESS_LOOKING=s3cr3tvalue"))
        self.assertEqual(self.pair("toolu_st")[1]["output"], terminal.HIDDEN_OUTPUT)
        self.assert_no_secret("HARMLESS_LOOKING", "COLOR=blue")
        for cmd in ("ls -la", "cat src/token.py", "git status", "env FOO=1 make", "pytest tests/"):
            self.assertFalse(terminal.reads_sensitive(cmd), cmd)

    def test_redact_text_units(self):
        for text, gone, kept in (
                ("AWS_SECRET_ACCESS_KEY=abc123xyz", "abc123xyz", "AWS_SECRET_ACCESS_KEY="),
                ("export GITHUB_TOKEN='a b c'", "a b c", "GITHUB_TOKEN="),
                ("password: hunter2pass", "hunter2pass", "password:"),
                ('{"client_secret": "zzzyyyxxx"}', "zzzyyyxxx", "client_secret"),
                ("Cookie: sid=abc; other=def", "sid=abc", "Cookie:"),
                ("git clone https://user:tok3nvalue@host/r.git", "tok3nvalue", "host/r.git"),
                ("-----BEGIN OPENSSH PRIVATE KEY-----\nAAAAB3\nno end marker", "AAAAB3", ""),
                ("token ghp_abcdefghijklmnopqrstuvwxyz0123456789", "ghp_abcdefghij", "token")):
            out = common.redact_text(text)
            self.assertNotIn(gone, out, text)
            self.assertIn(kept, out, text)
            self.assertEqual(common.redact_text(out), out, text)  # stable
        for harmless in ("Author: Ada <ada@example.com>", "PWD=/home/x", "FOO=bar", "error: no such file", "x = y + 1"):
            self.assertEqual(common.redact_text(harmless), harmless)

    def test_every_terminal_record_is_cleaned_on_its_way_to_disk(self):
        # whoever builds a record (a future adapter, a bug): emit() cleans it again
        raw = {"ts": 1.0, "kind": "activity", "agent": "x", "tool": "Bash", "summary": "s", "scene": "terminal",
               "phase": "end", "ref": "r1", "id": "r1:out", "output": LEAKY_OUTPUT + "x\n" * 500, "truncated": 0}
        common.emit([raw, dict(raw, phase="start", id="r1", command=LEAKY_COMMAND + "\x1b]0;t\x07" + "z" * 5000)])
        end, start = self.events()
        self.assert_no_secret()
        self.assertLessEqual(len(end["output"].split("\n")), terminal.OUT_MAX_LINES)
        self.assertGreater(end["truncated"], 400)
        self.assertLessEqual(len(start["command"]), terminal.CMD_MAX)
        self.assertNotIn("\x1b", start["command"])


class Caps(TermBase):
    def test_long_output_keeps_head_and_tail_around_a_marker(self):
        out = "".join("line %d\n" % i for i in range(1, 501))
        _s, end = self.run_cmd(resp=response(out))
        ls = end["output"].split("\n")
        self.assertEqual(len(ls), terminal.OUT_MAX_LINES)
        self.assertEqual((ls[0], ls[-1]), ("line 1", "line 500"))
        n = 500 - (terminal.OUT_MAX_LINES - 1)
        self.assertEqual(ls[terminal.OUT_HEAD_LINES], "… %d more lines …" % n)
        self.assertEqual(end["truncated"], n)
        self.assertLessEqual(len(end["output"]), terminal.OUT_MAX_CHARS)

    def test_character_cap_long_lines_and_control_characters(self):
        text, more = terminal.clean_output("\n".join("y" * 290 for _ in range(30)))
        self.assertLessEqual(len(text), terminal.OUT_MAX_CHARS)
        self.assertEqual(more, 30 - (len(text.split("\n")) - 1))
        self.assertIn("… %d more lines …" % more, text)
        text, more = terminal.clean_output("a" * 5000 + "\nend")
        self.assertEqual((len(text.split("\n")[0]), text.split("\n")[0][-1], more), (terminal.OUT_LINE_MAX, "…", 0))
        text, _ = terminal.clean_output("\x1b[31mred\x1b[0m\r\nbar 10%\rbar 100%\r\nbell\x07 nul\x00 \x1b]0;title\x07tab\there\r\n\n\n")
        self.assertEqual(text, "red\nbar 100%\nbell\\x07 nul\\x00 tab\there")
        self.assertEqual(terminal.clean_output(""), ("", 0))
        self.assertEqual(terminal.clean_output(None), ("", 0))

    def test_cleaning_is_idempotent(self):
        for raw in ("".join("line %d\n" % i for i in range(300)), "\n".join("y" * 290 for _ in range(30)),
                    LEAKY_OUTPUT, "one line", "x\n" * 200000):
            once, more = terminal.clean_output(raw)
            self.assertEqual(terminal.clean_output(once), (once, 0))
            self.assertLessEqual(len(once.split("\n")), terminal.OUT_MAX_LINES)
            self.assertLessEqual(len(once), terminal.OUT_MAX_CHARS)
        text, more = terminal.clean_output("x\n" * 200000)
        self.assertEqual(more, 200000 - (len(text.split("\n")) - 1))

    def test_command_cap(self):
        start, _e = self.run_cmd(command="echo " + "x" * 9000 + "\nsecond line")
        self.assertEqual(len(start["command"]), terminal.CMD_MAX)
        self.assertTrue(start["command"].endswith("…"))
        start, _e = self.run_cmd("toolu_ml", command="cat <<'EOF'\nline one\nEOF\n")
        self.assertEqual(start["command"], "cat <<'EOF'\nline one\nEOF")  # multi-line commands stay multi-line
        self.assertLessEqual(len(start["summary"]), common.SUMMARY_MAX)
        self.assertNotIn("\n", start["summary"])


class SettingOff(TermBase):
    def test_setting_off_gives_the_old_one_liner(self):
        self.assertTrue(terminal.enabled())
        for v, on in (("1", False), ("true", False), ("0", True), ("", True), ("off", True)):
            os.environ["CUCKCODING_NO_TERMINAL"] = v
            self.assertEqual(terminal.enabled(), on, v)
        os.environ["CUCKCODING_NO_TERMINAL"] = "1"
        self.assert_one_liners("toolu_o")
        self.assertFalse(os.path.exists(terminal.settings_path()))  # the variable alone did it

    def test_saved_setting_is_read_by_the_hook_and_the_variable_wins(self):
        self.assertTrue(terminal.set_enabled(False))  # what `cuckcoding --no-terminal` saves
        with open(os.path.join(self.data, "terminal.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"enabled": False})
        self.assertFalse(terminal.enabled())
        self.assert_one_liners("toolu_p")
        os.environ["CUCKCODING_NO_TERMINAL"] = "0"
        self.assertTrue(terminal.enabled())
        del os.environ["CUCKCODING_NO_TERMINAL"]
        terminal.set_enabled(True)
        self.assertEqual([e["phase"] for e in self.run_cmd("toolu_on")], ["start", "end"])
        with open(terminal.settings_path(), "w") as f:
            f.write("{broken")
        self.assertTrue(terminal.enabled())  # unreadable: the default

    def test_viewer_flags_save_the_setting(self):
        from unittest import mock
        from cuckcoding import cli, viewer
        seen = []
        with mock.patch.object(viewer, "ensure_watcher"), mock.patch.object(viewer, "_die_cleanly"), \
                mock.patch.object(viewer.shutil, "which", return_value="nvim-x"), \
                mock.patch.object(viewer, "nvim_ok", return_value=True), \
                mock.patch.object(viewer, "run_child", side_effect=lambda argv, env=None: seen.append(env)):
            self.assertEqual(cli.main(["--no-terminal", "--no-demo"]), 0)
            self.assertFalse(terminal.enabled())
            self.assertEqual(cli.main(["--no-demo"]), 0)  # it stays off until switched on again
            self.assertEqual(cli.main(["--terminal", "--no-demo"]), 0)
            self.assertTrue(terminal.enabled())
        self.assertEqual([e["CUCKCODING_NO_TERMINAL"] for e in seen], ["1", "1", "0"])  # what typing.lua is told

    def assert_one_liners(self, tid):
        self.hook("PreToolUse", "Bash", {"command": "make"}, tid=tid)
        self.hook("PostToolUse", "Bash", {"command": "make"}, tid=tid, tool_response=response("SECRET_OUT"))
        self.transcript(t_use(tid + "2", "PowerShell", {"command": "dir"}) + t_result(tid + "2", "SECRET_OUT"))
        evs = self.events()
        self.assertEqual([(e["id"], e["summary"], e["kind"], e["quiet"]) for e in evs],
                         [(tid, "make", "activity", True), (tid + "2", "dir", "activity", True)])
        self.assertTrue(all("scene" not in e and "command" not in e for e in evs))
        self.assertNotIn("SECRET_OUT", json.dumps(evs) + self.log())


# ---- the plain viewer -------------------------------------------------------------------------------------
def start(tid="c1", command="make test", shell="bash", **kw):
    r = {"ts": time.time(), "kind": "activity", "quiet": True, "agent": "main", "tool": "Bash", "cwd": "/w/proj",
         "summary": str(command).split("\n")[0], "source": "claude-hook", "scene": "terminal", "phase": "start",
         "shell": shell, "command": command, "id": tid}
    r.update(kw)
    return r


def end(tid="c1", output="2 passed", **kw):
    r = {"ts": time.time(), "kind": "activity", "quiet": True, "agent": "main", "tool": "Bash", "cwd": "/w/proj",
         "summary": "=> ok", "source": "claude-hook", "scene": "terminal", "phase": "end", "shell": "bash",
         "ref": tid, "id": tid + ":out", "output": output, "truncated": 0, "failed": False, "interrupted": False}
    r.update(kw)
    return r


def edit(path, content, **kw):
    r = {"ts": time.time(), "kind": "edit", "quiet": False, "agent": "main", "tool": "Write", "file": path,
         "content": content}
    r.update(kw)
    return r


class FakeSound:
    def __init__(self):
        self.played = []

    def play(self, name="key"):
        self.played.append(name)

    def handle_key(self, k):
        return False

    def status(self):
        return ""


class PlainScene(Sandbox):
    def viewer(self, size=(70, 20), sound=None):
        self.frames = []
        return plain.Viewer(out=self.frames.append, size=lambda: size, sleep=lambda s: None, getkey=lambda: None,
                            speed=1e6, rng=random.Random(1), sound=sound)

    def play(self, v, events):
        for e in events:
            v.feed(e)
        while v.queue:
            v.process(v.queue.pop(0))
        return v

    def screens(self):
        return [plain.strip_ansi(f).replace("\x1b[H", "").replace("\r\n", "\n") for f in self.frames]

    def run_file(self, events, size=(70, 20), sound=None):
        ep = os.path.join(self.tmp, "ev.jsonl")
        with open(ep, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
        self.frames = []
        return plain.run(ep, replay="5", until_idle=True, speed=1e6, out=self.frames.append, size=lambda: size,
                         getkey=lambda: None, rng=random.Random(1), sound=sound)

    def test_scene_is_typed_then_output_and_status_are_printed(self):
        snd = FakeSound()
        v = self.run_file([start(), end(output="collected 2 items\n2 passed", ms=1500)], sound=snd)
        self.assertEqual(v.text, "proj $ make test\ncollected 2 items\n2 passed\n[ok (1.5s)]")
        self.assertEqual(v.processed, 1)
        self.assertEqual(v.queue, [])
        self.assertEqual(snd.played, [])  # quiet records: no sound for the command, none for the output
        scr = self.screens()
        self.assertTrue(any("proj $ mak" in s and "make test" not in s for s in scr), "the command is typed")
        typed = next(i for i, s in enumerate(scr) if "proj $ make test" in s)
        running = next(i for i, s in enumerate(scr) if "running" in s)
        printed = next(i for i, s in enumerate(scr) if "2 passed" in s)
        self.assertTrue(typed <= running < printed)
        self.assertTrue(any("collected 2 items" in s and "2 passed" not in s for s in scr), "output comes line by line")
        self.assertFalse(any("collected" in s and "running" in s for s in scr))  # "running" is gone once it ended
        self.assertIn("terminal", scr[-1].split("\n")[0])  # the header says what is on screen
        self.assertIn("main", scr[-1].split("\n")[0])
        raw = "".join(self.frames)
        self.assertIn(plain.C_PROMPT + "proj $", raw)
        self.assertIn(plain.C_OK + "[ok (1.5s)]", raw)
        for line in scr[-1].split("\n"):
            self.assertLessEqual(sum(plain.cwidth(c) for c in line), 70)

    def test_powershell_prompt_failure_status_and_no_syntax_colors(self):
        v = self.run_file([start(shell="powershell", command="Get-Item x  # def return", cwd="C:\\w\\my proj\\"),
                           end(output="not found", failed=True, exit=1)])
        self.assertEqual(v.text, "my proj PS> Get-Item x  # def return\nnot found\n[exit 1]")
        raw = "".join(self.frames)
        self.assertIn(plain.C_FAIL + "[exit 1]", raw)
        self.assertNotIn(plain.C_KW, raw)   # a terminal is not source code: `def` / `return` stay plain

    def test_multi_line_command_crlf_and_escape_sequences(self):
        v = self.run_file([start(command="python - <<'EOF'\r\nprint(1)\r\nEOF"),
                           end(output="one\r\ntwo\x1b]0;evil\x07\r\n… 7 more lines …\nlast", truncated=7)])
        self.assertEqual(v.text, "proj $ python - <<'EOF'\nprint(1)\nEOF\none\ntwo\x1b]0;evil\x07\n… 7 more lines …\nlast\n[ok]")
        raw = "".join(self.frames)
        import re
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw).count("\x1b"), 0)  # never raw on the screen
        self.assertNotIn("\x07", raw)
        self.assertNotIn("\r\n\r", raw)
        self.assertIn("\\x1b]0;evil\\x07", plain.strip_ansi(raw))

    def test_the_end_can_arrive_while_the_scene_waits(self):
        v = self.viewer()
        calls = []

        def poll():
            calls.append(1)
            if len(calls) == 5:
                v.feed(end(output="late but in time"))
        v.poll = poll
        self.play(v, [start()])
        self.assertEqual(len(calls), 5)
        self.assertEqual(v.text, "proj $ make test\nlate but in time\n[ok]")
        self.assertTrue(any("running..." in s for s in self.screens()))

    def test_a_missing_end_does_not_block_and_a_late_end_is_a_compact_block(self):
        v = self.viewer()
        polls = []
        v.poll = lambda: polls.append(1)
        self.play(v, [start(command="npm run build\n--second line")])
        self.assertEqual(len(polls), int(plain.TERM_WAIT_MAX * 1000 / plain.TERM_POLL_MS) + 1)  # gave up at the limit
        self.assertEqual(v.text, "proj $ npm run build\n--second line\n[still running: its output is shown when it ends]")
        self.assertEqual((v.processed, v.term_open), (1, {}))
        long_out = "\n".join("o%d" % i for i in range(1, 31))
        self.assertEqual(v.feed(end(output=long_out, exit=1, failed=True, ms=900000)), "queued")
        self.play(v, [])
        tail = v.text.split("is shown when it ends]\n\n")[1].split("\n")
        self.assertEqual(tail[0], "output of: npm run build")
        self.assertEqual(tail[1:9] + tail[-4:], ["o%d" % i for i in range(1, 9)] + ["o28", "o29", "o30", "[exit 1 (15m00s)]"])
        self.assertEqual(tail[9], "… 19 more lines …")
        self.assertEqual(len(tail), 1 + plain.TERM_BLOCK_LINES + 1)
        self.assertIsNone(v.feed(end(output="again")))  # a duplicate end is dropped
        self.assertEqual(v.queue, [])

    def test_a_waiting_scene_gives_way_when_something_is_queued_behind_it(self):
        f = os.path.join(self.tmp, "a.py")
        v = self.viewer()
        polls = []

        def poll():
            polls.append(1)
            if len(polls) == 2:
                v.feed(edit(f, "x = 1\n"))
        v.poll = poll
        v.feed(start())
        v.process(v.queue.pop(0))
        self.assertIn("still running", v.text)
        self.assertLess(len(polls), plain.TERM_WAIT_BUSY * 1000 / plain.TERM_POLL_MS + 3)  # ~3 s, not 120
        self.assertEqual([e["tool"] for e in v.queue], ["Write"])
        v.feed(end(output="done at last"))
        self.assertEqual([e.get("phase") or e["tool"] for e in v.queue], ["Write", "end"])  # queue order is kept
        self.play(v, [])
        self.assertEqual(v.text, "output of: make test\ndone at last\n[ok]")  # the edit screen is not reused

    def test_an_end_whose_start_was_never_seen_is_a_compact_block(self):
        v = self.run_file([end("ghost", output="orphan output", shell="powershell")])
        self.assertEqual(v.text, "output of an earlier PowerShell command\norphan output\n[ok]")
        v = self.viewer()
        self.play(v, [end("g2", output="first"), start("g2")])  # the start came after its end: one line, no scene
        self.assertEqual(v.text, "output of an earlier shell command\nfirst\n[ok]")
        self.assertEqual(len(v.acts), 1)
        self.assertIn("make test", v.acts[0])

    def test_a_scene_never_interrupts_an_edit_and_plays_in_queue_order(self):
        f = os.path.join(self.tmp, "a.py")
        with open(f, "w") as fh:
            fh.write("x = 1\ny = 2\n")
        v = self.run_file([edit(f, "x = 1\ny = 2\n"), start(), end(), edit(f, "x = 1\ny = 2\n", ts=time.time() + 1)])
        self.assertEqual((v.text, v.processed), ("x = 1\ny = 2\n", 3))
        scr = self.screens()
        first_scene = next(i for i, s in enumerate(scr) if "proj $" in s)
        self.assertTrue(any("y = 2" in s for s in scr[:first_scene]), "the first edit is complete before the scene")
        self.assertFalse(any("proj $" in s and "x = 1" in s for s in scr))  # one screen at a time, no mix
        last_scene = max(i for i, s in enumerate(scr) if "[ok]" in s)
        self.assertTrue(any("x = 1" in s for s in scr[last_scene + 1:]))

    def test_long_queue_degrades_scenes_to_activity_lines(self):
        a = os.path.join(self.tmp, "a.py")
        with open(a, "w") as fh:
            fh.write("final\n")
        v = self.viewer()
        for e in [start("s1"), end("s1", summary="=> exit 1", failed=True, exit=1), start("s2", command="sleep 5")] \
                + [edit(a, "v%d\n" % i) for i in range(40)] + [end("old", output="an orphan")]:
            v.feed(e)
        self.assertEqual(len(v.queue), 43)
        self.assertEqual(v.skip_ahead(), 39)
        self.assertEqual([e["tool"] for e in v.queue], ["Jump"])
        self.assertEqual([l.split("  ", 3)[3] for l in v.acts], ["make test", "=> exit 1", "sleep 5", "=> ok"])
        self.assertEqual(v.feed(end("s2", summary="=> ok (5.0s)")), "activity")  # its end: one line too, no block
        self.assertEqual(v.queue[-1]["tool"], "Jump")
        self.play(v, [])
        self.assertEqual(v.text, "final\n")
        self.assertEqual((v.term_open, v.term_ends), ({}, {}))

    def test_run_with_a_long_queue_types_no_scene(self):
        a = os.path.join(self.tmp, "a.py")
        with open(a, "w") as fh:
            fh.write("final\n")
        evs = [start(), end()] + [edit(a, "v%d\n" % i) for i in range(40)]
        v = self.run_file(evs)
        self.assertEqual(v.text, "final\n")
        shown = "".join(self.screens())
        self.assertNotIn("proj $", shown)
        self.assertIn("make test", shown)  # as an activity line

    def test_setting_off_in_the_viewer_shows_the_old_one_liner(self):
        os.environ["CUCKCODING_NO_TERMINAL"] = "1"
        v = self.viewer()
        self.assertEqual([v.feed(start()), v.feed(end(output="SHOULD NOT SHOW"))], ["activity", None])
        self.assertEqual((v.queue, len(v.acts)), ([], 1))
        self.assertIn("Bash  make test", v.acts[0])
        self.assertNotIn("SHOULD NOT SHOW", "".join(self.screens()))

    def test_malformed_terminal_records_fall_back_to_a_line(self):
        v = self.viewer()
        bad = [start(id=None), start(id=5), start(command=None), start(command=["x"]), end(ref=None), end(output=7),
               dict(start(), phase="middle"), dict(start(), tool=""), dict(end(), tool=None)]
        self.assertEqual([v.feed(e) for e in bad], ["activity"] * 7 + [None, None])
        self.assertEqual(v.queue, [])
        v.process(start(id="x1", cwd=5, command="ok", agent=None, shell=9))  # odd fields never raise
        self.assertEqual(v.processed, 1)

    def test_demo_contains_a_terminal_scene(self):
        from cuckcoding import demo
        evs, files = demo.build(self.tmp)
        v = self.run_file(evs)
        with open(files[0], encoding="utf-8") as f:
            self.assertEqual(v.text, f.read())
        shown = "".join(self.screens())
        self.assertIn("$ python hello.py", shown)
        self.assertIn("Hello, World!\n[ok (0.1s)]", shown)


# ---- typing.lua, headless ---------------------------------------------------------------------------------
NVIM = shutil.which("nvim")


@unittest.skipUnless(NVIM, "needs Neovim")
class LuaScene(Sandbox):
    def nvim(self, events, timeout=60, **env):
        ev = os.path.join(self.tmp, "ev.jsonl")
        self.dump = os.path.join(self.tmp, "dump.txt")
        self.dbg = os.path.join(self.tmp, "dbg.log")
        for p in (self.dump, self.dbg):
            if os.path.exists(p):
                os.remove(p)
        with open(ev, "w", encoding="utf-8", newline="") as f:
            f.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
        e = dict(os.environ, CUCKCODING_EVENTS=ev, CUCKCODING_REPLAY="5", CUCKCODING_DUMP=self.dump,
                 CUCKCODING_HOME=self.data, CUCKCODING_DEBUG=self.dbg, CUCKCODING_SPEED="200")
        e.update(env)
        r = subprocess.run([NVIM, "--headless", "-n", "-u", os.path.join(LIB, "typing.lua")], env=e,
                           capture_output=True, timeout=timeout)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.dump, encoding="utf-8", newline="") as f:  # newline="": a "\r" (^M) must show up here
            out = f.read()
        with open(self.dbg, encoding="utf-8", errors="replace") as f:
            self.log_text = f.read()
        self.assertNotIn("ERROR", self.log_text)
        return out

    def test_scene_text_status_and_no_carriage_returns(self):
        out = self.nvim([start(command="python - <<'EOF'\r\nprint(1)\r\nEOF"),
                         end(output="one\r\ntab\there\r\n… 7 more lines …\nlast\x1b[0m\rx", ms=1500)])
        self.assertEqual(out, "proj $ python - <<'EOF'\nprint(1)\nEOF\none\ntab    here\n… 7 more lines …\n"
                              "last\\x1b[0m\\x0dx\n[ok (1.5s)]")
        self.assertNotIn("\r", out)
        self.assertIn("done terminal c1", self.log_text)

    def test_powershell_prompt_and_exit_code(self):
        out = self.nvim([start(shell="powershell", command="Get-Item x", cwd="C:\\w\\my proj\\"),
                         end(output="not found", failed=True, exit=1)])
        self.assertEqual(out, "my proj PS> Get-Item x\nnot found\n[exit 1]")

    def test_scene_between_edits_keeps_queue_order(self):
        f = os.path.join(self.tmp, "t.py")
        with open(f, "w") as fh:
            fh.write("x = 1\n")
        out = self.nvim([edit(f, "x = 1\n"), start(), end(), edit(f, "x = 1\n")])
        self.assertEqual(out, "x = 1\n")
        log = self.log_text
        self.assertLess(log.index("done Write"), log.index("done terminal c1"))
        self.assertLess(log.index("done terminal c1"), log.rindex("done Write"))

    def test_missing_end_does_not_block_and_orphan_end_is_a_block(self):
        t0 = time.time()
        out = self.nvim([start(command="npm run build"), end("ghost", output="\n".join("o%d" % i for i in range(1, 31)),
                                                             failed=True, exit=2)])
        self.assertLess(time.time() - t0, 30)  # TERM_WAIT_BUSY (3 s of viewer time), not forever
        lines = out.split("\n")
        self.assertEqual(lines[:2], ["proj $ npm run build", "[still running: its output is shown when it ends]"])
        self.assertEqual(lines[2:4], ["", "output of an earlier shell command"])
        self.assertEqual(lines[4:12] + lines[-4:], ["o%d" % i for i in range(1, 9)] + ["o28", "o29", "o30", "[exit 2]"])
        self.assertEqual(lines[12], "… 19 more lines …")
        self.assertIn("stopped waiting for c1", self.log_text)

    def test_missing_end_alone_times_out(self):
        out = self.nvim([start()])  # nothing queued behind it: TERM_WAIT_MAX (120 s of viewer time at speed 200)
        self.assertEqual(out, "proj $ make test\n[still running: its output is shown when it ends]")

    def test_long_queue_degrades_scenes_to_activity_lines(self):
        f = os.path.join(self.tmp, "t.py")
        with open(f, "w") as fh:
            fh.write("final\n")
        evs = [start(), end()] + [edit(f, "v%d\n" % i) for i in range(40)]
        evs[-1]["content"] = "final\n"
        out = self.nvim(evs)
        self.assertEqual(out, "final\n")
        self.assertNotIn("done terminal", self.log_text)
        self.assertIn("skipped 39", self.log_text)

    def test_setting_off_shows_one_activity_line(self):
        out = self.nvim([start(), end(output="SHOULD NOT SHOW")], CUCKCODING_NO_TERMINAL="1")
        lines = out.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("Bash  make test", lines[0])

    def test_malformed_terminal_records_do_not_kill_the_loop(self):
        out = self.nvim([start(id=None), start(command=None), end(ref=5), end(output=None), dict(start(), phase=3),
                         start("ok1", cwd=7, shell=None, agent={"a": 1}), end("ok1", output="fine", exit="x", ms="y")])
        self.assertEqual(out, "$ make test\nfine\n[ok]")


if __name__ == "__main__":
    unittest.main()
