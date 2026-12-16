"""One-shot demo startup for an agent-opened macOS Codex zsh terminal."""

import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time

from . import common

START = b"# >>> cuckcoding Codex panel demo >>>"
END = b"# <<< cuckcoding Codex panel demo <<<"
CLAIM_MAX_AGE = 60  # seconds: a claim older than this is from a tab that crashed
BLOCK = re.compile(rb"\n" + START + rb"\n[^\n]*\n" + END + rb"\n")


def codex_owner(pid):
    """Return the ChatGPT desktop ancestor of the installer, if any."""
    while pid > 1:
        result = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "ppid=", "-o", "comm="],
            capture_output=True, text=True, check=False,
        ).stdout.strip().split(maxsplit=1)
        if len(result) != 2:
            break
        parent, command = result
        if command.endswith("/ChatGPT.app/Contents/MacOS/ChatGPT"):
            return pid
        pid = int(parent)
    return None


def startup_file():
    return (Path(os.environ.get("ZDOTDIR") or common.home()) / ".zshrc").resolve()


def read(path):
    return path.read_bytes() if path.exists() else b""


def modify(path, fn):
    """Read-modify-write that re-reads just before the rename: if the file changed meanwhile (an editor saved,
    another tab), compute again from the new content instead of overwriting it. Gives up after a few rounds."""
    for _ in range(5):
        before = read(path)
        after = fn(before)
        if after == before:
            return False
        tmp = None
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            try:
                os.chmod(tmp, mode)
                f.write(after)
                f.flush()
                if read(path) != before:
                    continue  # changed under us: try again with the new content
                os.replace(tmp, path)
                return True
            finally:
                if tmp.exists():
                    tmp.unlink()
    return False


def disarm(path=None):
    path = path or startup_file()
    modify(path, lambda before: BLOCK.sub(b"", before))


def guard_line(owner, deadline, data, command):
    """The zsh line that arms the demo. The deadline is checked by the shell itself, so an unused block does
    nothing (starts no Python) once it has expired, even if it is still in the file."""
    return ('if [[ -t 0 && -t 1 && "$PPID" == ' + str(owner) + ' && $(date +%s) -lt ' + str(int(deadline))
            + ' ]]; then CUCKCODING_HOME=' + shlex.quote(data) + ' ' + command + ' "$PPID"; fi')


def prepare():
    owner = codex_owner(os.getppid()) if sys.platform == "darwin" else None
    if owner is None:
        print("cuckcoding: automatic panel demo needs the local macOS Codex app")
        return 1
    path = startup_file()
    data = os.path.abspath(common.data_dir())
    script = str(Path(__file__).resolve().parents[1] / "cc.py")
    deadline = int(time.time()) + 120
    arguments = [sys.executable, "-I", script, "_launch-codex-panel-demo", str(path), str(owner), str(deadline)]
    command = " ".join(shlex.quote(x) for x in arguments)
    # Guard on the actual desktop parent's PID and on the deadline before launching Python.
    line = guard_line(owner, deadline, data, command)
    arm = lambda before: BLOCK.sub(b"", before) + b"\n" + START + b"\n" + line.encode() + b"\n" + END + b"\n"  # noqa: E731
    modify(path, arm)
    print("cuckcoding: Codex panel demo ready. Open a NEW terminal panel now.")
    return 0


def launch(path, owner, deadline, parent):
    if parent != owner or not sys.stdin.isatty() or not sys.stdout.isatty():
        return 0
    # Serialize concurrent tabs. The winner removes the hook before playing.
    claim = Path(common.data_dir()) / "codex-panel-demo.claim"
    try:  # a claim left by a crashed tab must not block the demo forever
        if claim.exists() and time.time() - claim.stat().st_mtime > CLAIM_MAX_AGE:
            claim.unlink()
    except OSError:
        pass
    try:
        os.makedirs(str(claim.parent), mode=0o700, exist_ok=True)
        fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return 0
    os.close(fd)
    try:
        path = Path(path)
        if not BLOCK.search(read(path)):
            return 0
        disarm(path)
    finally:
        try:
            claim.unlink()
        except OSError:
            pass
    if time.time() > int(deadline):
        return 0
    from .cli import main
    return main(["demo", "--then-watch"])
