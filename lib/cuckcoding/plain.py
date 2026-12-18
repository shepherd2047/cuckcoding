"""Pure-Python typing viewer (stdlib only, ANSI escapes). Used when Neovim is missing or with --plain.

Same idea as typing.lua: replays Write/Edit events keystroke by keystroke with a human rhythm
(pauses, bursts, fake typos that get backspaced). The timing model is a port of typing.lua's build_steps.
"""
import os
import re
import sys
import json
import math
import time
import random
import shutil
import unicodedata

from . import common
from . import terminal

ESC = "\033"
RESET = ESC + "[0m"
C_HEAD = ESC + "[1;7m"
C_CUR = ESC + "[7m"
C_DEL = ESC + "[41;97m"
C_NEW = ESC + "[42;30m"
C_IDLE = ESC + "[3;90m"
C_COM = ESC + "[90m"
C_STR = ESC + "[32m"
C_KW = ESC + "[35m"
C_NUM = ESC + "[33m"
C_PROMPT = ESC + "[1;32m"  # terminal scene: the prompt
C_DIM = ESC + "[90m"       # ...the "running" line, the "N more lines" marker, a late block's title
C_OK = ESC + "[32m"        # ...the status line
C_FAIL = ESC + "[31m"
C_WARN = ESC + "[33m"

FAST = set("if end local return def the function then do for in and or not else elseif nil true false let const var fn is of to a an it as on at be".split())
KEYWORDS = set("""def class return if elif else for while import from as with try except finally raise lambda yield pass break continue
in is not and or None True False self function const let var local end then do elseif fn pub use struct enum impl match
await async new this null undefined true false typeof export default switch case package func interface type public private static void int""".split())
_KROWS = ["qwertyuiop", "asdfghjkl", "zxcvbnm"]
KEYS = {}
for _r, _row in enumerate(_KROWS):
    for _c, _ch in enumerate(_row):
        nb = []
        for rr, cc in ((_r, _c - 1), (_r, _c + 1), (_r - 1, _c), (_r - 1, _c + 1), (_r + 1, _c - 1), (_r + 1, _c)):
            if 0 <= rr < 3 and 0 <= cc < len(_KROWS[rr]):
                nb.append(_KROWS[rr][cc])
        KEYS[_ch] = nb


class Quit(Exception):
    pass


def cwidth(ch):
    if ch == "\t":
        return 4
    if unicodedata.combining(ch):
        return 0
    o = ord(ch)
    if o >= 0x1F000 or unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


# ---- human typing model (port of build_steps) -------------------------------
def build_steps(text, allow_typos=True, rng=random):
    """-> list of (char|None, delay_ms); None means backspace."""
    steps = []
    n, i = len(text), 0
    pending = 0.0
    bol = True
    line_has_bs = False

    def rnd(a, b):
        return rng.uniform(a, b)

    def push(s, d):
        steps.append((s, d))

    def line_bs(start):
        e = text.find("\n", start)
        return "\\" in text[start: n if e < 0 else e]
    line_has_bs = line_bs(0)
    while i < n:
        c = text[i]
        if c == "\n":
            push("\n", pending)
            pending = rnd(250, 600)
            bol = True
            line_has_bs = line_bs(i + 1)
            i += 1
        elif c in " \t" and bol:
            j = i
            while j < n and text[j] in " \t":
                j += 1
            push(text[i:j], 0)
            i = j
        else:
            bol = False
            if c in " \t":
                push(c, pending)
                pending = rnd(60, 120)
                i += 1
            elif re.match(r"\w", c):
                m = re.match(r"\w+", text[i:])
                w = m.group(0)
                mult = 0.65 if w in FAST else 1
                if pending == 0 and rng.random() < 1 / 25:
                    pending = rnd(400, 900)
                for k, ch in enumerate(w):
                    d = pending if k == 0 else min(130, max(25, math.exp(math.log(42) + 0.35 * rng.gauss(0, 1)) * mult))
                    pending = 0
                    if allow_typos and not line_has_bs and ch.isascii() and ch.isalpha() and rng.random() < 1 / 60 \
                            and ch.lower() in KEYS:
                        wrong = rng.choice(KEYS[ch.lower()])
                        if ch.isupper():
                            wrong = wrong.upper()
                        push(wrong, d)
                        steps.append((None, rnd(150, 300)))
                        push(ch, rnd(40, 90))
                    else:
                        push(ch, d)
                i += len(w)
            else:
                d = pending
                if c in "([{=":
                    d += rnd(40, 120)
                if d == 0:
                    d = max(25, min(130, math.exp(math.log(55) + 0.3 * rng.gauss(0, 1))))
                push(c, d)
                pending = 0
                if c in ",;:.)]}":
                    pending = rnd(120, 250)
                i += 1
    return steps


# ---- syntax coloring (simple, per line) ---------------------------------------
_TOK = re.compile(r"""(?P<com>\#.*|//.*|--.*)|(?P<str>"(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?)|(?P<num>\b\d[\w.]*)|(?P<id>[A-Za-z_]\w*)""")


def colorize(line):
    """-> list of color prefixes ('' for plain) one per char."""
    cols = [""] * len(line)
    for m in _TOK.finditer(line):
        k = m.lastgroup
        col = {"com": C_COM, "str": C_STR, "num": C_NUM}.get(k)
        if k == "id":
            col = C_KW if m.group(0) in KEYWORDS else ""
        if col:
            for x in range(m.start(), m.end()):
                cols[x] = col
    return cols


def strip_ansi(s):
    """Visible text of a frame line (our own color codes removed); tests use it to measure what the user sees."""
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", s)


def lf(s):
    return s.replace("\r\n", "\n") if isinstance(s, str) else s


SKIP_OVER = 30   # more queued edits than this: skip ahead
# Terminal scene (a shell command typed at a prompt). After the command is typed the scene waits for its end
# record; it stops waiting after TERM_WAIT_MAX seconds, or after TERM_WAIT_BUSY seconds once something else is
# queued behind it (the queue is never blocked by a long-running command). Both count viewer time, which
# CUCKCODING_SPEED scales like every other pause. The output of a scene that was left like that, or whose
# start was never seen, is shown later, in queue order, as a compact block.
TERM_WAIT_MAX = 120.0
TERM_WAIT_BUSY = 3.0
TERM_POLL_MS = 150       # how often a waiting scene looks for new events
TERM_BLOCK_LINES = 12    # output lines in a compact block (the first 8 and the last 3 around a marker)
TERM_TYPE_CAP = 8        # seconds at most for typing a command
TERM_REMEMBER = 500      # ids remembered for pairing late records
QUEUE_CAP = 200  # after collapsing per file, never keep more than this many
MAX_READ = 8 * 1024 * 1024


def read_local_text(path):
    """Text of a regular LOCAL file, else None. Event paths come from agent records: no UNC / device paths,
    nothing that is not a regular file (a FIFO would block the viewer), nothing huge."""
    try:
        if not isinstance(path, str) or not path or "\0" in path:
            return None
        if path.startswith(("\\\\", "//")):
            return None
        import stat
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_READ:
            return None
        with open(path, encoding="utf-8", errors="replace") as f:
            return lf(f.read())
    except (OSError, ValueError):
        return None


def short_path(p):
    q = p.replace("\\", "/")
    h = common.home().replace("\\", "/")
    if h and (q == h or q.startswith(h + "/")):
        return "~" + q[len(h):]
    return p


def term_prompt(ev):
    """`proj $ ` (bash) / `proj PS> ` (powershell): the cwd's short name, then the shell's prompt."""
    cwd = ev.get("cwd") if isinstance(ev.get("cwd"), str) else ""
    name = common.sanitize(os.path.basename(cwd.replace("\\", "/").rstrip("/")), keep="")
    if len(name) > 24:
        name = name[:23] + "…"
    return (name + " " if name else "") + ("PS> " if ev.get("shell") == "powershell" else "$ ")


def _remember(d, key, value=True):
    d[key] = value
    while len(d) > TERM_REMEMBER:
        d.pop(next(iter(d)))


def header_text(agent, file, tool, queue, width):
    if not file:
        return " cuckcoding" if width < 50 else "  cuckcoding  (%d queued)" % queue
    if width < 70:
        ag = agent if len(agent) <= 14 else agent[:13] + "…"
        s = " %s %s %s" % (ag, os.path.basename(file.replace("\\", "/")) or file, tool)
        if queue and width >= 56:
            s += " +%d" % queue
        return s
    return "  %s   %s   %s   (%d queued)" % (agent, short_path(file), tool, queue)


# ---- the viewer ----------------------------------------------------------------
class Viewer:
    def __init__(self, out=None, size=None, sleep=None, getkey=None, speed=1.0, rng=None, banner=None, sound=None):
        self.sound = sound  # sound.Player or None (silent; tests never make noise)
        self.out = out or sys.stdout.write
        self.size = size or (lambda: tuple(shutil.get_terminal_size((80, 24))))
        self._sleep = sleep or time.sleep
        self.getkey = getkey or (lambda: None)
        self.speed = max(0.1, speed)
        self.rng = rng or random
        self.default_idle = "waiting for your agent to do your job…"
        self.idle_msg = banner or self.default_idle
        self.text = ""
        self.pos = 0
        self.show_cursor = False
        self.mark = None  # (start, end, style)
        self.cur = ("", "", "")
        self.queue = []
        self.acts = []     # quiet activity lines (Read/Grep/Bash/...): shown in the header and, when idle, as a log
        self.act_t = 0.0
        self.skipped = 0   # edits skipped when the queue got long
        self.notice = ""
        self.notice_t = 0.0
        self.idle = True
        self.shown_file = None
        self.last_frame = []
        self.processed = 0
        self.term = False        # the screen shows a terminal scene (no syntax colors; term_marks instead)
        self.term_marks = []     # (start, end, color) ranges of the scene text
        self.term_on = terminal.enabled()
        self.term_open = {}      # start id -> True: scenes queued or playing, their end record is expected
        self.term_ends = {}      # start id -> end record that arrived for one of those
        self.term_late = {}      # start id -> command: scenes we stopped waiting for (their end comes as a block)
        self.term_skip = {}      # start id -> True: scenes shown as one line (skip-ahead): so is their end
        self.term_done = {}      # start id -> True: the end was already shown (a start arriving now is one line)
        self.poll = None         # set by run(): reads new events; a waiting scene calls it

    # -- time / keys
    def sleep(self, ms):
        ms = max(1.0, ms / self.speed)
        end = time.monotonic() + ms / 1000
        while True:
            self.check_keys()
            left = end - time.monotonic()
            if left <= 0:
                return
            self._sleep(min(left, 0.05))

    def check_keys(self):
        k = self.getkey()
        if k in ("q", "Q", "\x03", "\x04"):
            raise Quit()
        if k and self.sound and self.sound.handle_key(k):
            self.draw()

    silent = False

    def click(self, name="key"):
        if self.sound and not self.silent:
            self.sound.play(name)

    # -- rendering
    def frame(self):
        w, h = self.size()
        w = max(20, w)
        h = max(5, h)
        rows = []  # list of (visual line string)
        head = header_text(*self.cur, len(self.queue), w)
        mark = self.sound.status() if self.sound else ""
        if self.notice and time.monotonic() - self.notice_t < 10 and w >= 40:  # "skipped N" wins over a long path
            tail = "  | " + self.notice
            room = w - 1 - (len(mark) + 3 if mark and w >= 30 else 0)
            head = head[: max(0, room - len(tail))] + tail
        if mark and w >= 30:
            head = head[: w - 1 - len(mark) - 3].ljust(w - 1 - len(mark) - 1) + mark
        if self.acts and time.monotonic() - self.act_t < 8 and w >= 40:
            room = w - 1 - len(head) - len(mark) - 6
            if room > 12:
                head += "  | " + self.acts[-1][:room]
        head = head[: w - 1]
        out = [C_HEAD + head.ljust(w - 1) + RESET]
        body_h = h - 1
        if self.idle:
            msg = self.idle_msg
            if self.acts and time.monotonic() - self.act_t < 8:
                return out + [C_IDLE + l[: w - 1] + RESET for l in self.acts[-body_h:]]
            lines = [""] * max(0, body_h // 2 - 1) + [C_IDLE + msg + RESET]
            return out + [l for l in lines][:body_h]
        text = self.text
        col = [""] * len(text)
        off = 0
        if self.term:  # a terminal: no syntax colors, only the scene's own (prompt, status line...)
            for s0, e0, st in self.term_marks:
                for x in range(max(0, s0), min(e0, len(text))):
                    col[x] = st
        else:
            for ln in text.split("\n"):
                for k, c in enumerate(colorize(ln)):
                    col[off + k] = c
                off += len(ln) + 1
        style = {}
        if self.mark:
            s, e, st = self.mark
            for x in range(s, min(e, len(text))):
                style[x] = st
        # wrap into visual rows, remember where cursor lands
        cur_row = 0
        cells = []  # per visual row: list of (char, prefix)
        row = []
        rw = 0
        cursor_at = None
        for idx in range(len(text) + 1):
            if self.show_cursor and idx == self.pos:
                cursor_at = (len(cells), len(row))
            if idx == len(text):
                break
            ch = text[idx]
            if ch == "\n":
                if self.show_cursor and idx == self.pos:
                    row.append((" ", C_CUR))
                    cursor_at = None
                cells.append(row)
                row, rw = [], 0
                continue
            disp = "    " if ch == "\t" else ch
            if ch != "\t" and len(ch) == 1 and (ch < " " or "\x7f" <= ch <= "\x9f" or "\u202a" <= ch <= "\u202e"
                                 or "\u2066" <= ch <= "\u2069"):
                disp = common.sanitize(ch, keep="")  # visible `\x1b`, never the raw control character
                cw = len(disp)
            else:
                cw = cwidth(ch)
            if rw + cw > w - 1:
                cells.append(row)
                row, rw = [], 0
                if self.show_cursor and idx == self.pos:
                    cursor_at = (len(cells), 0)
            pre = style.get(idx) or col[idx]
            if self.show_cursor and idx == self.pos:
                pre = C_CUR
            row.append((disp, pre))
            rw += cw
        if self.show_cursor and self.pos >= len(text):
            row.append((" ", C_CUR))
        cells.append(row)
        if cursor_at is not None and cursor_at[0] < len(cells):
            cur_row = cursor_at[0]
        else:
            cur_row = len(cells) - 1 if self.pos >= len(text) else 0
            if self.show_cursor and self.pos < len(text):
                # cursor on a newline char
                cur_row = min(len(cells) - 1, text[: self.pos].count("\n"))
        top = max(0, min(cur_row - body_h // 2, max(0, len(cells) - body_h)))
        for r in cells[top: top + body_h]:
            s, last = "", ""
            for ch, pre in r:
                if pre != last:
                    s += RESET + pre if pre else RESET
                    last = pre
                s += ch
            out.append(s + RESET)
        self.last_frame = out
        return out

    def draw(self):
        fr = self.frame()
        self.out(ESC + "[H" + "".join(l + ESC + "[K\r\n" for l in fr[:-1]) + fr[-1] + ESC + "[K" + ESC + "[J")

    # -- state helpers
    def show_text(self, text, path=None):
        self.idle = False
        self.shown_file = path
        self.text = text
        self.mark = None
        self.pos = 0
        self.term = False
        self.term_marks = []

    def type_text(self, new, cap=12):
        q = len(self.queue)
        scale = 0.5 if q > 5 else 1
        fast = q > 10
        rest = ""
        if len(new) > 3000:
            cut = new.find("\n", 400)
            cut = len(new) if cut < 0 else cut
            rest, new = new[cut + 1:], new[: cut + 1] if cut < len(new) else new
            cap = min(cap, 8)
        if fast:
            rest, new = new + rest, ""
        steps = build_steps(new, True, self.rng) if new else []
        total = sum(d for _, d in steps)
        if total * scale > cap * 1000:
            scale = cap * 1000 / total
        if scale < 0.3:
            steps = [s for k, s in enumerate(steps) if s[0] is not None and not (k + 1 < len(steps) and steps[k + 1][0] is None)]
        deadline = time.monotonic() + cap + 2
        acc = 0.0
        cue = None
        self.show_cursor = True
        for ch, d in steps:
            acc += d * scale
            if time.monotonic() > deadline:
                acc = 0
            if acc >= 4:
                self.draw()
                if cue:
                    self.click(cue)
                    cue = None
                self.sleep(acc)
                acc = 0
            if ch is None:
                if self.pos > 0:
                    self.text = self.text[: self.pos - 1] + self.text[self.pos:]
                    self.pos -= 1
            else:
                self.text = self.text[: self.pos] + ch + self.text[self.pos:]
                self.pos += len(ch)
            if self.sound and (not ch or not ch.isspace() or len(ch) == 1):
                from . import sound as _s
                cue = "bulk" if scale < .3 else _s.sound_for(ch)
        if cue:
            self.draw()
            self.click(cue)
        if rest:
            lines = rest.split("\n")
            per = min(40, 4000 / max(1, len(lines)))
            for k, ln in enumerate(lines):
                s = ln + ("\n" if k < len(lines) - 1 else "")
                self.text = self.text[: self.pos] + s + self.text[self.pos:]
                self.pos += len(s)
                self.draw()
                if ln.strip():
                    self.click("bulk")
                self.sleep(per)
        self.draw()

    # -- events
    def do_write(self, ev):
        self.show_text("", ev.get("file"))
        self.draw()
        self.sleep(300)
        self.type_text(lf(ev.get("content") or ""))
        self.show_cursor = False
        self.draw()

    def do_edit(self, ev):
        old, new = lf(ev.get("old") or ""), lf(ev.get("new") or "")
        disk = ev.get("after")
        if isinstance(disk, str):
            disk = lf(disk)
        else:
            disk = read_local_text(ev["file"])
            if disk is None:
                return
        before = pos = None
        if new and not ev.get("replace_all") and old and new in disk:
            pos = disk.find(new)
            before = disk[:pos] + old + disk[pos + len(new):]
        elif old and old in disk:
            before, pos = disk, disk.find(old)
        elif old and self.shown_file == ev["file"] and old in self.text:
            before, pos = self.text, self.text.find(old)  # file rewritten later: build on the screen
        if before is None:
            self.show_text(disk, ev["file"])
            s = disk.find(new) if new else -1
            if s >= 0:
                self.pos = s
                self.mark = (s, s + len(new), C_NEW)
                self.draw()
                self.sleep(900)
            self.mark = None
            self.draw()
            return
        self.show_text(before, ev["file"])
        self.pos = pos
        self.show_cursor = True
        self.draw()
        self.sleep(self.rng.uniform(500, 900) * (0.5 if len(self.queue) > 5 else 1))
        self.mark = (pos, pos + len(old), C_DEL)
        self.draw()
        self.sleep(300)
        self.mark = None
        self.text = self.text[:pos] + self.text[pos + len(old):]
        self.draw()
        if old:
            self.click("backspace")
        self.sleep(80)
        self.type_text(new)
        self.show_cursor = False
        self.draw()
        if ev.get("replace_all"):
            final = read_local_text(ev["file"])
            if final is not None and final != self.text:
                self.text = final
                self.draw()

    def do_jump(self, ev):
        """Skipped edits of one file: show its final state at once (silent)."""
        text = read_local_text(ev.get("file"))
        if text is None:
            return
        self.show_text(text, ev["file"])
        self.draw()
        self.sleep(300)

    # -- terminal scene
    def feed(self, ev):
        """One record read from events.jsonl -> the queue (edits, terminal scenes) or the activity log.
        Returns "activity", "queued" or None (ignored)."""
        if ev.get("kind") == "activity":
            if not (isinstance(ev.get("tool"), str) and ev["tool"]):
                return None
            if ev.get("scene") == "terminal":
                how = self.feed_terminal(ev)
                if how != "line":
                    return how
            self.activity(ev)
            return "activity"
        if isinstance(ev.get("file"), str) and ev["file"] and isinstance(ev.get("tool"), str):
            self.queue.append(ev)
            return "queued"
        return None

    def feed_terminal(self, ev):
        """Route a terminal record: "queued" (a scene or a compact block waits its turn in the queue), None
        (kept for a scene, or dropped) or "line" (show it as the one-line activity it also is)."""
        phase = ev.get("phase")
        if phase == "start":
            rid = ev.get("id")
            if not self.term_on or not isinstance(rid, str) or not rid or not isinstance(ev.get("command"), str) \
                    or rid in self.term_done or rid in self.term_open:
                return "line"
            self.term_open[rid] = True
            self.queue.append(ev)
            return "queued"
        if phase != "end":
            return "line"
        if not self.term_on:
            return None  # scenes are off: the start's one line is all there is, as before
        ref = ev.get("ref")
        if not isinstance(ref, str) or not ref or not isinstance(ev.get("output"), str):
            return "line"
        if self.term_skip.pop(ref, None):
            return "line"
        if ref in self.term_open:
            self.term_ends[ref] = ev  # its scene is queued or waiting right now
            return None
        if ref in self.term_done:
            return None  # a duplicate
        _remember(self.term_done, ref)
        self.queue.append(ev)  # late (we stopped waiting) or its start was never seen: a compact block
        return "queued"

    def term_add(self, s, color=""):
        """Append text to the scene (the view follows the end)."""
        a = len(self.text)
        self.text += s
        self.pos = len(self.text)
        if color and s.strip("\n"):
            self.term_marks.append((a, a + len(s.rstrip("\n")), color))

    def term_status(self, end):
        color = C_WARN if end.get("interrupted") is True or end.get("background") is True else \
            C_FAIL if end.get("failed") is True or end.get("exit") not in (None, 0) else C_OK
        self.term_add("[%s]" % terminal.status_text(end), color)

    def term_wait(self, rid):
        """Show "running" until the scene's end record is here -> that record, or None when we stop waiting
        (TERM_WAIT_MAX seconds, or TERM_WAIT_BUSY seconds with other events queued behind)."""
        base, marks = self.text, list(self.term_marks)
        waited = 0.0  # ms of viewer time
        k = 0
        while True:
            self.text, self.term_marks = base, list(marks)
            self.pos = len(base)
            end = self.term_ends.pop(rid, None)
            if end is not None and k:
                return end
            if end is None and k and (waited > TERM_WAIT_MAX * 1000 or (waited > TERM_WAIT_BUSY * 1000 and self.queue)):
                return None
            self.term_add("running" + "." * (k % 4), C_DIM)
            self.draw()
            if end is not None:  # already here (replay, a fast command): still one beat of "running"
                self.term_ends[rid] = end
                self.sleep(250)
            else:
                self.sleep(TERM_POLL_MS)
                waited += TERM_POLL_MS
                if self.poll:
                    self.poll()
            k += 1

    def do_terminal(self, ev):
        """A shell command acted out: prompt, the command typed, "running", the output line by line (no
        typing, no sound), a status line."""
        rid = ev["id"]
        prompt = term_prompt(ev)
        cmd = lf(ev.get("command") or "")
        self.show_text(prompt, None)
        self.term = True
        self.term_marks = [(0, len(prompt.rstrip()), C_PROMPT)]
        self.pos = len(self.text)
        self.show_cursor = True
        self.draw()
        self.sleep(300)
        self.type_text(cmd, cap=TERM_TYPE_CAP)
        self.term_add("\n")
        self.show_cursor = False
        try:
            end = self.term_wait(rid)
        finally:
            self.term_open.pop(rid, None)
        if end is None:
            _remember(self.term_late, rid, cmd.split("\n", 1)[0])
            self.term_add("[still running: its output is shown when it ends]", C_DIM)
            self.draw()
            self.sleep(400)
            return
        _remember(self.term_done, rid)
        out = lf(end.get("output") or "")
        ls = out.split("\n") if out else []
        per = min(40, 1200 / max(1, len(ls)))
        for ln in ls:
            self.term_add(ln + "\n", C_DIM if terminal._MORE_RE.match(ln) else "")
            self.draw()
            self.sleep(per)
        self.term_status(end)
        self.draw()
        self.sleep(500)

    def do_term_block(self, ev):
        """An end record without a scene to finish (we stopped waiting for it, or its start was never seen):
        its output at once as a short block, below the scene on screen if there is one."""
        cmd = self.term_late.pop(ev.get("ref"), "")
        ls = lf(ev.get("output") or "").split("\n") if ev.get("output") else []
        if len(ls) > TERM_BLOCK_LINES:
            ls = ls[:8] + ["… %d more lines …" % (len(ls) - 11)] + ls[-3:]
        if not self.term or self.idle:
            self.show_text("", None)
            self.term = True
        elif self.text:
            self.term_add("\n\n" if not self.text.endswith("\n") else "\n")
        self.show_cursor = False
        title = "output of: " + cmd if cmd else "output of an earlier %s command" % \
            ("PowerShell" if ev.get("shell") == "powershell" else "shell")
        self.term_add(title + "\n", C_DIM)
        for ln in ls:
            self.term_add(ln + "\n", C_DIM if terminal._MORE_RE.match(ln) else "")
        self.term_status(ev)
        self.draw()
        self.sleep(600)

    def term_degrade(self, ev):
        """Long queue: a queued scene (or block) becomes the one-line activity it also is."""
        if ev.get("phase") == "start":
            rid = ev.get("id")
            self.term_open.pop(rid, None)
            end = self.term_ends.pop(rid, None)
            self.activity(ev)
            if end is not None:
                self.activity(end)
            else:
                _remember(self.term_skip, rid)
        else:
            self.activity(ev)

    def activity(self, ev):
        """Quiet activity: one compact line, no typing, no sound."""
        line = "%s  %s  %s  %s" % (time.strftime("%H:%M:%S", time.localtime(ev.get("ts") or time.time())),
                                  ev.get("agent") or "?", ev.get("tool") or "?", ev.get("summary") or "")
        self.acts.append(common.sanitize(line, keep=""))
        del self.acts[:-200]
        self.act_t = time.monotonic()
        self.idle_msg = self.default_idle
        self.draw()

    def skip_ahead(self):
        """Long queue: edits of the same file collapse to one "show the final state" step; returns how many
        queued edits were skipped (also shown in the header for a few seconds)."""
        scenes = [ev for ev in self.queue if ev.get("scene") == "terminal"]
        if scenes:  # terminal scenes are not typed when we are this far behind: one activity line each
            self.queue = [ev for ev in self.queue if ev.get("scene") != "terminal"]
            for ev in scenes:
                self.term_degrade(ev)
        counts = {}
        for ev in self.queue:
            counts[str(ev.get("file"))] = counts.get(str(ev.get("file")), 0) + 1
        seen, out, skipped = {}, [], 0
        for ev in self.queue:
            k = str(ev.get("file"))
            seen[k] = seen.get(k, 0) + 1
            if seen[k] < counts[k]:
                skipped += 1
            elif counts[k] > 1:
                out.append(dict(ev, tool="Jump", quiet=True))
            else:
                out.append(ev)
        if len(out) > QUEUE_CAP:
            skipped += len(out) - QUEUE_CAP
            out = out[-QUEUE_CAP:]
        self.queue = out
        if skipped:
            self.skipped += skipped
            self.notice = "skipped %d" % self.skipped
            self.notice_t = time.monotonic()
        return skipped

    def process(self, ev):
        if ev.get("scene") == "terminal" and ev.get("kind") == "activity":
            self.cur = (common.sanitize(ev.get("agent") or "?", keep=""), "terminal",
                        common.sanitize(ev.get("tool") or "", keep=""))
            self.idle_msg = self.default_idle
            self.silent = ev.get("quiet") is not False  # the existing rule: quiet records make no sound
            try:
                if ev.get("phase") == "start":
                    self.do_terminal(ev)
                else:
                    self.do_term_block(ev)
            except Quit:
                raise
            except Exception:
                pass
            self.processed += 1
            return
        if ev.get("kind") == "activity":
            return self.activity(ev)
        self.cur = tuple(common.sanitize(ev.get(k) or d, keep="") for k, d in (("agent", "?"), ("file", ""), ("tool", "")))
        self.idle_msg = self.default_idle
        src = str(ev.get("source") or "")
        # sound only for a real, non-quiet edit; never for quiet / shell-derived / git-derived / skipped ones
        self.silent = not (ev.get("kind") == "edit" and not ev.get("quiet")) or "bash" in src or src == "git"
        try:
            if ev.get("tool") == "Jump":
                self.do_jump(ev)
            elif ev.get("tool") == "Write":
                self.do_write(ev)
            elif ev.get("tool") == "NotebookEdit":
                self.do_write(dict(ev, content=ev.get("new_source") or ""))
            else:
                self.do_edit(ev)
        except Quit:
            raise
        except Exception:
            pass
        self.processed += 1

    def show_idle(self):
        self.idle = True
        self.shown_file = None
        self.cur = ("", "", "")
        self.draw()


def run(events_path=None, replay=None, banner=None, until_idle=False, speed=None, out=None, size=None,
        getkey=None, sleep=None, rng=None, sound=None, tick=None, tick_every=10.0):
    """Main loop. Returns the viewer (tests inspect .text). until_idle: stop once the queue is drained."""
    if speed is None:
        try:
            speed = float(os.environ.get("CUCKCODING_SPEED") or 1)
        except ValueError:
            speed = 1.0
    v = Viewer(out=out, size=size, sleep=sleep, getkey=getkey, speed=speed, rng=rng, banner=banner, sound=sound)
    path = events_path or common.events_path()
    cutoff = time.time() - float(replay) * 60 if replay else None
    try:
        offset = 0 if replay else (os.path.getsize(path) if os.path.exists(path) else 0)
    except OSError:
        offset = 0
    partial = ""
    last_act = time.monotonic()

    def read_new():
        """Read what was appended to the events file and hand each record to the viewer."""
        nonlocal offset, partial, last_act
        try:
            size_now = os.path.getsize(path)
        except OSError:
            size_now = 0
        if size_now < offset:
            offset, partial = 0, ""
        if size_now > offset:
            with open(path, "rb") as f:
                f.seek(offset)
                data = f.read(size_now - offset)
            offset += len(data)
            lines = (partial + data.decode("utf-8", "replace")).split("\n")
            partial = lines.pop()
            for l in lines:
                try:
                    ev = json.loads(l)
                except ValueError:
                    continue
                if not isinstance(ev, dict) or (cutoff is not None and (ev.get("ts") or 0) < cutoff):
                    continue
                if v.feed(ev) == "activity":
                    last_act = time.monotonic()
    v.poll = read_new
    v.show_idle()
    last_tick = time.monotonic()
    try:
        while True:
            v.check_keys()
            if tick and time.monotonic() - last_tick >= tick_every:
                last_tick = time.monotonic()
                try:
                    tick()  # e.g. bring a crashed watcher back
                except Exception:
                    pass
            read_new()
            if len(v.queue) > SKIP_OVER:
                v.skip_ahead()
            if v.queue:
                ev = v.queue.pop(0)
                v.process(ev)
                v.sleep(150 if len(v.queue) > 10 else 600)
                last_act = time.monotonic()
            else:
                if until_idle and v.processed:
                    return v
                if not v.idle and time.monotonic() - last_act > 8:
                    v.show_idle()
                v.sleep(100)
    except Quit:
        v.quit = True
        return v


# ---- terminal plumbing ------------------------------------------------------------
def enable_vt():
    if os.name == "nt":
        os.system("")
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 0x0004)
        except Exception:
            pass


class Keys:
    """Non-blocking single-key reader. Context manager (cbreak on unix)."""

    def __enter__(self):
        self.old = None
        if os.name != "nt" and sys.stdin.isatty():
            import termios
            import tty
            self.fd = sys.stdin.fileno()
            self.old = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        return self

    def __exit__(self, *a):
        if self.old is not None:
            import termios
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.old)

    def __call__(self):
        try:
            if os.name == "nt":
                import msvcrt
                if msvcrt.kbhit():
                    ch = msvcrt.getwch()
                    return ch
                return None
            if not sys.stdin.isatty():
                return None
            import select
            if select.select([sys.stdin], [], [], 0)[0]:
                return os.read(self.fd, 1).decode("utf-8", "ignore")
        except Exception:
            return None
        return None


def run_terminal(events_path=None, replay=None, banner=None, until_idle=False, tick=None):
    """Run on the real terminal (alt screen, hidden cursor). Returns True if the user did NOT quit early."""
    enable_vt()
    w = sys.stdout.write

    def out(s):
        w(s)
        sys.stdout.flush()
    out(ESC + "[?1049h" + ESC + "[?25l" + ESC + "[2J")
    quit_early = False
    try:
        with Keys() as keys:
            snd = None
            if not os.environ.get("CUCKCODING_NO_SOUND"):
                from . import sound
                snd = sound.Player()
            v = run(events_path, replay, banner, until_idle, out=out, getkey=keys, sound=snd, tick=tick)
            quit_early = getattr(v, "quit", False)
    except KeyboardInterrupt:
        quit_early = True
    finally:
        out(RESET + ESC + "[?25h" + ESC + "[?1049l")
    return not quit_early
