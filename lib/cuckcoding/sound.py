"""Soft typing sounds (stdlib only, standalone so it can also run as a helper process).

- sounds live in lib/cuckcoding/sounds/*.wav (made by tools/gen_sounds.py)
- settings: <data dir>/sound.json  {"muted": bool, "volume": 0.0-1.0}
- players: macOS `afplay -v`, Windows winsound (in-process), Linux paplay / aplay
- helper mode (used by the Neovim viewer): `python3 -I sound.py`; reads one command per line on stdin:
  key | space | return | backspace | mute 0/1 | vol 0.45 | quit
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
KEYS = ("key1", "key2", "key3", "key4")
SPECIAL = ("space", "return", "backspace")
DEFAULT = {"muted": False, "volume": 0.5}
MAX_PER_SEC = 25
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
    if ch == "\n" or ch == "\r":
        return "return"
    if ch == " ":
        return "space"
    return None


class Player:
    """Plays key sounds. Cheap: one tiny process per sound on mac/linux, in-memory winsound on Windows."""

    def __init__(self, plat=None, which=shutil.which, spawn=None, clock=time.monotonic, rng=None, load_state=True):
        self.plat = plat or platform()
        self.which = which
        self.clock = clock
        self.rng = rng or random
        self._spawn = spawn or self._popen
        st = load() if load_state else dict(DEFAULT)
        self.muted, self.volume = st["muted"], st["volume"]
        self.last = -1.0
        self.procs = []
        self.mem = {}
        self.available = self._probe()

    def _probe(self):
        if self.plat == "win":
            try:
                import winsound  # noqa: F401
            except ImportError:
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
    def throttled(self):
        now = self.clock()
        if self.last >= 0 and now - self.last < 1.0 / MAX_PER_SEC:
            return True
        self.last = now
        return False

    def pick(self, name):
        if name in ("key", None):
            return self.rng.choice(KEYS)
        return name if name in SPECIAL else self.rng.choice(KEYS)

    def play(self, name="key"):
        """Play a sound; returns True if one was started."""
        if self.muted or not self.available or self.volume <= 0 or self.throttled():
            return False
        f = self.pick(name)
        vol = clamp(self.volume * self.rng.uniform(0.85, 1.15))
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
        import winsound
        key = (path, round(vol, 1))
        data = self.mem.get(key)
        if data is None:
            import wave
            import array
            with wave.open(path, "rb") as w:
                params = w.getparams()
                frames = w.readframes(w.getnframes())
            a = array.array("h")
            a.frombytes(frames)
            a = array.array("h", [int(x * key[1]) for x in a])
            import io
            bio = io.BytesIO()
            with wave.open(bio, "wb") as w:
                w.setparams(params)
                w.writeframes(a.tobytes())
            data = self.mem[key] = bio.getvalue()
        winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        return True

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
        elif c in ("key",) + SPECIAL:
            p.play(c)


if __name__ == "__main__":
    helper_main()
