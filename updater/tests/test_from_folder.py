"""30 Dec 2026: offline update from an unzipped release folder ('Update (Windows).bat' / 'Update (Mac).command' run
`update.py --apply --from-folder <new folder>`) and --wait-busy (the update waits for a running order instead of
refusing at once). Everything after the fetch is the normal update, so these tests check the source and the wait."""
from __future__ import annotations

import io
import subprocess
import sys
import tarfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import REPO_DIR, UPDATER_DIR, UpdaterTestCase, snapshot, update  # noqa: E402
from helpers import setUpModule, tearDownModule  # noqa: F401,E402  (unittest module hooks)


def unpack_tag(tag: str, dest: Path, version_text: str | None = None) -> Path:
    """The release as a user has it after unzipping: the tag's files in one folder, VERSION inside."""
    body = subprocess.run(["git", "-C", str(REPO_DIR), "archive", "--format=tar", f"refs/tags/{tag}"],
                          capture_output=True, check=True).stdout
    dest.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(body)) as tf:
        for m in tf.getmembers():
            if m.isfile():
                target = dest / m.name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tf.extractfile(m).read())
    (dest / "VERSION").write_text((version_text if version_text is not None else tag.lstrip("v")) + "\n")
    return dest


class FolderSourceTests(UpdaterTestCase):
    def folder(self, tag="v1.1.0", **kw) -> Path:
        dest = self.tmp / f"Downloads with space/scalefox-{tag}-{len(kw)}{kw.get('version_text', '')}"
        return dest if dest.is_dir() else unpack_tag(tag, dest, **kw)

    def test_offers_exactly_its_own_version(self):
        src = update.LocalFolderSource(self.folder())
        self.assertEqual(src.latest(), "v1.1.0")
        self.assertTrue(src.is_published("v1.1.0"))
        self.assertFalse(src.is_published("v1.0.1"))
        self.assertIn("Downloads with space", src.describe())

    def test_version_file_with_v_prefix_and_prerelease(self):
        self.assertEqual(update.LocalFolderSource(self.folder(version_text="v1.1.0")).latest(), "v1.1.0")
        pre = update.LocalFolderSource(self.folder("v1.0.1", version_text="1.2.0-rc1"))
        self.assertIsNone(pre.latest())
        self.assertEqual(pre.latest(allow_prerelease=True), "v1.2.0-rc1")

    def test_not_a_release_folder_is_refused_clearly(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        for folder, words in ((self.tmp / "missing", "not a folder"), (empty, "no VERSION file")):
            with self.subTest(folder=folder.name), self.assertRaises(update.UpdateError) as cm:
                update.LocalFolderSource(folder)
            self.assertIn(words, cm.exception.reason)
        (empty / "VERSION").write_text("banana\n")
        with self.assertRaises(update.UpdateError) as cm:
            update.LocalFolderSource(empty)
        self.assertIn("not a version", cm.exception.reason)
        (empty / "VERSION").write_text("1.2.3\n")
        with self.assertRaises(update.UpdateError) as cm:
            update.LocalFolderSource(empty)
        self.assertIn("no app.py", cm.exception.reason)

    def test_fetch_copies_program_files_only(self):
        folder = self.folder()
        junk = {".git/config": "x", "backend/__pycache__/app.cpython-312.pyc": "x", "node_modules/a/i.js": "x",
                ".local-data/accounts.json": "{}", "logs/app.log": "x", "backend/old.pyc": "x", "scratch.tmp": "x",
                "chrome-profiles/p1/Cookies": "x", "backups/b/x": "x", ".venv/bin/python": "x"}
        for rel, text in junk.items():
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_text(text)
        dest = self.tmp / "fetched"
        info = update.LocalFolderSource(folder).fetch("v1.1.0", dest, lambda *a, **k: None)
        self.assertTrue((dest / "backend" / "app.py").is_file())
        self.assertTrue((dest / "VERSION").is_file())
        for rel in junk:
            self.assertFalse((dest / rel).exists(), rel)
        self.assertEqual(info["files"], sum(1 for p in dest.rglob("*") if p.is_file()))
        with self.assertRaises(update.UpdateError):
            update.LocalFolderSource(folder).fetch("v1.0.1", self.tmp / "other", lambda *a, **k: None)

    def test_update_from_folder_end_to_end_keeps_data(self):
        self.install("v1.0.0")
        before = snapshot(self.data)
        up = self.updater()
        up.source = update.LocalFolderSource(self.folder())
        res = up.apply()
        self.assertTrue(res["ok"], f"{res}\n{self.app_output()}")
        self.assertEqual((res["from"], res["to"]), ("v1.0.0", "v1.1.0"))
        self.assertEqual(self.live_version(), (200, "v1.1.0"))
        self.assertEqual(self.layout.current_tag(), "v1.1.0")
        self.assertEqual(snapshot(self.data), before, "data must be byte-identical")
        meta = (self.layout.release_dir("v1.1.0") / ".scalefox-release.json").read_text()
        self.assertIn("folder:", meta)
        again = self.updater()
        again.source = update.LocalFolderSource(self.folder())
        res2 = again.apply()  # the same folder a second time: nothing to do
        self.assertTrue(res2["ok"])
        self.assertIn("up to date", res2["message"])

    def test_older_folder_is_never_installed_by_apply(self):
        self.install("v1.1.0")
        up = self.updater()
        up.source = update.LocalFolderSource(self.folder("v1.0.1"))
        res = up.apply()
        self.assertTrue(res["ok"])
        self.assertEqual(self.layout.current_tag(), "v1.1.0")


class WaitBusyTests(UpdaterTestCase):
    def test_without_wait_a_busy_app_is_refused_at_once(self):
        self.install("v1.0.0")
        self.set_status({"amazon": "running"})
        t0 = time.monotonic()
        res = self.updater().apply(target_tag="v1.0.1")
        self.assertTrue(res.get("refused"), res)
        self.assertLess(time.monotonic() - t0, 30)
        self.assertEqual(self.layout.current_tag(), "v1.0.0")

    def test_waits_for_the_order_then_updates(self):
        self.install("v1.0.0")
        self.set_status({"amazon": "running"})
        messages = []
        up = self.updater(busy_wait=60, busy_poll=0.3, progress_cb=lambda s, p, m: messages.append((s, m)))
        out = {}
        th = threading.Thread(target=lambda: out.setdefault("res", up.apply(target_tag="v1.0.1")))
        th.start()
        deadline = time.monotonic() + 20
        while not any("waiting for the running order" in m for _s, m in messages) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(any("Amazon is running" in m for _s, m in messages), messages)
        self.assertEqual(self.layout.current_tag(), "v1.0.0", "nothing switched while the order runs")
        self.assertEqual(self.live_version(), (200, "v1.0.0"))
        self.set_status({"amazon": "completed"})  # the order finishes
        th.join(180)
        self.assertFalse(th.is_alive())
        self.assertTrue(out["res"]["ok"], out["res"])
        self.assertEqual(self.live_version(), (200, "v1.0.1"))

    def test_gives_up_after_the_wait_and_changes_nothing(self):
        self.install("v1.0.0")
        backups = len(update.backup_dirs(self.layout))
        self.set_status({"croma": "awaiting_otp"})
        t0 = time.monotonic()
        res = self.updater(busy_wait=1.5, busy_poll=0.3).apply(target_tag="v1.0.1")
        self.assertGreaterEqual(time.monotonic() - t0, 1.4)
        self.assertTrue(res.get("refused"), res)
        self.assertIn("Croma is awaiting_otp", res["message"])
        self.assertEqual(len(update.backup_dirs(self.layout)), backups, "no backup made")
        self.assertEqual(self.layout.current_tag(), "v1.0.0")


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(UPDATER_DIR / "update.py"), *args], capture_output=True,
                              text=True, timeout=60)

    def test_help_lists_the_new_options(self):
        out = self.run_cli("--help").stdout
        self.assertIn("--from-folder", out)
        self.assertIn("--wait-busy", out)

    def test_from_folder_and_repo_together_are_refused(self):
        out = self.run_cli("--check", "--from-folder", ".", "--repo", ".")
        self.assertEqual(out.returncode, update.EXIT_CHECK, out.stderr)
        self.assertIn("not both", out.stderr)

    def test_bad_folder_is_a_clear_error(self):
        out = self.run_cli("--check", "--from-folder", str(Path(__file__).parent / "no such folder"))
        self.assertEqual(out.returncode, update.EXIT_CHECK)
        self.assertIn("not a folder", out.stderr)


if __name__ == "__main__":
    unittest.main()
