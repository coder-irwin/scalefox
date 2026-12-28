@echo off
rem ============================================================================================================
rem  Scalefox for Windows - ONE-CLICK SETUP. Download only this file and double-click it.
rem  It downloads the newest published Scalefox from GitHub (github.com/coder-irwin/scalefox) and installs it - or
rem  repairs / updates an existing install, keeping all data (sign-ins, cards, addresses, orders, settings).
rem  No admin rights and no Python needed. Google Chrome is installed too when it is missing.
rem  Options are passed on to the installer (for example --port 5080). SCALEFOX_NO_PAUSE=1 = no final "Press any key".
rem ============================================================================================================
setlocal
rem Windows PowerShell 5.1 started from a newer PowerShell inherits its module path and then cannot load its own
rem modules (seen on GitHub's Windows runner, 28 Dec 2026): start it with its default module path.
set "PSModulePath="
echo Scalefox setup: getting the newest version from GitHub ...
powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $w=Join-Path $env:LOCALAPPDATA 'ScalefoxSetup'; if (Test-Path -LiteralPath $w) { Remove-Item -LiteralPath $w -Recurse -Force }; New-Item -ItemType Directory -Force -Path $w | Out-Null; $r=Invoke-RestMethod -Uri 'https://api.github.com/repos/coder-irwin/scalefox/releases/latest' -Headers @{'User-Agent'='Scalefox-Setup'}; $t=[string]$r.tag_name; if ($t -notmatch '^v[0-9]+[.][0-9]+[.][0-9]+$') { throw ('unexpected release tag: ' + $t) }; Write-Host ('Newest Scalefox version: ' + $t); $z=Join-Path $w 'scalefox.zip'; Invoke-WebRequest -UseBasicParsing -Uri ('https://github.com/coder-irwin/scalefox/archive/refs/tags/' + $t + '.zip') -OutFile $z; Add-Type -AssemblyName System.IO.Compression.FileSystem; [System.IO.Compression.ZipFile]::ExtractToDirectory($z, $w); Remove-Item -LiteralPath $z -Force; $d=Get-ChildItem -LiteralPath $w -Directory | Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'INSTALL_WINDOWS.bat') } | Select-Object -First 1; if (-not $d) { throw 'INSTALL_WINDOWS.bat is missing in the download' }; Rename-Item -LiteralPath $d.FullName -NewName 'scalefox'"
if errorlevel 1 (
  echo.
  echo Could not download Scalefox. Check the internet connection and run this file again.
  if not defined SCALEFOX_NO_PAUSE pause
  exit /b 1
)
call "%LOCALAPPDATA%\ScalefoxSetup\scalefox\INSTALL_WINDOWS.bat" %*
exit /b %ERRORLEVEL%
