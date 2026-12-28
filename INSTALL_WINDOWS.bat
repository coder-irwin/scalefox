@echo off
rem ============================================================================================================
rem  Scalefox for Windows - ONE CLICK INSTALL (or repair). Double-click this file.
rem  Installs the Scalefox app from THIS folder (a "git clone" of the repo or the unzipped GitHub ZIP), sets up
rem  start at login and a desktop link, and opens http://127.0.0.1:5077. No admin rights needed. Your data
rem  (%LOCALAPPDATA%\ScalefoxData) is kept on every re-run. Extra options go to installer\install.py
rem  (for example --port 5080). Set SCALEFOX_NO_PAUSE=1 to skip the final "Press any key" (scripts, AI agents).
rem ============================================================================================================
setlocal
set "SRC=%~dp0"
if "%SRC:~-1%"=="\" set "SRC=%SRC:~0,-1%"
if not exist "%SRC%\installer\install_windows.bat" (
  echo This folder has no installer\install_windows.bat. Download the whole Scalefox repo and try again.
  if not defined SCALEFOX_NO_PAUSE pause
  exit /b 1
)
set "TAG=v1.0.0"
if exist "%SRC%\VERSION" for /f "usebackq delims=" %%v in ("%SRC%\VERSION") do set "TAG=v%%v"

rem A "git clone" folder would make the installer pick the newest git TAG (older code). Copy this folder's code
rem (without .git) to a staging folder and install exactly that code, labelled with this folder's VERSION.
set "STAGE=%TEMP%\scalefox-source"
echo Preparing the Scalefox code (%TAG%) from:
echo   %SRC%
robocopy "%SRC%" "%STAGE%" /MIR /XD .git node_modules __pycache__ .venv venv /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (
  echo Could not copy the code to %STAGE%.
  if not defined SCALEFOX_NO_PAUSE pause
  exit /b 1
)

if defined SCALEFOX_NO_PAUSE (
  call "%SRC%\installer\install_windows.bat" --source "%STAGE%" --tag %TAG% %* < NUL
) else (
  call "%SRC%\installer\install_windows.bat" --source "%STAGE%" --tag %TAG% %*
)
exit /b %ERRORLEVEL%
