"""People across stores, profile name + contact email, ready matrix, orders enrichment, keep-alive status / manual
check (18 Dec 2026). Temporary files inside data/_test_people_*; no store and no browser is opened."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "automation"))

import tests_support  # noqa: F401,E402  (API token for the test client)
import account_setup as a  # noqa: E402
import keep_signed_in as k  # noqa: E402

CLIENT = {"username": "clientone", "role": "client"}
ADMIN = {"username": "admin", "role": "admin"}


def _accounts():
    # Same phone on 4 stores with different numbers (the Amazon 7 / Croma 7 / JioMart 7 / Reliance 6 case), an email
    # login shared by 2 stores, a phone on one store only, and a client-owned pair.
    return {
        "_comment": "test",
        "amazon": [{"account": 1, "label": "Own", "email": "9000000041"},
                   {"account": 7, "label": "Client number 5", "email": "9000000042"},
                   {"account": 8, "label": "Client A", "email": "9000000043", "owner": "clientone"}],
        "flipkart": [{"account": 2, "label": "Mail ID", "email": "someone@rediffmail.com"},
                     {"account": 3, "label": "Solo", "email": "9000000044"}],
        "jiomart": [{"account": 7, "label": "Client number 5", "email": "+91 90000 00042"},
                    {"account": 8, "label": "Client A", "email": "9000000043", "owner": "clientone"}],
        "croma": [{"account": 7, "label": "Client number 5", "email": "9000000042"},
                  {"account": 4, "label": "Mail ID", "email": "Someone@Rediffmail.com"}],
        "reliance": [{"account": 6, "label": "Client number 5", "email": "9000000042"},
                     {"account": 1, "label": "Own", "email": "9000000041"}],
    }


class Base(unittest.TestCase):
    def setUp(self):
        (HERE / "data").mkdir(exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="_test_people_", dir=HERE / "data"))
        (self.tmp / "accounts.json").write_text(json.dumps(_accounts()))
        self.env = patch.dict(os.environ, {
            "AUTOMATION_ACCOUNTS_FILE": str(self.tmp / "accounts.json"),
            "SALEFOX_PEOPLE_FILE": str(self.tmp / "people.json"),
            "SALEFOX_CONTACT_EMAILS": str(self.tmp / "contact_emails.json"),
            "SALEFOX_ADDRESSES": str(self.tmp / "addresses.json"),
            "SALEFOX_PROFILE_BLOCKS": str(self.tmp / "blocks.json"),
            "SALEFOX_PROFILE_BLOCKS_OFF": "1",
            "AUTOMATION_CARDS_FILE": str(self.tmp / "cards.json"),
            "SALEFOX_KEEPALIVE_DIR": str(self.tmp / "keep"),
        })
        self.env.start()
        self.signin = patch.object(a, "SIGNIN_FILE", self.tmp / "signin.json")
        self.signin.start()

    def tearDown(self):
        self.signin.stop()
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_signin(self, data):
        (self.tmp / "signin.json").write_text(json.dumps(data))


class PeopleLinkingTests(Base):
    def test_suggestions_group_shared_logins_without_phones(self):
        groups = a.suggest_people()
        by_name = {g["name"]: g for g in groups}
        self.assertEqual(by_name["Client number 5"]["links"], {"amazon": 7, "jiomart": 7, "croma": 7, "reliance": 6})
        self.assertEqual(by_name["Client number 5"]["phone_last4"], "0042")
        self.assertEqual(by_name["Own"]["links"], {"amazon": 1, "reliance": 1})
        self.assertEqual(by_name["Mail ID"]["links"], {"flipkart": 2, "croma": 4})  # email match ignores case
        self.assertEqual(by_name["Mail ID"]["email"], "someone@rediffmail.com")
        self.assertNotIn("Solo", by_name)  # one store only: nothing to link
        self.assertNotIn("9000000042", json.dumps(groups))  # the full phone never leaves the server
        # biggest group first
        self.assertEqual(groups[0]["name"], "Client number 5")

    def test_client_sees_only_own_profiles_in_suggestions(self):
        names = [g["name"] for g in a.suggest_people(CLIENT)]
        self.assertEqual(names, ["Client A"])

    def test_accept_suggestions_creates_people_and_clears_them(self):
        (self.tmp / "contact_emails.json").write_text(json.dumps({"Reliance Digital": {"6": "c5@rediffmail.com"}}))
        out = a.accept_suggestions("all")
        self.assertEqual(out["errors"], [])
        self.assertEqual(len(out["created"]), 4)
        self.assertEqual(out["suggestions_left"], 0)
        people = {p["name"]: p for p in a.load_people()}
        self.assertEqual(people["Client number 5"]["phone"], "9000000042")
        self.assertEqual(people["Client number 5"]["email"], "c5@rediffmail.com")  # from the Reliance contact email
        self.assertEqual(people["Client number 5"]["links"]["reliance"], 6)
        if sys.platform != "win32":  # Windows: icacls instead of mode bits (test_private_files)
            self.assertEqual(oct((self.tmp / "people.json").stat().st_mode & 0o777), "0o600")
        listed = a.list_people()
        self.assertEqual(listed["suggestions"], [])
        view = next(p for p in listed["people"] if p["name"] == "Client number 5")
        self.assertEqual(view["phone"], "******0042")
        self.assertEqual(a.list_people(reveal=True)["people"][0]["phone"].isdigit(), True)

    def test_accept_one_key_only(self):
        key = next(g["key"] for g in a.suggest_people() if g["name"] == "Own")
        out = a.accept_suggestions([key])
        self.assertEqual([p["name"] for p in out["created"]], ["Own"])
        self.assertEqual(out["suggestions_left"], 3)

    def test_save_person_validation_and_unique_links(self):
        p = a.save_person({"name": "Testraj - Sample Studios", "phone": "+91 90000 00042", "email": "e@x.com",
                           "links": {"amazon": 7, "Reliance Digital": 6}})["person"]
        self.assertEqual(p["links"], {"amazon": 7, "reliance": 6})
        self.assertEqual(p["phone_last4"], "0042")
        self.assertEqual([x["label"] for x in p["profiles"]], ["Client number 5", "Client number 5"])
        for bad, words in (({"name": ""}, "name"), ({"name": "X", "phone": "12345"}, "10-digit"),
                           ({"name": "X", "email": "nope"}, "email"), ({"name": "X", "links": {"myntra": 1}}, "Unknown store"),
                           ({"name": "X", "links": {"amazon": 99}}, "not set up"),
                           ({"name": "X", "links": {"amazon": 7}}, "already belongs"),
                           ({"name": "testraj - sample studios"}, "already used")):
            with self.assertRaises(a.SetupError) as ctx:
                a.save_person(bad)
            self.assertIn(words, str(ctx.exception), bad)
        # update keeps the id; a 0 / empty link removes the store; phone/email kept when not sent
        upd = a.save_person({"id": p["id"], "name": "Testraj", "links": {"amazon": 0, "reliance": 6}})["person"]
        self.assertEqual((upd["id"], upd["links"], upd["phone_last4"], upd["email"]), (p["id"], {"reliance": 6}, "0042", "e@x.com"))
        self.assertEqual(a.delete_person(p["id"]), {"deleted": p["id"]})
        self.assertEqual(a.load_people(), [])

    def test_client_owner_rules(self):
        with self.assertRaises(PermissionError):
            a.save_person({"name": "Mine", "links": {"amazon": 7}}, CLIENT)  # the admin's profile
        mine = a.save_person({"name": "Mine", "links": {"amazon": 8, "jiomart": 8}}, CLIENT)["person"]
        self.assertEqual(mine["owner"], "clientone")
        admins = a.save_person({"name": "Admin's", "links": {"amazon": 7}})["person"]
        self.assertEqual([p["name"] for p in a.list_people(CLIENT)["people"]], ["Mine"])
        with self.assertRaises(PermissionError):
            a.save_person({"id": admins["id"], "name": "Taken over"}, CLIENT)
        with self.assertRaises(PermissionError):
            a.delete_person(admins["id"], CLIENT)


class ProfileEditTests(Base):
    def test_name_and_contact_email(self):
        out = a.save_profile("Reliance Digital", "6", name="  Testraj   - Studios ", email="c5@rediffmail.com")
        self.assertEqual((out["store"], out["account"], out["name"], out["contact_email"]),
                         ("reliance", 6, "Testraj - Studios", "c5@rediffmail.com"))
        # written where unified_automation._profile_contact_email reads it (engine brand + account as text)
        self.assertEqual(json.loads((self.tmp / "contact_emails.json").read_text()), {"Reliance Digital": {"6": "c5@rediffmail.com"}})
        row = next(r for r in json.loads((self.tmp / "accounts.json").read_text())["reliance"] if r["account"] == 6)
        self.assertEqual((row["label"], row["email"]), ("Testraj - Studios", "9000000042"))  # login ID untouched
        self.assertEqual(a.contact_email("reliance", 6), "c5@rediffmail.com")
        # name only: the email stays; empty email removes it
        a.save_profile("reliance", 6, name="New name")
        self.assertEqual(a.contact_email("reliance", 6), "c5@rediffmail.com")
        a.save_profile("reliance", 6, email="")
        self.assertEqual(a.contact_email("reliance", 6), "")
        self.assertEqual(json.loads((self.tmp / "contact_emails.json").read_text()), {})
        long = a.save_profile("amazon", 1, name="x" * 200)
        self.assertEqual(len(long["name"]), a.LABEL_MAX)

    def test_errors_and_owner(self):
        for args, words in ((("myntra", 1, "N"), "Unknown store"), (("amazon", "x", "N"), "number"),
                            (("amazon", 1, "  "), "Enter a name"), (("amazon", 1, None, "bad"), "not an email")):
            with self.assertRaises(a.SetupError) as ctx:
                a.save_profile(*args)
            self.assertIn(words, str(ctx.exception))
        with self.assertRaises(a.SetupError):
            a.save_profile("amazon", 5, "N")  # not set up (admin)
        with self.assertRaises(PermissionError):
            a.save_profile("amazon", 7, "N", user=CLIENT)
        self.assertEqual(a.save_profile("amazon", 8, "Mine", user=CLIENT)["name"], "Mine")

    def test_contact_email_falls_back_to_person(self):
        a.save_person({"name": "C5", "email": "person@x.com", "links": {"croma": 7, "reliance": 6}})
        self.assertEqual(a.contact_email("croma", 7), "person@x.com")
        a.save_profile("croma", 7, email="own@x.com")
        self.assertEqual(a.contact_email("Croma", "7"), "own@x.com")  # the profile's own email wins
        self.assertEqual(a.contact_email("amazon", 1), "")
        self.assertEqual(a.contact_email("nowhere", "x"), "")  # never raises

    def test_profiles_for_and_overview_carry_name_email_person(self):
        from accounts import profiles_for
        a.save_person({"name": "C5", "email": "person@x.com", "links": {"reliance": 6}})
        a.save_profile("reliance", 1, email="own@x.com")
        rows = {p["account"]: p for p in profiles_for("reliance")}
        self.assertEqual((rows[6]["name"], rows[6]["contact_email"], rows[6]["person"]["name"]),
                         ("Client number 5", "", "C5"))
        self.assertEqual(rows[6]["email"], "9000000042")  # still the login ID
        self.assertEqual((rows[1]["contact_email"], rows[1]["person"]), ("own@x.com", None))
        self.assertEqual(rows[2]["name"], "Profile 2")
        ov = a.overview()
        p6 = next(p for p in ov["stores"]["reliance"]["profiles"] if p["account"] == 6)
        self.assertEqual((p6["name"], p6["person"]["name"]), ("Client number 5", "C5"))


class ReadyMatrixTests(Base):
    def test_matrix_states(self):
        now = datetime(2026, 12, 18, 15, 0, 0)
        fmt = lambda d: d.strftime("%Y-%m-%d %H:%M:%S")
        (self.tmp / "addresses.json").write_text(json.dumps([{"id": "A-1", "pincode": "110001", "house": "AB-12C"}]))
        self.write_signin({
            "amazon:7": {"signed_in": True, "checked_at": fmt(now - timedelta(hours=2)),
                         "address": {"count": 1, "default": True, "pins": ["110001"], "read_at": fmt(now)}},
            "jiomart:7": {"signed_in": True, "checked_at": fmt(now - timedelta(hours=30))},
            "croma:7": {"signed_in": False, "checked_at": fmt(now - timedelta(hours=1))},
            "reliance:6": {"signed_in": True, "checked_at": fmt(now - timedelta(minutes=10))},
            "amazon:1": {"signed_in": True, "checked_at": fmt(now - timedelta(hours=1)),
                         "address": {"count": 0, "default": False, "pins": []}},
            "flipkart:3": {"watching": True, "signed_in": False},
        })
        (self.tmp / "blocks.json").write_text(json.dumps({
            "reliance:1": {"until": now.timestamp() + 3600, "reason": "card ending in 1111 is not saved on this account"}}))
        a.save_person({"name": "C5", "links": {"amazon": 7, "jiomart": 7, "croma": 7, "reliance": 6}})
        m = a.ready_matrix(now=now)
        row = m["people"][0]
        cells = row["stores"]
        self.assertIsNone(cells["flipkart"])
        self.assertEqual((row["ready"], row["total"]), (1, 4))
        self.assertTrue(cells["amazon"]["ready"])
        self.assertEqual(cells["amazon"]["signin"]["status"], "signed_in")
        self.assertEqual(cells["amazon"]["signin"]["age_hours"], 2.0)
        self.assertEqual((cells["amazon"]["address"]["saved"], cells["amazon"]["address"]["matches_book"]), (True, True))
        self.assertEqual(cells["jiomart"]["signin"]["status"], "stale")
        self.assertIn("unknown — check", cells["jiomart"]["signin"]["text"])
        self.assertFalse(cells["jiomart"]["ready"])
        self.assertEqual(cells["croma"]["signin"]["status"], "signed_out")
        rel = cells["reliance"]
        self.assertEqual((rel["email"]["needed"], rel["email"]["present"]), (True, False))
        self.assertIn("needs a contact email", rel["problems"])
        self.assertIsNone(rel["address"]["saved"])  # Reliance addresses are not read at sign-in
        unlinked = {(c["store"], c["account"]): c for c in m["unlinked"]}
        self.assertNotIn(("amazon", 7), unlinked)
        self.assertEqual(unlinked[("amazon", 1)]["address"]["saved"], False)
        self.assertEqual(unlinked[("flipkart", 3)]["signin"]["status"], "signing_in")
        self.assertEqual(unlinked[("flipkart", 2)]["signin"]["status"], "never_checked")
        self.assertEqual(unlinked[("flipkart", 2)]["email"]["source"], "login")
        r1 = unlinked[("reliance", 1)]
        self.assertTrue(r1["skip"]["skipped"])
        self.assertFalse(r1["card"]["saved_on_store"])
        s = m["summary"]
        self.assertEqual(s["profiles"], 11)
        self.assertEqual((s["ready"], s["stale"], s["signed_out"], s["skipped"]), (1, 1, 1, 1))
        self.assertEqual(s["address_missing"], 1)
        self.assertEqual(s["email_missing"], 2)
        # a contact email (profile or person) makes Reliance ready on that point
        a.save_profile("reliance", 6, email="c5@x.com")
        rel = a.ready_matrix(now=now)["people"][0]["stores"]["reliance"]
        self.assertTrue(rel["ready"], rel["problems"])
        self.assertEqual(rel["email"]["source"], "profile")

    def test_client_sees_only_own(self):
        m = a.ready_matrix(CLIENT)
        self.assertEqual({(c["store"], c["account"]) for c in m["unlinked"]}, {("amazon", 8), ("jiomart", 8)})


class KeepAliveStatusTests(Base):
    def test_last_run_reads_newest_file(self):
        self.assertIsNone(k.last_run())
        d = self.tmp / "keep"
        d.mkdir()
        (d / "2026-12-17.json").write_text(json.dumps({"runs": [{"status": "done", "checked": []}]}))
        (d / "2026-12-18.json").write_text(json.dumps({"runs": [
            {"status": "skipped_busy", "checked": []},
            {"status": "done", "started_at": "2026-12-18 08:00:00", "finished_at": "2026-12-18 08:10:00",
             "checked": [{"store": "croma", "account": 7, "signed_in": False}, {"store": "amazon", "account": 7, "signed_in": True}],
             "skipped": [{"store": "flipkart", "account": 2}], "still_signed_in": 1,
             "newly_signed_out": [{"store": "croma", "account": 7, "at": "08:05"}]}]}))
        last = k.last_run()
        self.assertEqual((last["status"], last["checked"], last["still_signed_in"], last["skipped"]), ("done", 2, 1, 1))
        self.assertEqual(last["newly_signed_out"][0]["account"], 7)

    def test_manual_run_refused_when_busy_and_runs_when_idle(self):
        busy = lambda: k.Deps(busy=lambda s: (s == "amazon", "Amazon is awaiting_bank"), profiles=lambda s: [1],
                              check=lambda s, n: self.fail("must not check"), sleep=lambda x: None)
        out = k.start_manual_run("admin", busy)
        self.assertEqual((out["started"], out["status"]), (False, "skipped_busy"))
        self.assertIn("Amazon is awaiting_bank", out["reason"])
        checked = []
        idle = lambda: k.Deps(stores=("croma",), busy=lambda s: (False, ""), profiles=lambda s: [7],
                              in_use=lambda s, n: "", check=lambda s, n: checked.append((s, n)) or {"signed_in": False},
                              sleep=lambda x: None, pause_s=0)
        out = k.start_manual_run("admin", idle)
        self.assertTrue(out["started"])
        k._manual["thread"].join(5)
        self.assertEqual(checked, [("croma", 7)])
        st = k.manual_status()
        self.assertFalse(st["running"])
        self.assertEqual(st["result"]["newly_signed_out"][0]["account"], 7)
        self.assertFalse(k.scheduler_running())  # the scheduler is never switched on by a manual run


class RouteTests(Base):
    @classmethod
    def setUpClass(cls):
        from app import app
        app.config.update(TESTING=True)
        cls.app = app

    def setUp(self):
        super().setUp()
        self.orders_env = patch.dict(os.environ, {"AUTOMATION_ORDERS_LOG": str(self.tmp / "orders.csv"),
                                                  "SALEFOX_DB": str(self.tmp / "t.sqlite3")})
        self.orders_env.start()
        self.c = tests_support.use_authed_client(self.app).test_client()

    def tearDown(self):
        self.orders_env.stop()
        super().tearDown()

    def as_client(self):
        return patch("security.current_user", return_value=dict(CLIENT))

    def test_people_routes(self):
        r = self.c.get("/api/setup/people")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()["suggestions"]), 4)
        r = self.c.post("/api/setup/people", json={"action": "accept_suggestions", "keys": "all"})
        self.assertEqual((r.status_code, len(r.get_json()["created"])), (200, 4))
        pid = r.get_json()["created"][0]["id"]
        r = self.c.post("/api/setup/people", json={"id": pid, "name": "Renamed"})
        self.assertEqual((r.status_code, r.get_json()["person"]["name"]), (200, "Renamed"))
        self.assertEqual(self.c.post("/api/setup/people", json={"name": ""}).status_code, 400)
        self.assertEqual(self.c.post("/api/setup/people", json={"action": "nope"}).status_code, 400)
        self.assertEqual(self.c.post("/api/setup/people", data="x").status_code, 400)
        body = json.dumps(self.c.get("/api/setup/people").get_json())
        self.assertNotIn("9000000042", body)
        self.assertIn("9000000042", json.dumps(self.c.get("/api/setup/people?reveal=1").get_json()))
        with self.as_client():
            r = self.c.get("/api/setup/people")
            self.assertEqual(r.get_json()["people"], [])  # the admin's people are not shown
            r = self.c.post("/api/setup/people", json={"id": pid, "name": "Mine now"})
            self.assertEqual(r.status_code, 403)
            r = self.c.post("/api/setup/people", json={"action": "delete", "id": pid})
            self.assertEqual(r.status_code, 403)
            r = self.c.post("/api/setup/people", json={"name": "Mine", "links": {"amazon": 7}})
            self.assertEqual(r.status_code, 403)
        self.assertEqual(self.c.post("/api/setup/people", json={"action": "delete", "id": pid}).status_code, 200)

    def test_profile_route(self):
        r = self.c.post("/api/setup/profile", json={"store": "reliance", "account": 6, "name": "C5", "email": "c5@x.com"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"store": "reliance", "account": 6, "name": "C5", "contact_email": "c5@x.com",
                                        "person": None})
        self.assertEqual(self.c.post("/api/setup/profile", json={"store": "reliance", "account": 6, "email": "x"}).status_code, 400)
        with self.as_client():
            r = self.c.post("/api/setup/profile", json={"store": "reliance", "account": 6, "name": "Mine"})
            self.assertEqual(r.status_code, 403)

    def test_ready_route(self):
        r = self.c.get("/api/setup/ready")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["summary"]["profiles"], 11)
        with self.as_client():
            self.assertEqual(self.c.get("/api/setup/ready").get_json()["summary"]["profiles"], 2)

    def test_keep_signed_in_routes(self):
        r = self.c.get("/api/setup/keep-signed-in")
        self.assertEqual(r.status_code, 200)
        j = r.get_json()
        self.assertIn("last_run", j)
        self.assertIn("manual", j)
        self.assertFalse(j["scheduler_running"])
        with self.as_client():
            self.assertEqual(self.c.post("/api/setup/keep-signed-in/run").status_code, 403)
        with patch.object(k, "start_manual_run", return_value={"started": False, "status": "skipped_busy",
                                                                "reason": "Amazon is running"}) as m:
            r = self.c.post("/api/setup/keep-signed-in/run")
            self.assertEqual(r.status_code, 409)
            m.assert_called_once()
        with patch.object(k, "start_manual_run", return_value={"started": True, "status": "started"}):
            self.assertEqual(self.c.post("/api/setup/keep-signed-in/run").status_code, 202)

    def test_orders_get_profile_name_and_person(self):
        import order_log
        a.save_person({"name": "C5", "links": {"reliance": 6, "amazon": 7}})
        a.save_profile("amazon", 1, name="Own 9000000041")
        order_log.append_order({"store": "Reliance Digital", "account": "6", "product_name": "p1", "status": "Failed"})
        order_log.append_order({"store": "Amazon", "account": "1", "product_name": "p2", "status": "Failed"})
        order_log.append_order({"store": "Amazon", "account": "", "product_name": "p3", "status": "Failed"})
        rows = {r["product_name"]: r for r in self.c.get("/api/orders").get_json()["orders"]}
        self.assertEqual((rows["p1"]["profile_name"], rows["p1"]["person"]), ("Client number 5", "C5"))
        self.assertTrue(rows["p1"]["person_id"].startswith("P-"))
        self.assertEqual((rows["p2"]["profile_name"], rows["p2"]["person"]), ("Own 90******41", ""))  # masked view
        self.assertEqual((rows["p3"]["profile_name"], rows["p3"]["person"]), ("", ""))
        revealed = {r["product_name"]: r for r in self.c.get("/api/orders?reveal=1").get_json()["orders"]}
        self.assertEqual(revealed["p2"]["profile_name"], "Own 9000000041")


if __name__ == "__main__":
    unittest.main()
