"""30 Dec 2026: the location note <fixed folder>/install_path.txt that the launcher writes at every start and the
installer at the end of an install. 'Update (Windows).bat' / 'Update (Mac).command' read it first to find the install."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support as S  # noqa: E402
import launcher as L  # noqa: E402


class LocationDirTests(unittest.TestCase):
    def test_fixed_folder_per_system(self):
        self.assertEqual(str(L.location_dir("Windows", {"LOCALAPPDATA": r"C:\Users\First Last\AppData\Local"})),
                         r"C:\Users\First Last\AppData\Local\Scalefox")
        self.assertEqual(L.location_dir("Darwin", {"HOME": "/Users/first last"}),
                         Path("/Users/first last/Library/Application Support/Scalefox"))
        self.assertEqual(L.location_dir("Linux", {"HOME": "/home/u"}), Path("/home/u/.local/share/Scalefox"))
        self.assertEqual(L.location_dir("Linux", {"HOME": "/home/u", "XDG_DATA_HOME": "/x"}), Path("/x/Scalefox"))

    def test_override_wins_everywhere(self):
        for system in ("Windows", "Darwin", "Linux"):
            self.assertEqual(L.location_dir(system, {"SCALEFOX_LOCATION_DIR": "/t/n", "HOME": "/h"}), Path("/t/n"))


class NoteFileTests(unittest.TestCase):
    def setUp(self):
        S.TMP_BASE.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="note Tëst ", dir=str(S.TMP_BASE)))
        self.addCleanup(S.shutil.rmtree, str(self.tmp), True)
        self.env = {"SCALEFOX_LOCATION_DIR": str(self.tmp / "loc dir")}

    def test_write_then_read(self):
        home, data = self.tmp / "Scalefox", self.tmp / "Scalefox Data"
        note = L.write_location_note(home, data, env=self.env)
        self.assertEqual(note, self.tmp / "loc dir" / "install_path.txt")
        self.assertEqual(note.read_bytes(), f"{home}\ndata={data}\n".encode("utf-8"))
        self.assertEqual(L.read_location_note(env=self.env), (home, data))

    def test_same_content_is_not_rewritten(self):
        note = L.write_location_note("/a", "/b", env=self.env)
        os.utime(note, (1_000_000, 1_000_000))
        L.write_location_note("/a", "/b", env=self.env)
        self.assertEqual(int(note.stat().st_mtime), 1_000_000)
        L.write_location_note("/a2", "/b", env=self.env)
        self.assertEqual(L.read_location_note(env=self.env)[0], Path("/a2"))
        self.assertEqual([p.name for p in note.parent.iterdir()], ["install_path.txt"], "no temp file left")

    @unittest.skipIf(S.IS_WIN or (hasattr(os, "geteuid") and os.geteuid() == 0), "POSIX permissions, not root")
    def test_unwritable_folder_never_raises(self):
        ro = self.tmp / "ro"
        ro.mkdir()
        ro.chmod(0o500)
        self.addCleanup(ro.chmod, 0o700)
        self.assertIsNone(L.write_location_note("/a", "/b", env={"SCALEFOX_LOCATION_DIR": str(ro / "sub")}))

    def test_missing_or_empty_note_reads_as_none(self):
        self.assertIsNone(L.read_location_note(env=self.env))
        (self.tmp / "loc dir").mkdir()
        (self.tmp / "loc dir" / "install_path.txt").write_text("\n")
        self.assertIsNone(L.read_location_note(env=self.env))
        (self.tmp / "loc dir" / "install_path.txt").write_text("/only/path\n")
        self.assertEqual(L.read_location_note(env=self.env), (Path("/only/path"), None))


if __name__ == "__main__":
    unittest.main()
