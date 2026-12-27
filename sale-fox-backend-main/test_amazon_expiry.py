"""Bug #64 (17 Dec 2026, by eye twice): Amazon's add-card popup kept the year at 2026 while the app logged 12/2030.
Replica of the apx frame's native selects, in a page and inside an iframe. Headless Chrome; nothing is contacted."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

FORM = """<label>Expiry date</label>
<select name="ppw-expirationDate_month">%s</select>
<select name="ppw-expirationDate_year">%s</select>""" % ("".join(f"<option value='{m}'>{m:02d}</option>" for m in range(1, 13)),
                                                        "".join(f"<option value='{y}'>{y}</option>" for y in range(2026, 2047)))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class ApxExpiry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def _read(self):
        from selenium.webdriver.common.by import By
        self.d.switch_to.default_content()
        frames = self.d.find_elements(By.TAG_NAME, "iframe")
        if frames:
            self.d.switch_to.frame(frames[0])
        vals = self.d.execute_script("return [document.querySelector(\"select[name$='_month']\").value, document.querySelector(\"select[name$='_year']\").value];")
        self.d.switch_to.default_content()
        return vals

    def test_top_level_selects(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text("<meta charset=utf-8><body>" + FORM, encoding="utf-8"); self.d.get(f.as_uri())
        self.assertTrue(AmazonPaymentSystem()._set_apx_expiry(self.d, "12", "2030"))
        self.assertEqual(self._read(), ["12", "2030"])

    def test_selects_inside_a_frame(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        d = Path(tempfile.mkdtemp()); (d / "inner.html").write_text("<meta charset=utf-8><body>" + FORM, encoding="utf-8")
        (d / "outer.html").write_text("<meta charset=utf-8><body><h1>Add a new credit or debit card</h1><iframe src='inner.html' width=600 height=300></iframe>", encoding="utf-8")
        self.d.get((d / "outer.html").as_uri())
        self.assertTrue(AmazonPaymentSystem()._set_apx_expiry(self.d, "09", "2031"))
        self.assertEqual(self._read(), ["9", "2031"])

    def test_missing_year_is_not_claimed(self):
        from payment_systems.amazon_payment import AmazonPaymentSystem
        f = Path(tempfile.mkdtemp()) / "p.html"; f.write_text("<meta charset=utf-8><body><select name='ppw-expirationDate_month'><option value='12'>12</option></select>", encoding="utf-8"); self.d.get(f.as_uri())
        self.assertFalse(AmazonPaymentSystem()._set_apx_expiry(self.d, "12", "2030"))


if __name__ == "__main__":
    unittest.main()
