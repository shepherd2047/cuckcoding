# cuckcoding installer for Windows (PowerShell 5.1+). Idempotent.
#   irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1 | iex
#   (non-interactive, installs missing Python/Neovim with winget:)
#   & ([scriptblock]::Create((irm https://raw.githubusercontent.com/shepherd2047/cuckcoding/main/install.ps1))) -Yes
# Flags: -Yes (run winget for missing deps), -NoDeps (never touch winget)
# Env:   CUCKCODING_HOME (data dir, default %USERPROFILE%\.cuckcoding), CUCKCODING_SRC (use this checkout),
#        CUCKCODING_NO_PATH=1 (do not edit the persistent user PATH), CUCKCODING_NVIM (neovim binary name),
#        CUCKCODING_REF (tag, branch or commit to download, default main), CUCKCODING_TARBALL_URL (override download),
#        CUCKCODING_SHA256 (expected sha256 of the downloaded zip, checked before extracting)
param([switch]$Yes, [switch]$NoDeps)
$ErrorActionPreference = 'Stop'
function Say($m) { Write-Host "cuckcoding: $m" }

$UserHome = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }
$Data = if ($env:CUCKCODING_HOME) { $env:CUCKCODING_HOME } else { Join-Path $UserHome '.cuckcoding' }
$App  = Join-Path $Data 'app'
$Bin  = Join-Path $Data 'bin'
$Nvim = if ($env:CUCKCODING_NVIM) { $env:CUCKCODING_NVIM } else { 'nvim' }
$Ref  = if ($env:CUCKCODING_REF) { $env:CUCKCODING_REF } else { 'main' }
$Zip  = if ($env:CUCKCODING_TARBALL_URL) { $env:CUCKCODING_TARBALL_URL } else { "https://github.com/shepherd2047/cuckcoding/archive/$Ref.zip" }
$WantSha = if ($env:CUCKCODING_SHA256) { $env:CUCKCODING_SHA256.Trim().ToLower() } else { '' }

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
  if (-not $WantSha -and -not $env:CUCKCODING_TARBALL_URL -and $Ref -eq 'main') {
    Say "note: this follows the moving main branch. To pin it, set CUCKCODING_REF=<tag or commit> and CUCKCODING_SHA256=<sha256 of that zip>."
  }
  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
  Invoke-WebRequest -UseBasicParsing -Uri $Zip -OutFile (Join-Path $Tmp 'src.zip')
  if ($WantSha) {
    $got = (Get-FileHash -Algorithm SHA256 -Path (Join-Path $Tmp 'src.zip')).Hash.ToLower()
    if ($got -ne $WantSha) {
      Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
      Say "SHA-256 mismatch: expected $WantSha, got $got. Nothing was installed."
      exit 1
    }
    Say "sha256 verified"
  }
  Expand-Archive -Path (Join-Path $Tmp 'src.zip') -DestinationPath (Join-Path $Tmp 'x')
  $Src = (Get-ChildItem (Join-Path $Tmp 'x') | Select-Object -First 1).FullName
}
if (-not (Test-Path (Join-Path $Src 'lib\cc.py'))) { Say "bad source dir: $Src"; exit 1 }

# ---- copy files + shim ---------------------------------------------------------
New-Item -ItemType Directory -Force -Path $Data | Out-Null
# Only replace a directory that is ours: it carries our marker, or (installs from before the marker
# existed) holds nothing but our own bin and lib folders. Anything else is somebody's data.
if (Test-Path $App) {
  $ours = $false
  if (Test-Path (Join-Path $App '.cuckcoding-marker')) { $ours = $true }
  elseif ((Get-Item $App -Force).PSIsContainer) {
    $odd = @(Get-ChildItem -Force $App | Where-Object { $_.Name -ne 'bin' -and $_.Name -ne 'lib' })
    $ours = ($odd.Count -eq 0)
  }
  if (-not $ours) { Say "refusing to replace ${App}: it is not a cuckcoding app dir (no .cuckcoding-marker). Remove it yourself or set CUCKCODING_HOME."; exit 1 }
}
# Stage, then swap by rename, so a viewer that is running right now never sees a half-copied app dir.
$Stage = "$App.new"
if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
New-Item -ItemType Directory -Force -Path $Stage | Out-Null
Copy-Item -Recurse -Force (Join-Path $Src 'lib') $Stage
Copy-Item -Recurse -Force (Join-Path $Src 'bin') $Stage
[IO.File]::WriteAllText((Join-Path $Stage '.cuckcoding-marker'), "cuckcoding owns this directory`n")
if (Test-Path $App) {
  $Old = "$App.old"
  if (Test-Path $Old) { Remove-Item -Recurse -Force $Old -ErrorAction SilentlyContinue }
  try { Rename-Item -Path $App -NewName (Split-Path $Old -Leaf) }
  catch { Say "could not replace $App (a running viewer may hold files open). Close it (press q) and re-run."; Remove-Item -Recurse -Force $Stage -ErrorAction SilentlyContinue; exit 1 }
  Rename-Item -Path $Stage -NewName (Split-Path $App -Leaf)
  Remove-Item -Recurse -Force $Old -ErrorAction SilentlyContinue
} else {
  Rename-Item -Path $Stage -NewName (Split-Path $App -Leaf)
}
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
Write-Host "Next step: start the viewer in your coding app's own terminal panel (this installer never opens a window)."
Write-Host "Easiest: ask your coding agent: show me cuckcoding. Or do it yourself:"
Write-Host "  - in your coding app: open its Terminal panel (Claude/Codex app: Ctrl+backtick or the Terminal button; VS Code / Cursor: menu View > Terminal), type  cuckcoding demo --then-watch  and press Enter"
Write-Host "    (if Windows says it's not found, open a NEW terminal tab so PATH is picked up)"
Write-Host "It plays a short demo by itself, then keeps watching. Leave it open next to your agent. Press q in it to close."
