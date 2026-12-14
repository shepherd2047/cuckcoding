#!/bin/sh
# cuckcoding installer. Idempotent. Works from a checkout (sh install.sh) or piped:
#   curl -fsSL https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.sh | sh -s -- --yes
# Flags: --yes (never prompt, install missing Neovim), --no-deps (never touch package managers), --help
# Env:   CUCKCODING_HOME (data dir, default ~/.cuckcoding)  CUCKCODING_BIN_DIR (default ~/.local/bin)
#        CUCKCODING_SRC (use this checkout)  CUCKCODING_TARBALL_URL (override download)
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
      if [ -f "$0" ]; then sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'
      else echo "usage: install.sh [--yes] [--no-deps]"; fi
      exit 0 ;;
    *) echo "install.sh: unknown flag $a" >&2; exit 2 ;;
  esac
done

DATA="${CUCKCODING_HOME:-$HOME/.cuckcoding}"
APP="${CUCKCODING_APP:-$DATA/app}"
BINDIR="${CUCKCODING_BIN_DIR:-$HOME/.local/bin}"
NVIM="${CUCKCODING_NVIM:-nvim}"
TARBALL="${CUCKCODING_TARBALL_URL:-https://github.com/shepherd2047/cuckcoding/archive/refs/heads/main.tar.gz}"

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
  if command -v curl >/dev/null 2>&1; then curl -fsSL "$TARBALL" -o "$TMP/src.tgz"
  elif command -v wget >/dev/null 2>&1; then wget -q "$TARBALL" -O "$TMP/src.tgz"
  else say "need curl or wget to download"; exit 1; fi
  mkdir "$TMP/x" && tar -xzf "$TMP/src.tgz" -C "$TMP/x" --strip-components=1
  SRC="$TMP/x"
fi
[ -f "$SRC/lib/cc.py" ] || { say "bad source dir: $SRC"; exit 1; }

# ---- copy files ------------------------------------------------------------
mkdir -p "$DATA"
chmod 700 "$DATA" 2>/dev/null || true
if [ -e "$APP" ]; then
  # only replace a directory that is ours: it has our marker, or is the default app dir name
  if [ -f "$APP/.cuckcoding-marker" ] || { [ "$(basename "$APP")" = "app" ] && [ "$APP" != "$HOME" ] && [ "$APP" != "/" ]; }; then
    rm -rf "$APP"
  else
    say "refusing to replace $APP: it is not a cuckcoding app dir (no .cuckcoding-marker). Remove it yourself or set CUCKCODING_APP."
    exit 1
  fi
fi
mkdir -p "$APP"
cp -R "$SRC/bin" "$SRC/lib" "$APP/"
printf 'cuckcoding owns this directory\n' > "$APP/.cuckcoding-marker"
find "$APP" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
chmod +x "$APP/bin/cuckcoding"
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

Next step: open the viewer. Easiest: ask your coding agent "open cuckcoding for me".
Or do it yourself:
  - in your coding app: open its Terminal panel (VS Code / Cursor: menu View > Terminal), type  cuckcoding  and press Enter
  - macOS: press Command+Space, type Terminal, press Return, type  cuckcoding , press Return
  - Linux: press Ctrl+Alt+T, type  cuckcoding , press Enter
It first plays a short demo by itself. Put that window next to your agent's window and leave it open. Press q in it to close.
MSG
if [ "$YES" != 1 ] && [ -t 0 ] && [ -t 1 ]; then
  printf "Open it now in a new window? [Y/n] "
  read -r ans || ans=n
  case "$ans" in n|N|no|NO) ;; *) python3 -I "$APP/lib/cc.py" open || true ;; esac
fi
}

main "$@"
