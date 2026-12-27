"""28 Dec 2026 02:14 live (test install): "Amazon showed no 'Deliver to this address' button" (the app's own click had
landed on the header logo) put Amazon profile 1 + the address on the 3-hour skip list (accounts/profile_blocks.json),
because bulk wraps every address-step failure as "the delivery address could not be set (...)" and that wrapper text
itself was a lasting reason. A failure of the app's own step (a control not found, a list that did not open, a click
that went elsewhere) must never block a profile; only the store's refusal does (it did not accept the address, its
form has no such field, it shows another address after the choice). Nothing is contacted."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import bulk_fill  # noqa: E402

HOME = {"id": "a-home", "label": "Home Delhi", "pincode": "110001"}
WRAP = "order 1: profile 1: the delivery address could not be set ({}); next profile."


class StoreRefusalOnlyTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp(prefix="h18_blocks_")) / "profile_blocks.json"
        for p in (mock.patch.object(bulk_fill, "_blocks_path", lambda: self.path),
                  mock.patch.dict(os.environ, {"SALEFOX_PROFILE_BLOCKS_OFF": ""})):
            p.start()
            self.addCleanup(p.stop)
        self.key = {1: bulk_fill.address_key({"delivery_address": HOME})}

    def record(self, detail):
        bulk_fill._record_blocks("amazon", [WRAP.format(detail)], self.key, {1: "Home Delhi (110001)"})
        return bulk_fill._load_blocks()

    def test_app_step_failures_never_block(self):
        for detail in ("Amazon showed no 'Deliver to this address' button. Nothing was ordered.",
                       "Amazon's checkout shows no 'Change' for the delivery address. Nothing was ordered.",
                       "Amazon's address list did not open after 'Change' (the page was still loading). Nothing was ordered.",
                       "Amazon left the checkout while the address was being chosen (it now shows /ref=nav_logo). "
                       "Nothing was ordered.",
                       "Amazon showed no 'Add a new delivery address'. Nothing was ordered.",
                       "Amazon's new-address form did not open. Nothing was ordered."):
            with self.subTest(detail=detail[:50]):
                self.assertEqual(self.record(detail), {})

    def test_store_refusals_still_block_that_address(self):
        for detail in ("Amazon did not accept the new address (Please enter a valid pincode). Nothing was ordered.",
                       "Amazon's checkout does not show the chosen address (Home Delhi) after choosing it. Nothing was ordered.",
                       "Reliance Digital's add-address form has no field for: email. Nothing was ordered."):
            with self.subTest(detail=detail[:50]):
                self.path.unlink(missing_ok=True)
                self.assertIn("amazon:1", self.record(detail))


if __name__ == "__main__":
    unittest.main()
