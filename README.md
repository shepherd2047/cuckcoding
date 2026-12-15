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

- On macOS and Linux, `--yes` lets the installer try to install Neovim. Use `--no-deps` to skip the package manager. Linux support is less tested.
- On Windows, the installer prints `winget` commands for missing dependencies. To let it run them, use `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1))) -Yes`.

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
| Open a separate terminal window | `cuckcoding open` |
| Check the installation | `cuckcoding doctor` |

Click inside the viewer. Press `m` to mute or unmute, `+` / `-` to adjust the volume, and `q` to quit.

The viewer plays [recorded keystrokes](lib/cuckcoding/sounds/CREDITS.md) in short bursts as the code appears. Fast edits get fewer clicks. Pauses stay quiet.

## What shows up

- **Codex** — The viewer follows local sessions in `~/.codex/sessions/` and picks up `apply_patch` edits. A shell command such as `sed -i` can change files without recording a patch.
- **Claude Code** — The installer backs up `~/.claude/settings.json` and merges hooks for file edits and Bash commands. The watcher also follows subagent transcripts. Restart Claude Code if the hooks haven’t loaded.
- **Other agents and shell edits** — Run `cuckcoding watch-git .` in a second terminal at the root of your Git repo. Leave both terminals open. This checks the working tree about once a second and can also pick up your own edits.

<details>
<summary><strong>Capture limits and local files</strong></summary>

Claude Code’s Bash hooks compare the project before and after each command. They skip deleted files and large or slow scans. The limits are 512 KB per text file, about 5,000 files and 50 MB of cached content. Subagent shell edits depend on the app firing Bash hooks.

The viewer reads edit events from `~/.cuckcoding/events.jsonl`. The colorized diff goes to `edits.log` in the same directory. On Windows the default directory is `%USERPROFILE%\.cuckcoding`. These files can contain paths and source code from multiple sessions. Check what’s visible before sharing your screen or logs.

`cuckcoding clear` empties the active logs. Rotated `.1` copies remain. Run `cuckcoding uninstall` to remove cuckcoding’s hooks, launcher and local data.

Override paths with `CUCKCODING_HOME`, `CUCKCODING_EVENTS`, `CUCKCODING_LOG`, `CUCKCODING_CLAUDE_DIR`, `CUCKCODING_CODEX_DIR` and `CUCKCODING_NVIM`. Set `CUCKCODING_SPEED` to change the playback speed.

</details>

## Tests

Run `sh tests/run.sh` on macOS or Linux, or `powershell -NoProfile -ExecutionPolicy Bypass -File tests\windows_test.ps1` on Windows. The install and uninstall tests use a temporary profile.

[MIT License](LICENSE).
