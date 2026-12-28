# Scalefox on Windows (Windows 10 / 11, x64 or ARM64)

https://github.com/coder-irwin/scalefox (branch `main` or `windows`, same code). `INSTALL_WINDOWS.bat` is a one-click installer that sets up its own private Python environment and dependencies automatically.

## Prerequisites

- **Windows 10 or 11** (64-bit x64 or ARM64)
- **Google Chrome** installed: https://www.google.com/chrome/
- **Internet connection** for the first install (downloads `uv` 0.11.26, private Python 3.12, and pinned packages from `requirements.lock`)
- **~2 GB free disk space**
- **No pre-installed Python needed** (if Python 3.9+ is missing, `bootstrap_windows.ps1` downloads `uv` with SHA-256 verification and installs a private Python 3.12 automatically)
- **No admin rights needed**

## Install (one time)

1. Install Google Chrome if it is not already installed: https://www.google.com/chrome/
2. Get the code, either way:
   - **ZIP (no git needed):** download https://github.com/coder-irwin/scalefox/archive/refs/heads/windows.zip, right-click the ZIP > **Extract All**.
   - **git:** `git clone --branch windows https://github.com/coder-irwin/scalefox.git`
3. Open the extracted folder and double-click **`INSTALL_WINDOWS.bat`**.
   - If SmartScreen says *"Windows protected your PC"*: click **More info** > **Run anyway**.
   - The first install takes 3–10 minutes (`[1/13]` through `[13/13]`). Do not close the window while it runs.
4. Wait for **`Scalefox v1.0.x is installed and running: http://127.0.0.1:5077`**. Chrome opens the dashboard and your Desktop gets a **Scalefox** link. Scalefox now starts automatically at every logon.

Code and private Python go to `%LOCALAPPDATA%\Scalefox`; your data goes to `%LOCALAPPDATA%\ScalefoxData` (kept on repairs, updates, and uninstall).

## After installing (in the dashboard)

- **Account Setup:** sign in each store account (Amazon, Flipkart, JioMart, Croma, Reliance Digital). You type the mobile number and OTP in the browser window that opens.
- **Addresses & Cards:** add delivery addresses and payment cards.

## Windows security & Smart App Control

- Never turn off Windows Defender, SmartScreen, Smart App Control, or your firewall.
- If **Windows Smart App Control** blocks `uv`'s venv trampoline (`os error 4551`) or the unsigned `pythonw.exe` (task exit code `101`), **both the installer and the updater automatically fall back** to `python -m venv --without-pip` and `python.exe`.
  - When falling back to `python.exe`, the launcher hides its own console window at logon (it may flash for a moment).
- If third-party antivirus or Defender quarantines `uv.exe`, restore/allow it in **Windows Security > Protection history**, then re-run `INSTALL_WINDOWS.bat`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `port 5077 is used by another program` or `reserved by Windows` | Run `INSTALL_WINDOWS.bat --port 5080`, then use `http://127.0.0.1:5080`. |
| `Google Chrome was not found` | Install Chrome from https://www.google.com/chrome/ and re-run `INSTALL_WINDOWS.bat`. |
| Download error / timeout (`uv`, Python, packages) | Check internet / proxy / VPN and re-run `INSTALL_WINDOWS.bat` (safe to resume). |
| Not enough disk space | Free at least 2 GB and re-run `INSTALL_WINDOWS.bat`. |
| `/health` does not respond after install | Check the logs below, fix the reported error, then re-run `INSTALL_WINDOWS.bat`. |
| Side-by-side test install | Use custom `SCALEFOX_HOME`, `SCALEFOX_DATA_DIR`, `--port`, and `--no-autostart --no-shortcut --no-browser`. Existing scheduled tasks belonging to another install folder are left untouched. |

Logs to inspect:

```powershell
Get-Content "$env:LOCALAPPDATA\Scalefox\installer.log" -Tail 120
Get-Content "$env:LOCALAPPDATA\ScalefoxData\logs\launcher.log" -Tail 80
Get-Content "$env:LOCALAPPDATA\ScalefoxData\logs\app.log" -Tail 120
```

## Repair, update, remove

- **Repair / reinstall:** double-click `INSTALL_WINDOWS.bat` again (data, admin key, and settings are kept).
- **Update:** when a newer release is published on GitHub, the dashboard shows a one-click **Update** (backs up data and rolls back automatically if the new version fails to start).
- **Remove (keeps data):** `installer\install_windows.bat --uninstall`
- **Remove everything (irreversible):** `installer\install_windows.bat --uninstall --delete-data` (type `DELETE` to confirm).

## For scripts / AI agents (PowerShell)

```powershell
$env:SCALEFOX_NO_PAUSE = "1"          # skip the final "Press any key"
& "<repo folder>\INSTALL_WINDOWS.bat"
Invoke-RestMethod http://127.0.0.1:5077/health   # status: ok
schtasks /Query /TN Scalefox                     # start-at-login task exists
```

*(Other platforms: see `installer/README.md` for macOS and Linux instructions.)*
