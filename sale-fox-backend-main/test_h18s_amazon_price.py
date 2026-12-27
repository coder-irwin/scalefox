"""28 Dec 2026 (H16 public-page check, item G). On today's Amazon product page the price-to-pay block's
`.a-offscreen` span is blank (the price is in `.a-price-whole`), and `#corePriceDisplay_desktop_feature_div .a-price
.a-offscreen` first matches a blank span too, so the product-page extractor's first-match selectors found no price at
all (the next non-blank span there is the struck-through M.R.P., which must never be taken as the price). Dead selectors (#priceblock_*, #price) stay as a last resort. Search cards:
a blank first `.a-price .a-offscreen` must not make a priced card 'out of stock'. Synthetic markup, made-up product."""
import sys, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "scrapers/brand_scrapers/amazon"))
import tests_support  # noqa: F401,E402
from bs4 import BeautifulSoup  # noqa: E402
import amazon_scraper as az  # noqa: E402

PDP = """<html><body><span id="productTitle"> Zentra Volt USB-C Cable 1.5m </span>
<div id="corePriceDisplay_desktop_feature_div">
  <span class="a-price aok-align-center reinventPricePriceToPayMargin priceToPay apex-pricetopay-value">
    <span class="a-offscreen"> </span><span aria-hidden="true"><span class="a-price-symbol">₹</span><span class="a-price-whole">1,299</span></span>
  </span>
  <span class="aok-offscreen">₹1,299.00 with 48 percent savings</span>
  <span class="a-price a-text-price" data-a-strike="true"><span class="a-offscreen">₹2,499</span><span aria-hidden="true">₹2,499</span></span>
</div>
<span id="twister-plus-price-data-price" class="aok-hidden">1299</span>
</body></html>"""

CARD = """<div data-component-type="s-search-result" data-asin="B0TEST0001">
  <div data-cy="title-recipe"><a href="/Zentra-Volt-Cable/dp/B0TEST0001"><h2 class="a-size-medium a-color-base"><span>Zentra Volt USB-C Cable 1.5m Braided</span></h2></a></div>
  <span class="a-price" data-a-color="base"><span class="a-offscreen"></span><span aria-hidden="true"><span class="a-price-symbol">₹</span><span class="a-price-whole">349</span></span></span>
  <span class="a-price a-text-price"><span class="a-offscreen">₹899</span></span>
</div>"""


class AmazonPriceSelectorTests(unittest.TestCase):
    def test_pdp_price_is_price_to_pay_not_mrp(self):
        s = az.AmazonScraper()
        out = s._extract_product_details(BeautifulSoup(PDP, "html.parser"), "https://www.amazon.in/dp/B0TEST0001", "B0TEST0001")
        self.assertEqual(out["price_num"], 1299.0, out.get("price"))
        self.assertEqual(out["mrp_num"], 2499.0)

    def test_pdp_twister_price_when_no_price_block(self):
        html = '<html><body><span id="productTitle">Zentra</span><span id="twister-plus-price-data-price">749</span></body></html>'
        out = az.AmazonScraper()._extract_product_details(BeautifulSoup(html, "html.parser"), "u", "B0TEST0002")
        self.assertEqual(out["price_num"], 749.0)

    def test_search_card_with_blank_offscreen_keeps_its_price(self):
        item = BeautifulSoup(CARD, "html.parser").select_one("div[data-asin]")
        out = az.AmazonScraper()._parse_search_item_node(item, "usb c cable", is_phone_query=False, in_stock_only=True)
        self.assertIsNotNone(out, "a priced card was dropped as out of stock")
        self.assertEqual(out["price_num"], 349.0)
        self.assertEqual(out["mrp_num"], 899.0)


if __name__ == "__main__":
    unittest.main()
