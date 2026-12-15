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
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", s)


def short_path(p):
    q = p.replace("\\", "/")
    h = common.home().replace("\\", "/")
    if h and (q == h or q.startswith(h + "/")):
        return "~" + q[len(h):]
    return p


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
        self.idle = True
        self.shown_file = None
        self.last_frame = []
        self.processed = 0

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

    def click(self, name="key"):
        if self.sound:
            self.sound.play(name)

    # -- rendering
    def frame(self):
        w, h = self.size()
        w = max(20, w)
        h = max(5, h)
        rows = []  # list of (visual line string)
        head = header_text(*self.cur, len(self.queue), w)
        mark = self.sound.status() if self.sound else ""
        if mark and w >= 30:
            head = head[: w - 1 - len(mark) - 3].ljust(w - 1 - len(mark) - 1) + mark
        head = head[: w - 1]
        out = [C_HEAD + head.ljust(w - 1) + RESET]
        body_h = h - 1
        if self.idle:
            msg = self.idle_msg
            lines = [""] * max(0, body_h // 2 - 1) + [C_IDLE + msg + RESET]
            return out + [l for l in lines][:body_h]
        text = self.text
        col = [""] * len(text)
        off = 0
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
            cw = cwidth(ch)
            if rw + cw > w - 1:
                cells.append(row)
                row, rw = [], 0
                if self.show_cursor and idx == self.pos:
                    cursor_at = (len(cells), 0)
            disp = "    " if ch == "\t" else ch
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
        self.type_text(ev.get("content") or "")
        self.show_cursor = False
        self.draw()

    def do_edit(self, ev):
        old, new = ev.get("old") or "", ev.get("new") or ""
        disk = ev.get("after")
        if not isinstance(disk, str):
            try:
                with open(ev["file"], encoding="utf-8", errors="replace") as f:
                    disk = f.read()
            except OSError:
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
            try:
                with open(ev["file"], encoding="utf-8", errors="replace") as f:
                    final = f.read()
                if final != self.text:
                    self.text = final
                    self.draw()
            except OSError:
                pass

    def process(self, ev):
        self.cur = (ev.get("agent") or "?", ev.get("file") or "", ev.get("tool") or "")
        self.idle_msg = self.default_idle
        try:
            if ev.get("tool") == "Write":
                self.do_write(ev)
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
        getkey=None, sleep=None, rng=None, sound=None):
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
    v.show_idle()
    try:
        while True:
            v.check_keys()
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
                    if isinstance(ev, dict) and ev.get("file") and ev.get("tool") and (cutoff is None or (ev.get("ts") or 0) >= cutoff):
                        v.queue.append(ev)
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


def run_terminal(events_path=None, replay=None, banner=None, until_idle=False):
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
            v = run(events_path, replay, banner, until_idle, out=out, getkey=keys, sound=snd)
            quit_early = getattr(v, "quit", False)
    except KeyboardInterrupt:
        quit_early = True
    finally:
        out(RESET + ESC + "[?25h" + ESC + "[?1049l")
    return not quit_early
