#!/bin/sh
# Full install/uninstall in a throwaway HOME. Never touches the real one.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
H=$(mktemp -d)
trap 'rm -rf "$H"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
export HOME="$H"
unset CUCKCODING_HOME CUCKCODING_APP CUCKCODING_EVENTS CUCKCODING_LOG CUCKCODING_BIN_DIR CUCKCODING_NVIM CUCKCODING_CLAUDE_DIR CUCKCODING_CODEX_DIR || true

mkdir -p "$H/.claude" "$H/.codex/sessions"
cat > "$H/.claude/settings.json" <<'EOF'
{"theme": "dark", "hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}]}}
EOF
cp "$H/.claude/settings.json" "$H/orig.json"
export PATH="$H/.local/bin:$PATH"

# 1. first install
timeout 180 sh "$ROOT/install.sh" --yes > "$H/out1.txt" 2>&1 || { cat "$H/out1.txt"; fail "install failed"; }
grep -q "all good" "$H/out1.txt" || { cat "$H/out1.txt"; fail "doctor not green"; }
[ -x "$H/.local/bin/cuckcoding" ] || fail "no cuckcoding on PATH"
command -v cuckcoding >/dev/null || fail "not on PATH"
timeout 60 cuckcoding doctor >/dev/null || fail "doctor via PATH"
python3 - "$H" <<'EOF'
import json, sys
h = sys.argv[1]
d = json.load(open(h + "/.claude/settings.json"))
assert d["theme"] == "dark"
cmds = [x["command"] for g in d["hooks"]["PostToolUse"] for x in g["hooks"]]
assert "echo mine" in cmds and any(c.endswith("cuckcoding/app/lib/hook.py\" 2>/dev/null || true") for c in cmds), cmds
assert len([c for c in cmds if "cuckcoding" in c]) == 1
assert "codex" in open(h + "/.cuckcoding/adapters").read()
EOF

# 2. hook works for real through the installed path
HOOK="$H/.cuckcoding/app/lib/hook.py"
echo '{"tool_name":"Write","tool_input":{"file_path":"/tmp/x","content":"hi"}}' | python3 "$HOOK"
grep -q '"tool": "Write"' "$H/.cuckcoding/events.jsonl" || fail "hook produced no event"

# 3. idempotent re-install
timeout 180 sh "$ROOT/install.sh" --yes > "$H/out2.txt" 2>&1 || fail "re-install failed"
python3 - "$H" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1] + "/.claude/settings.json"))
assert len([x for g in d["hooks"]["PostToolUse"] for x in g["hooks"] if "cuckcoding" in x["command"]]) == 1
EOF

# 4. missing Neovim without --yes: prints command, does not run it, still installs
CUCKCODING_NVIM=no-such-nvim timeout 120 sh "$ROOT/install.sh" --no-deps > "$H/out3.txt" 2>&1 </dev/null || true
grep -q "neovim >= 0.9 missing" "$H/out3.txt" || fail "no neovim warning"
CUCKCODING_NVIM=no-such-nvim timeout 120 sh "$ROOT/install.sh" > "$H/out4.txt" 2>&1 </dev/null || true
grep -qE "I would run: |no known package manager" "$H/out4.txt" || { cat "$H/out4.txt"; fail "no install command printed"; }
timeout 180 sh "$ROOT/install.sh" --yes >/dev/null 2>&1

# 5. uninstall
timeout 60 cuckcoding uninstall > "$H/out5.txt" 2>&1 || fail "uninstall failed"
python3 - "$H" <<'EOF'
import json, sys
h = sys.argv[1]
assert json.load(open(h + "/.claude/settings.json")) == json.load(open(h + "/orig.json"))
EOF
[ ! -e "$H/.cuckcoding" ] || fail "data dir left behind"
[ ! -e "$H/.local/bin/cuckcoding" ] || fail "link left behind"
[ ! -e "$H/.claude/settings.json.bak-cuckcoding" ] || fail "backup left behind"
echo "install_test: OK"
