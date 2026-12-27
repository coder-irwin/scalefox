"""28 Dec 2026 (live session issue C): Reliance Digital answers the app's plain HTTP search with 403 'Access Denied'
(5 requests), so the search depends on its real-browser step. That step only looked at Reliance profile 1
(<data root>/chrome-profiles/reliance-digital/account_1). The test install had only Reliance profile 2, so the browser
step returned 'unavailable' without a word and the user saw 'Blocked by site'. Now the browser step uses this data
root's Reliance profile whose window is open, else the lowest-numbered one that exists; with no Reliance profile at
all the error says so. No network, no browser: chrome_session, subprocess and the driver are fakes."""
import os, sys, tempfile, types, unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE / "scrapers/brand_scrapers/reliance"))
import tests_support  # noqa: F401,E402
import scraper_registry  # noqa: E402
import reliance_scraper as rs  # noqa: E402

ITEM = {"slug": "acme-usb-c-cable-1m-x1", "name": "Acme USB Type-C Cable 1 m", "brand": {"name": "Acme"},
        "item_code": "100001", "price": {"effective": {"min": 199}, "marked": {"min": 399}}}


class FakeDriver:
    def __init__(self, items):
        self.items, self.visited = items, []

    def set_page_load_timeout(self, _s):
        pass

    def set_script_timeout(self, _s):
        pass

    @property
    def switch_to(self):
        return types.SimpleNamespace(new_window=lambda _kind: None)

    def get(self, url):
        self.visited.append(url)

    def execute_script(self, _js):
        return {"state": {"productListingPage": {"productlists": {"items": self.items}}}, "text": "Reliance Digital"}

    def execute_async_script(self, _js, path, payload):
        return {"data": {"articles": []}, "path": path}


def fake_chrome_session(open_profiles, driver):
    """open_profiles: profile folders whose own Chrome answers on DevTools."""
    calls = types.SimpleNamespace(attached=[], launched=[])
    cs = types.ModuleType("chrome_session")
    cs.own_devtools_port = lambda p: 9555 if Path(p) in [Path(x) for x in open_profiles] else None
    cs.debug_port = lambda store, account: 9400 + int(account)
    cs.launch_port = lambda preferred, log=None: preferred
    cs.owns_port = lambda port, profile: True
    cs.desktop_user_agent = lambda v: "UA"
    cs.oscompat = types.SimpleNamespace(detached_kwargs=lambda: {})

    def launch_profile_cmd(profile, port, headless=True, extra=()):
        calls.launched.append((Path(profile), port))
        return ["chrome"]
    cs.launch_profile_cmd = launch_profile_cmd

    def attach_to_profile(profile, port=None):
        calls.attached.append(Path(profile))
        return driver
    cs.attach_to_profile = attach_to_profile
    cs.end_session = lambda d, close_tab=True: None
    return cs, calls


class RelianceBrowserProfileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="h18s_rel_profiles_"))
        self.env = mock.patch.dict(os.environ, {"AUTOMATION_PROFILE_ROOT": str(self.root)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def make_profiles(self, *accounts):
        for n in accounts:
            (self.root / "reliance-digital" / f"account_{n}").mkdir(parents=True, exist_ok=True)
        return [self.root / "reliance-digital" / f"account_{n}" for n in accounts]

    def run_browser(self, cs):
        s = rs.RelianceScraper()
        with mock.patch.dict(sys.modules, {"chrome_session": cs}), mock.patch.object(rs.time, "sleep"), \
                mock.patch("subprocess.Popen") as popen:
            popen.return_value = mock.Mock(poll=mock.Mock(return_value=None))
            items = s.scrape_via_checkout_browser("usb type c cable", pages=1)
        return s, items

    def test_only_profile_2_open_window_is_used(self):
        (p2,) = self.make_profiles(2)
        driver = FakeDriver([ITEM])
        cs, calls = fake_chrome_session([p2], driver)
        s, items = self.run_browser(cs)
        self.assertEqual([i["slug"] for i in items], [ITEM["slug"]], s.browser_outcome)
        self.assertEqual(calls.attached, [p2])
        self.assertEqual(s.browser_outcome, "items")
        self.assertTrue(driver.visited and "/products?q=usb" in driver.visited[0])

    def test_only_profile_2_closed_is_started_on_its_own_port(self):
        (p2,) = self.make_profiles(2)
        cs, calls = fake_chrome_session([], FakeDriver([ITEM]))
        s, items = self.run_browser(cs)
        self.assertEqual(len(items), 1, s.browser_outcome)
        self.assertEqual(calls.launched, [(p2, 9402)])  # profile 2's own port, not profile 1's
        self.assertEqual(calls.attached, [p2])

    def test_open_window_wins_over_lower_numbered_profile(self):
        p1, p3 = self.make_profiles(1, 3)
        cs, calls = fake_chrome_session([p3], FakeDriver([ITEM]))
        self.run_browser(cs)
        self.assertEqual(calls.attached, [p3])
        self.assertEqual(calls.launched, [])  # nothing new started while a Reliance window is open

    def test_post_json_uses_open_profile_2(self):
        (p2,) = self.make_profiles(2)
        cs, calls = fake_chrome_session([p2], FakeDriver([]))
        s = rs.RelianceScraper()
        with mock.patch.dict(sys.modules, {"chrome_session": cs}):
            body = s._browser_post_json("/ext/raven-api/inventory/multi/articles-v2", {"articles": []})
        self.assertEqual(calls.attached, [p2])
        self.assertEqual(body["path"], "/ext/raven-api/inventory/multi/articles-v2")

    def test_no_reliance_profile_says_so_and_stays_blocked(self):
        denied = mock.Mock(status_code=403, text="<html><title>Access Denied</title></html>")
        denied.json.side_effect = ValueError("not json")
        s = rs.RelianceScraper()
        s.session = mock.Mock(); s.session.get.return_value = denied
        cs, _calls = fake_chrome_session([], FakeDriver([]))
        with mock.patch.dict(sys.modules, {"chrome_session": cs}), mock.patch.object(s, "validate_pincode"), \
                mock.patch.object(rs.RelianceScraper, "scrape_stealth_fallback", lambda self, q, pages=1: []), \
                mock.patch.object(rs.time, "sleep"):
            with self.assertRaises(RuntimeError) as cm:
                s.scrape_catalog("usb type c cable", pages=1)
        self.assertEqual(scraper_registry.classify_error(cm.exception), "BLOCKED_BY_STORE", str(cm.exception))
        self.assertIn("no Reliance Digital profile", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
