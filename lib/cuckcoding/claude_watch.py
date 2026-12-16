"""Claude Code adapter.

Transcripts are the source of truth: every `tool_use` block of every Claude transcript (main sessions,
subagents, background agents, any nesting depth, plus paths the hook reported) becomes one event, keyed by
the tool_use id. The hook (PreToolUse/PostToolUse, matcher *) is only the low-latency fast path: hook and
transcript claim the same id (common.claim), so each tool call is emitted exactly once, whichever arrives
first. An edit seen in a transcript is held until its tool_result says it succeeded (a failed or denied edit
is never shown as applied).

Edit-type tools (Edit/Write/MultiEdit/NotebookEdit) -> typing events (with sound);
every other tool -> a quiet "activity" event: {"kind": "activity", "tool", "summary", "agent", "quiet": true}.
"""
import os
import sys
import json
import time
import datetime
import traceback

from . import common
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
        for ln in lines:
            try:
                self._line(path, ln, pend, out)
            except Exception as e:
                log_error("claude: %s: %s" % (os.path.basename(path), e))
        return out

    def _line(self, path, ln, pend, out):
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
            recs = common.events_from_tool(b["name"], inp, lab, ts, cwd, "claude-transcript")
            ck = common.content_key(d.get("sessionId"), b["name"], inp)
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

    def tick(self, ctx):
        pend = ctx.get("pend")
        if pend:
            now = time.time()
            for k in [k for k, (t, _r) in pend.items() if now - t > PEND_TTL]:
                del pend[k]
        return []

    def accept(self, rec, rid=None):
        ck = rec.pop("_ck", None)
        if rid and not common.claim(rid):
            return False
        if ck and not common.claim_content(ck + "|T"):
            common.unclaim(rid) if rid else None
            return False
        return True

    def release(self, rid):
        common.unclaim(rid)
