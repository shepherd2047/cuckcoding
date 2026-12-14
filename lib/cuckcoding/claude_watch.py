"""Claude Code adapter: PostToolUse hook (main session) + subagent transcript follower."""
import os
import re
import sys
import json
import glob
import time
import datetime

from . import common
from .watch import FollowAdapter

TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
MAXAGE = 6 * 3600
_ansi = re.compile(r"\x1b\[[0-9;]*m")


def hook_main():
    """PostToolUse hook: JSON on stdin -> events. Never raises, never prints."""
    try:
        raw = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else sys.stdin.read().encode()
        d = json.loads(raw.decode("utf-8-sig", "replace"))  # -sig: Windows PowerShell pipes prepend a BOM
        ti = d.get("tool_input") or {}
        tool = d.get("tool_name", "?")
        if tool == "Bash":  # shell commands: snapshot before, diff after (Pre/PostToolUse)
            from . import shellwatch
            shellwatch.handle(d)
            return 0
        if d.get("hook_event_name") == "PreToolUse":
            return 0
        agent = d.get("agent_type") or ("agent" if d.get("agent_id") else "main")
        recs = common.recs_from_tool(tool, ti, agent, time.time(), d.get("cwd") or "", "claude-hook")
        common.emit(recs)
    except Exception as ex:
        try:
            common.append(common.log_path(), "%s  cuckcoding hook error: %s\n" % (time.strftime("%H:%M:%S"), str(ex)[:200]))
        except Exception:
            pass
    return 0


def parse_ts(s):
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def hook_logged(tool, path, ts):
    """True if the hook already logged this edit (same tool+file within 8s)."""
    try:
        with open(common.log_path(), "rb") as fh:
            fh.seek(0, 2)
            n = fh.tell()
            fh.seek(max(0, n - 60000))
            t = fh.read().decode("utf-8", "replace")
    except OSError:
        return False
    base = os.path.basename(path)
    lt = time.localtime(ts)
    mine = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec
    for ln in _ansi.sub("", t).splitlines():
        m = re.match(r"(\d\d):(\d\d):(\d\d)  (\S.*?)  (\S.*)  (\w+)$", ln)
        if not m or m.group(6) != tool or m.group(4).startswith("sub:"):
            continue
        if os.path.basename(m.group(5)) != base:
            continue
        if abs(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) - mine) <= 8:
            return True
    return False


class ClaudeAdapter(FollowAdapter):
    name = "claude"

    def __init__(self):
        FollowAdapter.__init__(self)
        self._labels = {}

    def files(self):
        out, now = [], time.time()
        pat = os.path.join(common.claude_dir(), "projects", "*", "*", "subagents", "agent-*.jsonl")
        for f in glob.glob(pat):
            try:
                st = os.stat(f)
                if now - st.st_mtime <= MAXAGE:
                    out.append((f, st))
            except OSError:
                pass
        return out

    def label(self, path, agent_id):
        if path in self._labels:
            return self._labels[path]
        lab = None
        try:
            with open(path[:-6] + ".meta.json", encoding="utf-8") as f:
                m = json.load(f)
            desc = (m.get("description") or m.get("agentType") or "").strip()
            lab = "sub:%s [%s]" % (desc[:30], (agent_id or "")[:6]) if desc else None
        except Exception:
            pass
        if not lab:
            lab = "sub:" + (agent_id or os.path.basename(path)[6:12])[:8]
        self._labels[path] = lab
        return lab

    def parse(self, path, lines, ctx):
        out = []
        for ln in lines:
            if '"tool_use"' not in ln:
                continue
            try:
                d = json.loads(ln)
            except Exception:
                continue
            if d.get("type") != "assistant":
                continue
            c = (d.get("message") or {}).get("content")
            if not isinstance(c, list):
                continue
            for b in c:
                if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in TOOLS
                        and isinstance(b.get("input"), dict)):
                    continue
                ts = parse_ts(d.get("timestamp") or "") or time.time()
                recs = common.recs_from_tool(b["name"], b["input"], self.label(path, d.get("agentId")),
                                             ts, d.get("cwd") or "", "claude-subagent")
                for i, r in enumerate(recs):
                    r["id"] = "%s#%d" % (b.get("id"), i)
                    out.append(r)
        return out

    def accept(self, rec):
        return not hook_logged(rec.get("tool"), rec.get("file", ""), rec.get("ts") or time.time())
