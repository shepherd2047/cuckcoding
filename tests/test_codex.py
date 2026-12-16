import os
import json
import time
import shutil
import unittest

from helpers import Sandbox

PATCH = """*** Begin Patch
*** Add File: src/new.py
+def hello():
+    return 1
*** Update File: src/app.py
@@ def run():
     a = 1
-    b = 2
+    b = 3
+    c = 4
     return a
@@
-x = 0
+x = 9
*** Delete File: old.txt
*** End Patch"""


def poll(ad):
    ad.rescan()
    return ad.poll()


def run_once(ad):
    from cuckcoding import watch
    ad.rescan()
    watch.run([ad], once=True)


def line(typ, payload, ts="2026-12-13T02:58:26.344Z"):
    return json.dumps({"timestamp": ts, "type": typ, "payload": payload}) + "\n"


class CodexTest(Sandbox):
    def test_open_rollout_with_stale_mtime(self):
        from cuckcoding.codex import CodexAdapter
        day = os.path.join(self.home, ".codex", "sessions", "2026", "12", "13")
        os.makedirs(day)
        path = os.path.join(day, "rollout-long-lived.jsonl")

        def append(record):
            with open(path, "a", encoding="utf-8") as f:
                f.write(record)
            # Simulate a Windows writer keeping the handle open past six hours.
            os.utime(path, (1000000000, 1000000000))

        def write(cid):
            return line("response_item", {"type": "custom_tool_call", "name": "apply_patch",
                                          "call_id": cid, "input": PATCH})

        append(line("session_meta", {"cwd": self.home}))
        append(write("history"))
        for stale_at_start in (False, True):
            with self.subTest(stale_at_start=stale_at_start):
                os.utime(path, (1000000000, 1000000000) if stale_at_start else None)
                ad = CodexAdapter()
                self.assertEqual(poll(ad), [])
                cid = "live-" + str(stale_at_start)
                append(write(cid))
                self.assertEqual(poll(ad), [])  # wait for tool output
                append(line("response_item", {"type": "custom_tool_call_output", "call_id": cid}))
                events = poll(ad)
                self.assertEqual(len(events), 3)
                self.assertEqual(events[0]["file"], os.path.join(self.home, "src", "new.py"))
                self.assertEqual(events[0]["id"], "codex:%s#0" % cid)
                os.utime(path, None)  # closing the handle must not replay anything
                self.assertEqual(poll(ad), [])

    def test_active_rollout_keeps_pending_events_when_timestamp_ages_out(self):
        from cuckcoding.codex import CodexAdapter
        day = os.path.join(self.home, ".codex", "sessions")
        os.makedirs(day)
        path = os.path.join(day, "rollout-open.jsonl")
        ad = CodexAdapter()
        poll(ad)
        with open(path, "w", encoding="utf-8") as f:
            f.write(line("session_meta", {"cwd": self.home}))
            f.write(line("response_item", {"type": "custom_tool_call", "name": "apply_patch",
                                           "call_id": "pending", "input": PATCH}))
        self.assertEqual(poll(ad), [])
        os.utime(path, (1000000000, 1000000000))
        with open(path, "a", encoding="utf-8") as f:
            f.write(line("response_item", {"type": "custom_tool_call_output", "call_id": "pending"}))
        os.utime(path, (1000000000, 1000000000))
        self.assertEqual(len(poll(ad)), 3)
        self.assertEqual(poll(ad), [])

    def test_parse_patch(self):
        from cuckcoding.codex import parse_patch
        recs = parse_patch(PATCH, "/w")
        self.assertEqual([r["tool"] for r in recs], ["Write", "Edit", "Edit"])
        self.assertEqual(recs[0]["file"], os.path.normpath("/w/src/new.py"))
        self.assertEqual(recs[0]["content"], "def hello():\n    return 1\n")
        self.assertEqual(recs[1]["old"], "    a = 1\n    b = 2\n    return a")
        self.assertEqual(recs[1]["new"], "    a = 1\n    b = 3\n    c = 4\n    return a")
        self.assertEqual((recs[2]["old"], recs[2]["new"]), ("x = 0", "x = 9"))

    def test_js_wrapped_and_escaped(self):
        from cuckcoding.codex import extract_patches
        js = "text(await tools.apply_patch(`*** Begin Patch\\n*** Add File: a.txt\\n+hi\\n*** End Patch`))"
        p = extract_patches(js)
        self.assertEqual(len(p), 1)
        self.assertIn("\n+hi\n", p[0])

    def test_rollout_follow(self):
        from cuckcoding import watch
        from cuckcoding.codex import CodexAdapter
        day = os.path.join(self.home, ".codex", "sessions", "2026", "12", "13")
        os.makedirs(day)
        f = os.path.join(day, "rollout-2026-12-13T00-00-00-abc.jsonl")
        with open(f, "w") as fh:
            fh.write(line("session_meta", {"id": "abc", "cwd": "/w"}))
        ad = CodexAdapter()
        run_once(ad)
        with open(f, "a") as fh:
            # classic custom tool
            fh.write(line("response_item", {"type": "custom_tool_call", "name": "apply_patch", "call_id": "c1", "input": PATCH}))
            # shell function_call with apply_patch in argv
            fh.write(line("response_item", {"type": "function_call", "name": "shell", "call_id": "c2", "arguments": json.dumps(
                {"command": ["apply_patch", "*** Begin Patch\n*** Add File: z.txt\n+z\n*** End Patch"], "workdir": "/other"})}))
            # older event_msg form, different call
            fh.write(line("event_msg", {"type": "patch_apply_begin", "call_id": "c3", "changes": {
                "/w/q.py": {"type": "update", "unified_diff": "@@ -1,2 +1,2 @@\n keep\n-old\n+new\n"},
                "/w/r.py": {"type": "add", "content": "r\n"}}}))
            # same call as c1 reported again as event -> must not duplicate
            fh.write(line("event_msg", {"type": "patch_apply_begin", "call_id": "c1", "changes": {"/w/src/new.py": {"type": "add", "content": "dup"}}}))
            fh.write(line("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "*** Begin Patch\n*** Add File: nope\n+x\n*** End Patch"}]}))
            fh.write(line("response_item", {"type": "custom_tool_call_output", "call_id": "c1", "output": "Success"}))
            fh.write(line("response_item", {"type": "function_call_output", "call_id": "c2", "output": "Exit code: 0\nWall time: 0.1 seconds"}))
            fh.write(line("event_msg", {"type": "patch_apply_end", "call_id": "c3", "success": True}))
        run_once(ad)
        run_once(ad)
        ev = [e for e in self.events() if e["kind"] == "edit"]
        self.assertEqual(len(ev), 3 + 1 + 2)
        self.assertEqual(ev[0]["agent"], "codex")
        self.assertEqual(ev[0]["file"], os.path.normpath("/w/src/new.py"))
        self.assertEqual(ev[3]["file"], os.path.normpath("/other/z.txt"))
        self.assertEqual((ev[4]["old"], ev[4]["new"]), ("keep\nold", "keep\nnew"))
        self.assertNotIn("nope", self.log())

    def test_holds_until_output(self):
        from cuckcoding import watch
        from cuckcoding.codex import CodexAdapter
        day = os.path.join(self.home, ".codex", "sessions", "2026", "12", "13")
        os.makedirs(day)
        f = os.path.join(day, "rollout-x.jsonl")
        with open(f, "w") as fh:
            fh.write(line("session_meta", {"cwd": "/w"}))
        ad = CodexAdapter()
        run_once(ad)
        with open(f, "a") as fh:
            fh.write(line("response_item", {"type": "custom_tool_call", "name": "apply_patch", "call_id": "k", "input": PATCH}))
        run_once(ad)
        self.assertEqual(self.events(), [])
        with open(f, "a") as fh:
            fh.write(line("response_item", {"type": "custom_tool_call_output", "call_id": "k", "output": "ok"}))
        run_once(ad)
        self.assertEqual(len(self.events()), 3)


class CodexFailureTest(Sandbox):
    """H-2: an apply_patch that failed, was denied, or never reported back is never shown as applied."""

    def setUp(self):
        Sandbox.setUp(self)
        from cuckcoding.codex import CodexAdapter
        day = os.path.join(self.home, ".codex", "sessions", "2026", "12", "13")
        os.makedirs(day)
        self.f = os.path.join(day, "rollout-f.jsonl")
        with open(self.f, "w") as fh:
            fh.write(line("session_meta", {"cwd": "/w"}))
        self.ad = CodexAdapter()
        run_once(self.ad)

    def add(self, *lines):
        with open(self.f, "a") as fh:
            fh.write("".join(lines))
        run_once(self.ad)

    def call(self, cid):
        return line("response_item", {"type": "custom_tool_call", "name": "apply_patch", "call_id": cid, "input": PATCH})

    def check_failed(self, cid, out_line):
        self.add(self.call(cid))
        self.assertEqual(self.events(), [])
        self.add(out_line)
        self.assertEqual(self.edits(), [])
        act = self.activity()
        self.assertEqual(len(act), 1)
        self.assertTrue(act[0]["summary"].startswith("failed:"))
        self.assertEqual(act[0]["id"], "codex:%s!" % cid)

    def test_nonzero_exit_json_metadata(self):
        self.check_failed("k1", line("response_item", {"type": "custom_tool_call_output", "call_id": "k1",
                                                      "output": json.dumps({"output": "boom", "metadata": {"exit_code": 1}})}))

    def test_exit_code_header(self):
        self.check_failed("k2", line("response_item", {"type": "function_call_output", "call_id": "k2",
                                                      "output": "Exit code: 2\nWall time: 0.1 seconds\nOutput:\nx"}))

    def test_verification_failed(self):
        self.check_failed("k3", line("response_item", {"type": "custom_tool_call_output", "call_id": "k3",
                                                      "output": "apply_patch verification failed: Failed to find expected lines"}))

    def test_patch_apply_end_not_success(self):
        self.check_failed("k4", line("event_msg", {"type": "patch_apply_end", "call_id": "k4", "success": False}))

    def test_no_output_is_never_emitted_by_a_timer(self):
        self.add(self.call("k5"))
        time.sleep(0.3)
        for _ in range(3):
            run_once(self.ad)
        self.assertEqual(self.events(), [])

    def test_missing_call_id_does_not_swallow_the_next_idless_call(self):
        n = lambda name: line("response_item", {"type": "custom_tool_call", "name": "apply_patch",
                                                "input": PATCH.replace("src/new.py", name)})
        self.add(n("one.py"), n("two.py"))
        files = [e["file"] for e in self.edits()]
        self.assertIn(os.path.normpath("/w/one.py"), files)
        self.assertIn(os.path.normpath("/w/two.py"), files)

    def test_non_edit_tools_are_one_activity_each_and_web_search(self):
        self.add(line("response_item", {"type": "function_call", "name": "shell", "call_id": "s1",
                                        "arguments": json.dumps({"command": ["ls", "-la"]})}),
                 line("response_item", {"type": "web_search_call", "action": {"type": "search", "query": "cats"}}))
        self.assertEqual([(e["tool"], e["summary"]) for e in self.activity()], [("shell", "ls -la"), ("web_search", "cats")])

    def test_garbage_and_bom_lines_do_not_stop_the_file(self):
        self.add("\ufeff{not json\n", "[1,2]\n", line("response_item", {"type": "function_call", "name": "x", "call_id": "g1",
                                                                      "arguments": 5}))
        self.assertEqual([e["id"] for e in self.activity()], ["codex:g1"])


class CodexDiscoveryTest(Sandbox):
    def test_new_day_dir_found_and_deleted_files_pruned(self):
        from cuckcoding.codex import CodexAdapter
        root = os.path.join(self.home, ".codex", "sessions")
        old = os.path.join(root, "2025", "01", "01")
        os.makedirs(old)
        for i in range(30):
            with open(os.path.join(old, "rollout-%d.jsonl" % i), "w") as fh:
                fh.write(line("session_meta", {"cwd": "/w"}))
        ad = CodexAdapter()
        poll(ad)
        self.assertEqual(len(ad.files), 30)
        new = os.path.join(root, "2026", "12", "15")
        os.makedirs(new)
        with open(os.path.join(new, "rollout-new.jsonl"), "w") as fh:
            fh.write(line("session_meta", {"cwd": "/w"}) + line("response_item", {"type": "function_call", "name": "shell", "call_id": "n1", "arguments": "{}"}))
        self.assertEqual([e["id"] for e in poll(ad)], ["codex:n1"])  # created after start: read from its start
        self.assertEqual(poll(ad), [])  # nothing twice
        self.assertIn(os.path.join(new, "rollout-new.jsonl"), ad.files)
        shutil.rmtree(os.path.join(root, "2025"))
        poll(ad)
        self.assertEqual(len(ad.files), 1)


if __name__ == "__main__":
    unittest.main()
