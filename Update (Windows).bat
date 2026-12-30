@echo off
rem Scalefox for Windows - UPDATE the installed Scalefox from this NEW unzipped folder. Double-click this file.
rem Your data (%LOCALAPPDATA%\ScalefoxData) is kept on every run. No admin rights needed.
rem Options go to windows\update.ps1: -WaitBusyMinutes 30 (wait for a running order), -NoBrowser.
rem Set SCALEFOX_NO_PAUSE=1 to skip the final "Press any key" (scripts).
setlocal
cd /d "%~dp0"
if not exist "%~dp0windows\update.ps1" goto not_extracted
set "PSModulePath="
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\update.ps1" %*
set "RC=%ERRORLEVEL%"
goto done
:not_extracted
echo.
echo This file was opened from inside the ZIP, or the folder is incomplete.
echo Right-click the downloaded ZIP, choose "Extract All...", open the extracted folder
echo and double-click "Update (Windows).bat" there.
set "RC=1"
:done
echo.
if not defined SCALEFOX_NO_PAUSE pause
exit /b %RC%
