"""Command dispatch for everything that is not a terminal viewer."""
import os
import re
import sys
import json
import time
import shutil
import signal
import tempfile
import subprocess

from . import common, settings, __version__

SAMPLE = {"tool_name": "Write", "cwd": "/tmp", "tool_input": {"file_path": "/tmp/cuckcoding-doctor.txt", "content": "hi\n"}}


def bin_dir():
    if os.environ.get("CUCKCODING_BIN_DIR"):
        return os.environ["CUCKCODING_BIN_DIR"]
    if common.IS_WIN:
        return os.path.join(common.data_dir(), "bin")
    return os.path.join(common.home(), ".local", "bin")


def _norm(p):
    return os.path.normcase(os.path.normpath(p))


def user_path(add=None, remove=None):
    """Windows: edit the persistent user PATH (HKCU\\Environment). Skipped when CUCKCODING_NO_PATH is set."""
    if not common.IS_WIN or os.environ.get("CUCKCODING_NO_PATH"):
        return "skipped"
    import winreg
    sub = os.environ.get("CUCKCODING_REG_KEY") or "Environment"  # override is for tests only
    key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, sub, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE)
    try:
        try:
            cur, typ = winreg.QueryValueEx(key, "Path")
        except OSError:
            cur, typ = "", winreg.REG_EXPAND_SZ
        parts = [p for p in cur.split(";") if p]
        if remove:
            parts = [p for p in parts if _norm(p) != _norm(remove)]
        if add and not any(_norm(p) == _norm(add) for p in parts):
            parts.append(add)
        new = ";".join(parts)
        if new != cur:
            winreg.SetValueEx(key, "Path", 0, typ, new)
            if sub == "Environment":
                try:  # tell Explorer so new terminals see it
                    import ctypes
                    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 3000, None)
                except Exception:
                    pass
        return "ok"
    finally:
        winreg.CloseKey(key)


def nvim_cmd():
    return os.environ.get("CUCKCODING_NVIM") or "nvim"


def nvim_version():
    exe = shutil.which(nvim_cmd())
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, timeout=10).stdout.decode("utf-8", "replace")
        m = re.search(r"NVIM v(\d+)\.(\d+)", out)
        return (int(m.group(1)), int(m.group(2))) if m else None
    except Exception:
        return None


def stop_watcher():
    from . import viewer
    viewer.stop_watcher(viewer.watcher_pid())


def _procs():
    """[(pid, command line)] of this user's processes."""
    try:
        if common.IS_WIN:
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"],
                                 capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
            rows = [l.split("\t", 1) for l in out.splitlines() if "\t" in l]
        else:
            out = subprocess.run(["ps", "-u", str(os.getuid()), "-o", "pid=,command="],
                                 capture_output=True, timeout=30).stdout.decode("utf-8", "replace")
            rows = [l.strip().split(None, 1) for l in out.splitlines() if l.strip()]
        return [(int(r[0]), r[1]) for r in rows if len(r) == 2 and r[0].isdigit()]
    except Exception:
        return []


def stop_everything(everything=False):
    """Kill every cuckcoding process of this user: watcher, sound helpers, viewers (and their Neovim), players.
    Default scope: this install (the lib dir we run from and the app dir). everything=True: any path with 'cuckcoding'."""
    lib = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    keys = ["cuckcoding"] if everything else [lib, os.path.abspath(common.app_dir())]
    keys = [k.replace("\\", "/").lower() for k in keys]
    skip = {os.getpid(), os.getppid()}
    if not common.IS_WIN:  # never kill our own ancestors (the shell that typed the command, a test runner)
        try:
            out = subprocess.run(["ps", "-u", str(os.getuid()), "-o", "pid=,ppid="], capture_output=True,
                                 timeout=30).stdout.decode("utf-8", "replace").split()
            par = dict(zip(map(int, out[0::2]), map(int, out[1::2])))
            p = os.getpid()
            while p in par and p > 1:
                p = par[p]
                skip.add(p)
        except Exception:
            pass
    victims = [(pid, cmd) for pid, cmd in _procs()
               if pid not in skip and any(k in cmd.replace("\\", "/").lower() for k in keys)
               and not cmd.lstrip().startswith(("ps ", "grep "))]
    wp = None
    try:
        with open(common.pid_path(), encoding="utf-8") as f:
            wp = int(f.read().strip())
    except Exception:
        pass
    pids = {pid for pid, _ in victims}
    if wp and wp not in skip and common.pid_alive(wp):
        pids.add(wp)
    for pid in pids:
        common.kill_pid(pid)
    deadline = time.time() + 2
    while time.time() < deadline and any(common.pid_alive(p) for p in pids):
        time.sleep(0.1)
    for pid in pids:
        if common.pid_alive(pid) and not common.IS_WIN:
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass
    try:
        os.remove(common.pid_path())
    except OSError:
        pass
    return len(pids)


def cmd_stop(args):
    n = stop_everything("--all" in args)
    print("cuckcoding: stopped %d process(es)" % n)
    return 0


def cmd_setup():
    """Called by install.sh after files are copied: register enabled adapters."""
    names = []
    common.ensure_private_dir(common.data_dir())
    common.write_marker(common.data_dir())
    if os.path.isdir(common.claude_dir()):
        try:
            st = settings.install()
            print("claude: hook %s (%s)" % (st, settings.settings_file()))
            names.append("claude")
        except ValueError as e:
            print("claude: SKIPPED, %s" % e)
    else:
        print("claude: ~/.claude not found, skipping")
    if os.path.isdir(common.codex_dir()):
        names.append("codex")
        print("codex: adapter enabled (%s/sessions)" % common.codex_dir())
    else:
        print("codex: ~/.codex not found, skipping")
    with common.open_private(common.adapters_path(), "w") as f:
        f.write("".join(n + "\n" for n in names))
    if common.IS_WIN:
        print("PATH: user PATH %s (%s)" % (user_path(add=bin_dir()), bin_dir()))
    return 0


def cmd_doctor():
    bad = [0]

    def ok(msg):
        print("  [ ok ] " + msg)

    def warn(msg):
        print("  [warn] " + msg)

    def fail(msg):
        bad[0] += 1
        print("  [FAIL] " + msg)

    print("cuckcoding %s doctor" % __version__)
    v = sys.version_info
    (ok if v >= (3, 7) else fail)("python3 %d.%d.%d (need >= 3.7)" % v[:3])
    nv = nvim_version()
    if nv is None:
        warn("Neovim: missing (using plain viewer). Optional: brew install neovim / apt install neovim / winget install Neovim.Neovim")
    elif nv < (0, 9):
        warn("Neovim %d.%d is too old, need >= 0.9 (using plain viewer)" % nv)
    else:
        ok("neovim %d.%d" % nv)
    app = common.app_dir()
    lib = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for f in ("cc.py", "hook.py", "typing.lua", os.path.join("cuckcoding", "cli.py")):
        if not os.path.exists(os.path.join(lib, f)):
            fail("missing " + os.path.join(lib, f))
    ok("files present in %s" % lib)
    try:
        os.makedirs(common.data_dir(), exist_ok=True)
        t = os.path.join(common.data_dir(), ".w")
        open(t, "w").close()
        os.remove(t)
        ok("data dir writable: %s" % common.data_dir())
    except OSError as e:
        fail("data dir not writable: %s" % e)
    # hook smoke test in a scratch data dir
    tmp = tempfile.mkdtemp(prefix="cuckcoding-doctor-")
    try:
        env = dict(os.environ, CUCKCODING_HOME=tmp)
        env.pop("CUCKCODING_EVENTS", None)
        env.pop("CUCKCODING_LOG", None)
        subprocess.run([sys.executable, os.path.join(lib, "hook.py")], input=json.dumps(SAMPLE).encode(), env=env, timeout=15)
        evs = common.read_events(os.path.join(tmp, "events.jsonl"))
        if len(evs) == 1 and evs[0].get("tool") == "Write":
            ok("hook script turns tool JSON into an event")
        else:
            fail("hook script produced no event")
        if nv and nv >= (0, 9):
            r = subprocess.run([shutil.which(nvim_cmd()), "--headless", "-n", "-u", os.path.join(lib, "typing.lua"), "+qa!"],
                               env=env, capture_output=True, timeout=20)
            if r.returncode == 0 and not r.stderr.strip():
                ok("nvim typing UI loads")
            else:
                fail("nvim typing UI failed: %s" % r.stderr.decode("utf-8", "replace")[:200])
    except subprocess.TimeoutExpired:
        fail("a smoke test timed out")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # integrations
    if os.path.isdir(common.claude_dir()):
        try:
            d = settings._load(settings.settings_file()) or {}
            if settings._find(d):
                ok("Claude Code hook registered in %s" % settings.settings_file())
            else:
                warn("Claude Code found but hook not registered (run install.sh again)")
        except ValueError:
            fail("%s is not valid JSON" % settings.settings_file())
    else:
        warn("no ~/.claude: Claude Code adapter inactive")
    if os.path.isdir(os.path.join(common.codex_dir(), "sessions")) or os.path.isdir(common.codex_dir()):
        ok("Codex dir found: %s" % common.codex_dir())
    else:
        warn("no ~/.codex: Codex adapter inactive")
    ok("adapters enabled: %s" % (", ".join(common.enabled_adapters()) or "none (use watch-git)"))
    if any(_norm(p) == _norm(bin_dir()) for p in os.environ.get("PATH", "").split(os.pathsep) if p):
        ok("%s is on PATH" % bin_dir())
    else:
        warn("%s is not on PATH%s" % (bin_dir(), " (open a new terminal)" if common.IS_WIN else "; add: export PATH=\"%s:$PATH\"" % bin_dir()))
    print("doctor: %s" % ("all good" if not bad[0] else "%d problem(s)" % bad[0]))
    return 1 if bad[0] else 0


def _after_exit(command):
    """Windows: run a cmd command ~2 s after we exit (detached, no window)."""
    subprocess.Popen('cmd /c ping -n 3 127.0.0.1 >nul & ' + command, shell=True,
                     creationflags=0x08000000 | 0x00000008, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def cmd_uninstall():
    print("cuckcoding: uninstalling")
    stop_watcher()
    from . import codex_panel
    try:
        codex_panel.disarm()
    except OSError as error:
        print("  Codex demo hook: %s" % error)
    try:
        print("  claude hook: " + settings.uninstall())
    except Exception as e:
        print("  claude hook: error %s" % e)
    if common.IS_WIN:
        print("  user PATH: " + user_path(remove=bin_dir()))
    link = os.path.join(bin_dir(), "cuckcoding.cmd" if common.IS_WIN else "cuckcoding")
    later = None  # Windows: the .cmd shim that is probably running us; cmd.exe reads it again after we exit,
    # so deleting it now makes `cuckcoding uninstall` fail with "The system cannot find the path specified."
    try:
        if common.IS_WIN:
            if os.path.isfile(link) and (common._under(os.path.abspath(link), os.path.abspath(common.data_dir()))
                                         or "cc.py" in open(link, encoding="utf-8", errors="replace").read()):
                later = os.path.abspath(link)
        elif os.path.islink(link) and common.data_dir() in os.path.realpath(link) or \
                (os.path.isfile(link) and common.data_dir() in open(link, encoding="utf-8", errors="replace").read()):
            os.remove(link)
            print("  removed " + link)
    except Exception:
        pass
    d = common.data_dir()
    app = common.app_dir()
    if os.path.isdir(app) and not common._under(os.path.abspath(app), os.path.abspath(d)) \
            and os.path.abspath(app) != os.path.abspath(d):
        if common.safe_to_remove(app):
            shutil.rmtree(app, ignore_errors=True)
            print("  removed " + app)
        else:
            print("  not removing %s (no cuckcoding marker there)" % app)
    if os.path.isdir(d) and not common.safe_to_remove(d):
        print("  not removing %s: it has no cuckcoding marker and is not named .cuckcoding. Delete it yourself if intended." % d)
    elif os.path.isdir(d):
        keep = later and common._under(later, os.path.abspath(d))
        if keep:  # everything but the shim's folder now; the rest after we exit
            for name in os.listdir(d):
                p = os.path.join(d, name)
                if os.path.normcase(later) == os.path.normcase(os.path.abspath(p)) or common._under(later, os.path.abspath(p)):
                    continue
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    try:
                        os.remove(p)
                    except OSError:
                        pass
        else:
            shutil.rmtree(d, ignore_errors=True)
        if os.path.isdir(d) and common.IS_WIN:  # shim still used by the calling cmd.exe: finish after we exit
            _after_exit('rmdir /s /q "%s"' % d)
            print("  removing %s in a moment" % d)
            later = None if keep else later
        else:
            print("  removed " + d)
    if later:
        _after_exit('del /f /q "%s"' % later)
        print("  removing %s in a moment" % later)
    print("done. Nothing of cuckcoding is left.")
    return 0


def cmd_print(args):
    """Render recent events as colored diff blocks to stdout (diff view --replay)."""
    mins = float(args[0]) if args else 30
    cutoff = time.time() - mins * 60
    for r in common.read_events():
        if (r.get("ts") or 0) >= cutoff and r.get("tool") in ("Write", "Edit"):
            sys.stdout.write(common.render_block(r))
    return 0


def cmd_clear():
    for p in (common.events_path(), common.log_path(), common.seen_path()):
        try:
            open(p, "w").close()
        except OSError:
            pass
    print("cuckcoding: logs cleared")
    return 0


def main(argv):
    if not argv:
        from . import viewer
        return viewer.typing([])
    if argv[0] in ("-h", "--help", "help"):
        print("usage: cuckcoding [--replay N | open | demo | --no-demo | --plain | --mute | diff [--replay N] | clear | stop | doctor | uninstall | watch-git DIR | version]")
        return 0
    c, rest = argv[0], argv[1:]
    if c in ("prepare-codex-panel-demo", "_launch-codex-panel-demo"):
        from . import codex_panel
        if c == "prepare-codex-panel-demo":
            return codex_panel.prepare()
        return codex_panel.launch(*rest)
    if c in ("diff",):
        from . import viewer
        return viewer.diff(rest)
    if c in ("type", "--replay", "--no-demo", "--plain", "--dir", "--mute"):
        from . import viewer
        return viewer.typing(argv[1:] if c == "type" else argv)
    if c == "demo":
        from . import viewer
        if "--then-watch" in rest:  # play the demo, then keep watching: reuse the first-run flow
            try:
                os.remove(viewer.first_run_path())
            except OSError:
                pass
            return viewer.typing([r for r in rest if r != "--then-watch"])
        return viewer.typing(["demo"] + rest)
    if c == "open":
        from . import opener
        if "--window" in rest:
            rest = [r for r in rest if r != "--window"]
        elif opener.agent_env():
            print(opener.AGENT_MSG)
            return 0
        return opener.main(rest)
    if c == "hook":
        from .claude_watch import hook_main
        return hook_main()
    if c == "watch":
        from . import watch
        return watch.main(rest)
    if c == "watch-git":
        from . import gitwatch
        return gitwatch.main(rest)
    if c == "print":
        return cmd_print(rest)
    if c == "stop":
        return cmd_stop(rest)
    if c == "clear":
        return cmd_clear()
    if c == "doctor":
        return cmd_doctor()
    if c == "uninstall":
        return cmd_uninstall()
    if c == "setup":
        return cmd_setup()
    if c in ("version", "--version", "-V"):
        print(__version__)
        return 0
    print("cuckcoding: unknown command %r" % c, file=sys.stderr)
    return 2
