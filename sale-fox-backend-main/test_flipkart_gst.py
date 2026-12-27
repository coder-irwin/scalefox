"""16 Dec 2026: Flipkart GST on the order summary, as seen live on profile 1: 'Use GST Invoice' (plain divs) opens a
side panel 'Add new GST Details' with a GSTIN box (maxlength 15) and a Business Name box (maxlength 60), no names or
placeholders, and a 'Confirm and Save' div. Local copy; nothing is contacted."""
import os, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

PAGE = """<html><body style='font-family:sans-serif'><div>Order Summary</div>
<div id=row style='padding:8px'><div><div id=box style='display:inline-block;width:14px;height:14px;border:1px solid #333'></div>
 <div style='display:inline-block' onclick="document.getElementById('panel').style.display='block'">Use GST Invoice</div></div></div>
<div id=panel style='display:none;position:fixed;right:0;top:0;width:400px;height:100%;background:#fff;border-left:1px solid #ccc'>
 <div>Add new GST Details</div><div>GSTIN</div><input maxlength=15 id=g><div>Business Name</div><input maxlength=60 id=n>
 <div>Incorrect GSTIN details will lead to order cancellation</div>
 <div style='background:#ccc;padding:6px' onclick="if(g.value.length===15&&n.value){document.getElementById('panel').style.display='none';
   document.getElementById('row').innerHTML='<div>GST Invoice</div><div>'+g.value+'</div><div>'+n.value.toUpperCase()+'</div>'}">Confirm and Save</div>
</div></body></html>"""


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class FlipkartGstFormTests(unittest.TestCase):
    def test_gst_typed_and_saved(self):
        from selenium import webdriver
        import unified_automation as ua
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1300,800")
        d = webdriver.Chrome(options=o)
        try:
            d.get("data:text/html;charset=utf-8," + PAGE.replace("#", "%23"))
            engine = mock.MagicMock()
            with mock.patch.object(ua, "_evidence_shot"):
                ua._flipkart_apply_gst(d, engine, "07AAACT0000A1ZH", "Example Tradenet Private Limited")
            text = d.find_element("tag name", "body").text
            self.assertIn("07AAACT0000A1ZH", text)
            self.assertIn("EXAMPLE TRADENET PRIVATE LIMITED", text)
        finally:
            d.quit()


if __name__ == "__main__":
    unittest.main()
