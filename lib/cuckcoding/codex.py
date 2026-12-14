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
import glob
import time
import datetime

from . import common
from .watch import FollowAdapter

MAXAGE = 6 * 3600
HOLD = 3.0  # seconds to wait for the tool output so the file on disk is already patched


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
    path = path.strip()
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


class CodexAdapter(FollowAdapter):
    name = "codex"
    hold = HOLD

    def files(self):
        out, now = [], time.time()
        pat = os.path.join(common.codex_dir(), "sessions", "**", "rollout-*.jsonl")
        for f in glob.glob(pat, recursive=True):
            try:
                st = os.stat(f)
                if now - st.st_mtime <= MAXAGE:
                    out.append((f, st))
            except OSError:
                pass
        return out

    def parse(self, path, lines, ctx):
        out = []
        pend = ctx.setdefault("pending", {})
        handled = ctx.setdefault("handled", set())
        for ln in lines:
            if not ln:
                continue
            interesting = ("Begin Patch" in ln or "patch_apply" in ln or '"session_meta"' in ln
                           or '"turn_context"' in ln or "_output" in ln)
            if not interesting:
                continue
            try:
                d = json.loads(ln)
            except Exception:
                continue
            typ, p = d.get("type"), d.get("payload")
            if not isinstance(p, dict):
                continue
            ts = parse_ts(d.get("timestamp") or "") or time.time()
            if typ in ("session_meta", "turn_context"):
                if isinstance(p.get("cwd"), str):
                    ctx["cwd"] = p["cwd"]
                continue
            ptype = p.get("type")
            if typ == "response_item" and ptype in OUT_TYPES:
                cid = p.get("call_id")
                if cid in pend:
                    out += pend.pop(cid)[1]
                continue
            cid = p.get("call_id") or p.get("id")
            recs = []
            if typ == "response_item" and ptype in CALL_TYPES:
                if cid in handled:
                    continue
                cwd = _find_key(p.get("arguments"), "workdir") or ctx.get("cwd", "")
                if not os.path.isabs(cwd) and ctx.get("cwd"):
                    cwd = os.path.join(ctx["cwd"], cwd)
                text = "\n".join(_strings(p.get("input")) + _strings(p.get("arguments")) + _strings(p.get("action")))
                for patch in extract_patches(text):
                    recs += parse_patch(patch, cwd, "codex", ts)
            elif typ == "event_msg" and ptype == "patch_apply_begin":
                if cid in handled:
                    continue
                recs = self._from_changes(p.get("changes") or {}, ctx.get("cwd", ""), ts)
            else:
                continue
            if not recs:
                continue
            handled.add(cid)
            for i, r in enumerate(recs):
                r["id"] = "codex:%s#%d" % (cid, i)
            if cid and typ == "response_item" and self.hold > 0 and not self.first:
                pend[cid] = (time.time() + self.hold, recs)
            else:
                out += recs
        return out

    def _from_changes(self, changes, cwd, ts):
        recs = []
        for path, ch in changes.items():
            if not isinstance(ch, dict):
                continue
            base = {"ts": ts, "agent": "codex", "file": _abs(ch.get("move_path") or path, cwd), "cwd": cwd, "source": "codex"}
            t = ch.get("type")
            if t == "add":
                recs.append(dict(base, tool="Write", content=ch.get("content") or ""))
            elif t == "update":
                for old, new in parse_unified(ch.get("unified_diff")):
                    recs.append(dict(base, tool="Edit", old=old, new=new, replace_all=False))
        return recs

    def tick(self, ctx):
        pend = ctx.get("pending") or {}
        now, out = time.time(), []
        for cid in [c for c, (dl, _) in pend.items() if dl <= now]:
            out += pend.pop(cid)[1]
        return out
