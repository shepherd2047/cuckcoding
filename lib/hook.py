#!/usr/bin/env python3
"""cuckcoding: Claude Code hook (PreToolUse / PostToolUse / PostToolUseFailure / SubagentStart / SubagentStop).
Reads the hook JSON on stdin and appends events. Cross-platform. Always silent, always exits 0;
every failure is logged to <data dir>/hook-errors.log."""
import os
import sys
import time


def _log_failure():
    """Last-resort logger that needs nothing from the package (the import itself may be what failed)."""
    try:
        import traceback
        d = os.environ.get("CUCKCODING_HOME") or os.path.join(os.path.expanduser("~"), ".cuckcoding")
        os.makedirs(d, exist_ok=True)
        line = "%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), traceback.format_exc().strip().replace("\n", " | ")[:2000])
        p = os.path.join(d, "hook-errors.log")
        try:
            if os.path.getsize(p) > 256 * 1024:  # bounded: keep one old generation
                os.replace(p, p + ".1")
        except OSError:
            pass
        fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8", "replace"))
        finally:
            os.close(fd)
    except BaseException:
        pass


try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from cuckcoding.claude_watch import hook_main
    hook_main()
except BaseException:
    _log_failure()
sys.exit(0)
