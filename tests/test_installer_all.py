import os
import json
import unittest

from helpers import Sandbox

LIVE = {"type": "command", "command": "$HOME/.claude/hooks/livediff.sh", "timeout": 5}
LIVE_GROUP = {"matcher": "Edit|Write|NotebookEdit", "hooks": [LIVE]}
ALL = ("PreToolUse", "PostToolUse")


class InstallerAllTest(Sandbox):
    def setUp(self):
        Sandbox.setUp(self)
        self.cdir = os.path.join(self.home, ".claude")
        os.makedirs(self.cdir)
        os.environ["CUCKCODING_CLAUDE_DIR"] = self.cdir
        os.environ["CUCKCODING_HOME"] = self.data
        os.environ["CUCKCODING_APP"] = os.path.join(self.data, "app")
        self.sf = os.path.join(self.cdir, "settings.json")

    def put(self, d):
        with open(self.sf, "w") as f:
            json.dump(d, f, indent=2)

    def load(self):
        with open(self.sf) as f:
            return json.load(f)

    def raw(self):
        with open(self.sf, "rb") as f:
            return f.read()

    def ours(self, ev, data=None):
        from cuckcoding import settings
        d = data or self.load()
        return [(g, h) for g in d["hooks"].get(ev, []) for h in g["hooks"] if settings.is_ours(h.get("command"))]

    def test_fresh_install(self):
        from cuckcoding import settings
        self.assertEqual(settings.install(), "added")
        d = self.load()
        self.assertEqual(sorted(d["hooks"]), sorted(ALL))
        for ev in ALL:
            self.assertEqual(len(d["hooks"][ev]), 1)
            m = self.ours(ev)
            self.assertEqual(len(m), 1)
            self.assertEqual(m[0][0]["matcher"], "*")
        self.assertEqual(sorted(settings.registered_events(d)), sorted(ALL))

    def test_idempotent(self):
        from cuckcoding import settings
        settings.install()
        before = self.raw()
        self.assertEqual(settings.install(), "already")
        self.assertEqual(self.raw(), before)

    def test_migrate_old_layout(self):
        from cuckcoding import settings
        cmd = settings.hook_command()
        ours = {"type": "command", "command": cmd, "timeout": 5}
        old = {"theme": "dark", "hooks": {
            "PostToolUse": [dict(LIVE_GROUP, hooks=[dict(LIVE)]),
                            {"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash", "hooks": [dict(ours)]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [dict(ours)]}]}}
        self.put(old)
        self.assertEqual(settings.install(), "updated")
        d = self.load()
        for ev in ALL:
            m = self.ours(ev, d)
            self.assertEqual(len(m), 1, ev)
            self.assertEqual(m[0][0]["matcher"], "*")
        self.assertEqual(len(d["hooks"]["PostToolUse"]), 2)
        self.assertEqual(len(d["hooks"]["PreToolUse"]), 1)
        self.assertEqual(json.dumps(d["hooks"]["PostToolUse"][0], sort_keys=True),
                         json.dumps(LIVE_GROUP, sort_keys=True))
        self.assertEqual(d["theme"], "dark")
        before = self.raw()
        self.assertEqual(settings.install(), "already")
        self.assertEqual(self.raw(), before)
        self.assertEqual(settings.uninstall(), "removed")
        left = self.load()
        self.assertEqual(left["hooks"], {"PostToolUse": [LIVE_GROUP]})

    def test_foreign_shares_group(self):
        from cuckcoding import settings
        cmd = settings.hook_command()
        foreign = {"type": "command", "command": "echo foreign"}
        grp = {"matcher": "Edit|Write", "hooks": [dict(foreign), {"type": "command", "command": cmd}]}
        self.put({"hooks": {"PostToolUse": [grp]}})
        settings.install()
        d = self.load()
        first = d["hooks"]["PostToolUse"][0]
        self.assertEqual(first, {"matcher": "Edit|Write", "hooks": [foreign]})
        m = self.ours("PostToolUse", d)
        self.assertEqual(len(m), 1)
        self.assertEqual(m[0][0]["matcher"], "*")
        self.assertIsNot(m[0][0], first)
        before = self.raw()
        self.assertEqual(settings.install(), "already")
        self.assertEqual(self.raw(), before)
        settings.uninstall()
        self.assertEqual(self.load(), {"hooks": {"PostToolUse": [{"matcher": "Edit|Write", "hooks": [foreign]}]}})

    def test_uninstall_keeps_livediff(self):
        from cuckcoding import settings
        self.put({"hooks": {"PostToolUse": [dict(LIVE_GROUP, hooks=[dict(LIVE)])]}})
        settings.install()
        self.assertEqual(settings.uninstall(), "removed")
        self.assertEqual(self.load(), {"hooks": {"PostToolUse": [LIVE_GROUP]}})

    def test_uninstall_removes_created_file(self):
        from cuckcoding import settings
        self.assertEqual(settings.install(), "added")
        self.assertTrue(os.path.exists(self.sf))
        self.assertEqual(settings.uninstall(), "removed")
        self.assertFalse(os.path.exists(self.sf))

    def test_backup_created_once_and_never_deleted(self):
        from cuckcoding import settings
        orig = {"theme": "dark"}
        self.put(orig)
        bak = self.sf + ".bak-cuckcoding"
        settings.install()
        with open(bak) as f:
            self.assertEqual(json.load(f), orig)
        mt = os.stat(bak).st_mtime_ns
        d = self.load()
        d["extra"] = 1
        self.put(d)
        settings.uninstall()  # M-14: the only backup of the pre-install settings is kept
        with open(bak) as f:
            self.assertEqual(json.load(f), orig)
        self.put({"theme": "dark", "x": 2})
        settings.install()
        self.assertEqual(os.stat(bak).st_mtime_ns, mt)  # not overwritten either
        with open(bak) as f:
            self.assertEqual(json.load(f), orig)

    def test_uninstall_removes_stale_entries_of_another_app_dir_and_other_events(self):
        from cuckcoding import settings, common
        other = os.path.join(self.tmp, "otherapp")
        os.makedirs(os.path.join(other, "lib"))
        common.write_marker(other)
        stale = {"type": "command", "command": 'python3 "%s" 2>/dev/null || true' % os.path.join(other, "lib", "hook.py")}
        foreign = {"type": "command", "command": 'python3 "/x/other/hook.py"'}  # a hook.py that is not ours
        self.put({"hooks": {"PostToolUse": [{"matcher": "Edit", "hooks": [dict(stale), dict(foreign)]}],
                            "PostToolUseFailure": [{"matcher": "*", "hooks": [dict(stale)]}],
                            "Stop": [dict(LIVE_GROUP, hooks=[dict(LIVE)])]}})
        settings.install()
        self.assertEqual(settings.uninstall(), "removed")
        d = self.load()
        self.assertNotIn("PostToolUseFailure", d["hooks"])
        self.assertNotIn("PreToolUse", d["hooks"])
        self.assertEqual(d["hooks"]["PostToolUse"], [{"matcher": "Edit", "hooks": [foreign]}])
        self.assertEqual(d["hooks"]["Stop"], [LIVE_GROUP])

    def test_registered_events_ignores_narrow(self):
        from cuckcoding import settings
        cmd = settings.hook_command()
        d = {"hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": cmd}]}],
                       "PreToolUse": [{"hooks": [{"type": "command", "command": cmd}]}]}}
        self.assertEqual(settings.registered_events(d), ["PreToolUse"])


if __name__ == "__main__":
    unittest.main()
