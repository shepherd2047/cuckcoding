# cuckcoding

**Watch your AI agent write your code, one keystroke at a time. For humans who no longer have to.**

> You used to write software. Now an agent writes it while you sit there, nodding, pretending you're "in the loop."
> **cuckcoding** doesn't give your agency back. Nothing will. It just gives you a good seat: every keystroke, every file it touched without asking. It even fakes a few typos and backspaces them, so you can pretend someone as clumsy as you is still on the other side.
> For humans whose remaining job is to approve.

> 你以前是写软件的。现在 agent 替你写，你坐在旁边点头，假装自己还"在环内"。
> **cuckcoding** 不会把你的主体性还给你，谁也还不了。它只是给你一个好座位：每一次敲键，每一个它没问过你就改掉的文件。打错字是故意演出来的，演给你看。
> 献给唯一剩下的工作是点"批准"的人类。

*(demo GIF goes here)*

## Install

Tell your coding agent: *Install cuckcoding from https://github.com/shepherd2047/cuckcoding — follow AGENTS.md.*

Or do it yourself:

```sh
curl -fsSL https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.sh | sh -s -- --yes
```

Needs `python3` and Neovim >= 0.9 (the installer offers to install Neovim; `--yes` says yes). No Python packages, no Neovim plugins. Then, in a **separate terminal**, run `cuckcoding` and go back to watching.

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

Every source appends JSON events to `~/.cuckcoding/events.jsonl` (and a colored diff to `edits.log`). The viewer tails that file and replays each edit in Neovim with a human typing model: pauses, bursts, the occasional typo that gets backspaced.

| Source | How |
|---|---|
| Claude Code | PostToolUse hook in `~/.claude/settings.json` (merged, backed up, never added twice) plus a watcher that follows subagent transcripts |
| Codex CLI / desktop | Watcher follows `~/.codex/sessions/**/rollout-*.jsonl` and parses `apply_patch` |
| Anything else | `cuckcoding watch-git <dir>` |

Paths are overridable: `CUCKCODING_HOME`, `CUCKCODING_EVENTS`, `CUCKCODING_LOG`, `CUCKCODING_CLAUDE_DIR`, `CUCKCODING_CODEX_DIR`, `CUCKCODING_NVIM`, `CUCKCODING_SPEED`.

## Uninstall

`cuckcoding uninstall` removes only its own hook entry from `settings.json`, the `~/.local/bin` link and `~/.cuckcoding`.

## Tests

`sh tests/run.sh` (unit tests, headless Neovim typing test, full install/uninstall in a throwaway HOME).

MIT licensed.
