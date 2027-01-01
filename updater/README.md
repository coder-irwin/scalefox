# Scalefox updater: what the Update button does

## In plain words

When you press **Update**, Scalefox does these steps in order. If any step goes wrong, it puts everything back the
way it was and tells you exactly which step failed and why.

1. **Checks for a new version.** It asks the Scalefox page on GitHub for the newest *published* release (for
   example `v1.4.0`) and compares it with the version you are running. Only releases that passed all checks and
   were published are offered: a version number without a published release, a draft, or a test (pre-)release is
   never offered. If you already have the newest one, it stops here.
2. **Makes sure nothing is running.** It asks the app about every store (Amazon, Flipkart, Croma, JioMart,
   Reliance Digital, Apple, Samsung, vivo, OPPO, Mi). If any order or bulk purchase is running, waiting for an OTP,
   waiting for a bank or UPI payment, paused or starting, **the update does not start**. You see which store is busy.
   Finish or stop that run and press Update again.
3. **Backs up your data.** It copies your database, accounts, cards, settings and other files into
   `ScalefoxData/backups/<date-time>/`. It then checks every file in the copy (count, size and fingerprint).
   Your Chrome store profiles are not copied because they are large and an update never touches them. Their names
   are written down in the backup. The `run/` folder (which program is running right now) and half-written
   `*.tmp` files are left out too, so going back never brings back an out-of-date "running" record. The last 5 backups are kept and older ones are removed.
4. **Downloads the new version** into its own folder next to the current one. Your running app is not touched.
5. **Installs what the new version needs** into a fresh, separate Python environment. The current one stays as
   it is. It uses the same Python the installer put inside the Scalefox folder, and keeps its download cache
   there too. Nothing is added elsewhere on the computer, and uninstalling removes all of it.
6. **Test-runs the new version.** It starts the new version on a spare port, using a throwaway copy of your data
   (card details are left out), and checks that it answers. Your real data is not used for this test.
7. **Checks again that nothing started** while steps 3 to 6 ran.
8. **Switches over.** It stops the app, points Scalefox at the new version and starts it again.
9. **Confirms the app is healthy.** The new version must answer within 90 seconds.

**If something fails before step 8:** nothing was switched and your data was never touched. The app keeps
running the old version and you see the reason.

**If something fails at step 8 or 9:** Scalefox stops the new version, switches back to the old one and puts
your data back from the backup made in step 3. Then it starts the old version again. Any files the new version
changed or added are not deleted. They are moved into that backup folder (`replaced-<time>/`) so nothing is lost.

**Only one update at a time.** If an update (or a rollback) is already running, a second press is refused.

**Going back by hand (rollback):** the last 2 versions stay on the computer. *Roll back* switches back to the
previous version. It refuses while a run is busy, like Update does. Rollback changes only the program and leaves
your data as it is, because new versions only ever add to the data and never remove anything.

Everything is written to `ScalefoxData/logs/update.log`. Phone numbers, emails and long card-like numbers are
masked, and the local admin key is never written.

## Where things are

| | macOS | Windows |
|---|---|---|
| program (install folder) | `~/Scalefox` | `%LOCALAPPDATA%\Scalefox` |
| your data | `~/ScalefoxData` | `%LOCALAPPDATA%\ScalefoxData` |
| version now running | `~/Scalefox/current` (link) and `VERSION` | `current.txt` and `VERSION` |
| each version | `releases/<tag>/` + `venv-<tag>/` | same |
| update progress (for the app to show) | `update_status.json` | same |
| update log | `ScalefoxData/logs/update.log` | same |

The updater writes to the data folder only in `backups/` and `logs/` (and the launcher's own `run/` folder only
through `launcher.py --stop` when there is no autostart, and `run/launcher.hold` on Windows while it has Scalefox
stopped, so the task's 5-minute retry waits; see installer/README.md). The one exception is putting a backup
back after a failed update, and then it writes only files that the backup holds.

## For developers

```
python update.py --check                  # newer release?            exit 0 (4 = could not check)
python update.py --apply [--tag v1.2.3]   # update                    exit 0 ok, 1 failed+recovered, 2 refused,
python update.py --rollback               # previous version          3 failed and recovery incomplete
python update.py --status [--json]
python update.py --apply --port 5080          # live app port, if not the usual one
python update.py --check --repo /path/to/local/git/repo   # offline mirror / tests
```

API for the in-app button (`import update`):

- `check_for_update()` returns `{current, latest, update_available, ...}`.
- `spawn_detached_update()` starts `update.py --apply` in its own process group. **The button must use this**,
  because the update stops and restarts the app and an update running inside the app's process would be killed
  with it. Then poll `read_status()` (`update_status.json`: `state`, `step`, `percent`, `message`, `result`).
- `apply_update(progress_cb)` / `rollback()` run in the calling process (CLI, tests). `progress_cb(step, percent,
  message)`.

Settings: `REPO` at the top of `update.py` is the public repo (`coder-irwin/scalefox`).
Releases: the newest comes from `GET /repos/{REPO}/releases/latest` (drafts and pre-releases ignored, tag must be
plain `vX.Y.Z`); `--tag` must name a published release (`/releases/tags/<tag>`); `--allow-prerelease` also
considers pre-releases (never drafts). Code is the tag's tarball. Bare tags are never read. With `--repo <path>`
(local git repo) every `vX.Y.Z` tag counts as published.
Env overrides `SCALEFOX_HOME`, `SCALEFOX_DATA_DIR`, `SCALEFOX_PORT`, `SCALEFOX_UV` (path to uv),
`SCALEFOX_SELFTEST_PORT` (self-test port, see below).
Live port: `--port`, else `SCALEFOX_PORT`, else `"port"` in `ScalefoxData/settings.json` (saved by the installer),
else 5077. This is the same as the launcher's rule, plus `--port` in front.

What the launcher (built separately) is expected to do for this to work:

- Run the app from `current` (macOS) or `releases/<current.txt>` (Windows) with `venv-<tag>`'s python
  (falling back to `venv/` from the installer).
- Run under LaunchAgent `in.scalefox.user` / scheduled task `Scalefox`. The updater stops it with
  `launchctl bootout` / `schtasks /End` and starts it with `launchctl bootstrap` (or `kickstart -k`) /
  `schtasks /Run`.
- **Without autostart** (installed with `--no-autostart`, or start-at-login could not be registered) the launcher
  is restarted directly. "Autostart installed" means: macOS, the LaunchAgent plist exists (`SCALEFOX_LAUNCHAGENTS_DIR`
  honoured like the installer) and `launchctl print gui/<uid>/in.scalefox.user` succeeds (read-only); Windows,
  `install-state.json` does not record `"autostart": null` and `schtasks /Query /TN Scalefox` finds the task.
  Otherwise stop = `launcher-venv/bin/python launcher.py --stop` (Windows `Scripts\python.exe`); a non-zero exit
  (something still running) stops the update before anything is switched. Start = `launcher-venv` python
  (Windows `pythonw.exe`) running `launcher.py` detached (own session / process group), with `SCALEFOX_HOME`,
  `SCALEFOX_DATA_DIR` and `SCALEFOX_PORT` set. Health check, recovery and rollback are the same as with autostart.
  The method is chosen when the update first needs to stop the app (`--check`/`--status` never query launchd) and
  written to `update.log`.
- Recommended: `/health` returns `"version": "<tag>"`. The updater then also checks that the right version
  answers. Without it, the updater relies on stopping the old app before starting the new one.

uv (new `venv-<tag>`): every uv call gets exactly the installer's environment (`uv_env`, same function and
name list `UV_ENV_NAMES` as `installer/launcher.py`, a test compares them): `UV_PYTHON_INSTALL_DIR=<install>/python`,
`UV_CACHE_DIR=<install>/cache/uv`, `UV_MANAGED_PYTHON=1`, `UV_NO_CONFIG=1`, `UV_NO_PROGRESS=1`, and every inherited
`UV_*` variable dropped. The interpreter is `uv python find --managed-python 3.12` (installed into
`<install>/python` first if missing); one that resolves outside the install folder stops the update. uv itself is
`SCALEFOX_UV`, else `<install>/bin/uv` (from the installer), else uv on PATH (logged as a warning).

Self-test details: `import app` in the release's app folder (first found of `./`, `backend/`,
`sale-fox-backend-main/`, the same list as `installer/launcher.py`),
then the smoke tests, chosen the same way as CI (`run_tests.py`). These are top-level `test_*.py` modules that
contain `mark.smoke` or a line `SMOKE = True`. They run whole with `python -m unittest`, with HOME pointed into
the sandbox, and any failure stops the update. Finally the
app's WSGI object is served on a spare port (waitress, else wsgiref) and `GET /health` must return 200. Spare
port: the first free one from `<live port> + 100` upwards (downwards from `<live port> - 100` past 65535), up to
300 allowed ports tried; never the live port, never below 1024, never in 9400-9899 or 12001-14600 (the Chrome
DevTools ranges the app's store windows use). To pin it, set `SCALEFOX_SELFTEST_PORT` (used only when it is
1024-65535, not the live port, outside those two ranges and free; otherwise it is ignored with a line in
`update.log` and the rule above picks the port). The
`__main__` block of `app.py` is not run, so schedulers and browsers do not start during the test.

Tests: `cd updater && python -m unittest discover -s tests -v`. They use temp folders outside the repo (`<project>/.scalefox-test-tmp/updater`, or `SCALEFOX_TEST_TMP`), test
ports 5600-7600, a local git repo with stub releases, a fake launcher and a fake installer (plus one real-uv
test, run offline).
