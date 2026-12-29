"""29 Dec 2026 (order tracking now reads the delivery OTP): a store page can print the label and the code on two lines
("Delivery OTP\\n135790"). Masking caught only label and code on the same line."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tests_support  # noqa: F401,E402
import activity_log  # noqa: E402


class OtpOnTheNextLineTests(unittest.TestCase):
    def test_label_and_code_on_two_lines_are_masked(self):
        for text in ("Delivery OTP\n135790", "Share OTP with the delivery agent\n135790",
                     "OTP\n 135790", "Delivery code\n4321"):
            out = activity_log.redact(text)
            self.assertNotIn("135790", out, text)
            self.assertNotIn("4321", out, text)
            self.assertIn("[otp]", out, text)

    def test_postal_pin_codes_on_the_next_line_are_kept(self):
        for text in ("Pin code\n110001", "Delivery PIN\n110001", "PIN\n560001"):
            self.assertIn("1", activity_log.redact(text))
            self.assertNotIn("[otp]", activity_log.redact(text), text)

    def test_two_line_breaks_are_not_joined(self):
        self.assertNotIn("[otp]", activity_log.redact("OTP\n\nItems 12345"))


if __name__ == "__main__":
    unittest.main()
