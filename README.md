# cuckcoding

**You gave your agent write access. It gave you the chair in the corner.**

Ask Codex or Claude Code for a change. In the terminal beside your chat, **cuckcoding** follows the agent from file to file and replays each edit, one keystroke at a time.

**项目是你的，干的是 Agent。你坐旁边看，还按月续费。**

**cuckcoding** 把角落那把椅子搬进了侧栏。你在左边提要求，在右边看它一行行写代码。

![As Codex takes over a six-year-old repo, cuckcoding replays each edit on the right. The developer becomes a spectator in the corner. Asked whether to stop, they erase “Yes” and type “No. Slower.” Codex puts them on Spectator Pro with auto-renewal. They type “Thank you.”](assets/demo.gif)

*The chat is illustrated. The terminal uses cuckcoding’s Python viewer to replay sample Codex patches. The pauses, typos and backspaces are for show.*

## Install

Paste this into your agent chat.

```text
Install cuckcoding from https://github.com/shepherd2047/cuckcoding
Follow AGENTS.md. Start the demo in the terminal beside this chat
and leave it open to watch your edits.
```

After the demo, leave the terminal open and ask your agent to change a file. If the viewer didn’t start, expand the instructions below and run the second line for your platform.

<details>
<summary><strong>Manual install and first launch</strong></summary>

Open **New tab → Terminal** in Codex or **View → Terminal** in VS Code or Cursor. Run both lines for your platform. Already installed? Run just the second line.

**Windows · PowerShell**

```powershell
irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1 | iex
& "$env:USERPROFILE\.cuckcoding\bin\cuckcoding.cmd" demo --then-watch
```

**macOS / Linux**

```sh
curl -fsSL https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.sh | sh -s -- --yes
"$HOME/.cuckcoding/app/bin/cuckcoding" demo --then-watch
```

The full path works even if your app was open before installation. For the short command, restart the host app on Windows or put `~/.local/bin` on your shell’s PATH on macOS and Linux.

You need **Python 3.7+** with no extra packages. Neovim 0.9+ is optional. Without it, cuckcoding uses its built-in Python viewer.

- On macOS and Linux, `--yes` lets the installer try to install Neovim. Use `--no-deps` to skip the package manager; it then never runs brew, apt, dnf, pacman or sudo. Linux support is less tested.
- On Windows, the installer prints `winget` commands for missing dependencies. To let it run them, use `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1))) -Yes`.

- Re-running the installer is safe, also while a viewer is open. It swaps the app folder in one step and refuses to replace a folder that does not carry cuckcoding's `.cuckcoding-marker` file.
- **Pin what you install.** The one-liners follow the moving `main` branch. To install a fixed version, set `CUCKCODING_REF` to a tag or commit, and `CUCKCODING_SHA256` to the SHA-256 of that archive. The installer checks the hash before it unpacks anything and stops on a mismatch. `CUCKCODING_TARBALL_URL` replaces the download address entirely. Example: `curl -fsSL https://raw.githubusercontent.com/shepherd2047/cuckcoding/<ref>/install.sh | CUCKCODING_REF=<ref> CUCKCODING_SHA256=<sha256> sh -s -- --yes`. The PowerShell installer reads the same variables. There are no tagged releases yet, so use a commit hash.

</details>

## Watch

| What you want | Command |
| --- | --- |
| Watch edits with a demo on first launch | `cuckcoding` |
| Watch new edits and skip the intro | `cuckcoding --no-demo` |
| Play the demo again, then watch | `cuckcoding demo --then-watch` |
| Catch up on the last 30 minutes | `cuckcoding --replay 30` |
| See a scrolling diff | `cuckcoding diff` |
| Use the built-in Python viewer | `cuckcoding --plain` |
| Start with the key clicks muted | `cuckcoding --mute` |
| Show shell commands as one line, not as a terminal scene (`--terminal` turns the scene back on) | `cuckcoding --no-terminal` |
| Open a separate terminal window | `cuckcoding open` |
| Check the installation (runs a live self-test) | `cuckcoding doctor` |
| Empty the logs and caches | `cuckcoding clear` |
| Update to the latest version (`--check` only compares, `--ref TAG` picks a tag, branch or commit) | `cuckcoding update` |

`cuckcoding update` downloads the source again, checks it (`CUCKCODING_SHA256` works as in the installer) and runs its installer without touching any package manager. Your data and settings stay. Open viewers keep running the old code until you press `q` and start them again.

Only one viewer runs per data folder. A second `cuckcoding` there says so and exits. The background watcher starts with the viewer and stops by itself when no viewer has run for 10 minutes (`CUCKCODING_WATCHER_IDLE`, in seconds, changes that).

Click inside the viewer. Press `m` to mute or unmute, `+` / `-` to adjust the volume, and `q` to quit.

The viewer plays [recorded keystrokes](lib/cuckcoding/sounds/CREDITS.md) in short bursts as the code appears. Fast edits get fewer clicks. Pauses stay quiet.

## What shows up

Every tool call is shown. File edits (Write, Edit, NotebookEdit) are typed out with the key sounds. Everything else (reads, searches, web, subagent starts) appears as a quiet one-line activity entry without sound, labelled `main` or with the subagent’s name. Edits made by a shell command or found by the Git watcher are shown too, silently.

A shell command that Claude Code runs (Bash or PowerShell) gets a **terminal scene**: the viewer switches to a terminal screen, types the command at a prompt (`project $ ` or `project PS> `), shows `running` until the command ends, then prints the output and a status line such as `[ok (1.2s)]`, `[exit 1]` or `[interrupted]`. The scene is silent and waits its turn: it never cuts into a file that is being typed. If the result doesn’t arrive within 120 seconds, or within 3 seconds while other events are waiting, the viewer moves on and shows the output later as a short block. When the viewer is far behind (more than 30 events queued), commands go back to one line each. Codex commands stay one-line entries.

- **Codex** — The viewer follows local sessions in `~/.codex/sessions/` and picks up `apply_patch` edits. A shell command such as `sed -i` can change files without recording a patch.
- **Claude Code** — The installer backs up `~/.claude/settings.json` and merges hooks with the matcher `*` for `PreToolUse` and `PostToolUse`, so every tool call is seen, in the main session and in subagents. Older, narrower cuckcoding entries are replaced. The watcher also follows subagent transcripts. Restart Claude Code if the hooks haven’t loaded. If a hook ever fails, it still exits quietly and writes the error to `~/.cuckcoding/hook-errors.log`. On Windows, Claude Code runs hook commands through Git Bash, which it needs anyway.
- **Other agents and shell edits** — Run `cuckcoding watch-git .` in a second terminal at the root of your Git repo. Leave both terminals open. This checks the working tree about once a second and can also pick up your own edits.

<details>
<summary><strong>Capture limits and local files</strong></summary>

Claude Code’s Bash hooks compare the project before and after each command. They skip deleted files and large or slow scans. The limits are 512 KB per text file, about 5,000 files and 50 MB of cached content. Subagent shell edits depend on the app firing Bash hooks.

The viewer reads edit events from `~/.cuckcoding/events.jsonl`. The colorized diff goes to `edits.log` in the same directory. On Windows the default directory is `%USERPROFILE%\.cuckcoding`. These files can contain paths and source code from multiple sessions. Check what’s visible before sharing your screen or logs.

`cuckcoding clear` empties the active logs and also removes the caches (rotated `.1` copies, shell snapshots and cached file contents). Run `cuckcoding uninstall` to remove cuckcoding’s hooks, launcher and local data.

For a terminal scene, the command and its output are stored in the same two files. Before that, values that look like credentials are replaced with `<redacted>` (`NAME_TOKEN=…` assignments, bearer tokens and auth headers, URLs with a password, private-key blocks, common API-key formats). The output is hidden completely when the command names a secrets file such as `.env` or prints the whole environment. A command is cut at 2,000 characters; output keeps at most 40 lines and 4,000 characters, the first and the last lines around a `… N more lines …` marker. This filter is a best effort, not a guarantee. `cuckcoding --no-terminal` turns the scene off and stops the output from being recorded; the setting is saved in `terminal.json` in the data directory, where the hook reads it too. `cuckcoding --terminal` turns it back on. `CUCKCODING_NO_TERMINAL=1` (or `0`) overrides the saved setting for the process that has it in its environment.

Override paths with `CUCKCODING_HOME`, `CUCKCODING_EVENTS`, `CUCKCODING_LOG`, `CUCKCODING_CLAUDE_DIR`, `CUCKCODING_CODEX_DIR` and `CUCKCODING_NVIM`. Set `CUCKCODING_SPEED` to change the playback speed.

</details>

## Tests

Run `sh tests/run.sh` on macOS or Linux, or `powershell -NoProfile -ExecutionPolicy Bypass -File tests\windows_test.ps1` on Windows. The install and uninstall tests use a temporary profile and put failing stand-ins for brew, apt, dnf, pacman, sudo and winget first on PATH, so no test can install anything. GitHub Actions runs both on Ubuntu, macOS and Windows.

[MIT License](LICENSE).
