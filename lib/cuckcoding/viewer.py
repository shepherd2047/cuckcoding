"""Terminal viewers (cross-platform): typing view in Neovim, and a plain diff stream."""
import os
import sys
import time
import shutil
import subprocess

from . import common

LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def nvim_cmd():
    return os.environ.get("CUCKCODING_NVIM") or "nvim"


def watcher_pid():
    try:
        with open(common.pid_path()) as f:
            pid = int(f.read().strip())
        return pid if common.pid_alive(pid) else None
    except Exception:
        return None


def start_watcher():
    """Start the background watcher unless one runs. Returns its pid if WE started it."""
    os.makedirs(common.data_dir(), exist_ok=True)
    for p in (common.events_path(), common.log_path()):
        try:
            open(p, "a").close()
        except OSError:
            pass
    if watcher_pid():
        return None
    kw = {}
    if common.IS_WIN:
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen([sys.executable, "-I", os.path.join(LIB, "cc.py"), "watch"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    with open(common.pid_path(), "w") as f:
        f.write(str(p.pid))
    return p.pid


def stop_watcher(pid):
    if pid:
        common.kill_pid(pid)
        try:
            os.remove(common.pid_path())
        except OSError:
            pass


def _die_cleanly():
    """Turn SIGTERM/SIGHUP into SystemExit so the watcher we started is stopped."""
    import signal

    def h(signum, frame):
        raise SystemExit(0)
    for n in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, n):
            try:
                signal.signal(getattr(signal, n), h)
            except Exception:
                pass


def typing(args):
    replay = None
    if "--replay" in args:
        i = args.index("--replay")
        replay = args[i + 1] if i + 1 < len(args) else "30"
    exe = shutil.which(nvim_cmd())
    if not exe:
        print("cuckcoding: Neovim (>= 0.9) not found. Install it, or use: cuckcoding diff", file=sys.stderr)
        return 1
    env = dict(os.environ, CUCKCODING_EVENTS=common.events_path(), CUCKCODING_HOME=common.data_dir())
    if replay:
        env["CUCKCODING_REPLAY"] = replay
    started = start_watcher()
    _die_cleanly()
    try:
        subprocess.call([exe, "-n", "-u", os.path.join(LIB, "typing.lua")], env=env)
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        stop_watcher(started)
    return 0


def diff(args):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if common.IS_WIN:
        os.system("")  # enables ANSI colors in the Windows console
    started = start_watcher()
    _die_cleanly()
    log = common.log_path()
    print("\033[1m== cuckcoding diff: your agent is editing, you are watching (Ctrl-C quits) ==\033[0m", flush=True)
    try:
        if "--replay" in args:
            i = args.index("--replay")
            mins = float(args[i + 1]) if i + 1 < len(args) else 30.0
            cutoff = time.time() - mins * 60
            for r in common.read_events():
                if (r.get("ts") or 0) >= cutoff and r.get("tool") in ("Write", "Edit"):
                    sys.stdout.write(common.render_block(r))
            sys.stdout.flush()
            pos = os.path.getsize(log) if os.path.exists(log) else 0
        else:
            pos = 0
            if os.path.exists(log):
                with open(log, "rb") as f:  # last ~300 lines
                    data = f.read()
                tail = b"\n".join(data.split(b"\n")[-300:])
                sys.stdout.write(tail.decode("utf-8", "replace"))
                sys.stdout.flush()
                pos = len(data)
        buf = b""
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
                sys.stdout.write(buf[:cut].decode("utf-8", "replace"))
                sys.stdout.flush()
                buf = buf[cut:]
            time.sleep(0.3)
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        stop_watcher(started)
    return 0
