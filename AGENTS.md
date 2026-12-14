# AGENTS.md: installing cuckcoding

cuckcoding lets the human watch your edits replayed as typing in Neovim. Install it like this.

## Steps (non-interactive)

1. Run exactly one of:
   - from a checkout: `sh install.sh --yes`
   - or: `curl -fsSL https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.sh | sh -s -- --yes`
   `--yes` lets it install Neovim (>= 0.9) with brew / apt / dnf / pacman if missing; it prints the command first. Use `--no-deps` to never touch a package manager. Needs `python3`.
2. It copies files to `~/.cuckcoding/app`, links `~/.local/bin/cuckcoding`, registers the Claude Code hook in `~/.claude/settings.json` (backup: `settings.json.bak-cuckcoding`) if `~/.claude` exists, enables the Codex adapter if `~/.codex` exists, then runs `cuckcoding doctor`. Re-running is safe.
3. Verify: `cuckcoding doctor` (use the full path `~/.local/bin/cuckcoding` if it is not on PATH yet). It must end with `doctor: all good`. If `~/.local/bin` is not on PATH, tell the user to add it.
4. Tell the user: **open a separate terminal and run `cuckcoding`** (or `cuckcoding diff` for a plain diff stream). Claude Code may need a restart to pick up the new hook. For other agents, run `cuckcoding watch-git <project dir>` in the background.

## Windows (PowerShell)

1. Run: `irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1 | iex`
   For non-interactive installs that may run `winget` for a missing Python or Neovim:
   `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1))) -Yes` (use `-NoDeps` to never run winget).
2. It installs to `%USERPROFILE%\.cuckcoding\app`, creates `%USERPROFILE%\.cuckcoding\bin\cuckcoding.cmd`, adds that folder to the user PATH, registers the Claude Code hook (`py -3 ".../hook.py"`) in `%USERPROFILE%\.claude\settings.json` (backup + merge, idempotent), enables the Codex adapter if `%USERPROFILE%\.codex` exists, and runs `cuckcoding doctor`.
3. Verify with `%USERPROFILE%\.cuckcoding\bin\cuckcoding.cmd doctor`. Tell the user to open a NEW terminal and run `cuckcoding` there.

## Do not

- Do not run the viewer (`cuckcoding`, `cuckcoding diff`) yourself: it is interactive and never exits.
- Do not edit `settings.json` by hand; the installer merges it safely.

## Uninstall

`cuckcoding uninstall`.

## Repo map

`bin/cuckcoding` CLI, `lib/typing.lua` Neovim UI, `lib/hook.py` Claude hook, `install.ps1` Windows installer, `lib/cuckcoding/` adapters (python stdlib), `tests/run.sh` tests.
