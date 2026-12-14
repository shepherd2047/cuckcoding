# AGENTS.md: installing cuckcoding

cuckcoding lets the human watch your edits replayed as typing in Neovim. Install it like this.

## Steps (non-interactive)

1. Run exactly one of:
   - from a checkout: `sh install.sh --yes`
   - or: `curl -fsSL https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.sh | sh -s -- --yes`
   Neovim is optional: without it (or if its install fails or is declined) cuckcoding uses a built-in pure-Python viewer (`cuckcoding --plain` forces it). `--yes` lets it install Neovim (>= 0.9) with brew / apt / dnf / pacman if missing; it prints the command first. Use `--no-deps` to never touch a package manager. Needs `python3`.
2. It copies files to `~/.cuckcoding/app`, links `~/.local/bin/cuckcoding`, registers the Claude Code hook in `~/.claude/settings.json` (backup: `settings.json.bak-cuckcoding`) if `~/.claude` exists, enables the Codex adapter if `~/.codex` exists, then runs `cuckcoding doctor`. Re-running is safe.
3. Verify: `cuckcoding doctor` (use the full path `~/.local/bin/cuckcoding` if it is not on PATH yet). It must end with `doctor: all good`. If `~/.local/bin` is not on PATH, tell the user to add it.
4. **MANDATORY: show the user the viewer.** Assume the user knows nothing about terminals. Do it in this order (the viewer plays a short built-in demo by itself the first time, so the user sees what this is before any agent has edited anything):
   1. **The app's own terminal panel.** If you run inside an app with a built-in terminal panel and you have a tool to run a command in it (for example the Claude desktop app's Code tab exposes terminal tools such as `run_in_terminal` / `open_terminal_tab`; also VS Code / Cursor / JetBrains integrated terminals, or the Codex app if it has one), start `cuckcoding` in a NEW terminal tab of that panel, and show the panel if you have a tool for it. Then tell the user where it is ("the Terminal panel on the right/bottom of this app").
   2. **A panel you cannot control.** Tell the user how to open it and what to type: VS Code or Cursor: menu View > Terminal (or press Ctrl+` , the key under Esc), then type `cuckcoding` and press Enter. In other apps say "look for a Terminal button or panel" (do not invent menu names), then type `cuckcoding` and press Enter.
   3. **Neither exists:** run `cuckcoding open` (opens a new terminal window). If it fails (it prints the steps), give the click-by-click steps below.
   Then tell the user, in plain non-technical words and in the user's language: "A black window (the Terminal panel) just opened. First it plays a short demo by itself, so you can see what this is. That's where you'll watch me type. Put it next to this window. Leave it open. When I change code, you'll see it being typed there. To close it, click into it and press q." Say this again whenever the user asks "where do I see it".
   Click-by-click fallback: macOS: press Command+Space, type Terminal, press Return, type `cuckcoding`, press Return. Windows: press the Windows key, type Terminal (or PowerShell), press Enter, type `cuckcoding`, press Enter; if Windows says it is not found, close that window and open a new one. Linux: press Ctrl+Alt+T, type `cuckcoding`, press Enter.
   Claude Code may need a restart to pick up the new hooks (they also catch changes made by Bash commands). For agents without hooks (e.g. Codex shell edits like `sed -i`), run `cuckcoding watch-git <project dir>` in the background; it is not started automatically.

## Windows (PowerShell)

1. Run: `irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1 | iex`
   For non-interactive installs that may run `winget` for a missing Python or Neovim:
   `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1))) -Yes` (use `-NoDeps` to never run winget).
2. It installs to `%USERPROFILE%\.cuckcoding\app`, creates `%USERPROFILE%\.cuckcoding\bin\cuckcoding.cmd`, adds that folder to the user PATH, registers the Claude Code hook (`py -3 ".../hook.py"`) in `%USERPROFILE%\.claude\settings.json` (backup + merge, idempotent), enables the Codex adapter if `%USERPROFILE%\.codex` exists, and runs `cuckcoding doctor`.
3. Verify with `%USERPROFILE%\.cuckcoding\bin\cuckcoding.cmd doctor`. Then do step 4 of the steps above (viewer: terminal panel, else `cuckcoding open`, else click-by-click). On Windows a new terminal must be opened so PATH is picked up; `cuckcoding open` does that.

## Do not

- Do not run the viewer (`cuckcoding`, `cuckcoding diff`) in your own shell: it is interactive and never exits. Start it in a terminal panel tab or with `cuckcoding open`, which is a separate window.
- Do not edit `settings.json` by hand; the installer merges it safely.

## Uninstall

`cuckcoding uninstall`.

## Repo map

`bin/cuckcoding` CLI (`open`, `demo`, `--no-demo`, `--plain`), `lib/cuckcoding/plain.py` Python viewer (no Neovim), `lib/typing.lua` Neovim UI, `lib/hook.py` Claude hook (`shellwatch.py`: Bash pre/post snapshots), `install.ps1` Windows installer, `lib/cuckcoding/` adapters (python stdlib), `tests/run.sh` tests.
