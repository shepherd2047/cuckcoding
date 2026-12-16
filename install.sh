#!/bin/sh
# cuckcoding installer. Idempotent. Works from a checkout (sh install.sh) or piped:
#   curl -fsSL https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.sh | sh -s -- --yes
# Flags: --yes (never prompt, install missing Neovim), --no-deps (never touch package managers), --help
# Env:   CUCKCODING_HOME (data dir, default ~/.cuckcoding)  CUCKCODING_BIN_DIR (default ~/.local/bin)
#        CUCKCODING_SRC (use this checkout)  CUCKCODING_TARBALL_URL (override download)
#        CUCKCODING_REF (tag, branch or commit to download, default main)
#        CUCKCODING_SHA256 (expected sha256 of the downloaded tarball; checked before extracting)
#        CUCKCODING_NVIM (neovim binary name)
set -eu

say() { printf 'cuckcoding: %s\n' "$*"; }

# Everything runs inside main(), which is called on the very last line: a truncated download
# cannot execute a partial script (it fails to parse, or never reaches the call).
main() {
YES=0; NODEPS=0
for a in "$@"; do
  case "$a" in
    -y|--yes) YES=1 ;;
    --no-deps) NODEPS=1 ;;
    -h|--help)
      if [ -f "$0" ]; then sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'
      else echo "usage: install.sh [--yes] [--no-deps]"; fi
      exit 0 ;;
    *) echo "install.sh: unknown flag $a" >&2; exit 2 ;;
  esac
done

DATA="${CUCKCODING_HOME:-$HOME/.cuckcoding}"
APP="${CUCKCODING_APP:-$DATA/app}"
BINDIR="${CUCKCODING_BIN_DIR:-$HOME/.local/bin}"
NVIM="${CUCKCODING_NVIM:-nvim}"
REF="${CUCKCODING_REF:-main}"
TARBALL="${CUCKCODING_TARBALL_URL:-https://github.com/shepherd2047/cuckcoding/archive/$REF.tar.gz}"
WANT_SHA="${CUCKCODING_SHA256:-}"

# ---- python3 -----------------------------------------------------------
if ! command -v python3 >/dev/null 2>&1; then
  say "python3 is required but missing. Install it (macOS: brew install python3; Debian/Ubuntu: sudo apt-get install -y python3) and re-run."
  exit 1
fi

# ---- neovim >= 0.9 -------------------------------------------------------
nvim_ok() {
  command -v "$NVIM" >/dev/null 2>&1 || return 1
  v=$("$NVIM" --version 2>/dev/null | sed -n '1s/^NVIM v\([0-9]*\)\.\([0-9]*\).*/\1 \2/p')
  [ -n "$v" ] || return 1
  set -- $v
  [ "$1" -gt 0 ] || [ "$2" -ge 9 ]
}

if nvim_ok; then
  say "neovim ok ($("$NVIM" --version | head -1))"
elif [ "$NODEPS" = 1 ]; then
  say "neovim >= 0.9 missing; skipping install (--no-deps). cuckcoding will use its built-in plain viewer instead (works fine)."
else
  NEEDSUDO=0
  if command -v brew >/dev/null 2>&1; then PKG="brew install neovim"
  elif command -v apt-get >/dev/null 2>&1; then PKG="apt-get install -y neovim"; NEEDSUDO=1
  elif command -v dnf >/dev/null 2>&1; then PKG="dnf install -y neovim"; NEEDSUDO=1
  elif command -v pacman >/dev/null 2>&1; then PKG="pacman -S --noconfirm neovim"; NEEDSUDO=1
  else PKG=""; fi
  [ "$(id -u)" = 0 ] && NEEDSUDO=0
  CMD="$PKG"; RUNCMD="$PKG"
  if [ "$NEEDSUDO" = 1 ]; then
    CMD="sudo $PKG"
    # unattended: never let sudo prompt for a password (it would hang)
    if [ "$YES" = 1 ]; then RUNCMD="sudo -n $PKG"; else RUNCMD="sudo $PKG"; fi
  fi
  if [ -z "$CMD" ]; then
    say "neovim >= 0.9 missing and no known package manager found. That is fine: cuckcoding will use its built-in plain viewer (Neovim is optional)."
  else
    say "neovim >= 0.9 is missing. I would run: $CMD"
    GO=0
    if [ "$YES" = 1 ]; then GO=1
    elif [ -r /dev/tty ] && [ -w /dev/tty ]; then
      printf 'Run it now? [y/N] ' >/dev/tty
      read ans </dev/tty || ans=n
      case "$ans" in y|Y|yes) GO=1 ;; esac
    fi
    if [ "$GO" = 1 ]; then
      say "running: $RUNCMD"
      if [ "$YES" = 1 ]; then
        sh -c "$RUNCMD" </dev/null || say "could not install neovim unattended (sudo may need a password). Run it yourself if you want it: $CMD  -- continuing with the built-in plain viewer"
      else
        sh -c "$RUNCMD" || say "neovim install failed; continuing with the built-in plain viewer"
      fi
      nvim_ok || say "neovim still not >= 0.9 (distro packages can be old, or it was not installed); using the built-in plain viewer"
    else
      say "skipped. Run it yourself: $CMD"
    fi
  fi
fi

# ---- locate sources -----------------------------------------------------
SRC="${CUCKCODING_SRC:-}"
TMP=""
if [ -z "$SRC" ] && [ -f "$0" ] && [ "$(basename "$0")" = "install.sh" ]; then
  # only a real install.sh on disk counts; under `curl | sh`, $0 is the shell, never use cwd
  D=$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)
  if [ -n "$D" ] && [ -f "$D/lib/cc.py" ]; then SRC="$D"; fi
fi
if [ -z "$SRC" ]; then
  TMP=$(mktemp -d)
  trap 'rm -rf "$TMP"' EXIT
  say "downloading $TARBALL"
  if [ -z "$WANT_SHA" ] && [ -z "${CUCKCODING_TARBALL_URL:-}" ] && [ "$REF" = "main" ]; then
    say "note: this follows the moving main branch. To pin it, set CUCKCODING_REF=<tag or commit> and CUCKCODING_SHA256=<sha256 of that tarball>."
  fi
  if command -v curl >/dev/null 2>&1; then curl -fsSL "$TARBALL" -o "$TMP/src.tgz"
  elif command -v wget >/dev/null 2>&1; then wget -q "$TARBALL" -O "$TMP/src.tgz"
  else say "need curl or wget to download"; exit 1; fi
  if [ -n "$WANT_SHA" ]; then
    GOT=$(python3 -I -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$TMP/src.tgz") \
      || { say "could not hash the download"; exit 1; }
    WANT_LC=$(printf '%s' "$WANT_SHA" | tr 'A-F' 'a-f')
    if [ "$GOT" != "$WANT_LC" ]; then
      say "SHA-256 mismatch: expected $WANT_LC, got $GOT. Nothing was installed."
      exit 1
    fi
    say "sha256 verified"
  fi
  mkdir "$TMP/x" && tar -xzf "$TMP/src.tgz" -C "$TMP/x" --strip-components=1
  SRC="$TMP/x"
fi
[ -f "$SRC/lib/cc.py" ] || { say "bad source dir: $SRC"; exit 1; }

# ---- copy files ------------------------------------------------------------
mkdir -p "$DATA"
chmod 700 "$DATA" 2>/dev/null || true
# Only replace a directory that is ours: it carries our marker, or (installs from before the marker
# existed) holds nothing but our own bin/ and lib/ folders. Anything else is somebody's data.
if [ -e "$APP" ]; then
  OURSAPP=0
  if [ -d "$APP" ] && [ ! -L "$APP" ]; then
    if [ -f "$APP/.cuckcoding-marker" ]; then OURSAPP=1
    else
      OURSAPP=1
      for e in "$APP"/* "$APP"/.[!.]* "$APP"/..?*; do
        [ -e "$e" ] || [ -L "$e" ] || continue
        case "$(basename "$e")" in bin|lib) ;; *) OURSAPP=0 ;; esac
      done
    fi
  fi
  if [ "$OURSAPP" != 1 ] || [ "$APP" = "$HOME" ] || [ "$APP" = "/" ]; then
    say "refusing to replace $APP: it is not a cuckcoding app dir (no .cuckcoding-marker). Remove it yourself or set CUCKCODING_APP."
    exit 1
  fi
fi
# Stage next to the target and swap by rename, so a viewer or hook that is running right now never sees
# a half-copied app dir.
mkdir -p "$(dirname "$APP")"
STAGE="$APP.new.$$"
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "$SRC/bin" "$SRC/lib" "$STAGE/"
printf 'cuckcoding owns this directory\n' > "$STAGE/.cuckcoding-marker"
find "$STAGE" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
chmod +x "$STAGE/bin/cuckcoding"
if [ -e "$APP" ]; then
  OLD="$APP.old.$$"
  mv "$APP" "$OLD"
  if mv "$STAGE" "$APP"; then rm -rf "$OLD"; else mv "$OLD" "$APP"; rm -rf "$STAGE"; say "could not move the new app dir into place"; exit 1; fi
else
  mv "$STAGE" "$APP"
fi
say "installed files to $APP"

# ---- put on PATH -----------------------------------------------------------
mkdir -p "$BINDIR"
LINK="$BINDIR/cuckcoding"
OURS=1
if [ -e "$LINK" ] || [ -L "$LINK" ]; then
  OURS=0
  if [ -L "$LINK" ]; then
    case "$(readlink "$LINK")" in */app/bin/cuckcoding|"$APP/bin/cuckcoding") OURS=1 ;; esac
  fi
fi
if [ "$OURS" = 1 ]; then
  ln -sf "$APP/bin/cuckcoding" "$LINK"
  say "linked $LINK"
else
  say "WARNING: $LINK already exists and is not cuckcoding's; left it alone. Run cuckcoding via: $APP/bin/cuckcoding   (or remove that file and re-run)"
fi
case ":$PATH:" in
  *":$BINDIR:"*) ;;
  *) say "WARNING: $BINDIR is not on your PATH. Add this to your shell profile:  export PATH=\"$BINDIR:\$PATH\"" ;;
esac

# ---- register adapters, then doctor ---------------------------------------
export CUCKCODING_HOME="$DATA" CUCKCODING_APP="$APP" CUCKCODING_BIN_DIR="$BINDIR"
python3 -I "$APP/lib/cc.py" setup
python3 -I "$APP/lib/cc.py" doctor || say "doctor reported problems (see above)"
say "done."
cat <<MSG

Next step: start the viewer in your coding app's own terminal panel (this installer never opens a window).
Easiest: ask your coding agent "show me cuckcoding". Or do it yourself:
  - in your coding app: open its Terminal panel (Claude/Codex app: Ctrl+\` or the Terminal button; VS Code / Cursor: menu View > Terminal), type  cuckcoding demo --then-watch  and press Enter
  - plain terminal: open a new tab, type  cuckcoding demo --then-watch , press Enter
It plays a short demo by itself, then keeps watching. Leave it open next to your agent. Press q in it to close.
MSG
}

main "$@"
