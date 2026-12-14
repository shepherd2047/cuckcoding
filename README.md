# cuckcoding

**Watch your AI agent write your code, one keystroke at a time. For humans who no longer have to.**

> You never wrote code. You just say what you want, and an agent does it: on your machine, in your repo, while you watch from the chair in the corner.
> **cuckcoding** gives you the best seat in the room: every keystroke, every file it gets its hands on without asking. The typos are fake. It's putting on a show for you.
> For vibe coders who like to watch.

> 你从来没写过代码。你只负责说出想要什么，然后 agent 就在你的电脑上、你的项目里替你办了，而你坐在角落那把椅子上看着。
> **cuckcoding** 给你留了房间里最好的位置：每一次敲键，每一个它没问你就上了手的文件。打错字是故意演出来的，演给你看。
> 献给喜欢在一旁看着的 vibe coder。

*(demo GIF goes here)*

## Install

Tell your coding agent: *Install cuckcoding from https://github.com/shepherd2047/cuckcoding — follow AGENTS.md.*

Or do it yourself.

macOS / Linux:

```sh
curl -fsSL https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.sh | sh -s -- --yes
```

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1 | iex
```

Needs `python3` and Neovim >= 0.9 (no Python packages, no Neovim plugins). The unix installer offers to install a missing Neovim (`--yes` says yes). On Windows it prints the `winget` commands for a missing Python or Neovim; add `-Yes` to let it run them:
`& ([scriptblock]::Create((irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1))) -Yes`.
Then, in a **separate terminal**, run `cuckcoding` and go back to watching. (On Windows open a new terminal first so PATH is picked up.)

## Use

```sh
cuckcoding                 # typing view: edits replayed keystroke by keystroke (q quits)
cuckcoding --replay 30     # ...starting 30 minutes back
cuckcoding diff            # plain colored diff stream (no Neovim needed)
cuckcoding diff --replay 30
cuckcoding watch-git DIR   # any other agent: poll a git work tree and emit its edits
cuckcoding doctor          # check that everything works
cuckcoding clear           # empty the logs
cuckcoding uninstall       # remove everything, restore settings.json
```

## How it works

Every source appends JSON events to `~/.cuckcoding/events.jsonl` (`%USERPROFILE%\.cuckcoding` on Windows) and a colored diff to `edits.log`. The viewer tails that file and replays each edit in Neovim with a human typing model: pauses, bursts, the occasional typo that gets backspaced.

| Source | How |
|---|---|
| Claude Code | PostToolUse hook (`python lib/hook.py`) in `~/.claude/settings.json` (merged, backed up, never added twice) plus a watcher that follows subagent transcripts |
| Codex CLI / desktop | Watcher follows `~/.codex/sessions/**/rollout-*.jsonl` and parses `apply_patch` |
| Anything else | `cuckcoding watch-git <dir>` |

Python standard library only. Paths are overridable: `CUCKCODING_HOME`, `CUCKCODING_EVENTS`, `CUCKCODING_LOG`, `CUCKCODING_CLAUDE_DIR`, `CUCKCODING_CODEX_DIR`, `CUCKCODING_NVIM`, `CUCKCODING_SPEED`.

## Uninstall

`cuckcoding uninstall` removes only its own hook entry from `settings.json`, the PATH entry/link and `~/.cuckcoding`.

## Tests

`sh tests/run.sh` (unit tests, headless Neovim typing test, full install/uninstall in a throwaway HOME). Windows: `powershell -NoProfile -ExecutionPolicy Bypass -File tests\windows_test.ps1` (throwaway profile).

MIT licensed.
