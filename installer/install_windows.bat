@echo off
rem Scalefox installer for Windows. Double-click this file.
rem Uses an installed Python 3.9+ if there is one; otherwise bootstrap_windows.ps1 downloads the pinned uv
rem (checksum verified) and runs the installer with a private Python 3.12. Extra arguments go to install.py.
setlocal
set "HERE=%~dp0"
rem UTF-8 for Python text I/O (non-ASCII user names in paths and uv output)
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYCMD="

py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1
if not errorlevel 1 set "PYCMD=py -3"
if defined PYCMD goto run_python

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1
if not errorlevel 1 set "PYCMD=python"
if defined PYCMD goto run_python

echo No usable Python found; downloading uv to run the installer.
powershell -NoProfile -ExecutionPolicy Bypass -File "%HERE%bootstrap_windows.ps1" %*
set "RC=%ERRORLEVEL%"
goto done

:run_python
echo Using %PYCMD% to run the installer.
%PYCMD% "%HERE%install.py" %*
set "RC=%ERRORLEVEL%"

:done
echo.
if not defined SCALEFOX_NO_PAUSE pause
exit /b %RC%
