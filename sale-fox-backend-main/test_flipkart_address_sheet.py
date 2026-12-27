"""18 Dec 2026 09:20 live (client demo): after 'Add to cart' Flipkart opened 'Select delivery address' (the chosen
Testapuri address already 'Selected'); 'not deliverable in your location' inside the sheet stopped 5 profiles.
Replica in headless Chrome; no store is contacted."""
import base64, os, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import unified_automation as ua  # noqa: E402

SHEET = """<div role=dialog class=sheet style="position:fixed;right:0;top:0;width:420px;height:100%;background:#fff">
  <h2>Select delivery address</h2><button aria-label=Close onclick="this.closest('[role=dialog]').remove()">✕</button>
  <div>Sample Testname <b>Selected</b> SECOND FLOOR, AB-12C, Testapuri</div>
  <div>Tester G123, Demo Nagar, Ghaziabad <i>Not deliverable in your location</i></div></div>"""


def page(body):
    return "data:text/html;base64," + base64.b64encode(body.encode()).decode()


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class FlipkartAddressSheetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1400,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def test_live_case_sheet_text_does_not_stop_the_run(self):
        self.d.get(page("<h1>boAt Type C 3 A 1.5 m</h1><button>ADD TO CART</button><button>BUY NOW</button>" + SHEET))
        self.assertEqual(self.d.execute_script(ua._FK_ADDRESS_SHEET_JS), "selected")
        self.assertNotIn("not deliverable", self.d.execute_script(ua._FK_MAIN_TEXT_JS).lower())
        self.assertFalse(self.d.execute_script(ua._FK_CART_BUTTON_DEAD_JS))
        self.d.execute_script(ua._FK_CLOSE_SHEET_JS)
        self.assertEqual(self.d.execute_script(ua._FK_ADDRESS_SHEET_JS), "")

    def test_really_not_deliverable_still_stops(self):
        # 8 Dec 2026 case: the product's own block says it and Add to cart is dead
        self.d.get(page("<h1>Phone</h1><div>Out of stock · Not deliverable in your location</div>"
                        "<button disabled>ADD TO CART</button>"))
        self.assertIn("not deliverable", self.d.execute_script(ua._FK_MAIN_TEXT_JS).lower())
        self.assertTrue(self.d.execute_script(ua._FK_CART_BUTTON_DEAD_JS))


if __name__ == "__main__":
    unittest.main()
