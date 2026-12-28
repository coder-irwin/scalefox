# Releasing Scalefox

A release is a git tag `vX.Y.Z`. Installed apps only offer a version as "Update available" after GitHub has
proved that it installs, updates and rolls back on Windows and macOS. You run one command and push.

## The steps

1. **Fix** the problem on `main` (or merge the pull request). Commit.
2. **Test** on your machine if you like (the release command runs the tests anyway):
   ```
   python .github/workflows/support/run_tests.py backend
   ```
3. **Cut the release:**
   ```
   python scripts/release.py patch          # bug fixes:     1.4.2 -> 1.4.3
   python scripts/release.py minor          # new features:  1.4.2 -> 1.5.0
   python scripts/release.py major          # big changes:   1.4.2 -> 2.0.0
   ```
   Want to see what would happen first? Add `--dry-run`. Nothing is changed.
4. **Push the tag.** The command prints the exact line, for example:
   ```
   git push --atomic origin main v1.4.3
   ```
5. **GitHub proves it** (Actions tab -> "Release"; run time not measured yet - the first real run will show it):
   - all tests on Linux; smoke, installer and updater tests on macOS and Windows
   - on a fresh Windows machine and a fresh Mac: a real install, the app starts and answers `/health`
   - an update from the previous version with data present: data intact
   - three deliberately broken updates: each is refused or rolled back, the app keeps running, data intact
6. **Users see "Update available".** Only when every check passes is the GitHub Release created, and the
   in-app updater offers it. If anything fails, no release is created and nobody is offered the update.

## What `scripts/release.py` does

It stops at the first problem and leaves your files exactly as they were.

- Refuses if: there are uncommitted or untracked files, you are not on a branch, the tag already exists
  (here or on GitHub), or the new version is not higher than `VERSION`.
- Updates `requirements.lock` (the exact library versions users get) when it is missing or when
  `sale-fox-backend-main/requirements.txt` changed. To move to the newest library versions on purpose:
  `python scripts/release.py patch --refresh-lock`.
- Runs, in a clean Python 3.12 environment built from that lock: the secret scan, all backend tests, the
  installer and updater tests, and the frontend lint. Any failure = no release.
- Writes `VERSION`, rebuilds `frontend-dist/` (the ready-made dashboard, so user laptops need no Node), commits
  `Release vX.Y.Z` and creates the tag. **It never pushes.**

Undo before pushing: `git tag -d vX.Y.Z && git reset --hard HEAD~1`

Needs on your machine: git, Node.js 22 or newer with npm, and `uv` (https://docs.astral.sh/uv/).
Tests run with a temporary home folder, so they never touch your real `~/.sale-fox`, `~/Scalefox` or
`~/ScalefoxData`, and any browser they start is headless.

## If the Release workflow fails

- Open the failed run. The "Install / update / rollback gate" jobs have a summary table and a downloadable
  `release-gate-<os>` artifact with the installer, launcher, update and app logs.
- Fix the problem on `main`, then cut a **new** patch release (`python scripts/release.py patch`). Do not reuse
  or move a tag: installed apps may already have seen it.
- The failed tag stays on GitHub but no GitHub Release exists for it, so the updater does not offer it.
  (The updater must look at GitHub *Releases* - `releases/latest` - not at raw tags, for this to hold.)

## Everyday CI

Every push and pull request runs `.github/workflows/ci.yml`: secret scan, VERSION/lock check, frontend lint +
build + "committed `frontend-dist/` matches a fresh build", backend tests in 4 shards, the headless dashboard
E2E, and smoke + installer + updater tests on macOS and Windows.

If CI says `frontend-dist/` does not match: `python scripts/build_frontend_dist.py`, then commit `frontend-dist/`.

Smoke tests: a backend test module joins the macOS/Windows smoke set when it contains `mark.smoke` (the same
marker the updater's self-test uses) or a line `SMOKE = True`. Until one does, `test_app`, `test_security`,
`test_build_info` and `test_js_syntax` are used.

## Windows first (28 Dec 2026, owner)
Scalefox's users are on Windows. A release is published when the Windows and Linux checks pass: the CI matrix without
macOS (`ci`, Windows backend shards, Linux unit shards, smoke/installer/updater tests on Windows and Linux, dashboard
E2E, secret scan), the install / update / rollback gate on Windows and Linux, and the Windows E2E. The macOS jobs
(`ci-macos`, `install-gate-macos`) still run on every release and show their result, but are not in `publish`'s
`needs`: GitHub's hosted macOS runners are often unavailable ("not acquired by Runner"). A failing macOS job is
still read and fixed before the next release when it is a real failure.

