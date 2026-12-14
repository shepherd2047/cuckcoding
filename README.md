# cuckcoding

**Watch your AI agent write your code, one keystroke at a time. For humans who no longer have to.**

> You don't write code anymore. An agent does it: on your machine, in your repo, while you watch from the chair in the corner.
> **cuckcoding** gives you the best seat in the room: every keystroke, every file it gets its hands on without asking. The typos are fake. It's putting on a show for you.
> For vibe coders who like to watch.

> 想不想来点视觉上的感官刺激？
>
> 看着 agent 一下一下、一笔一笔，把你想要的代码敲进你的项目里。你插不上手，也不用插手，坐在角落那把椅子上看着就行。
>
> 它在哪个文件里进进出出、每一下敲在哪，你都看得清清楚楚。打错字是故意演出来的，演给你看。
>
> 献给喜欢在一旁看着的 vibe coder。

![cuckcoding demo](assets/demo.gif)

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

Linux: should work (install.sh supports apt/dnf/pacman), but hasn't been tested on a real machine yet. Reports welcome.

Needs `python3` (no Python packages). Neovim >= 0.9 is optional: it gives the nicest viewer, and without it cuckcoding uses a built-in plain Python viewer (`cuckcoding --plain` forces it). The unix installer offers to install a missing Neovim (`--yes` says yes). On Windows it prints the `winget` commands for a missing Python or Neovim; add `-Yes` to let it run them:
`& ([scriptblock]::Create((irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1))) -Yes`.
Then, in a **separate terminal**, run `cuckcoding` and go back to watching. (On Windows open a new terminal first so PATH is picked up.)

## Never used a terminal?

Easiest: ask your agent **"open cuckcoding in the terminal panel"** (or just **"open cuckcoding for me"**). It opens the viewer for you, and the first time it plays a short demo so you can see what it does.

Doing it yourself:

- **In your coding app:** look for a Terminal button or panel (VS Code / Cursor: menu View > Terminal, or press Ctrl+`). Type `cuckcoding` and press Enter.
- **macOS:** press Command+Space, type Terminal, press Return, type `cuckcoding`, press Return.
- **Windows:** press the Windows key, type Terminal (or PowerShell), press Enter, type `cuckcoding`, press Enter. If Windows says it's not found, close that window and open a new one.
- **Linux:** press Ctrl+Alt+T, type `cuckcoding`, press Enter.

Put that window next to your agent's window and leave it open. To close it, click into it and press `q`.

With agent-assisted installation in macOS Codex Desktop, the agent can open a fresh integrated zsh terminal and have it play the demo automatically. The temporary startup hook is removed before playback. See [the agent setup](AGENTS.md).

## Use

```sh
cuckcoding                 # typing view: edits replayed keystroke by keystroke (q quits); plays a demo the first time
cuckcoding open            # open the viewer in a NEW terminal window (an agent can run this for you)
cuckcoding --plain         # force the built-in Python viewer (used automatically without Neovim)
cuckcoding --mute          # start muted
cuckcoding demo            # replay the built-in demo any time (--no-demo skips the first-run one)
cuckcoding --replay 30     # ...starting 30 minutes back
cuckcoding diff            # plain colored diff stream (no Neovim needed)
cuckcoding diff --replay 30
cuckcoding watch-git DIR   # any other agent: poll a git work tree and emit its edits (agents without hooks, e.g. Codex shell edits)
cuckcoding doctor          # check that everything works
cuckcoding clear           # empty the logs
cuckcoding uninstall       # remove everything, restore settings.json
```

Soft MacBook-ish key clicks; press m to mute.

## How it works

Every source appends JSON events to `~/.cuckcoding/events.jsonl` (`%USERPROFILE%\.cuckcoding` on Windows) and a colored diff to `edits.log`. The viewer tails that file and replays each edit in Neovim with a human typing model: pauses, bursts, the occasional typo that gets backspaced.

| Source | How |
|---|---|
| Claude Code | Hooks (`python lib/hook.py`) in `~/.claude/settings.json` (merged, backed up, never added twice): PostToolUse for Edit/Write/MultiEdit/NotebookEdit, plus PreToolUse + PostToolUse for **Bash**, plus a watcher that follows subagent transcripts |
| Shell commands in Claude Code (`sed -i`, `echo >> file`, formatters, ...) | No polling: PreToolUse(Bash) snapshots the project (git work tree or plain folder, text files up to 512 KB, at most ~5000 files; contents cached privately under `~/.cuckcoding`, 50 MB cap), PostToolUse(Bash) diffs and shows exactly what the command changed, labelled with the agent. Too big or too slow: it shows nothing rather than slowing Claude down. Deleted files are ignored. If an app does not fire hooks for subagent Bash calls, those changes are not shown |
| Codex CLI / desktop | Watcher follows `~/.codex/sessions/**/rollout-*.jsonl` and parses `apply_patch`. Rollout logs only contain the shell command text, not what it changed, so `sed -i`-style changes are not visible: run `cuckcoding watch-git .` for those |
| Anything else (agents without hooks) | `cuckcoding watch-git <dir>` polls a git work tree (~1 s) and types out changes, labelled `file change` |

Python standard library only. Paths are overridable: `CUCKCODING_HOME`, `CUCKCODING_EVENTS`, `CUCKCODING_LOG`, `CUCKCODING_CLAUDE_DIR`, `CUCKCODING_CODEX_DIR`, `CUCKCODING_NVIM`, `CUCKCODING_SPEED`.

## Uninstall

`cuckcoding uninstall` removes only its own hook entry from `settings.json`, the PATH entry/link and `~/.cuckcoding`.

## Tests

`sh tests/run.sh` (unit tests, headless Neovim typing test, full install/uninstall in a throwaway HOME). Windows: `powershell -NoProfile -ExecutionPolicy Bypass -File tests\windows_test.ps1` (throwaway profile).

MIT licensed.
