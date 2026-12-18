"""Every Claude Code tool call must reach events.jsonl exactly once, whichever input path sees it."""
import os
import sys
import json
import time
import shutil
import subprocess
import unittest
import contextlib
import io

from helpers import Sandbox, LIB, symlink_or_skip

# Tool names and input shapes sampled (structure only, content scrubbed) from real transcripts, plus extras.
MATRIX = [
    ("Agent", {"description": "Fix thing", "model": "sonnet", "prompt": "do it"}),
    ("Bash", {"command": "ls -la", "description": "list"}),
    ("PowerShell", {"command": "Get-ChildItem", "description": "list"}),
    ("Edit", {"file_path": "/w/a.py", "old_string": "a", "new_string": "b", "replace_all": False}),
    ("Monitor", {"command": "tail -f x", "description": "watch", "timeout_ms": 1000}),
    ("Read", {"file_path": "/w/a.py", "limit": 10}),
    ("SendMessage", {"to": "x", "message": "hi", "summary": "s"}),
    ("SendUserFile", {"files": ["/w/a"], "caption": "c"}),
    ("SubagentHandback", {"message": "done"}),
    ("TaskStop", {"task_id": "t1"}),
    ("ToolSearch", {"query": "select:Read"}),
    ("Write", {"file_path": "/w/new.py", "content": "x\n"}),
    ("Grep", {"pattern": "foo", "path": "/w"}),
    ("Glob", {"pattern": "**/*.py"}),
    ("WebFetch", {"url": "https://example.com", "prompt": "p"}),
    ("WebSearch", {"query": "cats"}),
    ("Skill", {"skill": "init"}),
    ("TodoWrite", {"todos": [{"content": "a", "status": "pending"}]}),
    ("NotebookEdit", {"notebook_path": "/w/n.ipynb", "cell_id": "c1", "new_source": "print(1)"}),
    ("MultiEdit", {"file_path": "/w/m.py", "edits": [{"old_string": "1", "new_string": "2"},
                                                     {"old_string": "3", "new_string": "4"}]}),
    ("mcp__terminal__run_in_terminal", {"command": "echo hi", "cwd": "/w", "title": "t"}),
    ("mcp__ccd_turn__wrap_up", {"recap": "r"}),
    ("FrobnicateTool", {"weird": {"nested": [1, 2]}, "x": "y"}),
]
EDIT_NAMES = {"Edit", "Write", "NotebookEdit", "MultiEdit"}
SHELL_NAMES = {"Bash", "PowerShell"}  # shown as a terminal scene: a start and an end record


def tr(tid, error=False, text="ok"):
    """The user line carrying a tool's result."""
    b = {"type": "tool_result", "tool_use_id": tid, "content": text}
    if error:
        b["is_error"] = True
    return json.dumps({"type": "user", "message": {"role": "user", "content": [b]}}) + "\n"


def tu(tid, name, inp, sid="s1", cwd="/w", ts="2026-01-01T00:00:00Z", result="ok", **extra):
    """An assistant tool_use line, followed by its tool_result line (result="ok" | "error" | None)."""
    d = {"type": "assistant", "sessionId": sid, "cwd": cwd, "timestamp": ts,
         "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}}
    d.update(extra)
    return json.dumps(d) + "\n" + (tr(tid, result == "error") if result else "")


class Base(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        self.claude = os.path.join(self.home, ".claude")
        self.proj = os.path.join(self.claude, "projects", "-w-proj")
        os.makedirs(self.proj)
        os.makedirs(self.data)
        from cuckcoding import watch
        from cuckcoding.claude_watch import ClaudeAdapter
        self.watch = watch
        self.ad = ClaudeAdapter()
        self.poll()  # first poll: nothing existing is replayed

    def poll(self, n=1):
        for _ in range(n):
            self.ad.rescan()
            self.watch.run([self.ad], once=True)

    def write(self, path, text, mode="w"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode, encoding="utf-8", newline="") as f:
            f.write(text)

    def hook(self, ev, tool, inp, tid="toolu_h1", **kw):
        from cuckcoding import claude_watch
        d = {"hook_event_name": ev, "tool_name": tool, "tool_input": inp, "session_id": "s1", "cwd": "/w"}
        if tid:
            d["tool_use_id"] = tid
        d.update(kw)
        claude_watch.handle(d)

    def readfile(self, p):
        with open(p, encoding="utf-8") as f:
            return f.read()

    def by_id(self, prefix):
        return [e for e in self.events() if str(e.get("id", "")).startswith(prefix)]


class TranscriptPaths(Base):
    def check_activity(self, e, label, tool="Read"):
        self.assertEqual((e["kind"], e["quiet"], e["agent"], e["tool"]), ("activity", True, label, tool))

    def test_main_session_transcript(self):
        self.write(os.path.join(self.proj, "sess.jsonl"),
                   tu("toolu_1", "Edit", {"file_path": "/w/a.py", "old_string": "a", "new_string": "b"})
                   + tu("toolu_2", "Read", {"file_path": "/w/a.py"}))
        self.poll(3)
        ev = self.events()
        self.assertEqual(len(ev), 2, ev)
        self.assertEqual((ev[0]["kind"], ev[0]["quiet"], ev[0]["agent"], ev[0]["id"]), ("edit", False, "main", "toolu_1#0"))
        self.check_activity(ev[1], "main")
        self.assertEqual(ev[1]["summary"], "/w/a.py")
        self.assertEqual(ev[1]["id"], "toolu_2")

    def test_subagent_transcript(self):
        sub = os.path.join(self.proj, "sess", "subagents")
        self.write(os.path.join(sub, "agent-abc123def.meta.json"), json.dumps({"description": "refactor things"}))
        self.write(os.path.join(sub, "agent-abc123def.jsonl"), tu("toolu_s1", "Grep", {"pattern": "x"}))
        self.poll(2)
        ev = self.events()
        self.assertEqual(len(ev), 1)
        self.check_activity(ev[0], "sub:refactor things [abc123]", "Grep")

    def test_nested_depth_subagent(self):
        sub = os.path.join(self.proj, "sess", "subagents", "agent-aaa111", "subagents")
        self.write(os.path.join(sub, "agent-bbb222.meta.json"), json.dumps({"description": "deep one"}))
        self.write(os.path.join(sub, "agent-bbb222.jsonl"), tu("toolu_n1", "Bash", {"command": "echo hi"}))
        self.poll(2)
        ev = self.events()
        self.assertEqual([e["id"] for e in ev], ["toolu_n1", "toolu_n1:out"])  # a command: start + end
        for e in ev:
            self.check_activity(e, "sub:deep one [bbb222]", "Bash")

    def test_background_agent_meta_agenttype_only(self):
        sub = os.path.join(self.proj, "sess", "subagents")
        self.write(os.path.join(sub, "agent-ccc333.meta.json"),
                   json.dumps({"agentType": "general-purpose", "requestShape": "background"}))
        self.write(os.path.join(sub, "agent-ccc333.jsonl"), tu("toolu_b1", "WebSearch", {"query": "q"}, isSidechain=True))
        self.poll(2)
        ev = self.events()
        self.assertEqual(len(ev), 1)
        self.check_activity(ev[0], "sub:general-purpose [ccc333]", "WebSearch")

    def test_created_after_start_and_old_history_not_replayed(self):
        old = os.path.join(self.proj, "old.jsonl")
        self.write(old, tu("toolu_old", "Read", {"file_path": "/old"}))
        os.utime(old, (time.time() - 100, time.time() - 100))
        self.ad = type(self.ad)()
        self.poll()  # existing at start: idle
        self.assertEqual(self.events(), [])
        self.write(old, tu("toolu_new", "Read", {"file_path": "/new"}), "a")
        self.write(os.path.join(self.proj, "fresh.jsonl"), tu("toolu_fresh", "Read", {"file_path": "/fresh"}))
        self.poll(3)
        self.assertEqual(sorted(e["id"] for e in self.events()), ["toolu_fresh", "toolu_new"])

    def test_project_path_with_spaces(self):
        d = os.path.join(self.claude, "projects", "-Users-m-My Project (v2)", "sess dir", "subagents")
        self.write(os.path.join(d, "agent-ddd444.jsonl"), tu("toolu_sp", "Read", {"file_path": "/a b/c d.txt"}, cwd="/a b"))
        self.poll(2)
        ev = self.events()
        self.assertEqual((len(ev), ev[0]["summary"], ev[0]["cwd"]), (1, "/a b/c d.txt", "/a b"))

    def test_non_git_cwd(self):
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_ng", "Bash", {"command": "pwd"}, cwd="/definitely/not/git"))
        self.poll(2)
        ev = self.events()
        self.assertEqual((len(ev), ev[0]["cwd"], ev[0]["summary"]), (2, "/definitely/not/git", "pwd"))
        self.assertEqual((ev[1]["cwd"], ev[1]["ref"]), ("/definitely/not/git", "toolu_ng"))

    def test_claude_config_dir(self):
        cfg = os.path.join(self.tmp, "custom-claude")
        os.environ["CLAUDE_CONFIG_DIR"] = cfg
        from cuckcoding import common
        self.assertEqual(common.claude_dir(), cfg)
        os.makedirs(cfg)
        self.assertIn("claude", common.enabled_adapters())
        self.write(os.path.join(cfg, "projects", "p", "s.jsonl"), tu("toolu_cfg", "Read", {"file_path": "/c"}))
        self.poll(2)
        self.assertEqual([e["id"] for e in self.events()], ["toolu_cfg"])

    def test_watchlist_path_outside_projects(self):
        out = os.path.join(self.tmp, "elsewhere", "weird.jsonl")
        self.write(out, tu("toolu_w1", "Read", {"file_path": "/w/old"}))  # history: never replayed
        self.hook("PreToolUse", "Read", {"file_path": "/w/x"}, tid="toolu_w0", transcript_path=out,
                  agent_transcript_path=out)
        with open(os.path.join(self.data, "watchlist")) as f:
            self.assertEqual(f.read().split(), [out])  # once, even with two keys naming it
        self.poll(2)
        self.write(out, tu("toolu_w2", "Read", {"file_path": "/w/new"}), "a")
        self.poll(3)
        ids = sorted(e["id"] for e in self.events())
        self.assertEqual(ids, ["toolu_w0", "toolu_w2"])
        self.assertTrue(all(e["agent"] == "main" for e in self.events()))

    def test_sidechain_line_in_main_file_gets_sub_label(self):
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_sc", "Read", {"file_path": "/x"}, isSidechain=True, agentId="zzz999aaa"))
        self.poll(2)
        self.assertEqual(self.events()[0]["agent"], "sub:zzz999aa")

    def test_discovery_is_cheap_on_big_tree(self):
        for i in range(150):
            for j in range(3):
                self.write(os.path.join(self.claude, "projects", "p%d" % i, "s%d" % j, "subagents", "agent-%d.jsonl" % j), "{}\n")
        self.poll()
        self.assertEqual(len(self.ad.files), 450)
        t = time.time()
        for _ in range(20):
            self.ad.poll()  # nothing is due: no listing, no stat of idle files
        self.assertLess((time.time() - t) / 20, 0.02)
        for i in range(150):  # vanished transcripts are pruned from the state
            shutil.rmtree(os.path.join(self.claude, "projects", "p%d" % i))
        self.poll()
        self.assertEqual(len(self.ad.files), 0)
        self.assertEqual(self.ad._idle, {})


class Matrix(Base):
    def calls(self):
        return [("toolu_m%02d" % i, n, inp) for i, (n, inp) in enumerate(MATRIX)]

    def check(self, evs):
        by = {}
        for e in evs:
            by.setdefault(e["id"].split("#")[0], []).append(e)
        shells = 0
        for tid, name, inp in self.calls():
            es = by.get(tid)
            self.assertIsNotNone(es, name)
            if name in EDIT_NAMES:
                self.assertTrue(all(e["kind"] == "edit" and e["quiet"] is False for e in es), name)
                self.assertEqual(len(es), 2 if name == "MultiEdit" else 1, name)
            else:
                self.assertEqual(len(es), 1, name)
                e = es[0]
                self.assertEqual((e["kind"], e["quiet"], e["tool"]), ("activity", True, name))
                self.assertTrue(e["summary"], name)
                self.assertLessEqual(len(e["summary"]), 160)
                if name in SHELL_NAMES:  # a terminal scene: this start record plus exactly one end record
                    shells += 1
                    self.assertEqual((e.get("scene"), e.get("phase")), ("terminal", "start"), name)
                    ends = by.get(tid + ":out")
                    self.assertEqual(len(ends or []), 1, name)
                    self.assertEqual((ends[0]["kind"], ends[0]["phase"], ends[0]["ref"]), ("activity", "end", tid))
                else:
                    self.assertNotIn("scene", e, name)
        self.assertEqual(len(by), len(MATRIX) + shells)

    def test_transcript_matrix(self):
        self.write(os.path.join(self.proj, "m.jsonl"), "".join(tu(t, n, i) for t, n, i in self.calls()))
        self.poll(3)
        self.check(self.events())

    def test_hook_matrix(self):
        for t, n, i in self.calls():
            for ev in ("PreToolUse", "PostToolUse"):
                self.hook(ev, n, i, tid=t)
        self.check(self.events())

    def test_hook_then_transcript_matrix(self):
        for t, n, i in self.calls():
            for ev in ("PreToolUse", "PostToolUse"):
                self.hook(ev, n, i, tid=t)
        self.write(os.path.join(self.proj, "m.jsonl"), "".join(tu(t, n, i) for t, n, i in self.calls()))
        self.poll(3)
        self.check(self.events())

    def test_transcript_then_hook_matrix(self):
        self.write(os.path.join(self.proj, "m.jsonl"), "".join(tu(t, n, i) for t, n, i in self.calls()))
        self.poll(3)
        for t, n, i in self.calls():
            for ev in ("PreToolUse", "PostToolUse"):
                self.hook(ev, n, i, tid=t)
        self.check(self.events())

    def test_secrets_are_redacted_in_summary(self):
        self.hook("PreToolUse", "Bash", {"command": "curl -H 'Authorization: Bearer abcdefghijklmnopqrstuv' x"}, tid="toolu_sec")
        self.assertNotIn("abcdefghijklmnop", json.dumps(self.events()))


class Dedupe(Base):
    EDIT = ("Edit", {"file_path": "/w/a.py", "old_string": "a", "new_string": "b"})
    ACT = ("Bash", {"command": "make"})

    def fire(self, name, inp, tid):
        if name == "Edit":
            self.hook("PostToolUse", name, inp, tid=tid)
        else:
            self.hook("PreToolUse", name, inp, tid=tid)
            self.hook("PostToolUse", name, inp, tid=tid)

    ONCE = ["toolu_x_Bash", "toolu_x_Bash:out", "toolu_x_Edit#0"]  # the edit; the command's start and end

    def ids(self):
        return sorted(e["id"] for e in self.events())

    def test_hook_only(self):
        for name, inp in (self.EDIT, self.ACT):
            self.fire(name, inp, "toolu_x_" + name)
        self.assertEqual(self.ids(), self.ONCE)

    def test_transcript_only(self):
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_x_Edit", *self.EDIT) + tu("toolu_x_Bash", *self.ACT))
        self.poll(3)
        self.assertEqual(self.ids(), self.ONCE)

    def test_hook_then_transcript(self):
        for name, inp in (self.EDIT, self.ACT):
            self.fire(name, inp, "toolu_x_" + name)
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_x_Edit", *self.EDIT) + tu("toolu_x_Bash", *self.ACT))
        self.poll(3)
        self.assertEqual(self.ids(), self.ONCE)

    def test_transcript_then_hook(self):
        # the transcript line is written BEFORE the tool runs, so this is the common order for slow tools
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_x_Edit", *self.EDIT) + tu("toolu_x_Bash", *self.ACT))
        self.poll(3)
        for name, inp in (self.EDIT, self.ACT):
            self.fire(name, inp, "toolu_x_" + name)
        self.assertEqual(self.ids(), self.ONCE)

    def test_identical_content_different_ids_stay_two(self):
        for order in ("hook", "transcript", "both"):
            for k in range(2):
                self.fire(*self.ACT, tid="toolu_%s_%d" % (order, k)) if order != "transcript" else None
            if order != "hook":
                self.write(os.path.join(self.proj, "%s.jsonl" % order),
                           "".join(tu("toolu_%s_%d" % (order, k), *self.ACT) for k in range(2)))
                self.poll(3)
            self.assertEqual(sorted(e["id"] for e in self.by_id("toolu_%s_" % order)),
                             ["toolu_%s_0" % order, "toolu_%s_0:out" % order,
                              "toolu_%s_1" % order, "toolu_%s_1:out" % order], order)

    def test_identical_edits_different_ids_stay_two(self):
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_e1", *self.EDIT) + tu("toolu_e2", *self.EDIT))
        self.poll(3)
        for t in ("toolu_e1", "toolu_e2"):
            self.fire(*self.EDIT, tid=t)
        self.assertEqual([e["id"] for e in self.events()], ["toolu_e1#0", "toolu_e2#0"])

    def test_same_basename_two_dirs(self):
        for d in ("/a", "/b"):
            self.hook("PostToolUse", "Write", {"file_path": d + "/README.md", "content": "x"}, tid="toolu_r" + d[1])
        self.write(os.path.join(self.proj, "s.jsonl"),
                   tu("toolu_ra", "Write", {"file_path": "/a/README.md", "content": "x"})
                   + tu("toolu_rb", "Write", {"file_path": "/b/README.md", "content": "x"}))
        self.poll(3)
        self.assertEqual(sorted(e["file"] for e in self.events()), ["/a/README.md", "/b/README.md"])

    def test_no_tool_use_id_falls_back_to_content_hash(self):
        # hook without tool_use_id, then the transcript: one event; two identical calls: two events
        for _ in range(2):
            self.hook("PreToolUse", "Bash", {"command": "make"}, tid=None)
        self.hook("PostToolUse", "Bash", {"command": "make"}, tid=None)  # Post without id adds nothing
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_f1", "Bash", {"command": "make"})
                   + tu("toolu_f2", "Bash", {"command": "make"}))
        self.poll(3)
        self.assertEqual(len(self.events()), 2)
        self.assertTrue(all("scene" not in e for e in self.events()))  # no id: the plain line, and no end record
        self.hook("PostToolUse", "Edit", self.EDIT[1], tid=None)
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_f3", *self.EDIT), "a")
        self.poll(3)
        self.assertEqual(len(self.edits()), 1)

    def test_hook_via_real_script_and_debug_dump(self):
        env = dict(os.environ, CUCKCODING_HOOK_DEBUG="1")
        d = {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_use_id": "toolu_real", "session_id": "s", "cwd": "/w",
             "tool_input": {"file_path": "/w/x"}, "transcript_path": "/nowhere/t.jsonl"}
        r = subprocess.run([sys.executable, os.path.join(LIB, "hook.py")], input=json.dumps(d).encode(), env=env,
                           capture_output=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))
        self.assertEqual([e["id"] for e in self.events()], ["toolu_real"])
        dump = json.loads(self.readfile(os.path.join(self.data, "hook-payload-keys.log")).splitlines()[0])
        self.assertTrue(dump["has_tool_use_id"])
        self.assertIn("transcript_path", dump["keys"])
        self.assertNotIn("/w/x", json.dumps(dump))  # keys only, never content


class Robustness(Base):
    def test_partial_line_completed_later(self):
        f = os.path.join(self.proj, "p.jsonl")
        line = tu("toolu_p1", "Read", {"file_path": "/p"})
        self.write(f, "")
        self.poll()
        self.write(f, line[:40], "a")
        self.poll(2)
        self.assertEqual(self.events(), [])
        self.write(f, line[40:], "a")
        self.poll(2)
        self.assertEqual([e["id"] for e in self.events()], ["toolu_p1"])

    def test_garbage_lines_and_bom(self):
        f = os.path.join(self.proj, "g.jsonl")
        self.write(f, "\ufeff" + tu("toolu_g1", "Read", {"file_path": "/1"}) + "not json\n{\"a\":\n\n[1,2]\n\"str\"\n"
                   + "\x00\x01garbage\n" + tu("toolu_g2", "Read", {"file_path": "/2"}))
        self.poll(3)
        self.assertEqual([e["id"] for e in self.events()], ["toolu_g1", "toolu_g2"])

    def test_truncated_or_rotated_file(self):
        f = os.path.join(self.proj, "r.jsonl")
        self.write(f, tu("toolu_r1", "Read", {"file_path": "/1"}) + tu("toolu_r2", "Read", {"file_path": "/2"}))
        self.poll(2)
        self.write(f, tu("toolu_r3", "Read", {"file_path": "/3"}))  # truncated + rewritten, shorter
        self.poll(3)
        self.assertEqual([e["id"] for e in self.events()], ["toolu_r1", "toolu_r2", "toolu_r3"])
        self.write(f, tu("toolu_r1", "Read", {"file_path": "/1"}) + tu("toolu_r4", "Read", {"file_path": "/4"}))
        self.poll(3)  # replayed from the start: r1 is not shown twice
        self.assertEqual([e["id"] for e in self.events()][-1:], ["toolu_r4"])
        self.assertEqual(len(self.events()), 4)

    def test_huge_line_two_concurrent_appenders(self):
        target = os.path.join(self.data, "events.jsonl")
        script = ("import sys, json; sys.path.insert(0, %r)\nfrom cuckcoding import common\n"
                  "ch = sys.argv[1]\nfor i in range(30):\n"
                  "    common.append(sys.argv[2], json.dumps({'c': ch, 'blob': ch * 20000}) + '\\n')\n" % LIB)
        env = dict(os.environ)
        ps = [subprocess.Popen([sys.executable, "-c", script, ch, target], env=env) for ch in "ab"]
        for p in ps:
            self.assertEqual(p.wait(timeout=60), 0)
        with open(target, "rb") as f:
            lines = f.read().split(b"\n")
        self.assertEqual(lines.pop(), b"")
        self.assertEqual(len(lines), 60)
        for ln in lines:
            d = json.loads(ln)
            self.assertEqual(d["blob"], d["c"] * 20000)

    def test_unicode_and_space_filenames(self):
        p = "/tmp/ünï cödé dir/ファイル name (1).txt"
        self.hook("PostToolUse", "Write", {"file_path": p, "content": "héllo ✓\n"}, tid="toolu_u")
        self.assertEqual((self.events()[0]["file"], self.events()[0]["content"]), (p, "héllo ✓\n"))
        self.assertIn("ファイル", self.log())

    def test_file_outside_cwd(self):
        self.hook("PostToolUse", "Write", {"file_path": "/elsewhere/x.txt", "content": "1"}, tid="toolu_o", cwd="/w/proj")
        self.assertEqual((self.events()[0]["file"], self.events()[0]["cwd"]), ("/elsewhere/x.txt", "/w/proj"))

    def test_missing_file_path_is_activity(self):
        for ev in ("PreToolUse", "PostToolUse"):
            self.hook(ev, "Edit", {"old_string": "a", "new_string": "b"}, tid="toolu_nf")
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_nf", "Edit", {"old_string": "a", "new_string": "b"}))
        self.poll(2)
        ev = self.events()
        self.assertEqual((len(ev), ev[0]["kind"], ev[0]["quiet"]), (1, "activity", True))

    def test_notebook_and_multiedit(self):
        self.hook("PostToolUse", "NotebookEdit", {"notebook_path": "/w/n.ipynb", "cell_id": "c9", "new_source": "x=1"}, tid="toolu_nb")
        self.hook("PostToolUse", "MultiEdit", {"file_path": "/w/m.py", "edits": [
            {"old_string": "1", "new_string": "2"}, {"old_string": "3", "new_string": "4", "replace_all": True}]}, tid="toolu_me")
        ev = self.edits()
        self.assertEqual([(e["tool"], e["id"]) for e in ev], [("NotebookEdit", "toolu_nb#0"), ("Edit", "toolu_me#0"), ("Edit", "toolu_me#1")])
        self.assertEqual((ev[0]["file"], ev[0]["new_source"], ev[0]["cell_id"]), ("/w/n.ipynb", "x=1", "c9"))
        self.assertTrue(ev[2]["replace_all"])

    def test_pre_without_post(self):
        self.hook("PreToolUse", "Read", {"file_path": "/w/x"}, tid="toolu_pre1")
        self.hook("PreToolUse", "Edit", {"file_path": "/w/x", "old_string": "a", "new_string": "b"}, tid="toolu_pre2")
        self.assertEqual([e["id"] for e in self.events()], ["toolu_pre1"])  # edit waits for Post / transcript
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_pre2", "Edit", {"file_path": "/w/x", "old_string": "a", "new_string": "b"}))
        self.poll(2)
        self.assertEqual([e["id"] for e in self.events()], ["toolu_pre1", "toolu_pre2#0"])

    def test_failed_tool(self):
        self.hook("PreToolUse", "Edit", {"file_path": "/w/x", "old_string": "a", "new_string": "b"}, tid="toolu_fail1")
        self.hook("PostToolUseFailure", "Edit", {"file_path": "/w/x", "old_string": "a", "new_string": "b"}, tid="toolu_fail1")
        self.hook("PostToolUseFailure", "Read", {"file_path": "/nope"}, tid="toolu_fail2")  # Pre was missed
        ev = self.events()
        self.assertEqual([(e["kind"], e["id"]) for e in ev], [("activity", "toolu_fail1!"), ("activity", "toolu_fail2")])
        self.assertTrue(ev[0]["summary"].startswith("failed:"))
        # transcript: an assistant Edit followed by an error tool_result in the same batch = activity, not typing
        self.write(os.path.join(self.proj, "s.jsonl"),
                   tu("toolu_fail3", "Edit", {"file_path": "/w/y", "old_string": "a", "new_string": "b"}, result=None)
                   + tr("toolu_fail3", error=True))
        self.poll(2)
        last = self.events()[-1]
        self.assertEqual((last["kind"], last["id"]), ("activity", "toolu_fail3!"))

    def test_hook_errors_are_logged_silently(self):
        r = subprocess.run([sys.executable, os.path.join(LIB, "hook.py")], input=b"not json", capture_output=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))
        self.assertIn("JSONDecodeError", self.readfile(os.path.join(self.data, "hook-errors.log")))

    def test_hook_import_failure_is_logged(self):
        lone = os.path.join(self.tmp, "lone")
        os.makedirs(lone)
        shutil.copy(os.path.join(LIB, "hook.py"), lone)  # no cuckcoding package next to it
        r = subprocess.run([sys.executable, os.path.join(lone, "hook.py")], input=b"{}", capture_output=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""))
        self.assertIn("ModuleNotFoundError", self.readfile(os.path.join(self.data, "hook-errors.log")))

    def test_subagent_events_without_tool_are_ignored(self):
        for ev in ("SubagentStart", "SubagentStop"):
            self.hook(ev, "", {}, tid=None, agent_id="abcdef123", agent_type="Explore")
        self.assertEqual(self.events(), [])
