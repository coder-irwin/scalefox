"""17 Dec 2026 (owner: 'why are you looping'): a profile that failed for a lasting reason is skipped for a few hours;
never all profiles."""
import os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import bulk_fill  # noqa: E402


class ProfileBlockTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "profile_blocks.json"
        self.p = mock.patch.object(bulk_fill, "_blocks_path", lambda: self.path); self.p.start()
        self.e = mock.patch.dict(os.environ, {"SALEFOX_PROFILE_BLOCKS_OFF": ""}); self.e.start()

    def tearDown(self):
        self.p.stop(); self.e.stop()

    def test_lasting_failure_is_recorded_and_skipped_next_run(self):
        bulk_fill._record_blocks("reliance", ["order 1: profile 5: the delivery address could not be set (Reliance "
                                              "Digital's add-address form asks for an email ...); next profile.",
                                              "order 2: profile 6 refused 2 unit(s) (limit); trying 1."])
        log = []
        self.assertEqual(bulk_fill._skip_known_blocked("reliance", [5, 6, 7], log), [6, 7])
        self.assertIn("profile 5 skipped", log[0])

    def test_never_all_profiles(self):
        bulk_fill._record_blocks("croma", ["order 1: profile 3 cannot take this order (Croma did not show its OTP screen "
                                           "after the login ID was entered...); next profile."])
        self.assertEqual(bulk_fill._skip_known_blocked("croma", [3], []), [3])

    def test_block_expires(self):
        # 18 Dec 2026: signed out = 12 h (a 3-hour skip ran out between runs); other lasting problems = 3 h
        bulk_fill._record_blocks("croma", ["order 1: profile 3 cannot take this order (Croma did not show its OTP screen); next profile."])
        with mock.patch("time.time", return_value=time.time() + 4 * 3600):
            self.assertEqual(bulk_fill._skip_known_blocked("croma", [3, 4], []), [4])
        with mock.patch("time.time", return_value=time.time() + 13 * 3600):
            self.assertEqual(bulk_fill._skip_known_blocked("croma", [3, 4], []), [3, 4])
        bulk_fill._record_blocks("reliance", ["order 1: profile 5: Reliance's add-address form asks for an email and none is set"])
        with mock.patch("time.time", return_value=time.time() + 4 * 3600):
            self.assertEqual(bulk_fill._skip_known_blocked("reliance", [5, 6], []), [5, 6])

    def test_product_problems_are_not_recorded(self):
        bulk_fill._record_blocks("flipkart", ["order 1: profile 1: Flipkart checkout did not open: the product is not "
                                              "deliverable to this account's saved address; next profile."])
        self.assertEqual(bulk_fill._skip_known_blocked("flipkart", [1, 2], []), [1, 2])


if __name__ == "__main__":
    unittest.main()
