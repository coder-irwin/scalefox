@echo off
rem ============================================================================================================
rem  Scalefox for Windows - ONE-CLICK SETUP. Download only this file and double-click it.
rem  It downloads the newest published Scalefox from GitHub (github.com/coder-irwin/scalefox) and installs it - or
rem  repairs / updates an existing install, keeping all data (sign-ins, cards, addresses, orders, settings).
rem  No admin rights and no Python needed. Google Chrome is installed too when it is missing.
rem  Options are passed on to the installer (for example --port 5080). SCALEFOX_NO_PAUSE=1 = no final "Press any key".
rem  A chosen PUBLISHED version instead of the newest: Scalefox-Setup.bat v1.0.6 [options]  (or SCALEFOX_VERSION=v1.0.6)
rem  The download is checked against the release's SHA256SUMS when the release has one (v1.0.7 and later).
rem ============================================================================================================
setlocal
rem Windows PowerShell 5.1 started from a newer PowerShell inherits its module path and then cannot load its own
rem modules (seen on GitHub's Windows runner, 28 Dec 2026): start it with its default module path.
set "PSModulePath="
set "SCALEFOX_SETUP_PIN=%SCALEFOX_VERSION%"
set "PINNED="
set "ARG1=%~1"
if not defined ARG1 goto download
if /i not "%ARG1:~0,1%"=="v" goto download
rem First argument vX.Y.Z = that published version; the other arguments still go to the installer
set "SCALEFOX_SETUP_PIN=%ARG1%"
set "PINNED=1"
set "PINNED_ARGS=%*"
call set "PINNED_ARGS=%%PINNED_ARGS:*%ARG1%=%%"
:download
echo Scalefox setup: getting Scalefox from GitHub ...
powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; function Get-Code($e) { try { return [int]$e.Exception.Response.StatusCode } catch { return 0 } }; $repo='coder-irwin/scalefox'; $api='https://api.github.com/repos/'+$repo; $web='https://github.com/'+$repo; $test=[string]$env:SCALEFOX_SETUP_TEST_BASE; if ($test -and ($env:GITHUB_ACTIONS -ne 'true')) { Write-Host 'Note: SCALEFOX_SETUP_TEST_BASE is ignored (only for the GitHub release check).'; $test='' }; if ($test) { if ($test -notmatch '^http://127[.]0[.]0[.]1:[0-9]+$') { throw ('SCALEFOX_SETUP_TEST_BASE must be http://127.0.0.1:PORT, not ' + $test) }; Write-Host ('TEST MODE (GitHub release check): downloading from ' + $test); $api=$test+'/repos/'+$repo; $web=$test+'/'+$repo }; $w=Join-Path $env:LOCALAPPDATA 'ScalefoxSetup'; if (Test-Path -LiteralPath $w) { Remove-Item -LiteralPath $w -Recurse -Force }; New-Item -ItemType Directory -Force -Path $w | Out-Null; $h=@{'User-Agent'='Scalefox-Setup'}; $pin=[string]$env:SCALEFOX_SETUP_PIN; if ($pin) { if ($pin -notmatch '^v[0-9]+[.][0-9]+[.][0-9]+$') { throw ('not a Scalefox version (example: v1.0.6): ' + $pin) }; try { $r=Invoke-RestMethod -Uri ($api+'/releases/tags/'+$pin) -Headers $h } catch { if ((Get-Code $_) -eq 404) { throw ('Scalefox ' + $pin + ' is not a published release. Nothing was installed.') }; throw } } else { $r=Invoke-RestMethod -Uri ($api+'/releases/latest') -Headers $h }; $t=[string]$r.tag_name; if ($t -notmatch '^v[0-9]+[.][0-9]+[.][0-9]+$') { throw ('unexpected release tag: ' + $t) }; if ($pin -and ($t -ne $pin)) { throw ('GitHub answered ' + $t + ' for ' + $pin) }; if ($pin) { Write-Host ('Scalefox version chosen: ' + $t) } else { Write-Host ('Newest Scalefox version: ' + $t) }; $z=Join-Path $w 'scalefox.zip'; $s=Join-Path $w 'SHA256SUMS'; $hasSums=$false; try { Invoke-WebRequest -UseBasicParsing -Uri ($web+'/releases/download/'+$t+'/SHA256SUMS') -Headers $h -OutFile $s; $hasSums=$true } catch { if ((Get-Code $_) -ne 404) { throw } }; if ($hasSums) { $sums=@(Get-Content -LiteralPath $s); $n='Scalefox-'+$t+'.zip'; $want=''; foreach ($l in $sums) { if (($l -match '^([0-9a-fA-F]{64}) [ *](.+)$') -and ($Matches[2].Trim() -eq $n)) { $want=$Matches[1].ToLower() } }; if (-not $want) { throw ('the SHA256SUMS of ' + $t + ' does not list ' + $n + '. Nothing was installed.') }; Invoke-WebRequest -UseBasicParsing -Uri ($web+'/releases/download/'+$t+'/'+$n) -Headers $h -OutFile $z; $got=(Get-FileHash -Algorithm SHA256 -LiteralPath $z).Hash.ToLower(); if ($got -ne $want) { Remove-Item -LiteralPath $z -Force; throw ('checksum mismatch for ' + $n + ': got ' + $got + ', SHA256SUMS says ' + $want + '. The download is damaged or not the published file. Nothing was installed.') }; Write-Host ('Checksum OK: ' + $n + ' matches the published SHA256SUMS') } else { Write-Host ('Note: ' + $t + ' was released before checksums were published: using the GitHub source zip of ' + $t); Invoke-WebRequest -UseBasicParsing -Uri ($web+'/archive/refs/tags/'+$t+'.zip') -Headers $h -OutFile $z }; Add-Type -AssemblyName System.IO.Compression.FileSystem; [System.IO.Compression.ZipFile]::ExtractToDirectory($z, $w); Remove-Item -LiteralPath $z -Force; if (Test-Path -LiteralPath $s) { Remove-Item -LiteralPath $s -Force }; $d=Get-ChildItem -LiteralPath $w -Directory | Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'INSTALL_WINDOWS.bat') } | Select-Object -First 1; if (-not $d) { throw 'INSTALL_WINDOWS.bat is missing in the download' }; Rename-Item -LiteralPath $d.FullName -NewName 'scalefox'"
if errorlevel 1 (
  echo.
  echo Scalefox was not installed - see the message above. Check the internet connection and run this file again.
  if not defined SCALEFOX_NO_PAUSE pause
  exit /b 1
)
if defined PINNED goto install_pinned
call "%LOCALAPPDATA%\ScalefoxSetup\scalefox\INSTALL_WINDOWS.bat" %*
exit /b %ERRORLEVEL%
:install_pinned
call "%LOCALAPPDATA%\ScalefoxSetup\scalefox\INSTALL_WINDOWS.bat" %PINNED_ARGS%
exit /b %ERRORLEVEL%
