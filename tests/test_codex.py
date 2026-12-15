import os
import json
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
                self.assertEqual(ad.poll(), [])
                cid = "live-" + str(stale_at_start)
                append(write(cid))
                self.assertEqual(ad.poll(), [])  # wait for tool output
                append(line("response_item", {"type": "custom_tool_call_output", "call_id": cid}))
                events = ad.poll()
                self.assertEqual(len(events), 3)
                self.assertEqual(events[0]["file"], os.path.join(self.home, "src", "new.py"))
                self.assertEqual(events[0]["id"], "codex:%s#0" % cid)
                os.utime(path, None)  # closing the handle must not replay anything
                self.assertEqual(ad.poll(), [])

    def test_active_rollout_keeps_pending_events_when_timestamp_ages_out(self):
        from cuckcoding.codex import CodexAdapter
        day = os.path.join(self.home, ".codex", "sessions")
        os.makedirs(day)
        path = os.path.join(day, "rollout-open.jsonl")
        ad = CodexAdapter()
        ad.poll()
        with open(path, "w", encoding="utf-8") as f:
            f.write(line("session_meta", {"cwd": self.home}))
            f.write(line("response_item", {"type": "custom_tool_call", "name": "apply_patch",
                                           "call_id": "pending", "input": PATCH}))
        self.assertEqual(ad.poll(), [])
        os.utime(path, (1000000000, 1000000000))
        with open(path, "a", encoding="utf-8") as f:
            f.write(line("response_item", {"type": "custom_tool_call_output", "call_id": "pending"}))
        os.utime(path, (1000000000, 1000000000))
        self.assertEqual(len(ad.poll()), 3)
        self.assertEqual(ad.poll(), [])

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
        ad.hold = 0
        watch.run([ad], once=True)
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
        watch.run([ad], once=True)
        watch.run([ad], once=True)
        ev = self.events()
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
        open(f, "w").write(line("session_meta", {"cwd": "/w"}))
        ad = CodexAdapter()
        watch.run([ad], once=True)
        with open(f, "a") as fh:
            fh.write(line("response_item", {"type": "custom_tool_call", "name": "apply_patch", "call_id": "k", "input": PATCH}))
        watch.run([ad], once=True)
        self.assertEqual(self.events(), [])
        with open(f, "a") as fh:
            fh.write(line("response_item", {"type": "custom_tool_call_output", "call_id": "k", "output": "ok"}))
        watch.run([ad], once=True)
        self.assertEqual(len(self.events()), 3)


if __name__ == "__main__":
    unittest.main()
