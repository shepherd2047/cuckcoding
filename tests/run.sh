#!/bin/sh
# Runs everything. Needs python3; typing tests need nvim (skipped if absent). Uses throwaway HOMEs only,
# and never runs a package manager (install_test.sh puts failing stubs first on PATH and checks them).
# Tests run one after the other, never in parallel.
set -eu
cd "$(dirname "$0")"

# run_to SECONDS CMD...: like `timeout`, which macOS lacks without coreutils (python fallback; kills the process group)
run_to() {
  secs=$1; shift
  if command -v timeout >/dev/null 2>&1; then timeout "$secs" "$@"
  elif command -v gtimeout >/dev/null 2>&1; then gtimeout "$secs" "$@"
  else
    python3 - "$secs" "$@" <<'PY'
import os, signal, subprocess, sys
secs = float(sys.argv[1])
p = subprocess.Popen(sys.argv[2:], start_new_session=True)
try:
    sys.exit(p.wait(timeout=secs))
except subprocess.TimeoutExpired:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass
    p.wait()
    print("run.sh: timed out after %ss: %s" % (sys.argv[1], " ".join(sys.argv[2:])), file=sys.stderr)
    sys.exit(124)
PY
  fi
}

# unittest discover runs the test files one after another in this single process
run_to 600 python3 -m unittest discover -s . -p 'test_*.py' -v
run_to 600 sh ./install_test.sh
echo "ALL TESTS PASSED"
