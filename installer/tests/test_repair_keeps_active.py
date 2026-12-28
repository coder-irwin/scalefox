"""28 Dec 2026 (v1.0.2 release run, Windows E2E step 7): install v1.0.1, in-app update to v1.0.2, then run the
installer again (repair): it switched back to v1.0.1, because it kept the tag from install-state.json, which the
in-app updater does not change. A repair now keeps the version that runs NOW (current / current.txt)."""
from __future__ import annotations

import os
import unittest
from unittest import mock

import support as S
import install as I

SOURCE = "coder-irwin/scalefox"


class RepairKeepsActiveVersionTests(unittest.TestCase):
    def make(self, system: str, port: int):
        root = S.make_tmp("repair-active-")
        self.addCleanup(S.cleanup_tmp, root)
        env = S.make_env(root, port)
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))
        inst = I.Installer(I.build_parser().parse_args([]), system=system)
        for tag in ("v1.0.1", "v1.0.2"):
            (inst.releases / tag).mkdir(parents=True, exist_ok=True)
        inst.state.update({"tag": "v1.0.1", "source": SOURCE, "source_kind": "github-release"})  # installer wrote v1.0.1
        inst.setup_logging(root / "repair.log")
        return inst

    def test_windows_repair_after_in_app_update_keeps_the_new_version(self):
        inst = self.make("Windows", 7611)
        (inst.install_root / "current.txt").write_text("v1.0.2\n", encoding="utf-8")  # the updater switched
        self.assertEqual(inst.choose_tag("github-release", SOURCE), "v1.0.2")

    @unittest.skipIf(os.name == "nt", "POSIX symlink layout")
    def test_posix_repair_after_in_app_update_keeps_the_new_version(self):
        inst = self.make("Darwin", 7612)
        (inst.install_root / "current").symlink_to(inst.releases / "v1.0.2")
        self.assertEqual(inst.choose_tag("github-release", SOURCE), "v1.0.2")

    def test_no_current_release_falls_back_to_the_installed_tag(self):
        inst = self.make("Windows", 7613)
        self.assertEqual(inst.choose_tag("github-release", SOURCE), "v1.0.1")

    def test_latest_still_asks_for_the_newest_published_release(self):
        inst = self.make("Windows", 7614)
        inst.args.latest = True
        (inst.install_root / "current.txt").write_text("v1.0.2\n", encoding="utf-8")
        with mock.patch.object(I, "latest_published_release", return_value="v1.0.9"):
            self.assertEqual(inst.choose_tag("github-release", SOURCE), "v1.0.9")

    def test_other_source_is_not_a_repair(self):
        inst = self.make("Windows", 7615)
        (inst.install_root / "current.txt").write_text("v1.0.2\n", encoding="utf-8")
        with mock.patch.object(I, "latest_published_release", return_value="v1.0.9"):
            self.assertEqual(inst.choose_tag("github-release", "someone/else"), "v1.0.9")

    def test_unsafe_current_txt_is_ignored(self):
        inst = self.make("Windows", 7616)
        (inst.install_root / "current.txt").write_text("..\\evil\n", encoding="utf-8")
        self.assertEqual(inst.choose_tag("github-release", SOURCE), "v1.0.1")


if __name__ == "__main__":
    unittest.main()
