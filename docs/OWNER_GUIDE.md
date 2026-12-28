# Scalefox owner guide

## 1. One-time setup on a user's laptop

Before the first install for anyone: set the public repo in `installer/install.py` (`REPO_URL`,
`GITHUB_REPO`) and `updater/update.py` (`REPO`). `scripts/release.py` refuses to cut a release while an
`OWNER/...` placeholder is left. Until the repo is set, an install only works with `--source <folder or git repo>`.

Full details: [installer/README.md](../installer/README.md).

### Mac

1. Install Google Chrome (https://www.google.com/chrome/).
2. Copy the `installer` folder to the laptop (or download the repo) and open it.
3. Double-click `install_mac.command`. If macOS blocks it: right-click, **Open**, **Open**.
4. Allow Terminal to access the Desktop if asked (desktop shortcut).
5. Wait for **Scalefox ... is installed and running**. The browser opens http://127.0.0.1:5077.
6. Check: the desktop has a **Scalefox** link, and the dashboard loads.
7. Check that the updater was copied: `~/Scalefox/update.py` exists. If it does not, the installer printed a
   warning and the in-app **Update** button cannot work.
8. Check status:
   `~/Scalefox/launcher-venv/bin/python ~/Scalefox/launcher.py --status`
9. Sit with the user for the first store sign-ins. On a new data folder the guided setup (**Set up Scalefox**)
   opens by itself (USER_GUIDE section 5). The user types their own passwords and OTPs.

### Windows

1. Install Google Chrome.
2. Copy the `installer` folder to the laptop and unzip it.
3. Double-click `install_windows.bat`. On "Windows protected your PC": **More info**, **Run anyway**.
4. Wait for **Scalefox ... is installed and running**. The browser opens http://127.0.0.1:5077.
5. Check: the desktop has a **Scalefox** link, and the dashboard loads.
6. Check that `%LOCALAPPDATA%\Scalefox\update.py` exists.
7. Check status:
   `%LOCALAPPDATA%\Scalefox\launcher-venv\Scripts\python.exe %LOCALAPPDATA%\Scalefox\launcher.py --status`
8. Sit with the user for the first store sign-ins.

### Linux

Desktop Linux with a graphical session (store windows are real Chrome windows), x86_64 or arm64, glibc-based (for
example Ubuntu 22.04 or newer; other distributions untested). Folders are the Mac ones: code `~/Scalefox`, data `~/ScalefoxData`.

1. Install Google Chrome (.deb / .rpm from https://www.google.com/chrome/) or the distribution's Chromium. The
   installer looks for `google-chrome`, `google-chrome-stable`, `chromium`, `chromium-browser` (on PATH, then
   `/usr/bin`, `/opt/google/chrome`, `/snap/bin`) and only warns, with the link, when none is found.
2. Copy the `installer` folder to the laptop, open a terminal there and run `sh install_linux.sh` as the user
   (never with sudo; the script refuses root). It uses python3 >= 3.9 if present, else downloads the pinned uv
   (0.11.26, glibc build, SHA-256 checked) and a private Python 3.12.
3. Wait for **Scalefox ... is installed and running**. The browser opens http://127.0.0.1:5077.
4. Check start at login: `systemctl --user status scalefox.service` shows **active (running)** and **enabled**.
   The unit is `~/.config/systemd/user/scalefox.service`: `Restart=on-failure` (a clean `launcher.py --stop`
   stays stopped until the next login), `KillMode=process` (a stop signals only the launcher, which stops the app;
   the app's Chrome windows and an in-app update survive), `WantedBy=default.target`. Without a systemd user
   manager the installer writes `~/.config/autostart/scalefox.desktop` instead and starts the launcher itself.
5. Check the link: **Scalefox** in the app menu (`~/.local/share/applications/scalefox.desktop`, opens
   http://127.0.0.1:5077 with `xdg-open`).
6. Check that `~/Scalefox/update.py` exists and run
   `~/Scalefox/launcher-venv/bin/python ~/Scalefox/launcher.py --status`.
7. Sit with the user for the first store sign-ins.

Linux notes:
- User services run while the user is logged in. A machine that must run Scalefox with nobody logged in needs
  `loginctl enable-linger <user>` (not done by the installer; store windows still need a desktop session).
- At login the service may start before the desktop has published `DISPLAY` / `WAYLAND_DISPLAY`; the launcher
  waits up to 20 s and copies them from the user manager before it starts the app.
- Keep-awake: while on mains power the launcher holds a `systemd-inhibit --what=sleep:idle` lock (released on
  battery). If logind / polkit refuses it, the launcher logs that once and runs on.
- Updates restart the app with `systemctl --user stop` / `start scalefox.service`, then the usual health check and
  automatic rollback; if systemctl cannot start it, the updater starts `launcher.py` directly.

No admin rights are needed on any system. The installer uses the laptop's Python 3.9+ if there is one,
otherwise it downloads the pinned `uv` (checksum checked) and a private Python 3.12. It does not change any
Python already on the laptop.

### Useful installer options

- Repair: run the installer again the same way. Data, admin key and settings are kept. A repair also copies a
  fresh `launcher.py` and `update.py` from the installed release into the install folder.
- `--tag vX.Y.Z` install an exact version. `--latest` on a repair moves to the newest version (skips the
  updater's busy check and backup; prefer the updater).
- `--port N` another port. It is saved in `settings.json` (`"port"`); the launcher and the updater both read it.
  The desktop link and the browser opened by the installer use the saved port, but the user guide tells users to
  type http://127.0.0.1:5077, so use another port only when 5077 is taken.
- `--no-autostart` no start at login. Updates still work (see section 6).
- `--uninstall` keeps the data folder. `--uninstall --delete-data` asks the user to type `DELETE`.

## 2. How releases reach users

See [RELEASING.md](RELEASING.md). In short:

1. Fix on `main`, commit.
2. `python scripts/release.py patch` (or `minor`, `major`). It runs every test and never pushes.
3. Push the printed tag line.
4. GitHub proves install, update and rollback on fresh Windows and macOS machines. Only then is the GitHub
   Release created.
5. Installed apps offer only published GitHub Releases (plain `vX.Y.Z` tags; drafts and pre-releases are never
   offered). The dashboard shows **Update available vX.Y.Z** and an **Update** button at the bottom of the left
   menu. The user presses it.

How the in-app update works:

- The app never updates itself. The button starts the installed updater (`<install>/update.py --apply`) in its own
  process, so the app restart cannot stop it half way.
- The button is greyed out while any store is busy: a run, a payment or OTP wait, a bulk job, a sign-in window or a
  keep-signed-in check. The server refuses too ("Finish or stop the running store work first ... Nothing was
  changed."), and the updater checks again before it switches.
- The updater backs up the data folder, tests the new version on a spare port with a throwaway copy of the data
  (cards are never copied into it), switches, restarts and checks `/health`. On any failure after the switch it
  goes back to the old version and restores the backup.
- The result is one short line: "Updated to vX", "Update to vX failed - your data was kept", "Rolled back to
  vX" or "Update not started: ...". The updater's full reason is folded under **Details** (home folder shown as
  `~`) and is in `logs/update.log`.
- The check for a new release is cached for 10 minutes (GitHub allows 60 unauthenticated requests an hour).

To update a laptop by hand:
`~/Scalefox/launcher-venv/bin/python ~/Scalefox/update.py --apply`
(Windows: `%LOCALAPPDATA%\Scalefox\launcher-venv\Scripts\python.exe %LOCALAPPDATA%\Scalefox\update.py --apply`).

Never reuse or move a tag. If a release fails, cut a new patch release.

## 3. Reading a user's log bundle

The user presses **Send logs to developer** at the bottom of the left menu (USER_GUIDE section 10). Only the admin
(the laptop's own user) sees the button.

Where the zip goes:

- Default: copied to the user's `Downloads` folder (else `Desktop`, else the home folder). The user sends it to you
  by email or chat. `SCALEFOX_LOGS_SAVE_DIR` overrides the folder.
- Upload: only when `settings.json` has `"log_destination"` set to an `https://` URL (or
  `{"url": "https://...", "token": "..."}`). If the upload fails, the zip is still saved locally.
- A copy of the newest 3 zips stays in the data folder under `logs/bundles/`.
- File name: `scalefox-logs-<date>-<time>-<4 characters>.zip`.

What is in the zip:

| File | What it shows |
|---|---|
| `system.json` | App version, OS, machine, Python, Chrome version, data folder, chosen days |
| `settings.json` | The data folder's `settings.json` with every secret key removed |
| `activity/` | `logs/activity/YYYY-MM-DD.jsonl` for the chosen days: runs, setup actions, errors |
| `journal/` | `logs/journal/<day>/*.jsonl`: checkout run records |
| `logs/` | `update.log`, `update-run.log`, `launcher.log` (with rotated copies), the last 2 MB of `app.log` and the launchd logs, the last 2 MB of the install folder's `installer.log` |
| `screenshots/` | Failure screenshots of the chosen days (only if the user left the box ticked) |
| `MANIFEST.json` | Every packed file, its size, what was skipped and how many lines the second clean-up changed |

Limits: 1 to 30 days (default 7). A text file is cut to its last 8 MB. Screenshots: at most 60, 20 MB in total.
The whole bundle stops at 80 MB; the rest is listed as skipped in `MANIFEST.json`.

What is cleaned: every text file is cleaned again while it is packed, even lines written by the launcher or the
updater.

- Removed: passwords, OTPs, full card numbers (last 4 kept), CVV, UPI and ATM PINs, tokens, cookies and
  Authorization headers.
- Masked: phone numbers (`98******10`), emails (`na***@example.com`), street lines (`[street hidden]`, the 6-digit
  PIN code is kept), receiver and contact names (initials only), the user's home folder (shown as `~`).
- Not cleaned: screenshots are images. They can show a store page as it was, for example an address.

Other files on the user's laptop (data folder, see section 4):

| File | What it shows |
|---|---|
| `logs/launcher.log` | App starts, crashes, restarts, health checks |
| `logs/app.log` | App output |
| `logs/update.log` | Every update and rollback step (phones, emails, card-like numbers masked) |
| `logs/update-run.log` | Output of an update started from the dashboard |
| `<install>/installer.log` | Every install step and the full output of each command |
| `<install>/update_status.json` | State of the last or running update |

## 4. Safety rules

### Code folder vs data folder

| | Mac / Linux | Windows | Contents |
|---|---|---|---|
| Install (code) | `~/Scalefox` | `%LOCALAPPDATA%\Scalefox` | `releases/<tag>/`, `current`, `venv-<tag>/`, `launcher-venv/`, `launcher.py`, `install.py`, `update.py`, `VERSION`, `installer.log`, `update_status.json` |
| Data | `~/ScalefoxData` | `%LOCALAPPDATA%\ScalefoxData` | `db/`, `accounts.json`, `cards/`, `chrome-profiles/`, `logs/`, `backups/`, `api_token`, `settings.json` |

- Updates replace only the code folder. They write to the data folder only in `backups/` and `logs/`, except
  when putting a backup back after a failed update.
- Uninstall keeps the data folder unless the user types `DELETE`.
- The cards file (`cards/cards.local.json`) holds each card's number, expiry, name and CVV (owner decision,
  27 Dec 2026), so the app fills in the whole card at the payment step and the person types only the bank OTP.
  Since 28 Dec 2026 it is ENCRYPTED at rest (`card_vault.py` / `secret_store.py`): only the label, last 4 digits and
  network are readable in the file; the card itself is a token `dpapi:v1:...` (Windows DPAPI, this Windows user on
  this computer), `keychain:v1:...` (macOS: key in the login Keychain) or `keyfile:v1:...` (Linux: key in
  `~/.config/scalefox/secret.key`, outside the data folder). An older plain file and its plain backups are encrypted
  the first time the new version reads them (app start). The file is written atomically and restricted to the
  user's account (mode 0600 on macOS / Linux; Windows ACL for the user only). Its backups (`cards.local.json.bak-*`)
  are encrypted and restricted the same way, and only the newest 5 are kept. A CVV is checked when saved (3 digits;
  4 on Amex). The dashboard and APIs only say `cvv_saved`. Logs and the Send-logs bundle mask it, the bundle never
  packs the cards file, and bulk jobs in the database never store it.
- Store sign-in passwords (optional, Account Setup -> Store password) are saved encrypted the same way in
  `accounts/store_passwords.json` (0600 / Windows ACL), keyed by store + profile number, for a later sign-in filler.
  APIs say only saved yes / no (`GET /api/setup/passwords`, `PUT` / `DELETE /api/setup/passwords/<store>/<profile>`);
  a saved password is masked wherever it appears in a log line, a journal or the Send-logs bundle. Removing a
  profile removes its saved password. OTPs are never stored.
- Backups and other computers: the updater's data backup copies the encrypted files as they are, so a restore for
  the same user on the same computer works. A data folder restored on another computer or for another Windows user
  (or after deleting the macOS Keychain item "Scalefox data key" / the Linux key file) cannot decrypt the cards or
  passwords: the app keeps running and says "re-enter the card / password". Updater backups made BEFORE the first
  run of this version still hold the old plain cards file (the roll-back copy for the previous version); they age out
  after 5 more updates, or delete `<data>/backups/<stamp>/` by hand once the new version works.

### settings.json keys the app uses

| Key | Default | Meaning |
|---|---|---|
| `port` | `5077` | Live app port (installer, launcher, updater) |
| `setup_wizard` | not started | Guided setup progress (status, step, stores, skipped, completed) |
| `show_advanced_setup` | off for one local user | Owner / multi-user sections of Account Setup ("Show advanced options") |
| `light_mode` | on when installed, off in a developer run | Light mode switch |
| `max_chrome_windows` | `4` (1-10) | Store Chrome windows at once while light mode is on |
| `live_view_interval_s` | `2.0` (0.5-10) | Seconds between live-view pictures while light mode is on |
| `idle_close_minutes` | `10` (0-240, 0 = never) | Close a store window nobody used for this long, while light mode is on |
| `store_health` | off when installed, on in a developer run | Background store check ("Check stores every 6 hours") |
| `approve_each_order` | on when installed, off in a developer run | Every order (single and bulk, every store, Cash on Delivery too) stops at the store's final step and waits for Approve; the order window opens with "Approve each order myself" ticked. Unticking it in the order window applies to that window's runs only (then COD is placed directly and UPI / card / net banking go straight to payment). `false` = the order window starts unticked (the user's last choice is remembered). Sidebar: "Approve each order myself (default)" (admin) |
| `log_destination` | not set | Upload URL for log bundles (https only) |

The three light-mode numbers have no screen in the app. Change them in `settings.json` or with
`PUT /api/settings/light-mode` (admin; the same call takes `light_mode`, `store_health` and `approve_each_order`).
Whatever `approve_each_order` says, an order still waits for a person when the total cannot be read or is far above
the searched price, and stops without ordering on a wrong quantity or delivery address. A test run (Test only) and the
product page's GST check never place an order.

### Never publish data

1. Never commit, upload or attach anything from a data folder: `accounts.json`, `cards/`, `db/`,
   `chrome-profiles/`, `api_token`, `settings.json`, `backups/`.
2. Never copy one laptop's data folder to another laptop or into the repo.
3. Run the secret scan before every commit: `python scripts/scan_secrets.py --strict`. The release command and CI
   run it too.
4. Keep the personal-data scan inputs (`denylist.txt`, `scrub*.py` in the private analysis folder) out of the
   public repo.
5. `api_token` is the local admin key. Do not paste it into chats or tickets.
6. Log bundles from users can still hold order details and, in screenshots, addresses. Store them privately and
   delete them when done.

## 5. Support checklist

When a user reports a problem:

1. Which laptop (Mac/Windows) and which version? (Bottom of the left menu, or `VERSION` in the install folder.)
2. Does http://127.0.0.1:5077 open? If not: run `launcher.py --status` (section 1).
3. Was the laptop asleep or on battery when it happened?
4. Which store, which profile, which step? Was the profile still signed in (Account Setup)?
5. Was an update running? Check `update_status.json` and `logs/update.log`.
6. Get the log bundle (**Send logs to developer**, section 3) or the log files listed there.
7. Try a repair: run the installer again. It keeps data.
8. If a store changed its pages, fix on `main` and cut a patch release.
9. Note the fix and tell the user when the update is out.

## 6. Known limits

- One checkout per store at a time per laptop.
- The laptop must be awake. It is kept awake only while plugged in.
- Windows parts (installer, launcher, updater and the app's Windows port) must be verified on a real Windows
  laptop before the first release. Until then they are tested only on GitHub runners or not at all.
- Linux (28 Dec 2026): installer, autostart, launcher and updater are tested with fakes on every OS and end to end
  on a Linux host with systemctl in dry-run. A real systemd user session (login autostart, `systemctl --user`
  restarts during an update, keep-awake, store windows under Wayland/X11) has not been run on a real Linux laptop
  yet.
- An install made with `--no-autostart` is updated in place too: with no autostart registered, the updater stops the launcher (`launcher.py --stop`) and starts it again directly, with the same health check and automatic rollback.
- With light mode on, a run that needs a fifth store window waits (up to 30 minutes) for a busy one to finish.
  There is no screen for the window limit: to allow more, raise `max_chrome_windows` in `settings.json` (the
  timeout message says so). A search that has to open its own Chrome (the Reliance and Samsung browser fallbacks)
  counts against the same limit: it waits up to 90 seconds for a free window, never closes another one, and then
  goes on without its browser step. With light mode on, the Reliance window such a search opened is closed again
  afterwards unless a Reliance order is using it.
- Store health is off by default on an installed laptop. When the user ticks **Check stores every 6 hours**, the
  first check runs one full interval later. `STORE_HEALTH_INTERVAL_HOURS=0` turns it off everywhere and hides the
  checkbox.
- Ordering is on for all five marketplaces (Amazon, Flipkart, JioMart, Croma, Reliance Digital). To switch one
  store's ordering off on a laptop, set `AUTOMATION_CHECKOUT_DISABLED` in the app's environment to a comma-separated
  list of store keys (for example `croma`). Buy and bulk Buy on that store are then refused with "checkout is switched
  off" before anything starts; search and price comparison keep working.

## 7. Troubleshooting

### Chrome DevTools ports

Each data folder gets its own block of Chrome DevTools ports, derived from the data folder path: a base between
15000 and 20900 (steps of 100), and the block runs up to base + 4800. So two installs, or a test copy next to a live
app, do not share ports. The app only attaches to a Chrome it started on its own profile folder. If another program
or another Chrome holds the port, the app does not attach to it and uses a free port instead (it logs that).

- To force the old fixed ports, or any base: set `AUTOMATION_DEVTOOLS_BASE_PORT` (for example `9400`) in the app's
  environment.
- A test copy on a laptop that already runs Scalefox: give it its own `SALEFOX_DATA_DIR` and turn the background
  jobs off (README, "Background jobs and Chrome ports").

### The Update button does not appear

1. Check that `<install>/update.py` exists. If not, run a repair (the installer copies it from the release).
2. A developer checkout (no `SCALEFOX_HOME`) never offers updates; it says "updates come from git".
3. "Could not check for updates" on hover of the version line: no network, or the repo placeholder is not set.

### An update did not start

The panel says "The update did not start (nothing was changed)" when no result appears within 90 seconds. Read
`logs/update-run.log` in the data folder.
