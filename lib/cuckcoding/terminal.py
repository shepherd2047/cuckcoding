"""Terminal scene: a shell command acted out by the viewers (typed at a prompt, output printed, status line).

This module builds the two records of a scene and makes their text safe to store:
  start: an activity record + {"scene": "terminal", "phase": "start", "shell", "command"}, id = tool_use id
  end:   an activity record + {"scene": "terminal", "phase": "end", "ref": <start id>, "output", "truncated",
         "failed", "interrupted"} and, only when known, "exit" / "ms" / "background"; id = "<start id>:out"
Both keep kind "activity" and a summary, so a viewer that knows nothing about scenes shows one line each.

Payload shapes (verified against real Claude Code payloads, keys only):
  PostToolUse (Bash, PowerShell): tool_response = {"stdout": str, "stderr": str, "interrupted": bool, ...}
      (+ "backgroundTaskId" when sent to the background); "duration_ms" at the top level; no exit code.
  PostToolUseFailure: no tool_response; "error": "Exit code N\\n<output>" (or another message),
      "is_interrupt": bool, "duration_ms".
  transcript: the user line's tool_result block has "content" (str, or a list of text blocks) and "is_error";
      a failed command's content starts with "Exit code N\\n". The line's "toolUseResult" is the same dict as
      tool_response on success, a string ("Error: Exit code N\\n...") on failure, and missing in some files.
"""
import os
import re
import json

from . import common

TERMINAL_TOOLS = {"Bash": "bash", "PowerShell": "powershell"}  # Claude Code tool name -> shell
CMD_MAX = 2000            # characters of a command kept
OUT_MAX_LINES = 40        # lines of output kept: head + marker + tail
OUT_HEAD_LINES = 24       # ...of which this many come from the start
OUT_MAX_CHARS = 4000      # characters of output kept
OUT_LINE_MAX = 300        # a single output line is cut after this many characters
OUT_RAW_MAX = 256 * 1024  # raw output beyond this loses its middle before anything else looks at it
HIDDEN_OUTPUT = "(output hidden: the command reads a sensitive file)"
ELLIPSIS = "\u2026"

_MORE_RE = re.compile(r"^\u2026 (\d+) more lines? \u2026$")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Za-z]")
_CMD_WORD_RE = re.compile(r"""[^\s;|&<>()'"`=,{}\[\]]+""")
_ENV_DUMP_RE = re.compile(
    r"(?i)(?:^|[;&|(\n])\s*(?:(?:env|printenv|set|declare\s+-x|export(?:\s+-p)?)\s*(?=$|[;&|>)\n])"
    r"|printenv\b|(?:gci|ls|dir|get-childitem|get-item)\s+env:)")
_EXIT_RE = re.compile(r"\s*(?:Error: )?Exit code (-?\d+)[ \t]*(?:\r?\n|$)")


def settings_path():
    """<data dir>/terminal.json = {"enabled": bool}, written by `cuckcoding --no-terminal` / `--terminal`
    (the same way sound.json keeps `--mute`)."""
    return os.path.join(common.data_dir(), "terminal.json")


def enabled():
    """Is the terminal scene on? Off means: a shell command is one quiet activity line, as before, and its
    output is not recorded. CUCKCODING_NO_TERMINAL decides when it is set (1 = off, 0 = on); otherwise the
    saved setting (terminal.json) does, and the default is on. Read by whoever writes events (the hook, which
    runs in the agent's environment and therefore needs the saved setting, and the watcher) and by the viewers."""
    env = os.environ.get("CUCKCODING_NO_TERMINAL")
    if env is not None and env.strip():
        return env.strip().lower() in ("0", "false", "no", "off")
    try:
        with open(settings_path(), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("enabled"), bool):
            return d["enabled"]
    except (OSError, ValueError):
        pass
    return True


def set_enabled(on):
    """Save the setting. Returns False when it could not be written."""
    try:
        common.ensure_private_dir(common.data_dir())
        tmp = settings_path() + ".tmp"
        with common.open_private(tmp, "w") as f:
            json.dump({"enabled": bool(on)}, f)
        os.replace(tmp, settings_path())
        return True
    except OSError:
        return False


def shell_of(tool):
    """"bash" / "powershell" for a tool that runs a shell command, else None."""
    return TERMINAL_TOOLS.get(tool) if isinstance(tool, str) else None


def out_id(tid):
    """Id of the end record that belongs to the start record `tid` (the hook and the transcript both claim it)."""
    return "%s:out" % tid


def _txt(v):
    return v if isinstance(v, str) else ("" if v is None else str(v))


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def reads_sensitive(command):
    """Does the command name a file that common.is_sensitive() (`cat .env`, `type ~/.aws/credentials`) or dump
    the whole environment (`env`, `printenv`, `gci env:`)? Then its output is hidden whole. A plain word that
    merely looks like such a name (`grep password src`) hides the output too: over-hiding is the safe side."""
    if not isinstance(command, str) or not command:
        return False
    if _ENV_DUMP_RE.search(command):
        return True
    for m in _CMD_WORD_RE.finditer(command):
        tok = m.group(0).rstrip(":.,!?")
        if not tok or tok.startswith("-") or command[m.end():m.end() + 1] == "=":
            continue  # an option, or the NAME of an assignment (`API_TOKEN=... curl`): not a file
        if common.is_sensitive(tok):
            return True
    return False


def clean_command(cmd):
    """A command as it may be stored: secrets redacted, control characters visible, at most CMD_MAX characters."""
    s = _txt(cmd)[:CMD_MAX * 8]
    s = common.sanitize(common.redact_text(s)).strip("\n")
    return s if len(s) <= CMD_MAX else s[:CMD_MAX - 1] + ELLIPSIS


def _marker(n):
    return "%s %d more line%s %s" % (ELLIPSIS, n, "" if n == 1 else "s", ELLIPSIS)


def clean_output(text):
    """Command output as it may be stored -> (text, number of lines newly left out).
    Secrets are redacted first (so a cut can never split one), color codes dropped, control characters made
    visible, long lines cut; then at most OUT_MAX_LINES lines and OUT_MAX_CHARS characters stay: the head and
    the tail, with a `… N more lines …` line in between. Cleaning a cleaned text changes nothing (-> 0)."""
    s = _txt(text)
    gone = 0
    if len(s) > OUT_RAW_MAX:
        half = OUT_RAW_MAX // 2
        gone = s[half: len(s) - half].count("\n") + 1
        s = s[:half].rsplit("\n", 1)[0] + "\n" + _marker(gone) + "\n" + s[len(s) - half:].split("\n", 1)[-1]
    s = common.redact_text(s)
    s = _ANSI_RE.sub("", s).replace("\r\n", "\n")
    s = re.sub(r"[^\n]*\r(?!\n)", "", s)  # a progress line that overwrites itself: keep its last state
    ls = common.sanitize(s).split("\n")
    while ls and not ls[-1].strip():
        ls.pop()
    while ls and not ls[0].strip():
        ls.pop(0)
    ls = [l.rstrip() if len(l) <= OUT_LINE_MAX else l[:OUT_LINE_MAX - 1] + ELLIPSIS for l in ls]
    head, tail, marked = ls, [], 0
    for i, l in enumerate(ls):  # cut before (by us, here or above): keep cutting at the same place
        m = _MORE_RE.match(l)
        if m:
            head, tail, marked = ls[:i], ls[i + 1:], int(m.group(1))
            break
    more = 0
    if not marked and len(ls) > OUT_MAX_LINES:
        head, tail = ls[:OUT_HEAD_LINES], ls[len(ls) - (OUT_MAX_LINES - OUT_HEAD_LINES - 1):]
        more = len(ls) - len(head) - len(tail)

    def too_big():
        n = len(head) + len(tail) + (1 if marked + more else 0)
        return n > OUT_MAX_LINES or sum(len(l) + 1 for l in head + tail) + 24 > OUT_MAX_CHARS
    while too_big() and (len(head) > 1 or tail):
        if len(head) > 1 and len(head) >= len(tail):
            head.pop()
        else:
            tail.pop(0)
        more += 1
    total = marked + more
    return "\n".join(head + ([_marker(total)] if total else []) + tail), more + gone


def clean_rec(r):
    """Clean a terminal record in place (common.redact calls this for every record on its way to disk)."""
    if "command" in r:
        r["command"] = clean_command(r.get("command"))
    if "output" in r:
        out, more = clean_output(r.get("output"))
        r["output"] = out
        n = r.get("truncated")
        r["truncated"] = (n if _num(n) else 0) + more
    return r


def start_rec(tool, ti, agent, ts, cwd="", source="claude"):
    """Start of a scene: today's activity record plus scene / phase / shell / command."""
    ti = ti if isinstance(ti, dict) else {}
    r = common.activity_rec(tool, ti, agent, ts, cwd, source)
    r.update(scene="terminal", phase="start", shell=shell_of(tool) or "bash", command=clean_command(ti.get("command")))
    return r


def status_text(rec):
    """How a command ended, from an end record: `exit 1 (0.4s)`, `ok (2.0s)`, `failed`, `interrupted`,
    `running in background`. The duration is added when known."""
    ex = rec.get("exit")
    if rec.get("interrupted") is True:
        s = "interrupted"
    elif rec.get("background") is True:
        s = "running in background"
    elif _num(ex):
        s = "exit %d" % ex
    elif rec.get("failed") is True:
        s = "failed"
    else:
        s = "ok"
    ms = rec.get("ms")
    if _num(ms) and ms >= 0:
        s += " (%.1fs)" % (ms / 1000.0) if ms < 60000 else " (%dm%02ds)" % (ms // 60000, ms // 1000 % 60)
    return s


def end_rec(tool, ti, agent, ts, ref, cwd="", source="claude", output="", exit=None, failed=False,
            interrupted=False, ms=None, background=False):
    """End of a scene: the output (hidden whole when the command reads a sensitive file), how the command ended
    and how long it took. `ref` is the start record's id; `exit` is set only when the source states it."""
    ti = ti if isinstance(ti, dict) else {}
    output = _txt(output)
    if output.strip() and reads_sensitive(ti.get("command")):
        output = HIDDEN_OUTPUT
    out, more = clean_output(output)
    exit = int(exit) if _num(exit) else None
    r = common.activity_rec(tool, ti, agent, ts, cwd, source, "")
    r.update(scene="terminal", phase="end", shell=shell_of(tool) or "bash", ref=ref, output=out, truncated=more,
             failed=bool(failed) or bool(exit), interrupted=bool(interrupted))
    if exit is not None:
        r["exit"] = exit
    if _num(ms) and ms >= 0:
        r["ms"] = int(ms)
    if background:
        r["background"] = True
    r["summary"] = "=> " + status_text(r)
    return r


def split_exit(text):
    """Claude Code reports a failed command as `Exit code N`, a newline, then the output -> (N or None, rest)."""
    text = _txt(text)
    m = _EXIT_RE.match(text)
    return (int(m.group(1)), text[m.end():]) if m else (None, text)


def join_output(stdout, stderr):
    """stdout, then stderr."""
    out, err = _txt(stdout), _txt(stderr)
    if out.strip() and err.strip():
        return out.rstrip("\r\n") + "\n" + err
    return out if out.strip() else err


def from_response(resp):
    """Fields of an end record from a PostToolUse `tool_response` / a transcript `toolUseResult`:
    -> dict(output=, interrupted=, background=) or None when the value has no usable shape."""
    if isinstance(resp, str):
        return {"output": resp}
    if not isinstance(resp, dict):
        return None
    if not any(isinstance(resp.get(k), str) for k in ("stdout", "stderr")):
        return None
    return {"output": join_output(resp.get("stdout"), resp.get("stderr")),
            "interrupted": resp.get("interrupted") is True,
            "background": bool(resp.get("backgroundTaskId"))}


def content_text(content):
    """Text of a transcript tool_result `content`: a string, or a list of {"type": "text", "text": ...} blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""
