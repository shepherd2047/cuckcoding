"""`cuckcoding open`: open the viewer in a NEW terminal window (so an agent can do it for the user)."""
import os
import sys
import shlex
import shutil
import subprocess

from . import common

LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MANUAL = """cuckcoding: could not open a window by itself. Do this by hand:
  macOS:   press Command+Space, type Terminal, press Return, type cuckcoding, press Return
  Windows: press the Windows key, type Terminal (or PowerShell), press Enter, type cuckcoding, press Enter
           (if Windows says it's not found, close that window and open a new one)
  Linux:   press Ctrl+Alt+T, type cuckcoding, press Enter
  Or use the Terminal panel of your coding app and type cuckcoding there."""


AGENT_VARS = ("CLAUDECODE", "AI_AGENT", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID")
AGENT_MSG = ("cuckcoding: this looks like an AI agent's shell, so no separate window was opened.\n"
             "Run `cuckcoding demo --then-watch` in your app's terminal panel instead\n"
             "(Claude desktop: run_in_terminal tool; otherwise open a new terminal tab in this app and type it).\n"
             "Only if the user explicitly wants a separate window: `cuckcoding open --window`.")


def agent_env(env=None):
    """True if the environment looks like an AI agent's shell (Claude Code, Codex, ...)."""
    env = os.environ if env is None else env
    return any(env.get(k) for k in AGENT_VARS) or any(k.startswith("CODEX_") and env[k] for k in env)


def exe_path(platform=None):
    """Absolute launcher path (the new window may not have PATH set up yet)."""
    platform = platform or sys.platform
    if platform.startswith("win"):
        p = os.path.join(common.data_dir(), "bin", "cuckcoding.cmd")
        return p if os.path.exists(p) else "cuckcoding"
    p = os.path.join(os.path.dirname(LIB), "bin", "cuckcoding")
    return p if os.path.exists(p) else "cuckcoding"


def _applescript_str(s):
    return s.replace("\\", "\\\\").replace('"', '\\"')


def build_commands(platform, exe, which=shutil.which):
    """List of candidate argv lists to try, in order, for the given platform."""
    if platform == "darwin":
        sh = shlex.quote(exe)
        return [["osascript", "-e", 'tell application "Terminal" to do script "%s"' % _applescript_str(sh),
                 "-e", 'tell application "Terminal" to activate']]
    if platform.startswith("win"):
        cmds = []
        if which("wt"):
            cmds.append(["wt", "new-tab", "cmd", "/k", exe])
        # `start` takes the first QUOTED argument as the window title; a bare word would be run as a program,
        # so the title needs a space (subprocess quotes it) or Windows pops "cannot find 'cuckcoding'"
        cmds.append(["cmd", "/c", "start", "cuckcoding viewer", "cmd", "/k", exe])
        return cmds
    cmds = []
    for t, pre in (("x-terminal-emulator", ["-e"]), ("gnome-terminal", ["--"]), ("konsole", ["-e"]),
                   ("xfce4-terminal", ["-x"]), ("xterm", ["-e"])):
        if which(t):
            cmds.append([t] + pre + [exe])
    return cmds


def main(args, platform=None, runner=None):
    platform = platform or sys.platform
    run = runner or (lambda argv: subprocess.run(argv, capture_output=True, timeout=30).returncode)
    if runner is None and os.environ.get("CUCKCODING_NO_WINDOW"):  # tests: never reach the real desktop
        run = lambda argv: 1  # noqa: E731
    exe = exe_path(platform)
    for argv in build_commands(platform, exe):
        try:
            if run(argv) == 0:
                print("cuckcoding: opened a new terminal window with the viewer. Put it next to this window; press q in it to close.")
                return 0
        except Exception:
            continue
    print(MANUAL)
    return 1
