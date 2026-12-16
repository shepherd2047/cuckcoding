# AGENTS.md: installing cuckcoding

cuckcoding lets the human watch your edits replayed as typing in Neovim. Install it like this.

## Steps (non-interactive)

1. Run exactly one of:
   - from a checkout: `sh install.sh --yes`
   - or: `curl -fsSL https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.sh | sh -s -- --yes`
   Pinning (optional): `CUCKCODING_REF=<tag or commit>` picks what to download (default `main`), `CUCKCODING_SHA256=<hash>` is checked before unpacking and aborts on a mismatch, `CUCKCODING_TARBALL_URL` overrides the address. Windows reads the same variables.
   Neovim is optional: without it (or if its install fails or is declined) cuckcoding uses a built-in pure-Python viewer (`cuckcoding --plain` forces it). `--yes` lets it install Neovim (>= 0.9) with brew / apt / dnf / pacman if missing; it prints the command first. Use `--no-deps` to never touch a package manager. Needs `python3`.
2. It copies files to `~/.cuckcoding/app`, links `~/.local/bin/cuckcoding`, registers the Claude Code hook in `~/.claude/settings.json` (backup: `settings.json.bak-cuckcoding`; matcher `*` for PreToolUse and PostToolUse, so every tool call of the main session and of subagents is shown; old narrow entries are migrated) if `~/.claude` exists, enables the Codex adapter if `~/.codex` exists, then runs `cuckcoding doctor`. Re-running is safe, also while a viewer is open; it refuses to replace an app dir without the `.cuckcoding-marker` file.
3. Verify: `cuckcoding doctor` (use the full path `~/.local/bin/cuckcoding` if it is not on PATH yet). It runs a live self-test of the capture pipeline and must end with `doctor: all good`. If `~/.local/bin` is not on PATH, tell the user to add it.
4. **MANDATORY: show the user the viewer INSIDE THE APP YOU RUN IN, never in a separate window.** The one command is `cuckcoding demo --then-watch` (plays the short built-in demo, then keeps live-watching, so the panel stays useful). Pick the FIRST case that applies:
   1. **You have a tool that runs a command in the app's terminal panel** (Claude desktop app, Code tab, macOS and Windows: the terminal tool `run_in_terminal`, or `open_terminal_tab` then run): call it with command `cuckcoding demo --then-watch` and title `cuckcoding`, then show the terminal panel (Claude desktop: `show_pane` with pane "terminal", if you have it). Do NOT run `cuckcoding open`. If the command is not found, use the full path printed by the installer (`~/.local/bin/cuckcoding`, Windows `%USERPROFILE%\.cuckcoding\bin\cuckcoding.cmd`).
   2. **macOS Codex app with the `open_in_codex` tool and a zsh terminal:** after installation, run `~/.local/bin/cuckcoding prepare-codex-panel-demo`. If it reports ready, immediately call `open_in_codex` with `target: {type: "terminal", sessionId: "<fresh UUID>"}` to open a new side panel terminal. Generate the ID with `uuidgen`; omitting it can reuse an existing shell. Its startup plays the demo automatically and switches to live watching. Use the app terminal snapshot to verify playback. The user does not need to enter a command.
   3. **Other environments without a tool that can launch the viewer in the integrated terminal:** Do not run the viewer in your own shell. Tell the user to do it, in plain words: "In this app, open a new Terminal tab: Codex/ChatGPT app: click New tab > Terminal or press Ctrl+` (the key under Esc); VS Code / Cursor: menu View > Terminal; Claude Code CLI or other terminals: open a new tab or split in the same program. Type `cuckcoding demo --then-watch` and press Enter." (Windows: if it says not found, open a NEW terminal tab so PATH updates.) In unknown apps say "look for a Terminal button or panel" (do not invent menu names).
   4. **`cuckcoding open` (separate window) ONLY if the user explicitly asks for a separate window.** It refuses inside agent shells unless you add `--window`.
   Then tell the user, in plain non-technical words and in the user's language: "I started the viewer in this app's Terminal panel (the black area at the bottom/side). First it plays a short demo by itself, so you can see what this is; after that you'll watch me type there when I change code. Leave it open. To close it, click into it and press q." (In case 3 say "Please open the Terminal panel as follows ... and type ...".) In case 2, verify playback first. Repeat whenever the user asks "where do I see it".
   Claude Code may need a restart to pick up the new hooks (they also catch changes made by Bash commands). For agents without hooks (e.g. Codex shell edits like `sed -i`), run `cuckcoding watch-git <project dir>` in the background; it is not started automatically.

## Windows (PowerShell)

1. Run: `irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1 | iex`
   For non-interactive installs that may run `winget` for a missing Python or Neovim:
   `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1))) -Yes` (use `-NoDeps` to never run winget).
2. It installs to `%USERPROFILE%\.cuckcoding\app`, creates `%USERPROFILE%\.cuckcoding\bin\cuckcoding.cmd`, adds that folder to the user PATH, registers the Claude Code hook (`py -3 ".../hook.py"`) in `%USERPROFILE%\.claude\settings.json` (backup + merge, idempotent), enables the Codex adapter if `%USERPROFILE%\.codex` exists, and runs `cuckcoding doctor`.
3. Verify with `%USERPROFILE%\.cuckcoding\bin\cuckcoding.cmd doctor`. Then do step 4 of the steps above (viewer in the app's terminal panel). On Windows the terminal tab must be NEW (opened after install) so PATH is picked up.

## Behaviour to know

- Edits are typed with sound; every other tool call is a quiet one-line activity entry. One viewer runs per data dir (a second one exits with a message). The background watcher exits by itself when no viewer has run for 10 minutes.
- Hook errors never reach the agent; they go to `~/.cuckcoding/hook-errors.log`. `cuckcoding clear` empties logs and caches.

## Do not

- Do not run the viewer (`cuckcoding`, `cuckcoding diff`) in your own shell: it is interactive and never exits. Start it in the app's terminal panel (step 4). Never run `cuckcoding open` unless the user explicitly asks for a separate window; the installers never open one.
- Do not edit `settings.json` by hand; the installer merges it safely.

## Update

`cuckcoding update` re-installs from the published source (same `CUCKCODING_REF`, `CUCKCODING_TARBALL_URL`, `CUCKCODING_SHA256` as the installer; `--ref REF` picks a branch, tag or commit; never runs a package manager). `cuckcoding update --check` only reports whether a newer build exists. Tell the user to restart open viewers (press q, start again) and Claude Code if hooks changed.

## Uninstall

`cuckcoding uninstall`.

## Repo map

`bin/cuckcoding` CLI (`open`, `demo`, `--no-demo`, `--plain`), `lib/cuckcoding/update.py` the update command, `lib/cuckcoding/plain.py` Python viewer (no Neovim), `lib/typing.lua` Neovim UI, `lib/hook.py` Claude hook (`shellwatch.py`: Bash pre/post snapshots), `install.ps1` Windows installer, `lib/cuckcoding/` adapters (python stdlib), `tests/run.sh` tests (hermetic: failing stubs for brew/apt/dnf/pacman/sudo/winget are put first on PATH), `.github/workflows/test.yml` CI.
