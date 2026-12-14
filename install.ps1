# cuckcoding installer for Windows (PowerShell 5.1+). Idempotent.
#   irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1 | iex
#   (non-interactive, installs missing Python/Neovim with winget:)
#   & ([scriptblock]::Create((irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1))) -Yes
# Flags: -Yes (run winget for missing deps), -NoDeps (never touch winget)
# Env:   CUCKCODING_HOME (data dir, default %USERPROFILE%\.cuckcoding), CUCKCODING_SRC (use this checkout),
#        CUCKCODING_NO_PATH=1 (do not edit the persistent user PATH), CUCKCODING_NVIM (neovim binary name)
param([switch]$Yes, [switch]$NoDeps)
$ErrorActionPreference = 'Stop'
function Say($m) { Write-Host "cuckcoding: $m" }

$UserHome = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }
$Data = if ($env:CUCKCODING_HOME) { $env:CUCKCODING_HOME } else { Join-Path $UserHome '.cuckcoding' }
$App  = Join-Path $Data 'app'
$Bin  = Join-Path $Data 'bin'
$Nvim = if ($env:CUCKCODING_NVIM) { $env:CUCKCODING_NVIM } else { 'nvim' }
$Zip  = if ($env:CUCKCODING_TARBALL_URL) { $env:CUCKCODING_TARBALL_URL } else { 'https://github.com/shepherd2047/cuckcoding/archive/refs/heads/main.zip' }

function Find-Python {
  # returns @{ Exe=..; Pre=@(..) } or $null. Skips the Microsoft Store stub.
  foreach ($c in @(@('py', @('-3')), @('python', @()), @('python3', @()))) {
    $cmd = Get-Command $c[0] -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    try {
      $out = & $cmd.Source @($c[1]) -c "import sys; print(sys.version_info >= (3,7))" 2>$null
      if ($LASTEXITCODE -eq 0 -and "$out".Trim() -eq 'True') { return @{ Exe = $cmd.Source; Pre = $c[1]; Name = $c[0] } }
    } catch { }
  }
  return $null
}
function Nvim-Ok {
  $cmd = Get-Command $Nvim -ErrorAction SilentlyContinue
  if (-not $cmd) { return $false }
  $v = (& $cmd.Source --version 2>$null | Select-Object -First 1)
  if ("$v" -match 'NVIM v(\d+)\.(\d+)') { return ([int]$Matches[1] -gt 0 -or [int]$Matches[2] -ge 9) }
  return $false
}
function Offer-Winget($what, $cmd) {
  Say "$what is missing. I would run: $cmd"
  if ($NoDeps) { Say "skipped (-NoDeps). Run it yourself: $cmd"; return }
  if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { Say "winget not found; install $what manually."; return }
  if ($Yes) { Say "running: $cmd"; Invoke-Expression $cmd } else { Say "not running it without -Yes. Run it yourself: $cmd" }
}

# ---- dependencies --------------------------------------------------------
$py = Find-Python
if (-not $py) {
  Offer-Winget 'Python 3' 'winget install -e --id Python.Python.3.12'
  $py = Find-Python
  if (-not $py) { Say "Python 3 not usable yet. Install it, open a NEW terminal, and re-run."; exit 1 }
}
if (Nvim-Ok) { Say "neovim ok" }
else {
  Offer-Winget 'Neovim >= 0.9' 'winget install -e --id Neovim.Neovim'
  if (-not (Nvim-Ok)) { Say "Neovim not available: that is fine, cuckcoding will use its built-in plain viewer." }
}

# ---- locate sources ----------------------------------------------------------
$Src = $env:CUCKCODING_SRC
if (-not $Src -and $PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot 'lib\cc.py'))) { $Src = $PSScriptRoot }
$Tmp = $null
if (-not $Src) {
  $Tmp = Join-Path ([IO.Path]::GetTempPath()) ("cuckcoding-" + [guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Path $Tmp | Out-Null
  Say "downloading $Zip"
  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
  Invoke-WebRequest -UseBasicParsing -Uri $Zip -OutFile (Join-Path $Tmp 'src.zip')
  Expand-Archive -Path (Join-Path $Tmp 'src.zip') -DestinationPath (Join-Path $Tmp 'x')
  $Src = (Get-ChildItem (Join-Path $Tmp 'x') | Select-Object -First 1).FullName
}
if (-not (Test-Path (Join-Path $Src 'lib\cc.py'))) { Say "bad source dir: $Src"; exit 1 }

# ---- copy files + shim ---------------------------------------------------------
New-Item -ItemType Directory -Force -Path $Data | Out-Null
if (Test-Path $App) { Remove-Item -Recurse -Force $App }
New-Item -ItemType Directory -Force -Path $App | Out-Null
Copy-Item -Recurse -Force (Join-Path $Src 'lib') $App
Copy-Item -Recurse -Force (Join-Path $Src 'bin') $App
Get-ChildItem -Recurse -Force -Directory -Filter __pycache__ $App | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
Say "installed files to $App"

New-Item -ItemType Directory -Force -Path $Bin | Out-Null
$pre = ($py.Pre -join ' ')
# Keep the .cmd pure ASCII: the app path comes from %~dp0 at run time and the profile folder from
# %USERPROFILE%, so non-ASCII user names (C:\Users\Zoe-umlaut) still work.
$exePath = $py.Exe
if ($UserHome -and $exePath.StartsWith($UserHome, [StringComparison]::OrdinalIgnoreCase)) {
  $exePath = '%USERPROFILE%' + $exePath.Substring($UserHome.Length)
}
$exe = '"' + $exePath + '"'
$shim = "@echo off`r`n$exe $pre -I `"%~dp0..\app\lib\cc.py`" %*`r`n"
# anything non-ASCII left (e.g. Python in a non-ASCII folder outside the profile): use the console's OEM code page
$enc = if ($shim -match '[^\x00-\x7F]') { [Text.Encoding]::GetEncoding([Globalization.CultureInfo]::CurrentCulture.TextInfo.OEMCodePage) } else { New-Object Text.ASCIIEncoding }
[IO.File]::WriteAllText((Join-Path $Bin 'cuckcoding.cmd'), $shim, $enc)
Say "created shim $Bin\cuckcoding.cmd"

# ---- register adapters (hook, codex, user PATH), then doctor --------------
$env:CUCKCODING_HOME = $Data
$env:CUCKCODING_APP = $App
$env:CUCKCODING_BIN_DIR = $Bin
$env:CUCKCODING_PYTHON = if ($py.Name -eq 'py') { 'py -3' } else { $py.Name }
& $py.Exe @($py.Pre) -I (Join-Path $App 'lib\cc.py') setup
& $py.Exe @($py.Pre) -I (Join-Path $App 'lib\cc.py') doctor
if ($LASTEXITCODE -ne 0) { Say "doctor reported problems (see above)" }
if ($Tmp) { Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue }
Say "done."
Write-Host ""
Write-Host "Next step: open the viewer. Easiest: ask your coding agent: open cuckcoding for me"
Write-Host "Or do it yourself:"
Write-Host "  - in your coding app: open its Terminal panel (VS Code / Cursor: menu View > Terminal), type  cuckcoding  and press Enter"
Write-Host "  - or press the Windows key, type Terminal (or PowerShell), press Enter, type  cuckcoding , press Enter"
Write-Host "    (if Windows says it's not found, close that window and open a new one)"
Write-Host "It first plays a short demo by itself. Put that window next to your agent's window and leave it open. Press q in it to close."
if (-not $Yes -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
  $ans = Read-Host "Open it now in a new window? [Y/n]"
  if ($ans -notmatch '^(n|no)$') { & $py.Exe @($py.Pre) -I (Join-Path $App 'lib\cc.py') open }
}
