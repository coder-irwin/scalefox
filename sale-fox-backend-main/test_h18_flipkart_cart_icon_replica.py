"""28 Dec 2026 (H16's public-page check of Flipkart): the product page has no "ADD TO CART" text any more (the text
XPath for 2+ unit orders matches nothing); the cart button is an icon-only SVG (clipPath id "AddToCart_a") in a box left
of a grid holding "Buy with EMI" and "Buy now". Replica of that structure (synthetic text, headless Chrome; no store is
contacted): the icon finder must return the icon's box, both through the AddToCart SVG and, when the SVG has no such id,
through the walk from "Buy now" (10 levels deep in the real page)."""
import base64, os, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

D = '<div style="display:flex;flex-direction:column">'


def page(clip_id="AddToCart_a"):
    deep_buy = (D * 4 + '<div style="display:flex">Buy now</div><div style="display:flex">at ₹999</div>' + "</div>" * 4)
    deep_emi = (D * 4 + '<div style="display:flex">Buy with EMI</div><div>From ₹99/m</div>' + "</div>" * 4)
    return ('<html><body style="margin:0"><div style="height:400px">Sample product title</div>'
            '<div id=bar style="position:fixed;bottom:0;left:0;display:flex;gap:8px;align-items:center">'
            '<div id=icon style="width:44px;height:44px;border:1px solid #ccc" onclick="window.added=true"><div>'
            f'<svg width="24" height="24"><g clip-path="url(#{clip_id})"><path d="M1 1H9"/></g>'
            f'<defs><clipPath id="{clip_id}"><rect width="8" height="8"/></clipPath></defs></svg></div></div>'
            '<div rowcount="1"><div class="grid-formation" style="display:flex;gap:8px">'
            f'<div><div productactionbuttontype="PAY_WITH_EMI" style="width:200px">{deep_emi}</div></div>'
            f'<div><div productactionbuttontype="BUY_NOW" style="width:200px">{deep_buy}</div></div>'
            '</div></div></div></body></html>')


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class FlipkartCartIconReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1366,768")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def found(self, html):
        import unified_automation as ua
        self.d.get("data:text/html;base64," + base64.b64encode(html.encode()).decode())
        el = self.d.execute_script(ua._FK_CART_ICON_JS)
        return el.get_attribute("id") if el is not None else None

    def test_text_xpath_finds_no_add_to_cart(self):
        self.d.get("data:text/html;base64," + base64.b64encode(page().encode()).decode())
        upper = "translate(normalize-space(.), 'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')"
        self.assertEqual(self.d.find_elements("xpath", f"//*[starts-with({upper}, 'ADD TO CART') and string-length(normalize-space(.)) < 40]"), [])

    def test_icon_found_through_the_add_to_cart_svg(self):
        self.assertEqual(self.found(page()), "icon")

    def test_icon_found_by_the_walk_from_buy_now_without_the_svg_id(self):
        self.assertEqual(self.found(page(clip_id="cp_x1")), "icon")


if __name__ == "__main__":
    unittest.main()
