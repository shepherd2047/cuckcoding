# Windows end-to-end test in a THROWAWAY profile. Never touches the real profile or the persistent PATH.
#   powershell -NoProfile -ExecutionPolicy Bypass -File tests\windows_test.ps1
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$T = Join-Path ([IO.Path]::GetTempPath()) ("cuckcoding-wintest-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $T | Out-Null
$script:fails = 0
function Check($name, $cond) { if ($cond) { Write-Host "  PASS $name" } else { Write-Host "  FAIL $name"; $script:fails++ } }
$saved = @{ USERPROFILE = $env:USERPROFILE; HOME = $env:HOME }
try {
  Get-ChildItem Env: | Where-Object { $_.Name -like 'CUCKCODING_*' -or $_.Name -eq 'CLAUDE_CONFIG_DIR' } | ForEach-Object { Remove-Item "Env:$($_.Name)" }
  $env:USERPROFILE = $T; $env:HOME = $T; $env:CUCKCODING_NO_PATH = '1'
  New-Item -ItemType Directory -Path "$T\.claude" | Out-Null
  New-Item -ItemType Directory -Path "$T\.codex\sessions" -Force | Out-Null
  $orig = '{"theme": "dark", "hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}]}}'
  [IO.File]::WriteAllText("$T\.claude\settings.json", $orig)
  [IO.File]::WriteAllText("$T\orig.json", $orig)
  $chk = @'
import json, sys
t = sys.argv[1]
d = json.load(open(t + "/.claude/settings.json", encoding="utf-8"))
if sys.argv[2] == "merged":
    cmds = [h["command"] for g in d["hooks"]["PostToolUse"] for h in g["hooks"]]
    ours = [c for c in cmds if "cuckcoding" in c.lower()]
    assert "echo mine" in cmds and len(ours) == 1 and 'hook.py"' in ours[0], cmds
    assert d["theme"] == "dark"
    pre = [h["command"] for g in d["hooks"].get("PreToolUse", []) for h in g["hooks"] if "cuckcoding" in h["command"].lower()]
    assert len(pre) == 1, pre  # PreToolUse registered too (matcher *)
    print("merged ok:", ours[0])
else:
    assert d == json.load(open(t + "/orig.json", encoding="utf-8")), d
    print("restored ok")
'@
  [IO.File]::WriteAllText("$T\chk.py", $chk)

  Write-Host "== install (no -Yes, throwaway profile $T)"
  & "$Root\install.ps1" -NoDeps
  Check 'shim exists' (Test-Path "$T\.cuckcoding\bin\cuckcoding.cmd")
  & py -3 "$T\chk.py" $T merged; Check 'settings merged' ($LASTEXITCODE -eq 0)
  & "$Root\install.ps1" -NoDeps | Out-Null
  & py -3 "$T\chk.py" $T merged; Check 'idempotent re-install' ($LASTEXITCODE -eq 0)
  Check 'backup made' (Test-Path "$T\.claude\settings.json.bak-cuckcoding")

  Write-Host "== refuses to replace a foreign app dir"
  $foreign = "$T\precious"; New-Item -ItemType Directory -Path $foreign | Out-Null
  [IO.File]::WriteAllText("$foreign\keep.txt", 'x')
  $prevHome = $env:CUCKCODING_HOME
  $env:CUCKCODING_HOME = $foreign; $env:CUCKCODING_SRC = $Root
  New-Item -ItemType Directory -Path "$foreign\app" | Out-Null
  [IO.File]::WriteAllText("$foreign\app\keep.txt", 'x')
  & powershell -NoProfile -ExecutionPolicy Bypass -File "$Root\install.ps1" -NoDeps | Out-Null
  Check 'foreign app dir refused (exit 1)' ($LASTEXITCODE -eq 1)
  Check 'foreign app dir untouched' (Test-Path "$foreign\app\keep.txt")
  $env:CUCKCODING_HOME = $prevHome; Remove-Item Env:CUCKCODING_SRC

  Write-Host "== doctor via shim"
  & "$T\.cuckcoding\bin\cuckcoding.cmd" doctor
  Check 'doctor exit (0, or 1 only because nvim is absent)' ($LASTEXITCODE -le 1)

  Write-Host "== hook via the registered command"
  $cmd = (Get-Content "$T\.claude\settings.json" -Raw | ConvertFrom-Json).hooks.PostToolUse | ForEach-Object { $_.hooks } | Where-Object { $_.command -like '*cuckcoding*' } | ForEach-Object { $_.command }
  # Claude Code runs hook commands through Git Bash (not cmd.exe, and not WSL's System32\bash.exe)
  $g = Split-Path -Parent (Split-Path -Parent (Get-Command git).Source)  # ...\Git (from cmd\git.exe) or ...\Git\mingw64
  $gitBash = @("$g\bin\bash.exe", "$g\..\bin\bash.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
  $env:CC_HOOK_CMD = $cmd  # via env: Windows PowerShell 5.1 mangles embedded quotes in native arguments
  '{"tool_name":"Write","cwd":"C:/p","tool_input":{"file_path":"C:/p/a.py","content":"print(1)\n"}}' | & $gitBash -c 'eval $CC_HOOK_CMD'
  Remove-Item Env:CC_HOOK_CMD
  Check 'hook exit 0' ($LASTEXITCODE -eq 0)
  Check 'hook wrote event' ((Get-Content "$T\.cuckcoding\events.jsonl" -Raw) -match '"tool": "Write"')

  Write-Host "== unit tests (hook, subagent watcher, codex, settings, git, typing if nvim)"
  & py -3 -W ignore -m unittest discover -s "$Root\tests" -p 'test_*.py'
  Check 'unit tests' ($LASTEXITCODE -eq 0)

  Write-Host "== user PATH registry edit (scratch registry key, not the real Path)"
  $reg = @'
import os, sys, winreg
sys.path.insert(0, os.path.join(sys.argv[1], "lib"))
os.environ["CUCKCODING_REG_KEY"] = r"Software\cuckcoding-test-env"
os.environ.pop("CUCKCODING_NO_PATH", None)
from cuckcoding import cli
try:
    d = r"C:\x\cuck bin"
    assert cli.user_path(add=d) == "ok"
    assert cli.user_path(add=d) == "ok"
    k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, os.environ["CUCKCODING_REG_KEY"])
    v = winreg.QueryValueEx(k, "Path")[0]
    assert v.split(";").count(d) == 1, v
    cli.user_path(remove=d)
    assert winreg.QueryValueEx(k, "Path")[0] == "", "not removed"
    print("registry PATH add/idempotent/remove ok")
finally:
    try: winreg.DeleteKey(winreg.HKEY_CURRENT_USER, os.environ["CUCKCODING_REG_KEY"])
    except OSError: pass
'@
  [IO.File]::WriteAllText("$T\reg.py", $reg)
  & py -3 "$T\reg.py" "$T\.cuckcoding\app"
  Check 'registry PATH logic' ($LASTEXITCODE -eq 0)

  Write-Host "== uninstall"
  & "$T\.cuckcoding\bin\cuckcoding.cmd" uninstall
  Check 'uninstall exit 0 (shim not deleted under the running cmd.exe)' ($LASTEXITCODE -eq 0)
  Start-Sleep -Seconds 6
  & py -3 "$T\chk.py" $T restored; Check 'settings restored' ($LASTEXITCODE -eq 0)
  Check 'data dir gone' (-not (Test-Path "$T\.cuckcoding"))
  # the backup of the original settings.json may stay (settings.py keeps it); when it does it is the original
  if (Test-Path "$T\.claude\settings.json.bak-cuckcoding") { Check 'backup is the original' ((Get-Content "$T\.claude\settings.json.bak-cuckcoding" -Raw) -eq (Get-Content "$T\orig.json" -Raw)) }
} finally {
  $env:USERPROFILE = $saved.USERPROFILE; $env:HOME = $saved.HOME
  Remove-Item -Recurse -Force $T -ErrorAction SilentlyContinue
}
if ($script:fails -gt 0) { Write-Host "windows_test: $($script:fails) FAILED"; exit 1 }
Write-Host "windows_test: OK"
