"""28 Dec 2026 (live test install, H15 issue F): "Check all sign-ins now" said "0 checked, 0 still signed in" on a fresh
install, because the pass only re-checked profiles already RECORDED signed in (copied / never-checked profiles were
skipped). A person pressing it means "check every profile I set up": every configured profile is checked, one at a
time, with the same window rules (busy store / profile already open = skipped). The 12-hourly background keep-alive
still opens only profiles recorded signed in. Nothing is contacted: fakes only."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402
import account_setup  # noqa: E402
import keep_signed_in as k  # noqa: E402


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="h18_signin_all_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "accounts.json").write_text(json.dumps({
            "amazon": [{"account": 1}, {"account": 2}], "croma": [{"account": 2}], "flipkart": []}))
        # only amazon 2 was ever recorded (signed out); amazon 1 and croma 2 were copied and never checked
        (self.tmp / "signin.json").write_text(json.dumps({"amazon:2": {"signed_in": False}}))
        for p in (mock.patch.dict(os.environ, {"AUTOMATION_ACCOUNTS_FILE": str(self.tmp / "accounts.json"),
                                               "SALEFOX_KEEPALIVE_DIR": str(self.tmp / "results")}),
                  mock.patch.object(account_setup, "SIGNIN_FILE", self.tmp / "signin.json")):
            p.start()
            self.addCleanup(p.stop)


class ConfiguredProfilesTests(_Base):
    def test_every_saved_profile_in_order(self):
        self.assertEqual(account_setup.configured_profiles("amazon"), [1, 2])
        self.assertEqual(account_setup.configured_profiles("croma"), [2])
        self.assertEqual(account_setup.configured_profiles("flipkart"), [])
        # the keep-alive's own list is unchanged: only profiles recorded signed in
        self.assertEqual(account_setup.signed_in_profiles("amazon"), [])


class ManualRunChecksEveryProfileTests(_Base):
    def _deps(self, checked, signed, factory=None):
        deps = (factory or k.manual_deps)()
        deps.busy = lambda s: (False, "")
        deps.in_use = lambda s, n: ""
        deps.sleep = lambda s: None
        deps.pause_s = 0

        def check(store, n):
            checked.append((store, n))
            return {"signed_in": signed.get((store, n), False)}
        deps.check = check
        return deps

    def test_fresh_install_checks_all_configured_profiles(self):
        checked = []
        out = k.run_once(self._deps(checked, {("amazon", 1): True}))
        self.assertEqual(checked, [("amazon", 1), ("amazon", 2), ("croma", 2)])  # one at a time, store order
        self.assertEqual(len(out["checked"]), 3)
        self.assertEqual(out["still_signed_in"], 1)
        # never recorded signed in = "not signed in", not "newly signed out at HH:MM"
        self.assertEqual(out["newly_signed_out"], [])
        self.assertEqual([(i["store"], i["account"]) for i in out["not_signed_in"]], [("amazon", 2), ("croma", 2)])
        self.assertIn("not signed in", out["not_signed_in"][0]["message"])
        self.assertEqual([r["was_signed_in"] for r in out["checked"]], [False, False, False])

    def test_profile_recorded_signed_in_that_is_now_out_is_newly_signed_out(self):
        (self.tmp / "signin.json").write_text(json.dumps({"amazon:1": {"signed_in": True}}))
        out = k.run_once(self._deps([], {}))
        self.assertEqual([(i["store"], i["account"]) for i in out["newly_signed_out"]], [("amazon", 1)])

    def test_window_rules_still_apply(self):
        checked = []
        deps = self._deps(checked, {})
        deps.in_use = lambda s, n: "a window of this store is open" if (s, n) == ("amazon", 1) else ""
        out = k.run_once(deps)
        self.assertEqual(checked, [("amazon", 2), ("croma", 2)])
        self.assertEqual(out["skipped"][0]["account"], 1)

    def test_start_manual_run_uses_every_configured_profile(self):
        checked = []
        orig = k.manual_deps

        def factory():
            return self._deps(checked, {}, factory=orig)
        with mock.patch.object(k, "manual_deps", factory):
            started = k.start_manual_run(by="admin")
            self.assertTrue(started["started"], started)
            for _ in range(100):
                if not k.manual_status()["running"]:
                    break
                time.sleep(0.05)
        self.assertIs(k.manual_deps, orig)
        self.assertEqual(checked, [("amazon", 1), ("amazon", 2), ("croma", 2)])

    def test_scheduled_pass_still_opens_only_signed_in_profiles(self):
        self.assertEqual(k.Deps().profiles("amazon"), [])


if __name__ == "__main__":
    unittest.main()
