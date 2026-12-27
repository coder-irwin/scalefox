"""28 Dec 2026 02:14 live (test install, Amazon profile 1, Test only, address-book address): Buy Now opened Amazon's new
'Secure checkout' page (/checkout/p/.../pay?pipelineType=Chewbacca), the step pressed 'Change' next to 'Delivering to',
found the matching radio (input[name=destinationSubmissionUrl]) and pressed it with a real mouse click at the radio's
centre. The run then stood on amazon.in/ref=nav_logo (the header logo link) and said "Amazon showed no 'Deliver to this
address' button". Amazon's radio INPUT is invisible (opacity 0, absolutely positioned): when it has no positioned
parent its box sits at the page's top-left corner, under the header logo, so the mouse click there pressed the logo.

Replica in headless Chrome (synthetic page, made-up address; no store is contacted, nothing is ordered):
  * header with the logo link at the top-left (above everything);
  * 'Delivering to <name> ... Change'; Change opens 'Delivery addresses (2)' with the real radio name;
  * the radio inputs are opacity 0 / position absolute without a positioned parent (their box is under the logo);
  * 'Deliver to this address' is Amazon's a-button: an invisible INPUT over the text that answers only a real
    (trusted) press (seen live 28 Dec 03:00: the text is covered by that INPUT); it applies the checked radio.
The step must choose the address (never press what lies on top of an invisible radio) and say so."""
import base64
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

ADDR = {"id": "a1", "label": "Testapuri office", "name": "Sample Testname", "house": "AB-12C", "area": "Testapuri Road",
        "city": "New Delhi", "state": "DELHI", "pincode": "110001", "mobile": "9000000000"}

PAGE = r"""<html><head><style>
body{margin:0;font:16px sans-serif}
#hdr{position:sticky;top:0;height:64px;background:#131921;z-index:100}
#nav-logo{position:absolute;left:0;top:0;width:180px;height:64px;display:block;color:#fff}
.box{margin:20px 40px;padding:16px;border:1px solid #ccc}
.a-radio input{position:absolute;opacity:0;top:0;left:0;margin:6px}
.a-radio label{display:block;padding:8px 8px 8px 28px}
#list{display:none}
</style></head><body>
<div id=hdr><a id=nav-logo href="#ref=nav_logo" onclick="event.preventDefault();window.leftCheckout='logo';
  history.pushState({},'','#ref=nav_logo');document.body.innerHTML='<h1>Home page</h1>';">amazon.in</a>
  <span style="color:#fff;position:absolute;left:45%;top:20px">Secure checkout</span></div>
<div class=box id=deliv><h2 id=dh>Delivering to Sample Owner</h2>
  <div id=dtext>9 Other Lane, Samplenagar, GAUTAM BUDDHA NAGAR, UTTAR PRADESH, 201301, India</div>
  <a href="#" id=change onclick="event.preventDefault();document.getElementById('list').style.display='block';">Change</a></div>
<div style="height:500px"></div>
<div class=box id=list><h3>Delivery addresses (2)</h3>
  <div class=a-radio><label><input type=radio name=destinationSubmissionUrl value="/checkout/p/x/address/select?id=1" checked>
    <span>Sample Owner, 9 Other Lane, Samplenagar, GAUTAM BUDDHA NAGAR, UTTAR PRADESH, 201301, India</span></label></div>
  <div class=a-radio><label><input type=radio name=destinationSubmissionUrl value="/checkout/p/x/address/select?id=2">
    <span>Sample Testname, SECOND FLOOR, AB-12C, Testapuri Road, NEW DELHI, DELHI, 110001, India</span></label></div>
  <span class="a-button" style="position:relative;display:inline-block;width:220px;height:32px"><span class="a-button-inner">
    <span class="a-button-text" id=go>Deliver to this address</span></span>
    <input class="a-button-input" type=submit value="" style="position:absolute;inset:0;opacity:0;width:100%;height:100%"
     onclick="if(!event.isTrusted)return;
    const r=[...document.querySelectorAll('input[name=destinationSubmissionUrl]')].find(x=>x.checked);
    const t=r.closest('label').innerText.trim(); const name=t.split(',')[0];
    document.getElementById('dh').innerText='Delivering to '+name;
    document.getElementById('dtext').innerText=t.slice(name.length+2);
    document.getElementById('list').style.display='none';"></span>
</div><div style="height:1500px"></div></body></html>"""


class _Engine:
    def __init__(self):
        self.logs = []
        self.run_context = {}

    def log(self, m, level="INFO"):
        self.logs.append((level, m))


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class AmazonChosenAddressInvisibleRadioReplica(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions()
        o.add_argument("--headless=new")
        o.add_argument("--window-size=1300,900")
        cls.d = webdriver.Chrome(options=o)

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def setUp(self):
        self.d.get("data:text/html;base64," + base64.b64encode(PAGE.encode()).decode())

    def test_plain_mouse_click_on_the_radio_presses_the_logo_like_live(self):
        """The live failure, reproduced: the radio's box lies under the header logo."""
        from selenium.webdriver.common.action_chains import ActionChains
        self.d.find_element("id", "change").click()
        radio = self.d.find_elements("css selector", "input[name=destinationSubmissionUrl]")[1]
        self.d.execute_script("arguments[0].scrollIntoView({block: 'center'});", radio)
        ActionChains(self.d).move_to_element(radio).click().perform()
        self.assertEqual(self.d.execute_script("return window.leftCheckout || ''"), "logo")

    def test_step_chooses_the_address_without_leaving_checkout(self):
        import unified_automation as ua
        eng = _Engine()
        with mock.patch("heal.amazon_checkout_interruptions", return_value=""), \
                mock.patch.object(ua, "_evidence_shot"), mock.patch.object(ua, "_amazon_reopen_payment_list"):
            ua._amazon_apply_chosen_address(self.d, eng, ADDR)
        self.assertEqual(self.d.execute_script("return window.leftCheckout || ''"), "")
        self.assertIn("110001", self.d.find_element("id", "dtext").text)
        self.assertTrue(any("chose the saved address" in m for _, m in eng.logs), eng.logs)


class SafeClickUnitTests(unittest.TestCase):
    """The guard itself, without a browser: a press whose point is covered by another element is not made with the
    mouse."""

    def test_covered_point_uses_the_row_or_script_click(self):
        import unified_automation as ua

        class D:
            def __init__(self):
                self.calls = []

            def execute_script(self, js, *a):
                self.calls.append(js)
                if "elementFromPoint" in js:
                    return {"ok": False, "hit": "A#nav-logo href=/ref=nav_logo", "row": None}
                return None
        d = D()
        eng = _Engine()
        with mock.patch("selenium.webdriver.common.action_chains.ActionChains") as ac:
            how = ua._amazon_safe_click(d, eng, object(), "the address radio")
        ac.assert_not_called()
        self.assertIn("script", how)
        self.assertTrue(any("nav-logo" in m for _, m in eng.logs), eng.logs)


if __name__ == "__main__":
    unittest.main()
