# Scalefox on Windows (Windows 10 / 11, x64 or ARM64)

https://github.com/coder-irwin/scalefox (branch `main` or `windows`, same code). `INSTALL_WINDOWS.bat` is a one-click installer that sets up its own private Python environment and dependencies automatically.

## Prerequisites

- **Windows 10 or 11** (64-bit x64 or ARM64)
- **Google Chrome**: installed by the setup itself when it is missing (Google's own installer, for your Windows user,
  no admin rights; Windows checks Google's signature first)
- **Internet connection** for the first install (downloads `uv` 0.11.26, private Python 3.12, and pinned packages from `requirements.lock`)
- **~2 GB free disk space**
- **No pre-installed Python needed** (if Python 3.9+ is missing, `bootstrap_windows.ps1` downloads `uv` with SHA-256 verification and installs a private Python 3.12 automatically)
- **No admin rights needed**

## Install (one time) - one click

1. In Chrome (or Edge) open **https://github.com/coder-irwin/scalefox/releases/latest/download/Scalefox-Setup.bat**
   - it downloads the one file `Scalefox-Setup.bat`. If the browser asks whether to keep it, choose **Keep**.
2. Double-click **`Scalefox-Setup.bat`** in **Downloads**.
   - If SmartScreen says *"Windows protected your PC"*: click **More info** > **Run anyway**.
3. Wait. It downloads the newest Scalefox, installs Google Chrome if it is missing, sets up a private Python, the
   start-at-login task and the desktop link (1-10 minutes the first time; `[1/13]` ... `[13/13]`; not stuck).
4. When it says **`Scalefox v1.0.x is installed and running: http://127.0.0.1:5077`**, the dashboard opens.
   Scalefox now starts by itself at every logon.

Port: Scalefox uses **5077**. If another program already uses 5077, the setup picks the next free port by itself,
saves it, and the desktop link opens that one (the window shows the address).

Other way (same result): download https://github.com/coder-irwin/scalefox/archive/refs/heads/windows.zip , right-click
> **Extract All**, then double-click **`INSTALL_WINDOWS.bat`** in the extracted folder.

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
