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
        with open(common.pid_path(), encoding="utf-8") as f:
            pid = int(f.read().strip())
        return pid if common.pid_alive(pid) else None
    except Exception:
        return None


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
    with open(common.pid_path(), "w", encoding="utf-8") as f:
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
        subprocess.call([exe, "-n", "-u", os.path.join(LIB, "typing.lua")], env=denv)
        return os.path.exists(dump)
    finally:
        demo.cleanup(d)


def typing(args):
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
    exe = shutil.which(nvim_cmd())
    plain_mode = "--plain" in args or not exe or not nvim_ok(exe)
    env = dict(os.environ, CUCKCODING_EVENTS=common.events_path(), CUCKCODING_HOME=common.data_dir())
    env["CUCKCODING_PY"] = sys.executable or "python3"  # typing.lua starts the sound helper with it
    if replay:
        env["CUCKCODING_REPLAY"] = replay
    watch_dir = args[args.index("--dir") + 1] if "--dir" in args and args.index("--dir") + 1 < len(args) else None
    if watch_dir:  # the git-poll fallback is opt-in now (hooks see shell changes); `--dir` asks for it
        register_watch_dir(watch_dir)
    started = start_watcher()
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
                    done = plain.run_terminal(ep, replay="5", until_idle=True)
                finally:
                    demo.cleanup(d)
            else:
                done = play_demo(exe, env)
            if not done:
                return 0
            banner = demo.BANNER
        if plain_mode:
            from . import plain
            plain.run_terminal(common.events_path(), replay, banner)
        else:
            if banner:
                env["CUCKCODING_BANNER"] = banner
            subprocess.call([exe, "-n", "-u", os.path.join(LIB, "typing.lua")], env=env)
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        stop_watcher(started)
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
