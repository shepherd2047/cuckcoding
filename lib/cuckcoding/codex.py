"""Codex CLI / Codex desktop adapter.

Codex writes one JSONL "rollout" per session: <codex>/sessions/YYYY/MM/DD/rollout-*.jsonl.
Each line: {"timestamp", "type", "payload"}. Edits show up as apply_patch calls, in several shapes:
  * response_item / custom_tool_call, name "apply_patch", input = patch text
  * response_item / custom_tool_call, name "exec" (JS wrapper, patch inside a template string)
  * response_item / function_call (shell, exec_command, ...), arguments = JSON containing
    ["apply_patch", "*** Begin Patch ..."] or a heredoc `apply_patch <<'EOF' ...`
  * response_item / local_shell_call, action.command = [...]
  * event_msg / patch_apply_begin, changes = {path: {type: add|update|delete, ...}} (older builds)
Patch format:
  *** Begin Patch / *** Add File: p (+lines) / *** Update File: p [*** Move to: q] (@@ hunks)
  / *** Delete File: p / *** End Patch
"""
import os
import re
import json
import time
import datetime

from . import common
from .watch import FollowAdapter



# ---- patch parsing ---------------------------------------------------------
def _js_unescape(s):
    out, i = [], 0
    m = {"n": "\n", "t": "\t", "r": "", '"': '"', "'": "'", "`": "`", "\\": "\\", "$": "$"}
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in m:
            out.append(m[s[i + 1]])
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def extract_patches(text):
    """Find all '*** Begin Patch ... *** End Patch' blocks in any string (handles JS-escaped)."""
    res = []
    for m in re.finditer(r"\*\*\* Begin Patch(.*?)\*\*\* End Patch", text or "", re.S):
        body = m.group(1)
        if "\n" not in body.strip("\n ") and "\\n" in body:
            body = _js_unescape(body)
        res.append("*** Begin Patch" + body + "*** End Patch")
    return res


def _abs(path, cwd):
    path = str(path).strip()
    if os.path.isabs(path) or not cwd:
        return path
    return os.path.normpath(os.path.join(cwd, path))


def parse_patch(patch, cwd="", agent="codex", ts=None, source="codex"):
    """Patch text -> list of event records (Write for Add File, one Edit per hunk)."""
    ts = ts or time.time()
    recs = []
    cur = None  # ("add"|"update"|"delete", path)
    add_lines = []
    hunk = None

    def base(path):
        return {"ts": ts, "agent": agent, "file": _abs(path, cwd), "cwd": cwd, "source": source}

    def flush_hunk():
        nonlocal hunk
        if cur and cur[0] == "update" and hunk and (hunk["old"] or hunk["new"]):
            if hunk["old"] != hunk["new"]:
                r = base(cur[1])
                r.update(tool="Edit", old="\n".join(hunk["old"]), new="\n".join(hunk["new"]), replace_all=False)
                recs.append(r)
        hunk = None

    def flush_file():
        nonlocal add_lines
        flush_hunk()
        if cur and cur[0] == "add":
            r = base(cur[1])
            r.update(tool="Write", content="\n".join(add_lines) + ("\n" if add_lines else ""))
            recs.append(r)
        add_lines = []

    for raw in patch.replace("\r\n", "\n").split("\n"):
        ln = raw
        if ln.startswith("*** Begin Patch") or ln.startswith("*** End Patch"):
            continue
        m = re.match(r"\*\*\* (Add|Update|Delete) File:\s*(.+)$", ln)
        if m:
            flush_file()
            cur = (m.group(1).lower(), m.group(2).strip())
            continue
        m = re.match(r"\*\*\* Move to:\s*(.+)$", ln)
        if m and cur and cur[0] == "update":
            cur = ("update", m.group(1).strip())
            continue
        if ln.startswith("*** End of File"):
            continue
        if cur is None:
            continue
        if cur[0] == "add":
            if ln.startswith("+"):
                add_lines.append(ln[1:])
        elif cur[0] == "update":
            if ln.startswith("@@"):
                flush_hunk()
                hunk = {"old": [], "new": []}
                continue
            if hunk is None:
                hunk = {"old": [], "new": []}
            if ln.startswith("+"):
                hunk["new"].append(ln[1:])
            elif ln.startswith("-"):
                hunk["old"].append(ln[1:])
            elif ln.startswith(" "):
                hunk["old"].append(ln[1:])
                hunk["new"].append(ln[1:])
            elif ln == "":
                hunk["old"].append("")
                hunk["new"].append("")
    flush_file()
    # trailing blank context lines created by the final split are noise
    for r in recs:
        if r["tool"] == "Edit":
            while r["old"].endswith("\n") and r["new"].endswith("\n") and r["old"] and r["new"]:
                r["old"], r["new"] = r["old"][:-1], r["new"][:-1]
    return recs


def parse_unified(diff):
    """Unified diff text (patch_apply_begin 'update' change) -> list of (old, new) hunks."""
    hunks, old, new, inh = [], [], [], False
    for ln in (diff or "").split("\n"):
        if ln.startswith("@@"):
            if inh and (old or new):
                hunks.append(("\n".join(old), "\n".join(new)))
            old, new, inh = [], [], True
        elif not inh:
            continue
        elif ln.startswith("+"):
            new.append(ln[1:])
        elif ln.startswith("-"):
            old.append(ln[1:])
        elif ln.startswith(" "):
            old.append(ln[1:])
            new.append(ln[1:])
    if inh and (old or new):
        hunks.append(("\n".join(old), "\n".join(new)))
    return hunks


def _strings(o):
    """All string leaves of a JSON-ish object (decoding JSON-in-string arguments)."""
    if isinstance(o, str):
        s = o.strip()
        if s[:1] in "{[":
            try:
                return _strings(json.loads(s))
            except Exception:
                pass
        return [o]
    if isinstance(o, dict):
        return [x for v in o.values() for x in _strings(v)]
    if isinstance(o, list):
        return [x for v in o for x in _strings(v)]
    return []


def _find_key(o, key):
    if isinstance(o, str):
        s = o.strip()
        if s[:1] == "{":
            try:
                return _find_key(json.loads(s), key)
            except Exception:
                return None
    if isinstance(o, dict):
        if isinstance(o.get(key), str):
            return o[key]
        for v in o.values():
            r = _find_key(v, key)
            if r:
                return r
    return None


def parse_ts(s):
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


# ---- adapter ---------------------------------------------------------------
CALL_TYPES = ("custom_tool_call", "function_call", "local_shell_call")
OUT_TYPES = ("custom_tool_call_output", "function_call_output")
PEND_MAX = 500
PEND_TTL = 3600
_FAIL_TEXT = ("verification failed", "failed to apply", "failed to find expected lines", "patch rejected",
              "apply_patch failed", "error: ", "no such file", "permission denied", "rejected by user",
              "denied by user")


def output_failed(out):
    """Did a tool output (custom_tool_call_output / function_call_output / patch_apply_end) report failure?
    Looks at JSON metadata.exit_code / success, an `Exit code: N` header, and well-known failure texts."""
    if isinstance(out, dict):
        if out.get("success") is False:
            return True
        md = out.get("metadata")
        if isinstance(md, dict) and isinstance(md.get("exit_code"), int) and md["exit_code"] != 0:
            return True
        out = out.get("output") if isinstance(out.get("output"), str) else out.get("stderr")
    if not isinstance(out, str):
        return False
    t = out.strip()
    if t[:1] == "{":
        try:
            return output_failed(json.loads(t))
        except Exception:
            pass
    head = t[:400].lower()
    m = re.match(r"exit code:\s*(-?\d+)", head)
    if m and int(m.group(1)) != 0:
        return True
    return any(x in head for x in _FAIL_TEXT)


class CodexAdapter(FollowAdapter):
    name = "codex"

    def __init__(self):
        FollowAdapter.__init__(self)
        self._next_top = 0.0

    def discover(self, now):
        root = os.path.join(common.codex_dir(), "sessions")
        self.scan_dir(root, now, lambda n: n.startswith("rollout-") and n.endswith(".jsonl"), max_depth=5)

    def parse(self, path, lines, ctx):
        out = []
        for ln in lines:
            try:
                out += self._line(ln, ctx)
            except Exception as e:
                from .watch import log_error
                log_error("codex: %s: %s" % (os.path.basename(path), e))
        return out

    def _line(self, ln, ctx):
        if not ln:
            return []
        if ln[:1] == "\ufeff":
            ln = ln[1:]
        interesting = ("Begin Patch" in ln or "patch_apply" in ln or '"session_meta"' in ln
                       or '"turn_context"' in ln or "_output" in ln or '"function_call"' in ln
                       or '"custom_tool_call"' in ln or '"local_shell_call"' in ln
                       or '"web_search_call"' in ln)
        if not interesting:
            return []
        try:
            d = json.loads(ln)
        except Exception:
            return []
        if not isinstance(d, dict):
            return []
        pend = ctx.setdefault("pending", {})   # call id -> (time, [edit records]) waiting for the output
        handled = ctx.setdefault("handled", set())
        typ, p = d.get("type"), d.get("payload")
        if not isinstance(p, dict):
            return []
        ts = parse_ts(d.get("timestamp") or "") or time.time()
        if typ in ("session_meta", "turn_context"):
            if isinstance(p.get("cwd"), str):
                ctx["cwd"] = p["cwd"]
            return []
        ptype = p.get("type")
        cwd0 = ctx.get("cwd", "")
        if (typ == "response_item" and ptype in OUT_TYPES) or (typ == "event_msg" and ptype == "patch_apply_end"):
            cid = p.get("call_id")
            item = pend.pop(cid, None) if cid else None
            if not item:
                return []
            failed = output_failed(p if ptype == "patch_apply_end" else p.get("output"))
            if not failed and ptype == "patch_apply_end" and p.get("success") is False:
                failed = True
            if failed:
                r = item[1][0]
                return [dict(common.activity_rec("apply_patch", {}, "codex", r["ts"], r.get("cwd", ""), "codex",
                                                 "failed: apply_patch %s" % (r.get("file") or "")),
                             id="codex:%s!" % cid)]
            return item[1]
        raw_cid = p.get("call_id") or p.get("id")
        cid = raw_cid if isinstance(raw_cid, str) and raw_cid else None
        if typ == "response_item" and ptype == "web_search_call":
            act = p.get("action") if isinstance(p.get("action"), dict) else {}
            q = act.get("query") or " ".join(str(x) for x in (act.get("queries") or [])) or act.get("url") or ""
            return [dict(common.activity_rec("web_search", {"query": q}, "codex", ts, cwd0, "codex"),
                         id="codex:ws:" + common.content_key("codex", "web_search", {"q": q, "ts": ts})[:16])]
        # M-19: a call without any id gets an id from its own line; it never marks other id-less calls handled
        eid = cid or "h" + common.content_key("codex", "line", ln)[:16]
        if eid in handled:
            return []
        recs = []
        if typ == "response_item" and ptype in CALL_TYPES:
            cwd = _find_key(p.get("arguments"), "workdir") or cwd0
            if not os.path.isabs(cwd) and cwd0:
                cwd = os.path.join(cwd0, cwd)
            text = "\n".join(_strings(p.get("input")) + _strings(p.get("arguments")) + _strings(p.get("action")))
            for patch in extract_patches(text):
                recs += parse_patch(patch, cwd, "codex", ts)
            if not recs:  # not an edit: every other tool call is a quiet activity event
                handled.add(eid)
                return [self._activity(p, ts, cwd0, eid)]
        elif typ == "event_msg" and ptype == "patch_apply_begin":
            recs = self._from_changes(p.get("changes") or {}, cwd0, ts)
        else:
            return []
        if not recs:
            return []
        handled.add(eid)
        for i, r in enumerate(recs):
            r["id"] = "codex:%s#%d" % (eid, i)
        if not cid:
            return recs  # nothing to verify against: show it
        if len(pend) >= PEND_MAX:
            pend.pop(next(iter(pend)))
        pend[cid] = (time.time(), recs)   # shown only after the matching output says it worked (H-2)
        return []

    def _activity(self, p, ts, cwd, cid):
        args = p.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {"command": args}
        if not isinstance(args, dict):
            args = {}
        if p.get("type") == "local_shell_call":
            act = p.get("action") if isinstance(p.get("action"), dict) else {}
            args = {"command": act.get("command")}
            name = "shell"
        else:
            name = p.get("name") if isinstance(p.get("name"), str) and p.get("name") else "tool"
            if isinstance(p.get("input"), str) and not args:
                args = {"command": p["input"]}
        if "cmd" in args and "command" not in args:
            args["command"] = args["cmd"]
        return dict(common.activity_rec(name, args, "codex", ts, cwd, "codex"), id="codex:%s" % cid)

    def _from_changes(self, changes, cwd, ts):
        recs = []
        if not isinstance(changes, dict):
            return recs
        for path, ch in changes.items():
            if not isinstance(ch, dict) or not isinstance(path, str):
                continue
            mv = ch.get("move_path") if isinstance(ch.get("move_path"), str) else None
            base = {"ts": ts, "agent": "codex", "file": _abs(mv or path, cwd), "cwd": cwd, "source": "codex"}
            t = ch.get("type")
            if t == "add":
                recs.append(dict(base, tool="Write", content=ch.get("content") or ""))
            elif t == "update":
                for old, new in parse_unified(ch.get("unified_diff")):
                    recs.append(dict(base, tool="Edit", old=old, new=new, replace_all=False))
        return recs

    def tick(self, ctx):
        pend = ctx.get("pending")
        if pend:  # never emitted unverified: an output that never comes just expires
            now = time.time()
            for k in [k for k, (t, _r) in pend.items() if now - t > PEND_TTL]:
                del pend[k]
        return []
