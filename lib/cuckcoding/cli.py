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
    return os.environ.get("CUCKCODING_BIN_DIR") or os.path.join(common.home(), ".local", "bin")


def nvim_cmd():
    return os.environ.get("CUCKCODING_NVIM") or "nvim"


def nvim_version():
    exe = shutil.which(nvim_cmd())
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, timeout=10).stdout.decode()
        m = re.search(r"NVIM v(\d+)\.(\d+)", out)
        return (int(m.group(1)), int(m.group(2))) if m else None
    except Exception:
        return None


def watcher_pid():
    try:
        pid = int(open(common.pid_path()).read().strip())
        os.kill(pid, 0)
        return pid
    except Exception:
        return None


def stop_watcher():
    pid = watcher_pid()
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    try:
        os.remove(common.pid_path())
    except OSError:
        pass


def cmd_setup():
    """Called by install.sh after files are copied: register enabled adapters."""
    names = []
    os.makedirs(common.data_dir(), exist_ok=True)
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
    with open(common.adapters_path(), "w") as f:
        f.write("".join(n + "\n" for n in names))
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
        fail("Neovim not found (need >= 0.9); `cuckcoding diff` still works. Install: brew install neovim / apt install neovim")
    elif nv < (0, 9):
        fail("Neovim %d.%d is too old (need >= 0.9)" % nv)
    else:
        ok("neovim %d.%d" % nv)
    app = common.app_dir()
    lib = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for f in ("cc.py", "hook.sh", "typing.lua", os.path.join("cuckcoding", "cli.py")):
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
        subprocess.run(["sh", os.path.join(lib, "hook.sh")], input=json.dumps(SAMPLE).encode(), env=env, timeout=15)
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
                fail("nvim typing UI failed: %s" % r.stderr.decode()[:200])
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
    if bin_dir() in os.environ.get("PATH", "").split(os.pathsep):
        ok("%s is on PATH" % bin_dir())
    else:
        warn("%s is not on PATH; add: export PATH=\"%s:$PATH\"" % (bin_dir(), bin_dir()))
    print("doctor: %s" % ("all good" if not bad[0] else "%d problem(s)" % bad[0]))
    return 1 if bad[0] else 0


def cmd_uninstall():
    print("cuckcoding: uninstalling")
    stop_watcher()
    try:
        print("  claude hook: " + settings.uninstall())
    except Exception as e:
        print("  claude hook: error %s" % e)
    link = os.path.join(bin_dir(), "cuckcoding")
    try:
        if os.path.islink(link) and common.data_dir() in os.path.realpath(link) or \
                (os.path.isfile(link) and common.data_dir() in open(link).read()):
            os.remove(link)
            print("  removed " + link)
    except Exception:
        pass
    d = common.data_dir()
    if os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True)
        print("  removed " + d)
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
        print("usage: cuckcoding [diff|clear|doctor|uninstall|watch-git DIR|--replay N]")
        return 2
    c, rest = argv[0], argv[1:]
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
