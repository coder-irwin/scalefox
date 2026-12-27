# Scalefox: used by install_windows.bat when no Python 3.9+ is installed.
# Downloads the pinned uv release, verifies its SHA-256, gets a private Python 3.12 and runs install.py with it.
$ErrorActionPreference = "Stop"
# Windows PowerShell 5.1 redraws a progress bar per received block: downloads and Expand-Archive get many times slower
$ProgressPreference = 'SilentlyContinue'
# UTF-8 for the installer's Python (non-ASCII user names in paths and uv output)
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$UvVersion = "0.11.26"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = if ($env:SCALEFOX_HOME) { $env:SCALEFOX_HOME } else { Join-Path $env:LOCALAPPDATA "Scalefox" }

$arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
switch ($arch) {
  "AMD64" { $Asset = "uv-x86_64-pc-windows-msvc.zip";  $Sha = "4e1278ede866be6c0bf32d2f466cc6de7a9fb399ecf20c9ce2d186e52424be47" }
  "ARM64" { $Asset = "uv-aarch64-pc-windows-msvc.zip"; $Sha = "98246149741f558e25e45ecf2b0b20f34de0634269f2bf0dcb4012d4b6ba289a" }
  default { Write-Host "This Windows ($arch) is not supported; 64-bit Windows is needed."; exit 1 }
}

$Bin = Join-Path $Root "bin"
$Downloads = Join-Path $Root "downloads"
New-Item -ItemType Directory -Force -Path $Bin, $Downloads | Out-Null
$Archive = Join-Path $Downloads $Asset
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Write-Host "Downloading uv $UvVersion ..."
Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/astral-sh/uv/releases/download/$UvVersion/$Asset" -OutFile $Archive
$Got = (Get-FileHash -Algorithm SHA256 -Path $Archive).Hash.ToLower()
if ($Got -ne $Sha) {
  Remove-Item -Force $Archive
  Write-Host "Checksum mismatch for $Asset (got $Got). Not used."
  exit 1
}
$Extract = Join-Path $Downloads "uv-extract"
if (Test-Path $Extract) { Remove-Item -Recurse -Force $Extract }
Expand-Archive -Path $Archive -DestinationPath $Extract -Force
$UvExe = Get-ChildItem -Path $Extract -Recurse -Filter "uv.exe" | Select-Object -First 1
if (-not $UvExe) { Write-Host "uv.exe not found in the download."; exit 1 }
Copy-Item -Force $UvExe.FullName (Join-Path $Bin "uv.exe")
Remove-Item -Recurse -Force $Extract, $Archive

$Uv = Join-Path $Bin "uv.exe"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Root "python"
$env:UV_CACHE_DIR = Join-Path $Root "cache\uv"
$env:UV_NO_CONFIG = "1"
$env:UV_MANAGED_PYTHON = "1"
Remove-Item Env:VIRTUAL_ENV -ErrorAction SilentlyContinue
& $Uv python install 3.12 --no-bin --no-registry
if ($LASTEXITCODE -ne 0) { Write-Host "Could not get Python 3.12."; exit 1 }
& $Uv run --no-project --python 3.12 (Join-Path $Here "install.py") --uv $Uv @args
exit $LASTEXITCODE
