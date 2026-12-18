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
    viewer.stop_watcher()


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


def _ancestors():
    """Our own pid and every ancestor: never killed (the shell that typed the command, a test runner)."""
    skip = {os.getpid(), os.getppid()}
    if not common.IS_WIN:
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
    return skip


def _install_keys():
    lib = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [k.replace("\\", "/").rstrip("/").lower() for k in (lib, os.path.abspath(common.app_dir()))]


def is_our_process(cmd, keys=None):
    """Is this command line one of OUR processes: the watcher (`cc.py watch`), the Neovim viewer (`-u .../typing.lua`)
    or the sound helper (`.../cuckcoding/sound.py`) of THIS install? A command line that merely contains the word
    "cuckcoding" (an editor, `claude --add-dir ~/cuckcoding`, a shell command) is not."""
    c = cmd.replace("\\", "/").strip()
    low = c.lower()
    exe = os.path.basename(low.split(None, 1)[0]) if low else ""
    py = exe.startswith("python") or exe in ("py", "py.exe")
    for k in (keys if keys is not None else _install_keys()):
        if py and (low.find(k + "/cc.py watch") >= 0 or low.find(k + "/cuckcoding/sound.py") >= 0):
            return True
        if exe.startswith("nvim") and re.search(r"\s-u\s+\"?" + re.escape(k + "/typing.lua"), low):
            return True
    return False


def stop_targets(everything=False):
    """[(pid, description)] to stop. Default: the processes named in OUR pid/lock files, verified to be ours.
    everything=True: also every process of this install that looks like ours (see is_our_process)."""
    skip = _ancestors()
    found = {}
    wp = None
    try:
        with open(common.pid_path(), encoding="utf-8") as f:
            wp = int(f.read().strip())
    except Exception:
        pass
    if wp and wp not in skip and common.lock_is_held(common.watcher_lock_path()) and common.pid_is(wp, "cc.py", "watch"):
        found[wp] = "watcher"
    vp = common.read_lock_pid(common.lock_path())
    if vp and vp not in skip and common.lock_is_held(common.lock_path()) and common.pid_is(vp, "cc.py"):
        found[vp] = "viewer"
    if everything:
        keys = _install_keys()
        for pid, cmd in _procs():
            if pid not in skip and pid not in found and is_our_process(cmd, keys):
                found[pid] = common.sanitize(cmd, keep="")[:160]
    return sorted(found.items())


def stop_everything(everything=False, say=print):
    """Stop cuckcoding's own processes (see stop_targets). Prints the victims first. Returns how many."""
    targets = stop_targets(everything)
    for pid, what in targets:
        say("  stopping %d  %s" % (pid, what))
    pids = [pid for pid, _ in targets]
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
    wp = None
    try:
        with open(common.pid_path(), encoding="utf-8") as f:
            wp = int(f.read().strip())
    except Exception:
        pass
    if wp is not None and not common.pid_alive(wp):
        try:
            os.remove(common.pid_path())  # stale; the lock files stay (they are only locks)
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


def hook_python(ok, warn, fail):
    """argv of the python the REAL hook command runs (settings.python_cmd(): `python3`, `py -3`, or
    CUCKCODING_PYTHON), found like Claude Code's shell finds it. Warns when it is not the python running doctor."""
    import shlex
    try:
        argv = shlex.split(settings.python_cmd(), posix=not common.IS_WIN)
    except ValueError:
        argv = [settings.python_cmd()]
    exe = shutil.which(argv[0]) if argv else None
    if not exe:
        fail("the hook command runs `%s`, which is not on PATH: the hook cannot run" % " ".join(argv))
        return [sys.executable]
    try:
        same = os.path.samefile(exe, sys.executable)
    except OSError:
        same = False
    if not same:
        warn("the hook runs `%s` (%s), doctor runs %s: a different python" % (" ".join(argv), exe, sys.executable))
    return [exe] + argv[1:]


def _tail(path, n=3):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8192))
            data = f.read().decode("utf-8", "replace")
        return [l for l in data.splitlines() if l.strip()][-n:]
    except OSError:
        return []


def report_hook_health(ok, warn):
    """Last hook run and its duration (hook-status.json) and the last hook errors, both optional."""
    try:
        with open(common.hook_status_path(), encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict):
            raise ValueError("not an object")
        ts = st.get("ts") or st.get("time") or st.get("last")
        dur = st.get("ms")  # hook-status.json is {"ts", "ms", "event", "tool"}
        if dur is None:
            dur = st.get("duration_ms")
        if dur is None and st.get("duration") is not None:
            dur = float(st["duration"]) * 1000
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts))) if isinstance(ts, (int, float)) else "?"
        what = " (%s %s)" % (common.sanitize(st.get("event") or "", keep=""), common.sanitize(st.get("tool") or "", keep="")) \
            if st.get("event") or st.get("tool") else ""
        msg = "last hook run %s%s%s" % (when, what, ", took %d ms" % dur if isinstance(dur, (int, float)) else "")
        if st.get("error"):
            warn(msg + ", error: " + common.sanitize(st["error"], keep="")[:120])
        else:
            ok(msg)
    except (OSError, ValueError, TypeError):
        pass  # no status yet (the hook has not run) or an unreadable file: nothing to report
    errs = _tail(common.hook_errors_path())
    if errs:
        warn("recent hook errors (%s):" % common.hook_errors_path())
        for l in errs:
            print("         " + common.sanitize(l, keep="")[:200])


def run_selftest():
    """-> (ok, [lines]). selftest.run() returns (ok, lines) or [(ok, line), ...]; anything that raises is a failure."""
    try:
        from . import selftest
        res = selftest.run()
    except Exception as e:
        return False, ["pipeline self-test crashed: %s" % common.sanitize(e, keep="")]
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], bool):
        good, lines = res
        return good, [str(l) for l in (lines or [])]
    good, out = True, []
    for item in res or []:
        g, msg = item
        good = good and bool(g)
        out.append(("" if g else "FAILED: ") + str(msg))
    return good, out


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
        py = hook_python(ok, warn, fail)
        subprocess.run(py + [os.path.join(lib, "hook.py")], input=json.dumps(SAMPLE).encode(), env=env, timeout=15)
        evs = common.read_events(os.path.join(tmp, "events.jsonl"))
        if len(evs) == 1 and evs[0].get("tool") == "Write" and evs[0].get("kind") == "edit":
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
    good, lines = run_selftest()
    for l in lines:
        print("         " + common.sanitize(l, keep="")[:200])
    (ok if good else fail)("pipeline self-test " + ("passed" if good else "FAILED"))
    report_hook_health(ok, warn)
    # integrations
    if os.path.isdir(common.claude_dir()):
        try:
            d = settings._load(settings.settings_file()) or {}
            evs = settings.registered_events(d)
            if len(evs) == len(settings.EVENTS):
                ok("Claude Code hook registered for every tool (%s) in %s" % (", ".join(evs), settings.settings_file()))
            elif settings._find(d):
                warn("Claude Code hook registered only partly (%s); run install.sh again so every tool call is seen"
                     % (", ".join(evs) or "narrow matchers"))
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


_CMD_META = set('"&|<>^%\r\n')


def _after_exit(args):
    """Windows: run a cmd command ~2 s after we exit (detached, no window). `args` is an argv list (no shell=True);
    a path with cmd metacharacters is refused instead of being quoted wrongly."""
    if any(set(a) & _CMD_META for a in args):
        return False
    subprocess.Popen(["cmd", "/c", "ping", "-n", "3", "127.0.0.1", ">nul", "&"] + list(args),
                     creationflags=0x08000000 | 0x00000008, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def is_our_link(link):
    """Unix: the ~/.local/bin/cuckcoding symlink the installer made: it points at <app>/bin/cuckcoding.
    Nothing else (another tool's file, a regular file that merely mentions our data dir) is ever removed."""
    try:
        if not os.path.islink(link):
            return False
        t = os.readlink(link)
        t = os.path.normpath(t if os.path.isabs(t) else os.path.join(os.path.dirname(link), t))
        mine = os.path.normpath(os.path.join(os.path.abspath(common.app_dir()), "bin", "cuckcoding"))
        if t == mine:
            return True
        return t.endswith(os.sep + os.path.join("app", "bin", "cuckcoding")) \
            and common._under(t, os.path.abspath(common.data_dir())) is not None
    except OSError:
        return False


def cmd_uninstall():
    print("cuckcoding: uninstalling")
    stop_everything()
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
        elif is_our_link(link):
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
            if _after_exit(["rmdir", "/s", "/q", d]):
                print("  removing %s in a moment" % d)
            else:
                print("  could not remove %s (odd characters in the path): delete it yourself" % d)
            later = None if keep else later
        else:
            print("  removed " + d)
    if later:
        if _after_exit(["del", "/f", "/q", later]):
            print("  removing %s in a moment" % later)
    print("done. Nothing of cuckcoding is left.")
    return 0


def cmd_print(args):
    """Render recent events as colored diff blocks to stdout (diff view --replay)."""
    mins = float(args[0]) if args else 30
    cutoff = time.time() - mins * 60
    for r in common.read_events():
        if (r.get("ts") or 0) >= cutoff and r.get("tool") in ("Write", "Edit", "NotebookEdit") \
                and r.get("kind") != "activity":
            from . import viewer
            sys.stdout.write(viewer.render(r))
    return 0


def clear_targets():
    """Everything cuckcoding keeps in the data dir that is derived from your agent's work (files and dirs).
    Not settings (sound.json, terminal.json, adapters, manifest, marker, first_run_done)."""
    d = common.data_dir()
    files = [common.events_path(), common.log_path(), common.seen_path(), common.watchlist_path(),
             common.watch_dirs_path(), common.hook_errors_path(), common.hook_debug_path(),
             common.hook_status_path(), os.path.join(d, "codex-panel-demo.claim")]
    files += [f + ".1" for f in files[:2]]
    trees = [common.claims_dir()] + [os.path.join(d, n) for n in ("shellcache", "shellsnap", "shellindex")]
    return files, trees


def cmd_clear():
    files, trees = clear_targets()
    bad = 0
    for p in files:
        try:
            if os.path.lexists(p):
                if p in (common.events_path(), common.log_path()):
                    open(p, "w").close()  # a viewer may be tailing these: truncate, do not delete
                else:
                    os.remove(p)
        except OSError:
            bad += 1
    for t in trees:
        try:
            if os.path.islink(t) or os.path.isfile(t):
                os.remove(t)
            elif os.path.isdir(t):
                shutil.rmtree(t)
        except OSError:
            bad += 1
    print("cuckcoding: cleared events, log, caches and snapshots" + (" (%d item(s) could not be removed)" % bad if bad else ""))
    return 0


def main(argv):
    if not argv:
        from . import viewer
        return viewer.typing([])
    if argv[0] in ("-h", "--help", "help"):
        print("usage: cuckcoding [--replay N | open | demo | --no-demo | --plain | --mute | --no-terminal | --terminal | diff [--replay N] | clear | stop | doctor | update [--check] [--ref REF] | uninstall | watch-git DIR | version]")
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
    if c in ("type", "--replay", "--no-demo", "--plain", "--dir", "--mute", "--no-terminal", "--terminal"):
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
    if c == "update":
        from . import update
        return update.main(rest)
    if c == "uninstall":
        return cmd_uninstall()
    if c == "setup":
        return cmd_setup()
    if c in ("version", "--version", "-V"):
        print(__version__)
        return 0
    print("cuckcoding: unknown command %r" % c, file=sys.stderr)
    return 2
