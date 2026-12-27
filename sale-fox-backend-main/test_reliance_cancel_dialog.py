"""17 Dec 2026 18:58 live (RD6B23E09A0ED4C27F05): Reliance's 'Cancel Order' dialog - custom multi-select of items,
single-select of reasons, comment box, 'Confirm' disabled until both are chosen, and a 'Cancel' that only closes it."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

PAGE = """<meta charset=utf-8><div role=dialog class="modal cancel-modal">
<div class="multi-select-wrapper option-select"><div class=selected onclick="this.nextElementSibling.classList.remove('options-hide')"><div class=placeholder>Select item</div></div>
 <div class="options options-hide"><div class=option onclick="window.item=1; chk()"><div class=option-label>EVM Type-C cable</div></div></div></div>
<div class="single-select-wrapper option-select"><div class=selected onclick="this.nextElementSibling.classList.remove('options-hide')"><div class=placeholder>Pick one from following...</div></div>
 <div class="options options-hide"><div class=option onclick="window.reason=this.innerText.trim(); chk()"><div class=option-label>Delay in delivery</div></div>
 <div class=option onclick="window.reason=this.innerText.trim(); chk()"><div class=option-label>No longer needed</div></div></div></div>
<textarea placeholder="We'd love to hear from you.."></textarea>
<button id=c type=submit disabled onclick="window.confirmed=1">Confirm</button><button type=submit onclick="window.closed=1">Cancel</button></div>
<script>function chk(){ if (window.item && window.reason) document.getElementById('c').disabled = false; }</script>"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class RelianceCancelDialogTests(unittest.TestCase):
    def test_dialog_filled_and_confirm_enabled_never_its_cancel(self):
        from selenium import webdriver
        import order_cancel
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); d = webdriver.Chrome(options=o)
        try:
            f = Path(tempfile.mkdtemp()) / "c.html"; f.write_text(PAGE, encoding="utf-8"); d.get(f.as_uri())
            done = d.execute_script(order_cancel._RD_DIALOG_JS, order_cancel.COMMENT)
            self.assertIn("confirm-next", done)
            self.assertEqual(d.execute_script("return window.reason"), "No longer needed")
            self.assertEqual(d.execute_script("return window.item"), 1)
            self.assertFalse(d.find_element("id", "c").get_attribute("disabled"))
            self.assertEqual(d.find_element("tag name", "textarea").get_attribute("value"), order_cancel.COMMENT)
            self.assertIsNone(d.execute_script("return window.closed || null"))
        finally:
            d.quit()


if __name__ == "__main__":
    unittest.main()
