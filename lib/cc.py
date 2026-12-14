#!/usr/bin/env python3
"""Entry point. Run as: python3 -I lib/cc.py <command> [args]  (stdlib only)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cuckcoding.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
