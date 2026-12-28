# Scalefox on Windows (any Windows 10 / 11 laptop, x64 or ARM64)

Branch `windows` of https://github.com/coder-irwin/scalefox. Same app code as `main`, plus a one-click installer.

## Install (one time)

1. Install Google Chrome if it is not there: https://www.google.com/chrome/
2. Get the code, either way:
   - ZIP (no git needed): https://github.com/coder-irwin/scalefox/archive/refs/heads/windows.zip, then right-click the
     ZIP > **Extract All**.
   - or git: `git clone --branch windows https://github.com/coder-irwin/scalefox.git`
3. Open the folder and double-click **`INSTALL_WINDOWS.bat`**.
   If SmartScreen says "Windows protected your PC": **More info** > **Run anyway**.
4. Wait for **"Scalefox v1.0.0 is installed and running: http://127.0.0.1:5077"**. Chrome opens the dashboard and
   the desktop has a **Scalefox** link. Scalefox now starts by itself at every login.

No admin rights are needed. Code goes to `%LOCALAPPDATA%\Scalefox`, data to `%LOCALAPPDATA%\ScalefoxData`.

## After installing (in the dashboard)

- **Account Setup**: sign in each store account (Amazon, Flipkart, JioMart, Croma, Reliance Digital). You type
  the number and the OTP in the window that opens.
- Add delivery addresses and payment cards.

## Repair, update, remove

- Repair or reinstall: double-click `INSTALL_WINDOWS.bat` again (data is kept).
- Updates: when a newer version is published on GitHub, the dashboard shows a one-click **Update** (data is
  kept; it rolls back by itself if the new version does not start).
- Remove (keeps data): `installer\install_windows.bat --uninstall`
- Problems: send the last lines of `%LOCALAPPDATA%\Scalefox\installer.log`.

## For scripts / AI agents (PowerShell)

```powershell
$env:SCALEFOX_NO_PAUSE = "1"          # no "Press any key" at the end
& "<repo folder>\INSTALL_WINDOWS.bat"
Invoke-RestMethod http://127.0.0.1:5077/health   # status: ok
```
