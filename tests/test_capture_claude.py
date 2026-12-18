"""Claude capture: H-2 (failed/denied edits), the real-transcript tool matrix, hook agent labels."""
import os
import json
import time
import unittest
from unittest import mock

from test_pipeline import Base, tu, tr

# Tool names and input KEY names sampled from the newest real transcripts (content scrubbed to dummy values).
REAL_KEYS = {
    "Agent": ["description", "model", "prompt", "run_in_background", "subagent_type"],
    "AskUserQuestion": ["__unparsedToolInput", "questions"],
    "Bash": ["command", "dangerouslyDisableSandbox", "description", "run_in_background", "timeout"],
    "Edit": ["file_path", "new_string", "old_string", "replace_all"],
    "ListAgents": [],
    "Monitor": ["command", "description", "timeout_ms"],
    "Read": ["file_path", "limit", "offset"],
    "ReadNotifications": [],
    "SendMessage": ["content", "message", "notify_when_idle", "recipient", "recipient_kind", "summary", "to", "type"],
    "SendUserFile": ["caption", "display", "files", "status"],
    "Skill": ["args", "skill"],
    "TaskStop": ["task_id"],
    "ToolSearch": ["max_results", "query"],
    "Write": ["content", "file_path"],
    "mcp__srv__download_file_content": ["fileId"],
    "mcp__srv__search_files": ["excludeContentSnippets", "pageSize", "pageToken", "query"],
    "mcp__Claude_Browser__browser_batch": ["actions"],
    "mcp__Claude_Browser__computer": ["action", "scale"],
    "mcp__Claude_Browser__javascript_tool": ["action", "tabId", "text"],
    "mcp__Claude_Browser__tabs_context": [],
    "mcp__ccd_session__start_session": ["background", "branch_name", "context", "cwd", "initiation", "model", "name",
                                        "prompt", "title", "use_worktree", "wake_when_done"],
    "mcp__ccd_session_mgmt__get_usage": [],
    "mcp__ccd_turn__update_plan": ["advance", "done", "intro", "items", "scope", "start"],
    "mcp__ccd_turn__wrap_up": ["actions", "ask", "blocked", "recap"],
    "mcp__claude-artifacts__read_file": ["limit", "offset", "path", "slug"],
    "mcp__terminal__run_in_terminal": ["command", "cwd", "tab_id", "title"],
    "mcp__visualize__show_widget": ["loading_messages", "title", "widget_code"],
    "BrandNewUnknownTool": ["alpha", "beta"],
    "mcp__some_future__tool": ["x"],
}
PATHKEYS = {"file_path": "/w/dir/file.txt", "path": "/w/dir", "cwd": "/w"}


def dummy(tool, keys):
    ti = {}
    for k in keys:
        ti[k] = PATHKEYS.get(k) if k in PATHKEYS else ({"a": [1, 2]} if k in ("actions", "items", "questions", "files")
                                                       else ("dummy-%s" % k))
    if tool == "Edit":
        ti["replace_all"] = False
    return ti


class RealMatrix(Base):
    def calls(self):
        return [("toolu_r%02d" % i, n, dummy(n, k)) for i, (n, k) in enumerate(sorted(REAL_KEYS.items()))]

    def check(self, evs):
        by = {}
        for e in evs:
            by.setdefault(e["id"].split("#")[0], []).append(e)
        self.assertEqual([len(by.pop(t + ":out", [])) for t, n, _i in self.calls() if n == "Bash"], [1])  # its end
        self.assertEqual(len(by), len(REAL_KEYS))
        for tid, name, _inp in self.calls():
            es = by[tid]
            self.assertEqual(len(es), 1, name)
            if name in ("Edit", "Write"):
                self.assertEqual((es[0]["kind"], es[0]["quiet"]), ("edit", False), name)
            else:
                self.assertEqual((es[0]["kind"], es[0]["quiet"], es[0]["tool"]), ("activity", True, name))
                self.assertTrue(es[0]["summary"] or not REAL_KEYS[name], name)

    def test_transcript(self):
        self.write(os.path.join(self.proj, "s.jsonl"), "".join(tu(t, n, i) for t, n, i in self.calls()))
        self.poll(3)
        self.check(self.events())

    def test_hook_then_transcript_and_back(self):
        calls = self.calls()
        for t, n, i in calls[:15]:  # hook first
            for ev in ("PreToolUse", "PostToolUse"):
                self.hook(ev, n, i, tid=t)
        self.write(os.path.join(self.proj, "s.jsonl"), "".join(tu(t, n, i) for t, n, i in calls))
        self.poll(3)
        for t, n, i in calls[15:]:  # transcript first
            for ev in ("PreToolUse", "PostToolUse"):
                self.hook(ev, n, i, tid=t)
        self.check(self.events())


class FailedEdits(Base):
    EDIT = {"file_path": "/w/a.py", "old_string": "a", "new_string": "b"}

    def assert_failed_only(self, tid):
        self.assertEqual(self.edits(), [])
        acts = [a for a in self.activity() if a["id"] == tid + "!"]
        self.assertEqual(len(acts), 1)
        self.assertTrue(acts[0]["summary"].startswith("failed:"))

    def test_held_until_result_then_shown(self):
        f = os.path.join(self.proj, "s.jsonl")
        self.write(f, tu("toolu_h", "Edit", self.EDIT, result=None))
        self.poll(2)
        self.assertEqual(self.events(), [])  # nothing is shown as applied before the result
        self.write(f, tr("toolu_h"), "a")
        self.poll(2)
        self.assertEqual([e["id"] for e in self.edits()], ["toolu_h#0"])

    def test_is_error_in_later_chunk(self):
        f = os.path.join(self.proj, "s.jsonl")
        self.write(f, tu("toolu_e", "Write", {"file_path": "/w/x", "content": "c"}, result=None))
        self.poll(2)
        self.write(f, tr("toolu_e", error=True, text="<tool_use_error>File has not been read yet</tool_use_error>"), "a")
        self.poll(3)
        self.assert_failed_only("toolu_e")

    def test_denied_by_user(self):
        f = os.path.join(self.proj, "s.jsonl")
        self.write(f, tu("toolu_d", "Edit", self.EDIT, result=None)
                   + tr("toolu_d", error=True, text="The user doesn't want to proceed with this tool use."))
        self.poll(3)
        self.assert_failed_only("toolu_d")

    def test_subagent_failed_edit(self):
        sub = os.path.join(self.proj, "sess", "subagents")
        self.write(os.path.join(sub, "agent-fff666.meta.json"), json.dumps({"description": "worker"}))
        self.write(os.path.join(sub, "agent-fff666.jsonl"), tu("toolu_sf", "Edit", self.EDIT, result="error"))
        self.poll(3)
        self.assert_failed_only("toolu_sf")
        self.assertEqual(self.activity()[0]["agent"], "sub:worker [fff666]")

    def test_multiedit_failed_is_one_line_not_n_edits(self):
        f = os.path.join(self.proj, "s.jsonl")
        self.write(f, tu("toolu_m", "MultiEdit", {"file_path": "/w/m", "edits": [
            {"old_string": "1", "new_string": "2"}, {"old_string": "3", "new_string": "4"}]}, result="error"))
        self.poll(3)
        self.assert_failed_only("toolu_m")

    def test_hook_got_there_first_then_error_result_adds_nothing_applied(self):
        # PostToolUse only fires on success: if it fired, the edit happened; the transcript must not add a second edit
        self.hook("PostToolUse", "Edit", self.EDIT, tid="toolu_ok")
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_ok", "Edit", self.EDIT))
        self.poll(3)
        self.assertEqual([e["id"] for e in self.edits()], ["toolu_ok#0"])

    def test_unverified_edit_expires_and_is_never_emitted(self):
        from cuckcoding import claude_watch
        f = os.path.join(self.proj, "s.jsonl")
        self.write(f, tu("toolu_x", "Edit", self.EDIT, result=None))
        self.poll(2)
        with mock.patch.object(claude_watch, "PEND_TTL", -1):
            self.poll(2)
        self.write(f, tr("toolu_x"), "a")
        self.poll(2)
        self.assertEqual(self.events(), [])

    def test_activity_tools_are_not_held(self):
        f = os.path.join(self.proj, "s.jsonl")
        self.write(f, tu("toolu_b", "Bash", {"command": "make"}, result=None))
        self.poll(2)
        self.assertEqual([e["id"] for e in self.activity()], ["toolu_b"])


class HookLabels(Base):
    def test_hook_label_uses_meta_json_of_the_subagent(self):
        tp = os.path.join(self.proj, "sess.jsonl")
        meta = os.path.join(self.proj, "sess", "subagents", "agent-abc123xyz.meta.json")
        self.write(meta, json.dumps({"description": "do things"}))
        self.hook("PreToolUse", "Read", {"file_path": "/w/x"}, tid="toolu_l", agent_id="abc123xyz",
                  transcript_path=tp)
        self.assertEqual(self.events()[0]["agent"], "sub:do things [abc123]")

    def test_hook_label_without_meta_falls_back_to_agent_type(self):
        self.hook("PreToolUse", "Read", {"file_path": "/w/x"}, tid="toolu_l2", agent_id="zz9988ww", agent_type="Explore")
        self.assertEqual(self.events()[0]["agent"], "sub:Explore [zz9988]")

    def test_label_text_is_sanitized(self):
        sub = os.path.join(self.proj, "sess", "subagents")
        self.write(os.path.join(sub, "agent-eee555.meta.json"), json.dumps({"description": "x\x1b]52;c;QQ==\x07y"}))
        self.write(os.path.join(sub, "agent-eee555.jsonl"), tu("toolu_san", "Read", {"file_path": "/w/a"}))
        self.poll(3)
        ag = self.events()[0]["agent"]
        self.assertNotIn("\x1b", ag)
        self.assertIn("\\x1b", ag)
        self.assertNotIn("\x1b", self.log())

    def test_sensitive_and_secret_content_never_stored(self):
        self.hook("PostToolUse", "Write", {"file_path": "/w/.env", "content": "TOKEN=abc123456789"}, tid="toolu_s1")
        self.hook("PostToolUse", "Write", {"file_path": "/w/notes.txt", "content": "AKIAIOSFODNN7EXAMPLE"}, tid="toolu_s2")
        self.write(os.path.join(self.proj, "s.jsonl"), tu("toolu_s3", "Write", {"file_path": "/w/.npmrc", "content": "_authToken=zzz999"}))
        self.poll(3)
        blob = json.dumps(self.events()) + self.log()
        for s in ("abc123456789", "AKIAIOSFODNN7EXAMPLE", "zzz999"):
            self.assertNotIn(s, blob)
        self.assertEqual(len(self.edits()), 3)


if __name__ == "__main__":
    unittest.main()
