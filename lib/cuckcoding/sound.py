"""Soft typing sounds (stdlib only, standalone so it can also run as a helper process).

- sounds live in lib/cuckcoding/sounds/*.wav (see sounds/CREDITS.md)
- settings: <data dir>/sound.json  {"muted": bool, "volume": 0.0-1.0}
- players: macOS `afplay -v`, Windows waveOut (in-process), Linux paplay / aplay
- helper mode (used by the Neovim viewer): `python3 -I sound.py`; reads one command per line on stdin:
  key | space | return | backspace | bulk | mute 0/1 | vol 0.45 | quit
"""
import os
import sys
import json
import time
import random
import shutil
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SOUNDS = os.path.join(HERE, "sounds")
KEYS = tuple("key%d" % i for i in range(1, 13))
SPECIAL = ("space", "return", "backspace")
DEFAULT = {"muted": False, "volume": 0.5}
MIN_GAP = 0.040
STEP = 0.1


def data_dir():
    return os.environ.get("CUCKCODING_HOME") or os.path.join(os.path.expanduser("~"), ".cuckcoding")


def settings_path():
    return os.path.join(data_dir(), "sound.json")


def clamp(v):
    return max(0.0, min(1.0, float(v)))


def load():
    s = dict(DEFAULT)
    try:
        with open(settings_path(), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            if isinstance(d.get("muted"), bool):
                s["muted"] = d["muted"]
            if isinstance(d.get("volume"), (int, float)) and not isinstance(d.get("volume"), bool):
                s["volume"] = clamp(d["volume"])
    except (OSError, ValueError):
        pass
    return s


def save(s):
    try:
        os.makedirs(data_dir(), exist_ok=True)
        tmp = settings_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"muted": bool(s["muted"]), "volume": round(clamp(s["volume"]), 2)}, f)
        os.replace(tmp, settings_path())
    except OSError:
        pass


def platform():
    if os.name == "nt":
        return "win"
    return "mac" if sys.platform == "darwin" else "linux"


def player_cmd(plat, path, vol, which=shutil.which):
    """Argv that plays `path` at volume 0..1 for this OS, or None (Windows plays in-process; no player = None)."""
    vol = clamp(vol)
    if plat == "mac":
        return ["afplay", "-v", "%.2f" % vol, path] if which("afplay") else None
    if plat == "linux":
        if which("paplay"):
            return ["paplay", "--volume=%d" % int(vol * 65536), path]
        if which("aplay"):
            return ["aplay", "-q", path]  # aplay has no volume option
    return None


def sound_for(ch):
    if ch is None:
        return "backspace"
    if ch in ("\n", "\r"):
        return "return"
    return "space" if ch.isspace() else "key"


class Rhythm:
    """Select and accent visible strokes only. No timer, queue or catch-up clicks."""
    def __init__(self, rng):
        self.rng = rng
        self.last = None
        self.gap = 0
        self.beat = 0
        self.length = 3
        self.previous = None

    def accent(self, name, now):
        elapsed = float("inf") if self.last is None else now - self.last
        if elapsed < MIN_GAP:
            return 0
        if name == self.previous == "return" and elapsed < 1.2:
            return 0
        if name not in SPECIAL and elapsed < self.gap:
            return 0
        if elapsed > 0.23:
            self.beat = 0
        if name == "bulk":
            self.gap = self.rng.uniform(.19, .34)
            strength = .44
        elif name in SPECIAL:
            strength = {"space": .55, "return": 1.05, "backspace": .76}[name]
            self.gap = .050 if name != "return" else .11
            self.beat = 1 if name == "backspace" else 0
        else:
            # Short runs, then leave a few visible characters unvoiced.
            if self.beat == 0:
                self.length = self.rng.choice((2, 3, 3, 4, 5))
            strength = (1.0, .53, .74, .49, .64)[self.beat]
            self.beat += 1
            if self.beat >= self.length:
                self.beat = 0
                self.gap = self.rng.uniform(.15, .23)
            else:
                self.gap = self.rng.uniform(.054, .09)
        self.last = now
        self.previous = name
        return strength * self.rng.uniform(.91, 1.08)


class WaveOut:
    """One Windows voice per overlapping keystroke. No backlog after pauses."""
    def __init__(self, rate):
        import atexit
        import ctypes as ct
        import struct

        class Header(ct.Structure):
            _fields_ = [("data", ct.c_void_p), ("size", ct.c_uint32),
                        ("recorded", ct.c_uint32), ("user", ct.c_size_t),
                        ("flags", ct.c_uint32), ("loops", ct.c_uint32),
                        ("next", ct.c_void_p), ("reserved", ct.c_size_t)]

        self.header = Header
        self.api = ct.WinDLL("winmm")
        # WAVEFORMATEX: PCM, mono, signed 16 bit.
        self.fmt = struct.pack("<HHIIHHH", 1, 1, rate, 2 * rate, 2, 16, 0)
        self.voices = []
        atexit.register(self.close)

    def play(self, frames):
        import ctypes as ct
        api = self.api
        size = ct.sizeof(self.header)
        for i, (handle, header, data) in enumerate(self.voices):
            if header.flags & 1:  # WHDR_DONE
                if api.waveOutUnprepareHeader(handle, ct.byref(header), size) == 0:
                    self.voices.pop(i)
                    break
        else:
            if len(self.voices) >= 10:
                return False
            handle = ct.c_void_p()
            if api.waveOutOpen(ct.byref(handle), -1, self.fmt, 0, 0, 0):
                return False
        data = ct.create_string_buffer(frames)
        header = self.header(ct.addressof(data), len(frames))
        if api.waveOutPrepareHeader(handle, ct.byref(header), size):
            api.waveOutClose(handle)
            return False
        if api.waveOutWrite(handle, ct.byref(header), size):
            api.waveOutUnprepareHeader(handle, ct.byref(header), size)
            api.waveOutClose(handle)
            return False
        # Hold both references while WinMM uses these addresses asynchronously.
        self.voices.append((handle, header, data))
        return True

    def close(self):
        import ctypes as ct
        for handle, header, data in self.voices:
            self.api.waveOutReset(handle)
            self.api.waveOutUnprepareHeader(handle, ct.byref(header), ct.sizeof(header))
            self.api.waveOutClose(handle)
        self.voices.clear()


class Player:
    """Plays key sounds. Cheap: one tiny process per sound on mac/linux, in-memory waveOut on Windows."""

    def __init__(self, plat=None, which=shutil.which, spawn=None, clock=time.monotonic, rng=None, load_state=True):
        self.plat = plat or platform()
        self.which = which
        self.clock = clock
        self.rng = rng or random
        self._spawn = spawn or self._popen
        st = load() if load_state else dict(DEFAULT)
        self.muted, self.volume = st["muted"], st["volume"]
        self.rhythm = Rhythm(self.rng)
        self.procs = []
        self.mem = {}
        self.output = None
        self.previous = None
        self.available = self._probe()

    def _probe(self):
        if self.plat == "win":
            try:
                import ctypes
                if not ctypes.WinDLL("winmm").waveOutGetNumDevs():
                    return False
            except (ImportError, AttributeError, OSError):
                return False
            return os.path.isdir(SOUNDS)
        return os.path.isdir(SOUNDS) and player_cmd(self.plat, "x.wav", 0.5, self.which) is not None

    # -- state
    def persist(self):
        save({"muted": self.muted, "volume": self.volume})

    def set_muted(self, m, persist=True):
        self.muted = bool(m)
        if persist:
            self.persist()

    def toggle(self):
        self.set_muted(not self.muted)
        return self.muted

    def adjust(self, delta):
        self.volume = round(clamp(self.volume + delta), 2)
        self.persist()
        return self.volume

    # -- playing
    def pick(self, name):
        if name in SPECIAL:
            return name
        self.previous = self.rng.choice([k for k in KEYS if k != self.previous])
        return self.previous

    def play(self, name="key"):
        """Play a sound; returns True if one was started."""
        if self.muted or not self.available or self.volume <= 0:
            return False
        accent = self.rhythm.accent(name, self.clock())
        if not accent:
            return False
        f = self.pick(name)
        vol = clamp(self.volume * accent)
        path = os.path.join(SOUNDS, f + ".wav")
        try:
            if self.plat == "win":
                return self._play_win(path, vol)
            cmd = player_cmd(self.plat, path, vol, self.which)
            if not cmd:
                return False
            self._reap()
            self.procs.append(self._spawn(cmd))
            return True
        except Exception:
            return False

    def _popen(self, cmd):
        kw = {"start_new_session": True} if os.name != "nt" else {}
        return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, **kw)

    def _reap(self):
        """poll() finished children so none stays a zombie; drop stragglers."""
        alive = []
        for p in self.procs:
            try:
                if p.poll() is None:
                    alive.append(p)
            except Exception:
                pass
        self.procs = alive[-8:]

    def _play_win(self, path, vol):
        key = (path, max(0.01, round(vol, 2)))
        data = self.mem.get(key)
        if data is None:
            import wave
            import array
            with wave.open(path, "rb") as w:
                if w.getnchannels() != 1 or w.getsampwidth() != 2:
                    return False
                if self.output is None:
                    self.output = WaveOut(w.getframerate())
                frames = w.readframes(w.getnframes())
            a = array.array("h")
            a.frombytes(frames)
            data = self.mem[key] = array.array("h", (int(x * key[1]) for x in a)).tobytes()
        return self.output.play(data)

    def status(self):
        """Header marker, or '' when no player is available."""
        if not self.available:
            return ""
        return "🔇 muted" if self.muted else "🔊"

    def handle_key(self, k):
        """Viewer key handling. Returns True if the key was ours."""
        if not self.available:
            return False
        if k in ("m", "M"):
            self.toggle()
        elif k == "-":
            self.adjust(-STEP)
        elif k in ("+", "="):
            self.adjust(STEP)
        else:
            return False
        return True


def helper_main(stdin=None):
    p = Player()
    sys.stdout.write("state %d %d %.2f\n" % (p.available, p.muted, p.volume))
    sys.stdout.flush()
    for line in (stdin or sys.stdin):
        parts = line.split()
        if not parts:
            continue
        c = parts[0]
        if c == "quit":
            break
        if c == "mute" and len(parts) > 1:
            p.set_muted(parts[1] == "1")
        elif c == "vol" and len(parts) > 1:
            try:
                p.volume = clamp(parts[1])
                p.persist()
            except ValueError:
                pass
        elif c in ("key", "bulk") + SPECIAL:
            p.play(c)


if __name__ == "__main__":
    helper_main()
