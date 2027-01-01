# Scalefox installer

This folder installs Scalefox on a Mac or a Windows PC, keeps it running, and starts it at every login.
The app runs only on the computer itself, at http://127.0.0.1:5077.

| File | What it is |
|---|---|
| `install_mac.command` | Mac: double-click to install, repair, or pass options |
| `install_windows.bat` | Windows: double-click to install, repair, or pass options |
| `install_linux.sh` | Linux (Ubuntu 24.04 tested): `bash install_linux.sh` to install, repair, or pass options |
| `bootstrap_windows.ps1` | Used by the `.bat` when the PC has no Python |
| `install.py` | The installer itself (`python install.py --help`) |
| `launcher.py` | Runs at login and keeps the app running |
| `tests/` | Installer tests (Python standard library only) |

## Before you start: set the public repo (one time, owner)

`install.py` installs from the public repo https://github.com/coder-irwin/scalefox (published releases only).

## Mac: one-time setup

1. Install Google Chrome if it is not already there (https://www.google.com/chrome/).
2. Download the Scalefox repo (or just this `installer` folder) and open the `installer` folder.
3. Double-click `install_mac.command`. The first time, macOS may block it: right-click it, choose **Open**,
   then **Open** again. (Or in Terminal: `bash install_mac.command`.)
4. A Terminal window prints each step. If macOS asks whether Terminal may access the Desktop, click
   **Allow** (that is for the desktop link).
5. When it says **Scalefox ... is installed and running**, your browser opens http://127.0.0.1:5077.
   The desktop now has a **Scalefox** link.

## Windows: one-time setup

1. Install Google Chrome if it is not already there (https://www.google.com/chrome/).
2. Download the Scalefox repo (or just this `installer` folder) and unzip it.
3. Double-click `install_windows.bat`. If Windows SmartScreen shows "Windows protected your PC", click
   **More info**, then **Run anyway**.
   - Works even without Python installed (`bootstrap_windows.ps1` downloads pinned `uv` with SHA-256 verification and a private Python 3.12).
   - If Windows Smart App Control blocks `uv`'s venv trampoline (`os error 4551`) or the unsigned `pythonw.exe` (exit `101`), the installer and updater automatically fall back to `python -m venv --without-pip` and `python.exe` (no security settings need changing).
   - For scripted/unattended runs, set `SCALEFOX_NO_PAUSE=1` to skip the final pause.
   - See `WINDOWS_SETUP.md` in the repo root for the full Windows guide and troubleshooting table.
4. A black window prints each step. When it says **Scalefox ... is installed and running**, the browser opens
   http://127.0.0.1:5077 and the desktop has a **Scalefox** link. Press a key to close the window.

## Linux: one-time setup

1. Install Google Chrome or Chromium.
2. Download the Scalefox repo and unzip it.
3. In a terminal: `bash installer/install_linux.sh` (do not use sudo).
4. When it says **Scalefox ... is installed and running**, open http://127.0.0.1:5077. Start at login uses a
   systemd user service (`scalefox.service`), or an autostart entry when systemd is not available.

You do not need admin rights on any system. Everything goes into your own user folders.

## What each step does

| # | Step | Details |
|---|---|---|
| 1 | Checking this computer | Detects the system (macOS / Windows) and the chip (Apple silicon, Intel, x64, ARM64). |
| 2 | Stopping Scalefox if it is running | Lets a re-run replace files safely. Your data is not touched. |
| 3 | Getting uv | Downloads `uv` 0.11.26, a single program that installs Python and packages. It checks the SHA-256 against the value written in the installer and refuses the download if it differs. Stored in `<install>/bin`. |
| 4 | Getting Python 3.12 | `uv python install 3.12` puts a private Python inside `<install>/python`. It does not change any Python already on the computer. |
| 5 | Getting the Scalefox code | Asks GitHub for the newest **published release** of the public repo (`/releases/latest`), the same rule the updater uses. Drafts, pre-releases and tags without a release (for example a tag whose release run failed) are never installed, and the tag must be a plain `vX.Y.Z`. `--tag vX.Y.Z` must also be a published release. The release's archive is downloaded into `<install>/releases/<tag>` (no git needed). A re-run keeps the installed version unless you pass `--latest`. |
| 6 | Creating the Python environments | Builds `<install>/venv-<tag>` with the exact versions in the release's `requirements.lock` (the updater builds one per release the same way). It also builds `<install>/launcher-venv`, a small standard-library-only environment that runs the launcher, so start at login keeps working when an update removes an old `venv-<tag>`. |
| 7 | Switching to the version | Points `current` at `releases/<tag>` (Mac: a link; Windows: `current.txt`). Writes `VERSION` and copies the release's `installer/launcher.py` and `updater/update.py` into `<install>` (refreshed on every repair or upgrade). |
| 8 | Data folder, admin key, settings | Creates the data folder with `db/ cards/ chrome-profiles/ logs/ backups/`, a random admin key `api_token` that only you can read (Mac 0600; Windows ACL set to your user only), and `settings.json`. `settings.json` holds the port as `"port"` (a number), which the launcher and the updater read. If the key and settings already exist, they are kept. |
| 9 | Checking Google Chrome | Looks for Chrome. If Chrome is missing, the installer prints a clear message with the download link. Chrome is needed to place orders. |
| 10 | Start at login | Mac: LaunchAgent `in.scalefox.user` (starts at login; restarted if the launcher crashes or is killed). Windows: scheduled task `Scalefox` (at logon and again every 5 minutes while signed in if it is not running, restart on failure, runs on battery too). Skip with `--no-autostart` (updates then restart `launcher.py` directly; see updater/README.md). |
| 11 | Desktop link | `Scalefox.webloc` (Mac) or `Scalefox.url` (Windows), opening http://127.0.0.1:5077. Skip with `--no-shortcut`. |
| 12 | Starting Scalefox | Starts the launcher and waits until `GET /health` answers. If port 5077 is already used by another program, the installer stops and says so. |
| 13 | Opening the browser | Opens http://127.0.0.1:5077. Skip with `--no-browser`. |

All steps are printed and appended to `<install>/installer.log`. That log also records the full output of
every command the installer runs.

## Folders

| | Mac | Windows |
|---|---|---|
| Code, Python, venv, launcher (`<install>`) | `~/Scalefox` | `%LOCALAPPDATA%\Scalefox` |
| Your data (never touched by updates or uninstall) | `~/ScalefoxData` | `%LOCALAPPDATA%\ScalefoxData` |

## What the launcher does

`launcher.py` runs at login. It:

- starts the app from `current` with waitress on 127.0.0.1:5077, using that release's `venv-<tag>` (or `venv/` if a release has none) and the data folder. It serves the dashboard from the release's prebuilt `frontend-dist/`; an older release without it falls back to `sale-fox-frontend-main/dist`, and `launcher.log` says which one is used;
- checks `/health` every 60 s. If the app crashes, it restarts it. If 3 checks in a row fail, it treats the app as hung and restarts it. Restarts wait 5 s, 10 s, 20 s ... up to 5 min, and the wait resets after 10 healthy minutes;
- keeps the computer from sleeping while it is plugged in (Mac: `caffeinate -s`; Windows: on AC power only). The screen can still turn off;
- writes `ScalefoxData/logs/launcher.log` (rotated at 1 MB, 5 kept) and `logs/app.log` (rotated at 10 MB);
- allows only one copy to run at a time;
- stops cleanly when you log out or when you run `launcher.py --stop`.

Useful commands (Mac paths; on Windows use `%LOCALAPPDATA%\Scalefox\launcher-venv\Scripts\python.exe` and
`%LOCALAPPDATA%\Scalefox\launcher.py`):

```
~/Scalefox/launcher-venv/bin/python ~/Scalefox/launcher.py --status   # running? healthy?
~/Scalefox/launcher-venv/bin/python ~/Scalefox/launcher.py --stop     # stop until next login
```

Windows: the scheduled task starts the launcher at sign-in and then tries again every 5 minutes while you are
signed in (it does nothing while Scalefox runs). So Scalefox comes back by itself within 5 minutes after it was
blocked at sign-in (Smart App Control, seen on 1 Jan 2027), crashed, or was stopped with `--stop`. To keep it
stopped on purpose: `schtasks /Change /TN Scalefox /DISABLE` (and `/ENABLE` to turn it back on). An update or a
repair writes `ScalefoxData\run\launcher.hold` while it has Scalefox stopped, so a retry never starts it half way;
a hold left by an update or repair that died is ignored. A missing task is registered again from
`scalefox-task.xml` the next time the launcher starts.

## Repair, update, uninstall

- **Repair:** run the installer again, the same way. It stops Scalefox, rebuilds anything missing or broken
  (Python environment, launcher, start at login, desktop link), keeps your data, admin key and settings,
  and starts Scalefox again. To repair from the installed copy:
  `python3 ~/Scalefox/install.py` (Windows: `py %LOCALAPPDATA%\Scalefox\install.py`).
- **Newest version:** the updater (`update.py`) is the normal way, because it checks first that no run is busy
  and backs up your data. `install.py --latest` also switches to the newest tag, but it does not do those checks.
- **Uninstall:** `python3 install.py --uninstall`. This removes the code, start at login and the desktop link.
  It keeps the data folder.
- **Uninstall and delete all data:** `python3 install.py --uninstall --delete-data`. You must type `DELETE`
  to confirm. This cannot be undone: it deletes accounts, cards, signed-in store profiles and order history.

## Options

```
python install.py --help
  --source PATH_OR_URL   install from a local folder or another git repo (testing)
  --tag vX.Y.Z           install this exact published release
  --latest               on a repair, move to the newest version
  --refetch              download the code again
  --uv PATH              use an existing uv instead of downloading the pinned one
  --port N               use another port (default 5077)
  --no-autostart / --no-shortcut / --no-browser
  --timeout SECONDS      how long to wait for the app to start (default 240)
  --uninstall [--delete-data]
```

## Running the tests (developers)

```
cd installer/tests
python3 -m unittest discover -v                          # about 2 minutes, no network
SCALEFOX_TEST_NETWORK=1 python3 -m unittest test_network_optin   # real uv + Python 3.12 + PyPI download
```

The tests never touch your real home folder or a real install. They use temporary folders outside the repo
(choose the location with `SCALEFOX_TEST_TMP`) and ports 5199 and up.
They install with `--no-autostart --no-browser`. They run launchctl, schtasks and icacls in dry-run mode only:
those commands are logged, never executed. The LaunchAgent plist and the Windows task XML are generated and
checked, but never loaded.
