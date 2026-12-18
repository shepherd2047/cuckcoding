"""Terminal viewers (cross-platform): typing view in Neovim, and a plain diff stream.

Process ownership: one viewer per data dir (an OS lock that dies with the process), and one shared watcher
that the viewer starts detached when none holds the watcher lock. The viewer re-checks about every 10 s
while it runs and never kills the watcher when it exits (the watcher quits by itself when no viewer is left)."""
import os
import re
import sys
import time
import shutil
import subprocess

from . import common

LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WATCH_EVERY = 10.0  # seconds between "is the watcher still running?" checks while a viewer is open

_lock = None  # the viewer lock handle, kept for the life of the process
_spawned = None  # (Popen, monotonic time) of the last watcher we started


def nvim_cmd():
    return os.environ.get("CUCKCODING_NVIM") or "nvim"


# ---- safe output ------------------------------------------------------------------
_SGR = re.compile("(\x1b\\[(?:0|1|31|32|36)m)")  # the colors common.render_block itself writes
_REC_ONE_LINE = ("agent", "file", "cwd", "tool", "cell_id", "mode", "summary", "source")
_REC_TEXT = ("content", "old", "new", "new_source", "after")


def safe_rec(rec):
    """Copy of an event record with agent text neutralized (control characters become visible text)."""
    r = dict(rec)
    for k in _REC_ONE_LINE:
        if r.get(k) is not None:
            r[k] = common.sanitize(r[k], keep="")
    for k in _REC_TEXT:
        if r.get(k) is not None:
            r[k] = common.sanitize(r[k])
    return r


def render(rec):
    """common.render_block of a record whose text cannot talk to the terminal."""
    return common.render_block(safe_rec(rec))


def safe_log_text(s):
    """edits.log text for a terminal: our own SGR color codes stay, every other control character is made visible."""
    parts = _SGR.split(s)
    return "".join(p if i % 2 else common.sanitize(p) for i, p in enumerate(parts))


# ---- viewer lock ------------------------------------------------------------------
def acquire_lock():
    """One viewer per data dir (it plays the sounds and looks after the watcher). True when we hold the lock.
    The lock is an OS lock: it dies with the process, so a crash or kill -9 never leaves it stuck."""
    global _lock
    if _lock is not None:
        return True
    p = common.lock_path()
    h = common.try_lock(p)
    if h is None:
        pid = common.read_lock_pid(p)
        print("cuckcoding: a viewer is already running for %s%s.\n"
              "  Look in your other terminal / panel, or run `cuckcoding stop` first."
              % (common.sanitize(common.data_dir(), keep=""), " (pid %d)" % pid if pid else ""), file=sys.stderr)
        return False
    common.write_lock_pid(h)
    _lock = h
    return True


def release_lock():
    global _lock
    h, _lock = _lock, None
    common.unlock(h)


# ---- watcher ----------------------------------------------------------------------
def watcher_pid():
    """Pid of the running watcher (from its pid file, verified), else None."""
    try:
        with open(common.pid_path(), encoding="utf-8") as f:
            pid = int(f.read().strip())
        return pid if common.pid_is(pid, "cc.py", "watch") else None  # a recycled pid is not our watcher
    except Exception:
        return None


def watcher_running():
    return common.lock_is_held(common.watcher_lock_path())


def register_watch_dir(path=None):
    """Ask the watcher to follow the git work tree containing `path` (default: cwd), to catch changes
    made without a hook (shell commands). No-op outside a git work tree. Returns the root or None."""
    try:
        r = subprocess.run(["git", "-C", path or os.getcwd(), "rev-parse", "--show-toplevel"],
                           capture_output=True, timeout=10)
        root = r.stdout.decode("utf-8", "replace").strip() if r.returncode == 0 else ""
        if not root or not os.path.isdir(root):
            return None
        root = os.path.abspath(root)
        os.makedirs(common.data_dir(), exist_ok=True)
        try:
            with open(common.watch_dirs_path(), encoding="utf-8") as f:
                cur = [x.strip() for x in f if x.strip()]
        except OSError:
            cur = []
        if root not in cur:
            cur = (cur + [root])[-3:]
            with open(common.watch_dirs_path(), "w", encoding="utf-8") as f:
                f.write("".join(x + "\n" for x in cur))
        return root
    except Exception:
        return None


def watcher_argv():
    return [sys.executable, "-I", os.path.join(LIB, "cc.py"), "watch"]


def prepare_files():
    """The data dir and the (private) events/log files must exist before anyone tails them."""
    common.ensure_private_dir(common.data_dir())
    for p in (common.events_path(), common.log_path()):
        try:
            common.open_private(p, "a").close()
        except OSError:
            pass


def start_watcher():
    """Start the shared watcher detached (own session) unless one holds its lock. Returns its pid or None."""
    global _spawned
    prepare_files()
    if watcher_running():
        return None
    kw = {}
    if common.IS_WIN:
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(watcher_argv(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **kw)
    _spawned = (p, time.monotonic())
    return p.pid


def ensure_watcher():
    """Called at start and about every WATCH_EVERY seconds: bring a missing or crashed watcher back."""
    try:
        if _spawned and _spawned[0].poll() is None and time.monotonic() - _spawned[1] < 5:
            return None  # we just started one; it is still taking its lock
        return start_watcher()
    except Exception:
        return None


def stop_watcher():
    """Stop the watcher named in our pid file (only if that pid really is our watcher)."""
    pid = watcher_pid()
    if pid:
        common.kill_pid(pid)
    return pid


def run_child(argv, env=None):
    """Run a child (Neovim) to its end; meanwhile look after the watcher. The child never outlives us."""
    p = subprocess.Popen(argv, env=env)
    try:
        while True:
            try:
                return p.wait(timeout=WATCH_EVERY)
            except subprocess.TimeoutExpired:
                ensure_watcher()
    finally:
        if p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=3)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass


def _die_cleanly():
    """Turn SIGTERM/SIGHUP into SystemExit so the viewer cleans up (lock released, Neovim child ended)."""
    import signal

    def h(signum, frame):
        raise SystemExit(0)
    for n in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, n):
            try:
                signal.signal(getattr(signal, n), h)
            except Exception:
                pass


def first_run_path():
    return os.path.join(common.data_dir(), "first_run_done")


def play_demo(exe, env):
    """Replay the built-in demo in Neovim, then delete its throwaway files. Returns False if the user quit early."""
    from . import demo
    d, ep = demo.prepare()
    dump = os.path.join(d, "dump.txt")
    try:
        denv = dict(env, CUCKCODING_EVENTS=ep, CUCKCODING_REPLAY="5", CUCKCODING_DUMP=dump,
                    CUCKCODING_SPEED=demo.env_speed())
        denv.pop("CUCKCODING_BANNER", None)
        run_child([exe, "-n", "-u", os.path.join(LIB, "typing.lua")], env=denv)
        return os.path.exists(dump)
    finally:
        demo.cleanup(d)


def typing(args):
    if not acquire_lock():
        return 1
    try:
        return _typing(args)
    finally:
        release_lock()


def _typing(args):
    replay = None
    if "--replay" in args:
        i = args.index("--replay")
        replay = args[i + 1] if i + 1 < len(args) else "30"
    force_demo = "demo" in args
    if "--mute" in args:
        from . import sound
        st = sound.load()
        st["muted"] = True
        sound.save(st)
    from . import terminal
    if "--no-terminal" in args or "--terminal" in args:  # saved, like --mute: the hook reads it too
        terminal.set_enabled("--no-terminal" not in args)
    exe = shutil.which(nvim_cmd())
    plain_mode = "--plain" in args or not exe or not nvim_ok(exe)
    env = dict(os.environ, CUCKCODING_EVENTS=common.events_path(), CUCKCODING_HOME=common.data_dir())
    env["CUCKCODING_PY"] = sys.executable or "python3"  # typing.lua starts the sound helper with it
    env["CUCKCODING_NO_TERMINAL"] = "0" if terminal.enabled() else "1"  # typing.lua reads only the variable
    if replay:
        env["CUCKCODING_REPLAY"] = replay
    watch_dir = args[args.index("--dir") + 1] if "--dir" in args and args.index("--dir") + 1 < len(args) else None
    if watch_dir:  # the git-poll fallback is opt-in now (hooks see shell changes); `--dir` asks for it
        register_watch_dir(watch_dir)
    ensure_watcher()
    _die_cleanly()
    try:
        auto = (not os.path.exists(first_run_path()) and "--no-demo" not in args and not replay
                and not os.environ.get("CUCKCODING_NO_DEMO"))
        banner = None
        if force_demo or auto:
            try:
                with open(first_run_path(), "w", encoding="utf-8") as f:
                    f.write("1\n")
            except OSError:
                pass
            from . import demo
            if plain_mode:
                from . import plain
                d, ep = demo.prepare()
                try:
                    done = plain.run_terminal(ep, replay="5", until_idle=True, tick=ensure_watcher)
                finally:
                    demo.cleanup(d)
            else:
                done = play_demo(exe, env)
            if not done:
                return 0
            banner = demo.BANNER
        if plain_mode:
            from . import plain
            plain.run_terminal(common.events_path(), replay, banner, tick=ensure_watcher)
        else:
            if banner:
                env["CUCKCODING_BANNER"] = banner
            run_child([exe, "-n", "-u", os.path.join(LIB, "typing.lua")], env)
    except (KeyboardInterrupt, SystemExit):
        pass
    return 0


def nvim_ok(exe):
    """Neovim >= 0.9?"""
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, timeout=10).stdout.decode("utf-8", "replace")
        import re
        m = re.search(r"NVIM v(\d+)\.(\d+)", out)
        return bool(m) and (int(m.group(1)), int(m.group(2))) >= (0, 9)
    except Exception:
        return False


def diff(args):
    if not acquire_lock():
        return 1
    try:
        return _diff(args)
    finally:
        release_lock()


def _diff(args):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if common.IS_WIN:
        os.system("")  # enables ANSI colors in the Windows console
    ensure_watcher()
    _die_cleanly()
    log = common.log_path()
    print("\033[1m== cuckcoding diff: your agent is editing, you are watching (Ctrl-C quits) ==\033[0m", flush=True)
    try:
        if "--replay" in args:
            i = args.index("--replay")
            mins = float(args[i + 1]) if i + 1 < len(args) else 30.0
            cutoff = time.time() - mins * 60
            for r in common.read_events():
                if (r.get("ts") or 0) >= cutoff and r.get("tool") in ("Write", "Edit", "NotebookEdit") and r.get("kind") != "activity":
                    sys.stdout.write(render(r))
            sys.stdout.flush()
            pos = os.path.getsize(log) if os.path.exists(log) else 0
        else:
            pos = 0
            if os.path.exists(log):
                with open(log, "rb") as f:  # last ~300 lines
                    data = f.read()
                tail = b"\n".join(data.split(b"\n")[-300:])
                sys.stdout.write(safe_log_text(tail.decode("utf-8", "replace")))
                sys.stdout.flush()
                pos = len(data)
        buf = b""
        last_check = time.monotonic()
        while True:
            try:
                size = os.path.getsize(log)
            except OSError:
                size = 0
            if size < pos:
                pos = 0
            if size > pos:
                with open(log, "rb") as f:
                    f.seek(pos)
                    chunk = f.read()
                pos += len(chunk)
                buf += chunk
                cut = buf.rfind(b"\n") + 1
                sys.stdout.write(safe_log_text(buf[:cut].decode("utf-8", "replace")))
                sys.stdout.flush()
                buf = buf[cut:]
            if time.monotonic() - last_check >= WATCH_EVERY:
                last_check = time.monotonic()
                ensure_watcher()
            time.sleep(0.3)
    except (KeyboardInterrupt, SystemExit):
        pass
    return 0
