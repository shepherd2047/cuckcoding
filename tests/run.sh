#!/bin/sh
# Runs everything. Needs python3; typing tests need nvim (skipped if absent). Uses throwaway HOMEs only.
set -eu
cd "$(dirname "$0")"
timeout 300 python3 -m unittest discover -s . -p 'test_*.py' -v
timeout 400 sh ./install_test.sh
echo "ALL TESTS PASSED"
