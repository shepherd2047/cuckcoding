"""Claude Code adapter.

Transcripts are the source of truth: every `tool_use` block of every Claude transcript (main sessions,
subagents, background agents, any nesting depth, plus paths the hook reported) becomes one event, keyed by
the tool_use id. The hook (PreToolUse/PostToolUse, matcher *) is only the low-latency fast path: hook and
transcript claim the same id (common.claim), so each tool call is emitted exactly once, whichever arrives
first. An edit seen in a transcript is held until its tool_result says it succeeded (a failed or denied edit
is never shown as applied).

Edit-type tools (Edit/Write/MultiEdit/NotebookEdit) -> typing events (with sound);
every other tool -> a quiet "activity" event: {"kind": "activity", "tool", "summary", "agent", "quiet": true}.
A shell command (Bash, PowerShell) is an activity event that also opens a terminal scene (terminal.py): a start
record when the call is seen (id = tool_use id) and an end record with the output when its result is seen
(id = "<tool_use id>:out"). Hook and transcript claim both ids, so there is exactly one of each.
"""
import os
import sys
import json
import time
import datetime
import traceback

from . import common
from . import terminal
from .watch import FollowAdapter, log_error

PEND_MAX = 500        # edits waiting for their tool_result, per transcript
PEND_TTL = 3600
WATCHLIST_MAX = 200
SKIP_DIRS = ("tool-results", "node_modules", ".git")


# ---- hook ----------------------------------------------------------------------
def log_hook_error():
    """Always record a hook failure (traceback) in <data>/hook-errors.log. Never raises."""
    try:
        common.append(common.hook_errors_path(), "%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                                                traceback.format_exc().strip().replace("\n", " | ")[:2000]),
                      limit=256 * 1024)
    except Exception:
        pass


def sub_label(meta_path, agent_id, fallback=""):
    """`sub:<description> [id6]` from the agent's sibling meta.json (see sub_label_found for the flag)."""
    return sub_label_found(meta_path, agent_id, fallback)[0]


def sub_label_found(meta_path, agent_id, fallback=""):
    lab = None
    try:
        with open(meta_path, encoding="utf-8") as f:
            m = json.load(f)
        desc = " ".join(str(m.get("description") or m.get("agentType") or "").split())
        lab = "sub:%s [%s]" % (desc[:30], (agent_id or "")[:6]) if desc else None
    except Exception:
        pass
    if lab:
        return common.sanitize(lab, ""), True
    fb = " ".join(str(fallback or "").split())
    lab = "sub:%s [%s]" % (fb[:30], (agent_id or "")[:6]) if fb else "sub:" + (agent_id or "?")[:8]
    return common.sanitize(lab, ""), False


def hook_agent(d):
    """Label for the agent a hook payload belongs to."""
    aid = d.get("agent_id")
    if not aid:
        return "main"
    tp = d.get("transcript_path") or ""
    meta = ""
    if isinstance(tp, str) and tp.endswith(".jsonl"):
        meta = os.path.join(tp[:-6], "subagents", "agent-%s.meta.json" % aid)
    return sub_label(meta, str(aid), d.get("agent_type") or "")


def _under_projects(p):
    try:
        root = os.path.join(os.path.realpath(common.claude_dir()), "projects") + os.sep
        return os.path.realpath(p).startswith(root)
    except Exception:
        return False


def add_watchlist(d):
    """Remember transcript paths the hook saw, so the follower also reads transcripts outside the standard
    layout. Paths under <claude dir>/projects are found by the scan anyway."""
    paths = []
    for k, v in d.items():
        if k.endswith("transcript_path") and isinstance(v, str) and v and not _under_projects(v):
            paths.append(v)
    if not paths:
        return
    wl = common.watchlist_path()
    try:
        with open(wl, encoding="utf-8") as f:
            cur = [x.strip() for x in f if x.strip()]
    except OSError:
        cur = []
    new = [p for p in dict.fromkeys(paths) if p not in cur]
    if not new:
        return
    if len(cur) + len(new) > WATCHLIST_MAX:  # keep the newest
        keep = (cur + new)[-(WATCHLIST_MAX // 2):]
        tmp = wl + ".%d.tmp" % os.getpid()
        common.ensure_private_dir(common.data_dir())
        with common.open_private(tmp, "w") as f:
            f.write("".join(x + "\n" for x in keep))
        os.replace(tmp, wl)
        return
    common.append(wl, "".join(x + "\n" for x in new))


def debug_dump(d):
    """CUCKCODING_HOOK_DEBUG=1: record which keys real hook payloads carry (keys only, no content)."""
    if not os.environ.get("CUCKCODING_HOOK_DEBUG"):
        return
    ti = d.get("tool_input")
    common.append(common.hook_debug_path(), json.dumps({
        "ts": time.time(), "event": d.get("hook_event_name"), "tool": d.get("tool_name"),
        "keys": sorted(d.keys()), "tool_input_keys": sorted(ti.keys()) if isinstance(ti, dict) else None,
        "has_tool_use_id": bool(d.get("tool_use_id"))}) + "\n", limit=256 * 1024)


def edit_id(tid, i):
    return "%s#%d" % (tid, i)


def emit_claimed(recs, tid, ckey):
    """Claim each record (by id, else by content) and emit those this caller won."""
    out = []
    for i, r in enumerate(recs):
        edit = r.get("kind") != "activity"
        if tid:
            rid = edit_id(tid, i) if edit else tid
            if not common.claim(rid):
                continue
        else:
            tag = "%s%s" % (ckey, "#%d" % i if edit else "")
            n = common.claim_content_n(tag + "|H")
            if n < 0:
                continue
            rid = "c:%s.%d" % (tag[:24], n)
        r["id"] = rid
        out.append(r)
    if out:
        common.emit(out)
    return out


def handle(d, now=None):
    """One hook payload -> events (and shell snapshots). May raise; hook_main logs that."""
    if not isinstance(d, dict):
        return
    now = now or time.time()
    ev = d.get("hook_event_name") or ""
    tool = d.get("tool_name") or ""
    if not isinstance(tool, str) or not tool:
        return
    cwd = d.get("cwd") if isinstance(d.get("cwd"), str) else ""
    agent = hook_agent(d)
    try:
        add_watchlist(d)
    except Exception:
        log_hook_error()
    try:
        common.prune_claims_sometimes()
    except Exception:
        log_hook_error()
    ti = d.get("tool_input") if isinstance(d.get("tool_input"), dict) else {}
    tid = d.get("tool_use_id") if isinstance(d.get("tool_use_id"), str) else ""
    try:
        _emit_tool(d, ev, tool, ti, tid, agent, cwd, now)
    finally:
        if tool == "Bash":  # file changes made by shell commands: snapshot before, diff after
            from . import shellwatch
            shellwatch.handle(d)


def _emit_tool(d, ev, tool, ti, tid, agent, cwd, now):
    pre = ev == "PreToolUse"
    post = ev in ("PostToolUse", "PostToolUseFailure")
    if tid and terminal.shell_of(tool) and terminal.enabled():
        return _emit_terminal(d, ev, tool, ti, tid, agent, cwd, now)  # without an id: one line, as before
    ckey = common.content_key(d.get("session_id"), tool, ti)
    recs = common.events_from_tool(tool, ti, agent, now, cwd, "claude-hook")
    if recs[0].get("kind") != "activity":
        if pre:
            return  # the typing needs the file on disk: PostToolUse (or the transcript's tool_result)
        if ev == "PostToolUseFailure":  # the edit did not happen
            recs = [common.activity_rec(tool, ti, agent, now, cwd, "claude-hook",
                                        "failed: %s %s" % (tool, ti.get("file_path") or ti.get("notebook_path") or ""))]
            tid = tid + "!" if tid else tid
    elif post and not tid:
        return  # no id to pair Pre with Post: the PreToolUse payload already reported it
    emit_claimed(recs, tid, ckey)


def _emit_terminal(d, ev, tool, ti, tid, agent, cwd, now):
    """A shell command with a tool_use id: the start record when the call is first seen (normally PreToolUse)
    and the end record from PostToolUse / PostToolUseFailure. Each is claimed by its own id, so the transcript
    follower and the hook together emit exactly one start and one end."""
    recs = []
    if common.claim(tid):
        recs.append(dict(terminal.start_rec(tool, ti, agent, now, cwd, "claude-hook"), id=tid))
    if ev in ("PostToolUse", "PostToolUseFailure") and common.claim(terminal.out_id(tid)):
        if ev == "PostToolUseFailure":  # no tool_response: {"error": "Exit code N\n<output>", "is_interrupt": bool}
            code, out = terminal.split_exit(d.get("error") if isinstance(d.get("error"), str) else "")
            f = {"output": out, "exit": code, "failed": True, "interrupted": d.get("is_interrupt") is True}
        else:                           # {"stdout", "stderr", "interrupted", ...}: no exit code in the payload
            f = terminal.from_response(d.get("tool_response")) or {}
        recs.append(dict(terminal.end_rec(tool, ti, agent, now, tid, cwd, "claude-hook", ms=d.get("duration_ms"), **f),
                         id=terminal.out_id(tid)))
    if recs:
        common.emit(recs)
    return recs


def write_status(ev, tool, ms):
    """<data>/hook-status.json = {"ts","ms","event","tool"}: the last hook run (doctor reads it)."""
    try:
        p = common.hook_status_path()
        common.ensure_private_dir(os.path.dirname(p))
        tmp = "%s.%d.tmp" % (p, os.getpid())
        with common.open_private(tmp, "w") as f:
            json.dump({"ts": time.time(), "ms": int(ms), "event": ev, "tool": tool}, f)
        os.replace(tmp, p)
    except Exception:
        log_hook_error()


def hook_main():
    """Hook entry: JSON on stdin -> events. Never raises, never prints; every failure goes to hook-errors.log."""
    t0 = time.time()
    ev = tool = ""
    try:
        raw = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else sys.stdin.read().encode()
        d = json.loads(raw.decode("utf-8-sig", "replace"))  # -sig: Windows PowerShell pipes prepend a BOM
        if isinstance(d, dict):
            ev, tool = str(d.get("hook_event_name") or "")[:40], str(d.get("tool_name") or "")[:80]
        try:
            debug_dump(d)
        except Exception:
            log_hook_error()
        handle(d)
    except Exception:
        log_hook_error()
    write_status(ev, tool, (time.time() - t0) * 1000)
    return 0


def parse_ts(s):
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


# ---- transcript follower ---------------------------------------------------------
class ClaudeAdapter(FollowAdapter):
    name = "claude"

    def __init__(self):
        FollowAdapter.__init__(self)
        self._labels = {}    # path -> label (cached only once its meta.json was found)
        self._wl_sig = None
        self._wl = []

    # -- discovery: cheap even on a huge projects dir (see FollowAdapter.scan_dir) ---
    def discover(self, now):
        self.scan_dir(os.path.join(common.claude_dir(), "projects"), now, lambda n: n.endswith(".jsonl"),
                      skip=SKIP_DIRS)

    def forget(self, path):
        FollowAdapter.forget(self, path)
        self._labels.pop(path, None)

    def extra_paths(self):
        try:
            st = os.stat(common.watchlist_path())
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return []
        if sig != self._wl_sig:
            try:
                with open(common.watchlist_path(), encoding="utf-8") as f:
                    self._wl = [x.strip() for x in f if x.strip()][-WATCHLIST_MAX:]
                self._wl_sig = sig
            except OSError:
                pass
        return [p for p in self._wl if os.path.isfile(p)]

    # -- parsing ---------------------------------------------------------------------
    def label(self, path, d=None):
        lab = self._labels.get(path)
        if lab is None:
            base = os.path.basename(path)
            if base.startswith("agent-") and base.endswith(".jsonl"):
                lab, found = sub_label_found(path[:-6] + ".meta.json", base[6:-6])
                if found:
                    self._labels[path] = lab
            else:
                lab = self._labels[path] = "main"
        if lab == "main" and isinstance(d, dict) and d.get("isSidechain") and d.get("agentId"):
            return common.sanitize("sub:" + str(d["agentId"])[:8], "")
        return lab

    def parse(self, path, lines, ctx):
        out = []
        pend = ctx.setdefault("pend", {})  # tool_use id -> (time, [edit records]) waiting for the result
        term = ctx.setdefault("term", {})  # tool_use id -> shell command waiting for its result (terminal scene)
        for ln in lines:
            try:
                self._line(path, ln, pend, out, term)
            except Exception as e:
                log_error("claude: %s: %s" % (os.path.basename(path), e))
        return out

    def _line(self, path, ln, pend, out, term=None):
        if not ln:
            return
        if ln[:1] == "﻿":
            ln = ln[1:]
        if '"tool_use"' not in ln and '"tool_result"' not in ln:
            return
        try:
            d = json.loads(ln)
        except Exception:
            return
        if not isinstance(d, dict) or not isinstance(d.get("message"), dict):
            return
        c = d["message"].get("content")
        if not isinstance(c, list):
            return
        if d.get("type") == "user":
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    self._result(pend, b.get("tool_use_id"), bool(b.get("is_error")), out)
                    if term:
                        self._term_result(term, b, d, out)
            return
        if d.get("type") != "assistant":
            return
        ts = parse_ts(d.get("timestamp") or "") or time.time()
        lab = self.label(path, d)
        cwd = d.get("cwd") if isinstance(d.get("cwd"), str) else ""
        for b in c:
            if not (isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(b.get("name"), str)
                    and b.get("name") and isinstance(b.get("id"), str) and b.get("id")):
                continue
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            ck = common.content_key(d.get("sessionId"), b["name"], inp)
            if term is not None and terminal.shell_of(b["name"]) and terminal.enabled():
                r = terminal.start_rec(b["name"], inp, lab, ts, cwd, "claude-transcript")
                r["id"], r["_ck"] = b["id"], ck
                out.append(r)
                if len(term) >= PEND_MAX:
                    term.pop(next(iter(term)))
                cmd = inp.get("command")
                term[b["id"]] = (time.time(), b["name"], cmd[:terminal.CMD_MAX * 4] if isinstance(cmd, str) else "",
                                 lab, cwd, parse_ts(d.get("timestamp") or ""))
                continue
            recs = common.events_from_tool(b["name"], inp, lab, ts, cwd, "claude-transcript")
            edits = []
            for i, r in enumerate(recs):
                if r.get("kind") == "activity":
                    r["id"], r["_ck"] = b["id"], ck
                    out.append(r)
                else:
                    r["id"], r["_ck"] = edit_id(b["id"], i), "%s#%d" % (ck, i)
                    edits.append(r)
            if edits:
                if len(pend) >= PEND_MAX:
                    pend.pop(next(iter(pend)))
                pend[b["id"]] = (time.time(), edits)

    def _result(self, pend, tid, is_error, out):
        item = pend.pop(tid, None) if isinstance(tid, str) else None
        if not item:
            return
        recs = item[1]
        if not is_error:
            out.extend(recs)
            return
        r = recs[0]  # failed or denied: never shown as applied; one quiet line says so
        a = common.activity_rec(r["tool"], {}, r["agent"], r["ts"], r.get("cwd", ""), r.get("source", ""),
                                "failed: %s %s" % (r["tool"], r.get("file") or ""))
        a["id"], a["_ck"] = tid + "!", None
        out.append(a)

    def _term_result(self, term, b, d, out):
        """The tool_result of a shell command -> the end record of its terminal scene."""
        tid = b.get("tool_use_id")
        item = term.pop(tid, None) if isinstance(tid, str) else None
        if not item:
            return
        _t, tool, cmd, lab, cwd, ts0 = item
        failed = bool(b.get("is_error"))
        f = None if failed else terminal.from_response(d.get("toolUseResult"))
        if f is None:  # a failure, or a transcript without toolUseResult: the block's own text
            text = terminal.content_text(b.get("content"))
            code, rest = terminal.split_exit(text) if failed else (None, text)
            f = {"output": rest, "exit": code, "failed": failed,
                 "interrupted": failed and text.lstrip().startswith(("[Request interrupted", "[Tool call interrupted"))}
        ts1 = parse_ts(d.get("timestamp") or "") if isinstance(d.get("timestamp"), str) else None
        ms = (ts1 - ts0) * 1000 if ts0 and ts1 and ts1 >= ts0 else None
        r = terminal.end_rec(tool, {"command": cmd}, lab, ts1 or time.time(), tid, cwd, "claude-transcript", ms=ms, **f)
        r["id"], r["_ck"] = terminal.out_id(tid), None
        out.append(r)

    def tick(self, ctx):
        now = time.time()
        for name in ("pend", "term"):
            waiting = ctx.get(name)
            if waiting:
                for k in [k for k, v in waiting.items() if now - v[0] > PEND_TTL]:
                    del waiting[k]
        return []

    def accept(self, rec, rid=None):
        ck = rec.pop("_ck", None)
        if rec.get("scene") == "terminal" and rec.get("phase") == "end" and not common.claimed(rec.get("ref")):
            return False  # no start record exists under this id (e.g. a hook without tool_use_id reported the
            #               command as one plain line): no end record either, rather than guessing a pairing
        if rid and not common.claim(rid):
            return False
        if ck and not common.claim_content(ck + "|T"):
            common.unclaim(rid) if rid else None
            return False
        return True

    def release(self, rid):
        common.unclaim(rid)
