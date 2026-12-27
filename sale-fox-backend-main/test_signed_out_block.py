"""18 Dec 2026 (demo prep): a signed-out profile is skipped 12 h (not 3 h) and leaves the skip list as soon as the
sign-in check sees it signed in."""
import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import bulk_fill  # noqa: E402


class SignedOutBlockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALEFOX_PROFILE_BLOCKS": os.path.join(self.tmp.name, "b.json")})
        self.env.start(); os.environ.pop("SALEFOX_PROFILE_BLOCKS_OFF", None)

    def tearDown(self):
        os.environ["SALEFOX_PROFILE_BLOCKS_OFF"] = "1"; self.env.stop(); self.tmp.cleanup()

    def test_signed_out_12h_other_3h_and_clear(self):
        bulk_fill._record_blocks("croma", ["order 1: profile 3 cannot take this order (Croma did not show its OTP screen after the login ID was entered.)",
                                            "order 2: profile 5: Reliance's add-address form asks for an email and none is set"])
        b = bulk_fill._load_blocks(); now = time.time()
        self.assertAlmostEqual((b["croma:3"]["until"] - now) / 3600, 12, delta=0.1)
        self.assertAlmostEqual((b["croma:5"]["until"] - now) / 3600, 3, delta=0.1)
        self.assertTrue(bulk_fill.clear_block("croma", 3))
        self.assertNotIn("croma:3", bulk_fill._load_blocks())
        self.assertFalse(bulk_fill.clear_block("croma", 3))


if __name__ == "__main__":
    unittest.main()
