#!/bin/sh
# cuckcoding: Claude Code PostToolUse hook (Edit|Write|MultiEdit|NotebookEdit).
# Reads the hook JSON on stdin, appends events. Always silent, always exits 0.
D=$(dirname "$0")
python3 -I "$D/cc.py" hook >/dev/null 2>&1
exit 0
