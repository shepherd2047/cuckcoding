#!/usr/bin/env python3
"""cuckcoding: Claude Code PostToolUse hook (Edit|Write|MultiEdit|NotebookEdit).
Reads the hook JSON on stdin and appends events. Cross-platform. Always silent, always exits 0."""
import os
import sys

try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from cuckcoding.claude_watch import hook_main
    hook_main()
except BaseException:
    pass
sys.exit(0)
