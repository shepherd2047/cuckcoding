#!/bin/sh
# Full install/uninstall in a throwaway HOME. Never touches the real one, never runs a package manager.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
H=$(mktemp -d)          # throwaway HOME
S=$(mktemp -d)          # stub package managers (outside HOME)
trap 'rm -rf "$H" "$S"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

# ---- guard: package managers are stubs that record the call and fail -------------------------
STUBLOG="$S/calls.log"
: > "$STUBLOG"
for t in brew apt-get dnf pacman sudo winget; do
  cat > "$S/bin-$t" <<EOF
#!/bin/sh
echo "$t \$*" >> "$STUBLOG"
exit 1
EOF
done
mkdir -p "$S/stubs"
for t in brew apt-get dnf pacman sudo winget; do mv "$S/bin-$t" "$S/stubs/$t"; chmod +x "$S/stubs/$t"; done
check_stubs() { [ ! -s "$STUBLOG" ] || { cat "$STUBLOG" >&2; fail "a package manager was called"; }; }
trap 'check_stubs; rm -rf "$H" "$S"' EXIT

export HOME="$H"
unset CUCKCODING_APP CUCKCODING_EVENTS CUCKCODING_LOG CUCKCODING_NVIM CUCKCODING_CODEX_DIR CUCKCODING_SRC \
  CUCKCODING_TARBALL_URL CUCKCODING_REF CUCKCODING_SHA256 CUCKCODING_PYTHON || true
export CUCKCODING_HOME="$H/.cuckcoding" CUCKCODING_BIN_DIR="$H/.local/bin"
export CLAUDE_CONFIG_DIR="$H/.claude" CUCKCODING_CLAUDE_DIR="$H/.claude" CUCKCODING_NO_SOUND=1
export PATH="$S/stubs:$H/.local/bin:$PATH"
INSTALL="sh $ROOT/install.sh --yes --no-deps"

# (never put VAR=x in front of T: in some shells that assignment would leak past the function call)
# run with a timeout when one exists (macOS without coreutils has none)
if command -v timeout >/dev/null 2>&1; then T() { timeout "$@"; }
else T() { shift; "$@"; }; fi

mkdir -p "$H/.claude" "$H/.codex/sessions"
cat > "$H/.claude/settings.json" <<'EOF'
{"theme": "dark", "hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}]}}
EOF
cp "$H/.claude/settings.json" "$H/orig.json"

# 1. first install
T 180 $INSTALL > "$H/out1.txt" 2>&1 || { cat "$H/out1.txt"; fail "install failed"; }
grep -q "all good" "$H/out1.txt" || { cat "$H/out1.txt"; fail "doctor not green"; }
[ -x "$H/.local/bin/cuckcoding" ] || fail "no cuckcoding on PATH"
command -v cuckcoding >/dev/null || fail "not on PATH"
T 120 cuckcoding doctor >/dev/null || fail "doctor via PATH"
[ -f "$H/.cuckcoding/app/.cuckcoding-marker" ] || fail "no marker in app dir"
python3 - "$H" <<'EOF'
import json, sys
h = sys.argv[1]
d = json.load(open(h + "/.claude/settings.json"))
assert d["theme"] == "dark"
cmds = [x["command"] for g in d["hooks"]["PostToolUse"] for x in g["hooks"]]
assert "echo mine" in cmds and any(c.endswith("cuckcoding/app/lib/hook.py\" 2>/dev/null || true") for c in cmds), cmds
assert len([c for c in cmds if "cuckcoding" in c]) == 1
pre = [x["command"] for g in d["hooks"].get("PreToolUse", []) for x in g["hooks"] if "cuckcoding" in x["command"]]
assert len(pre) == 1, pre
assert "codex" in open(h + "/.cuckcoding/adapters").read()
EOF

# 2. hook works for real through the installed path
HOOK="$H/.cuckcoding/app/lib/hook.py"
echo '{"tool_name":"Write","tool_input":{"file_path":"/tmp/x","content":"hi"}}' | python3 "$HOOK"
grep -q '"tool": "Write"' "$H/.cuckcoding/events.jsonl" || fail "hook produced no event"

# 3. idempotent re-install (also while "old viewers" could be running: app dir is swapped by rename)
cp "$H/.claude/settings.json" "$H/before-reinstall.json"
T 180 $INSTALL > "$H/out2.txt" 2>&1 || fail "re-install failed"
cmp -s "$H/.claude/settings.json" "$H/before-reinstall.json" || fail "re-install changed settings.json"
[ -z "$(ls -d "$H"/.cuckcoding/app.new.* "$H"/.cuckcoding/app.old.* 2>/dev/null || true)" ] || fail "staging dirs left behind"

# 4. missing Neovim with --no-deps: says so, never touches a package manager, still installs
T 120 env CUCKCODING_NVIM=no-such-nvim sh "$ROOT/install.sh" --no-deps > "$H/out3.txt" 2>&1 </dev/null || fail "install without nvim failed"
grep -q "neovim >= 0.9 missing" "$H/out3.txt" || fail "no neovim warning"
check_stubs
T 180 $INSTALL >/dev/null 2>&1

# 4b. an app dir that is not ours is never deleted
mkdir -p "$H/precious"; echo keep > "$H/precious/keep.txt"
if T 60 env CUCKCODING_APP="$H/precious" CUCKCODING_SRC="$ROOT" sh "$ROOT/install.sh" --yes --no-deps >/dev/null 2>&1; then fail "installer replaced a foreign dir"; fi
[ -f "$H/precious/keep.txt" ] || fail "foreign dir was modified"

# 4c. pinned download: a wrong checksum installs nothing (uses a local tarball through file://)
( cd "$ROOT" && tar -czf "$H/src.tgz" bin lib ) 2>/dev/null
if T 60 env CUCKCODING_APP="$H/pin/app" CUCKCODING_HOME="$H/pin" CUCKCODING_TARBALL_URL="file://$H/src.tgz" CUCKCODING_SHA256=0000 \
   sh -s -- --yes --no-deps < "$ROOT/install.sh" >"$H/outpin.txt" 2>&1; then fail "bad sha256 was accepted"; fi
grep -q "SHA-256 mismatch" "$H/outpin.txt" || { cat "$H/outpin.txt"; fail "no sha mismatch message"; }
[ ! -e "$H/pin/app" ] || fail "mismatch still installed"

# 5. uninstall restores a plain settings.json exactly
T 120 cuckcoding uninstall > "$H/out5.txt" 2>&1 || fail "uninstall failed"
python3 - "$H" <<'EOF'
import json, sys
h = sys.argv[1]
assert json.load(open(h + "/.claude/settings.json")) == json.load(open(h + "/orig.json"))
EOF
[ ! -e "$H/.cuckcoding" ] || fail "data dir left behind"
[ ! -e "$H/.local/bin/cuckcoding" ] || fail "link left behind"
# the backup of the user's original settings.json is kept (settings.py no longer deletes it); if present it is the original
if [ -e "$H/.claude/settings.json.bak-cuckcoding" ]; then
  cmp -s "$H/.claude/settings.json.bak-cuckcoding" "$H/orig.json" || fail "backup is not the original settings.json"
fi

# 6. unrelated hook (livediff.sh) + OLD narrow cuckcoding entries from an earlier release:
#    after install: unrelated intact, ours exactly once per event; re-install changes nothing;
#    uninstall removes ours and keeps the unrelated one.
#    Designed for matcher "*" on PreToolUse and PostToolUse (group A, settings.py); matcher string not asserted.
OLDCMD="python3 \"$H/.cuckcoding/app/lib/hook.py\" 2>/dev/null || true"
export OLDCMD
python3 - "$H" <<'EOF'
import json, os, sys
h = sys.argv[1]; old = os.environ["OLDCMD"]
d = {"hooks": {
  "PostToolUse": [
    {"matcher": "Bash", "hooks": [{"type": "command", "command": "/opt/tools/livediff.sh"}]},
    {"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash", "hooks": [{"type": "command", "command": old, "timeout": 5}]}],
  "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": old, "timeout": 5}]}]}}
json.dump(d, open(h + "/.claude/settings.json", "w"), indent=2)
EOF
T 180 $INSTALL > "$H/out6.txt" 2>&1 || { cat "$H/out6.txt"; fail "install over old entries failed"; }
cat > "$H/chk6.py" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1] + "/.claude/settings.json"))
mode = sys.argv[2]
def cmds(ev):
    return [x["command"] for g in d.get("hooks", {}).get(ev, []) for x in g.get("hooks", [])]
if mode == "installed":
    for ev in ("PreToolUse", "PostToolUse"):
        ours = [c for c in cmds(ev) if "hook.py" in c and "cuckcoding" in c]
        assert len(ours) == 1, (ev, cmds(ev))
    assert cmds("PostToolUse").count("/opt/tools/livediff.sh") == 1, cmds("PostToolUse")
    # every one of our entries uses the catch-all matcher (design: "*")
    for ev in ("PreToolUse", "PostToolUse"):
        for g in d["hooks"][ev]:
            if any("hook.py" in x["command"] and "cuckcoding" in x["command"] for x in g["hooks"]):
                assert g.get("matcher") in ("*", "", None), g
else:
    assert not any("hook.py" in c for ev in d.get("hooks", {}) for c in cmds(ev)), d
    assert cmds("PostToolUse") == ["/opt/tools/livediff.sh"], d
EOF
python3 "$H/chk6.py" "$H" installed || fail "settings after install over old entries"
cp "$H/.claude/settings.json" "$H/after6.json"
T 180 $INSTALL >/dev/null 2>&1 || fail "second install failed"
cmp -s "$H/.claude/settings.json" "$H/after6.json" || fail "re-install changed settings.json"
T 120 cuckcoding uninstall >/dev/null 2>&1 || fail "uninstall (scenario 6) failed"
python3 "$H/chk6.py" "$H" removed || fail "settings after uninstall"

check_stubs
echo "install_test: OK"
