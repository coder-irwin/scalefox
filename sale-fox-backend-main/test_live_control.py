"""17 Dec 2026 (client order stuck at the bank's OTP page): clicks and typing on the dashboard's live view reach the
store window. A headless Chrome replica page stands in for the bank page; nothing is contacted."""
import os, sys, tempfile, threading, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

PAGE = """<meta charset=utf-8><style>body{margin:0} #pay{position:absolute;left:300px;top:200px;width:120px;height:40px}
#otp{position:absolute;left:300px;top:120px;width:160px;height:30px} #far{position:absolute;left:40px;top:500px}</style>
<input id=otp placeholder="Enter OTP" onkeydown="if(event.key==='Enter'){document.title='entered:'+this.value}">
<button id=pay onclick="document.title='pay-clicked'">Confirm &amp; Pay</button>
<button id=far onclick="document.title='far-clicked'">Cancel</button>"""


class MapPointTests(unittest.TestCase):
    def test_scales_from_displayed_image_to_viewport(self):
        import live_control
        # a 1200x800 viewport shown as a 600x400 picture: the picture's (150, 100) is the page's (300, 200)
        self.assertEqual(live_control.map_point(150, 100, 600, 400, 1200, 800), (300, 200))
        self.assertEqual(live_control.map_point(0, 0, 600, 400, 1200, 800), (0, 0))
        self.assertEqual(live_control.map_point(600, 400, 600, 400, 1200, 800), (1199, 799))  # edge stays inside

    def test_rejects_bad_geometry(self):
        import live_control
        with self.assertRaises(ValueError):
            live_control.map_point(10, 10, 0, 400, 1200, 800)
        with self.assertRaises(ValueError):
            live_control.map_point(700, 10, 600, 400, 1200, 800)
        with self.assertRaises(ValueError):
            live_control.click_at(None, "a", 1, 2, 3)
        with self.assertRaises(ValueError):
            live_control.type_text(None, "", enter=False)
        with self.assertRaises(ValueError):
            live_control.type_text(None, "x" * 501)


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class ReplicaPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from selenium import webdriver
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new"); o.add_argument("--window-size=1200,900")
        cls.d = webdriver.Chrome(options=o)
        f = Path(tempfile.mkdtemp()) / "bank.html"; f.write_text(PAGE, encoding="utf-8"); cls.d.get(f.as_uri())

    @classmethod
    def tearDownClass(cls):
        cls.d.quit()

    def setUp(self):
        self.d.execute_script("document.title='fresh'; document.getElementById('otp').value=''; document.activeElement.blur();")

    def _displayed(self, scale):
        """The live view shows the screenshot scaled; return (w, h) of that picture and a mapper for page points."""
        import live_control
        m = live_control.window_metrics(self.d)
        w, h = m["inner_width"] * scale, m["inner_height"] * scale
        return w, h, (lambda px, py: (px * scale, py * scale))

    def test_screenshot_is_viewport_times_dpr(self):
        import base64, io, struct
        import live_control
        raw = base64.b64decode(self.d.get_screenshot_as_base64())
        png_w, png_h = struct.unpack(">II", raw[16:24])  # PNG IHDR
        m = live_control.window_metrics(self.d)
        self.assertEqual((png_w, png_h), (round(m["inner_width"] * m["dpr"]), round(m["inner_height"] * m["dpr"])))

    def test_click_hits_the_button_under_scaled_coordinates(self):
        import live_control
        w, h, at = self._displayed(0.5)  # the dashboard shows the window at half size
        x, y = at(360, 220)              # centre of #pay in page pixels -> picture pixels
        result = live_control.click_at(self.d, x, y, w, h)
        self.assertEqual(self.d.title, "pay-clicked")
        self.assertEqual((result["css_x"], result["css_y"]), (360, 220))
        self.assertIn("button#pay", result["target"])

    def test_click_at_another_scale_hits_the_other_button(self):
        import live_control
        w, h, at = self._displayed(0.37)
        x, y = at(60, 510)
        live_control.click_at(self.d, x, y, w, h)
        self.assertEqual(self.d.title, "far-clicked")

    def test_type_goes_into_the_focused_input_and_enter_submits(self):
        import live_control
        w, h, at = self._displayed(0.5)
        x, y = at(380, 135)  # inside #otp
        live_control.click_at(self.d, x, y, w, h)
        self.assertEqual(self.d.execute_script("return document.activeElement.id"), "otp")
        result = live_control.type_text(self.d, "482913", enter=False)
        self.assertEqual(result, {"typed": 6, "enter": False})
        self.assertEqual(self.d.execute_script("return document.getElementById('otp').value"), "482913")
        self.assertEqual(self.d.title, "fresh")  # no Enter yet
        live_control.type_text(self.d, "", enter=True)
        self.assertEqual(self.d.title, "entered:482913")

    def test_type_with_enter_in_one_go(self):
        import live_control
        w, h, at = self._displayed(1.0)
        live_control.click_at(self.d, *at(380, 135), w, h)
        live_control.type_text(self.d, "1234", enter=True)
        self.assertEqual(self.d.title, "entered:1234")


class RouteTests(unittest.TestCase):
    """The Flask routes: auth, owner guard, no-window 409, and the typed text never reaching the engine log."""
    @classmethod
    def setUpClass(cls):
        import app as appmod
        cls.app = tests_support.use_authed_client(appmod.app)
        cls.client = cls.app.test_client()
        from unified_automation import ENGINES
        cls.engine = ENGINES["flipkart"]

    def setUp(self):
        self.saved = (self.engine.driver, list(self.engine.state["logs"]))
        self.engine.driver = None

    def tearDown(self):
        self.engine.driver, self.engine.state["logs"] = self.saved

    def test_unknown_store_and_missing_window(self):
        r = self.client.post("/api/automation/nostore/live/click", json={"x": 1, "y": 1, "w": 10, "h": 10})
        self.assertEqual(r.status_code, 404)
        r = self.client.post("/api/automation/flipkart/live/click", json={"x": 1, "y": 1, "w": 10, "h": 10})
        self.assertEqual(r.status_code, 409); self.assertIn("No Flipkart window is open", r.get_json()["error"])
        r = self.client.post("/api/automation/flipkart/live/type", json={"text": "hi"})
        self.assertEqual(r.status_code, 409)

    def test_requires_auth(self):
        from flask.testing import FlaskClient
        plain = FlaskClient(self.app)
        r = plain.post("/api/automation/flipkart/live/type", json={"text": "hi"}, base_url="http://127.0.0.1:5077")
        self.assertEqual(r.status_code, 401)

    def test_click_and_type_with_a_window(self):
        from unittest.mock import patch
        class FakeDriver:
            current_url = "https://bank.example/otp"
        self.engine.driver = FakeDriver()
        with patch("live_control.click_at", return_value={"css_x": 300, "css_y": 200, "target": "input#otp", "dpr": 2.0,
                                                         "inner_width": 1200.0, "inner_height": 800.0}) as click:
            r = self.client.post("/api/automation/flipkart/live/click", json={"x": 150, "y": 100, "w": 600, "h": 400})
            self.assertEqual(r.status_code, 200, r.get_json()); self.assertEqual(r.get_json()["status"], "clicked")
            self.assertEqual(click.call_args[0][1:], (150, 100, 600, 400))
        self.assertIn("clicked the store window at (300, 200) on input#otp", self.engine.state["logs"][-1])
        with patch("live_control.type_text", return_value={"typed": 6, "enter": True}) as typed:
            r = self.client.post("/api/automation/flipkart/live/type", json={"text": "482913", "enter": True})
            self.assertEqual(r.status_code, 200); self.assertEqual(r.get_json(), {"status": "typed", "typed": 6, "enter": True})
            self.assertEqual(typed.call_args[0][1:], ("482913", True))
        last = self.engine.state["logs"][-1]
        self.assertIn("typed 6 character(s)", last); self.assertIn("pressed Enter", last)
        self.assertNotIn("482913", " ".join(self.engine.state["logs"]))  # the OTP is never logged
        r = self.client.post("/api/automation/flipkart/live/click", json={"x": "a"})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/automation/flipkart/live/click", data="nope", content_type="text/plain")
        self.assertEqual(r.status_code, 400)

    def test_another_users_run_is_refused(self):
        class FakeDriver:
            current_url = "https://bank.example/otp"
        self.engine.driver = FakeDriver()
        saved_ctx = self.engine.run_context
        self.engine.run_context = {"owner": "someone-else"}
        try:
            import security
            from unittest.mock import patch
            with patch.object(security, "current_user", return_value={"username": "client2", "role": "client"}):
                r = self.client.post("/api/automation/flipkart/live/type", json={"text": "x"})
            self.assertEqual(r.status_code, 403)
        finally:
            self.engine.run_context = saved_ctx


if __name__ == "__main__":
    unittest.main()
