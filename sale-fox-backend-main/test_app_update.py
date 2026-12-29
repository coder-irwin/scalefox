"""In-app update (step 12) + single-user local defaults (step 14), 27 Dec 2026.

The installed updater is either tests_data/fake_update.py or a copy of the REAL updater/update.py in a temporary
install root (its GitHub source is the unconfigured placeholder, so nothing is fetched; Popen is mocked so nothing is
started). No real install, LaunchAgent, GitHub or live app is touched."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "automation"))
import tests_support  # noqa: E402,F401
import app_update  # noqa: E402


class InstalledCase(unittest.TestCase):
    updater_source = HERE / "tests_data" / "fake_update.py"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="s12_update_"))
        self.home, self.data = self.tmp / "Scalefox", self.tmp / "ScalefoxData"
        self.home.mkdir()
        self.data.mkdir()
        shutil.copy(self.updater_source, self.home / "update.py")
        self.env = patch.dict(os.environ, {"SCALEFOX_HOME": str(self.home), "SALEFOX_DATA_DIR": str(self.data)})
        self.env.start()
        app_update._cache.update(module=None, key=None, check=None, checked=0.0)
        self.busy = patch.object(app_update, "busy_reasons", return_value=[])
        self.busy.start()

    def tearDown(self):
        self.busy.stop()
        self.env.stop()

    def calls(self):
        try:
            return [json.loads(l) for l in (self.home / "calls.jsonl").read_text().splitlines()]
        except OSError:
            return []

    def wait_done(self, timeout=10):
        end = time.time() + timeout
        while (self.home / "RUNNING").exists() and time.time() < end:
            time.sleep(0.05)
        self.assertFalse((self.home / "RUNNING").exists())


class DeveloperCheckoutTests(unittest.TestCase):
    def test_no_install_root_means_git(self):
        with patch.dict(os.environ, {"SCALEFOX_HOME": ""}):
            st = app_update.status()
            self.assertFalse(st["installed"])
            self.assertFalse(st["update_available"])
            self.assertIn("updates come from git", st["message"])
            self.assertEqual(st["current"], __import__("app_paths").version())
            with self.assertRaises(app_update.UpdateRefused) as ctx:
                app_update.apply()
            self.assertIn("git", str(ctx.exception))

    def test_home_without_update_py_is_not_installed(self):
        with patch.dict(os.environ, {"SCALEFOX_HOME": tempfile.mkdtemp(prefix="s12_nohome_")}):
            self.assertIsNone(app_update.install_root())


class StatusTests(InstalledCase):
    def test_update_available_is_cached(self):
        st = app_update.status()
        self.assertTrue(st["installed"])
        self.assertTrue(st["update_available"])
        self.assertEqual((st["latest"], st["installed_tag"]), ("v1.3.0", "v1.2.0"))
        self.assertTrue(st["can_update"])
        self.assertEqual(st["message"], "Update available v1.3.0")
        app_update.status()
        self.assertEqual(sum(c["call"] == "check" for c in self.calls()), 1)  # cached: GitHub is asked once
        app_update.status(refresh=True)
        self.assertEqual(sum(c["call"] == "check" for c in self.calls()), 2)

    def test_up_to_date_and_offline(self):
        (self.home / "latest.txt").write_text("v1.2.0")
        st = app_update.status()
        self.assertFalse(st["update_available"])
        self.assertTrue(st["message"].startswith("Up to date"))
        (self.home / "latest.txt").write_text("error")
        st = app_update.status(refresh=True)
        self.assertFalse(st["update_available"])
        self.assertIn("could not reach GitHub", st["check_error"])
        self.assertIn("Could not check", st["message"])

    def test_busy_store_blocks_the_button(self):
        with patch.object(app_update, "busy_reasons", return_value=["Flipkart is busy"]):
            st = app_update.status()
            self.assertTrue(st["update_available"])
            self.assertFalse(st["can_update"])
            self.assertEqual(st["busy"], ["Flipkart is busy"])
            with self.assertRaises(app_update.UpdateRefused) as ctx:
                app_update.apply()
            self.assertIn("Flipkart is busy", str(ctx.exception))
        self.assertFalse(any(c["call"] == "spawn" for c in self.calls()))

    def test_broken_update_py_does_not_break_the_dashboard(self):
        (self.home / "update.py").write_text("raise RuntimeError('half copied')\n")
        st = app_update.status()
        self.assertTrue(st["installed"])
        self.assertFalse(st["can_update"])
        self.assertIn("could not be loaded", st["error"])

    def test_busy_reasons_reads_every_engine(self):
        self.busy.stop()
        try:
            import unified_automation as ua
            e = ua.ENGINES["amazon"]
            old = e.state["status"]
            e.state["status"] = "awaiting_bank"
            try:
                self.assertIn("Amazon is busy", app_update.busy_reasons())
            finally:
                e.state["status"] = old
        finally:
            self.busy.start()


class ApplyTests(InstalledCase):
    def test_apply_spawns_and_the_result_is_shown(self):
        venv = self.home / "launcher-venv" / "bin"
        venv.mkdir(parents=True)
        (venv / "python").write_text("")
        out = app_update.apply()
        self.assertTrue(out["started"])
        self.assertEqual(out["pid"], 4242)
        spawn = [c for c in self.calls() if c["call"] == "spawn"]
        self.assertEqual(spawn[0]["python"], str(venv / "python"))  # the launcher's venv, never pruned by updates
        self.wait_done()
        st = app_update.status()
        self.assertEqual(st["result"]["headline"], "Updated to v1.3.0")
        self.assertFalse(st["update_running"])
        prog = app_update.progress()
        self.assertTrue(any("[backup]" in l for l in prog["log"]))
        self.assertEqual(prog["state"], "ok")

    def test_rollback_result_and_running_refusal(self):
        (self.home / "outcome.txt").write_text("rollback")
        (self.home / "delay.txt").write_text("0.2")
        app_update.apply()
        st = app_update.status()
        self.assertTrue(st["update_running"])
        self.assertFalse(st["can_update"])
        self.assertTrue(st["message"].startswith("Updating"))
        with self.assertRaises(app_update.UpdateRefused) as ctx:
            app_update.apply()
        self.assertIn("already running", str(ctx.exception))
        self.wait_done()
        res = app_update.status()["result"]
        self.assertTrue(res["rolled_back"])
        # 28 Dec 2026: short headline; the raw reason only in the folded details
        self.assertEqual(res["headline"], "Update to v1.3.0 failed - your data was kept")
        self.assertEqual(res["subline"], "Rolled back to v1.2.0.")
        self.assertEqual(res["details"], "v1.3.0 did not answer /health within 90 s")

    def test_traceback_never_reaches_the_headline(self):
        (self.home / "outcome.txt").write_text("traceback")
        app_update.apply()
        self.wait_done()
        res = app_update.status()["result"]
        self.assertEqual(res["headline"], "Update to v1.3.0 failed - your data was kept")
        self.assertNotIn("Traceback", res["headline"] + res["subline"])
        self.assertIn("Traceback (most recent call last)", res["details"])
        self.assertNotRegex(res["details"], r"/Users/[^/~]|/home/[^/~]")  # any home folder shown as ~

    def test_headlines(self):
        base = {"updated_at": "2026-12-28 10:00:00"}
        S = app_update.summarize
        self.assertEqual(S({**base, "state": "ok", "result": {"changed": True, "to": "v2.0.0"}})["headline"],
                         "Updated to v2.0.0")
        self.assertEqual(S({**base, "state": "failed", "result": {"rolled_back": True, "from": "v1.9.0"}})["headline"],
                         "Rolled back to v1.9.0")
        self.assertEqual(S({**base, "state": "refused", "result": {"reason": "Flipkart is busy"}})["headline"],
                         "Update not started: Flipkart is busy")
        long = S({**base, "state": "refused", "result": {"reason": "x\n  File \"/Users/a/b.py\"\nValueError: y"}})
        self.assertEqual(long["headline"], "Update not started - nothing was changed")
        self.assertIn("ValueError", long["details"])
        self.assertEqual(S({**base, "state": "failed", "result": {}})["headline"], "Update failed - your data was kept")

    def test_plain_advice_is_shown_unfolded(self):
        """29 Dec 2026 (client, self-test failure v1.0.3 -> v1.0.6): the updater's plain words (not installed, running
        version unchanged, Send logs, Setup link) are shown as `advice`, outside the folded Details; never a
        traceback or a home folder."""
        base = {"updated_at": "2026-12-29 14:42:01", "state": "failed"}
        plain = ("The update to v1.0.7 was not installed: it failed its safety check (self-test) on this computer. "
                 "Scalefox v1.0.6 is still running, unchanged, and your data was not touched.")
        res = app_update.summarize({**base, "result": {"to": "v1.0.7", "from": "v1.0.6", "user_message": plain,
                                                       "reason": plain + "\n\nTechnical detail: Traceback ..."}})
        self.assertEqual(res["advice"], plain)
        self.assertEqual(res["headline"], "Update to v1.0.7 failed - your data was kept")
        bad = app_update.summarize({**base, "result": {"to": "v1.0.7", "user_message":
                                                       'Traceback (most recent call last):\n  File "/Users/a/x.py"'}})
        self.assertEqual(bad["advice"], "")
        self.assertEqual(app_update.summarize({**base, "result": {"to": "v1.0.7"}})["advice"], "")

    def test_progress_tail_is_bounded(self):
        logs = self.data / "logs"
        logs.mkdir()
        (logs / "update.log").write_text("".join(f"2026-12-27 10:00:00 INFO line {i}\n" for i in range(500)))
        prog = app_update.progress(lines=10)
        self.assertEqual(len(prog["log"]), 10)
        self.assertTrue(prog["log"][-1].endswith("line 499"))


class StatusFileReadTests(InstalledCase):
    """28 Dec 2026 (H12 open item): update_status.json is read open-read-close, a half-written file never blanks the
    dashboard (last good status is kept), and no handle stays open that would block the updater's os.replace."""

    def write_status(self, text):
        (self.home / "update_status.json").write_text(text, encoding="utf-8")

    def test_half_written_file_keeps_the_last_good_status(self):
        app_update._last_status.clear()
        self.write_status(json.dumps({"state": "ok", "updated_at": "2026-12-28 10:00:00",
                                      "result": {"changed": True, "to": "v1.3.0"}}))
        self.assertEqual(app_update.status()["result"]["headline"], "Updated to v1.3.0")
        for broken in ('{"state": "running", "step": "fet', "", "\xff"):
            self.write_status(broken)
            with patch.object(app_update.time, "sleep") as sleep:
                st = app_update.status()
                prog = app_update.progress()
            self.assertEqual(st["result"]["headline"], "Updated to v1.3.0", repr(broken))
            self.assertEqual(prog["state"], "ok", repr(broken))
            self.assertEqual(sleep.call_count, 2 * (app_update.STATUS_READ_TRIES - 1), "retried briefly, then kept")

    def test_missing_file_is_empty_and_a_retry_can_succeed(self):
        app_update._last_status.clear()
        path = self.home / "update_status.json"
        self.assertEqual(app_update.read_status_file(path), {})
        reads = iter([b'{"state": "runn', b'{"state": "running", "percent": 40}'])
        real_open = open

        def fake_open(p, mode="r", *a, **kw):
            if str(p) == str(path) and "b" in mode:
                from io import BytesIO
                return BytesIO(next(reads))
            return real_open(p, mode, *a, **kw)

        with patch("builtins.open", side_effect=fake_open), patch.object(app_update.time, "sleep"):
            self.assertEqual(app_update.read_status_file(path), {"state": "running", "percent": 40})

    def test_no_handle_is_left_open(self):
        path = self.home / "update_status.json"
        self.write_status('{"state": "running"}')
        opened = []
        real_open = open

        def spy(p, *a, **kw):
            fh = real_open(p, *a, **kw)
            if str(p) == str(path):
                opened.append(fh)
            return fh

        with patch("builtins.open", side_effect=spy):
            app_update.read_status_file(path)
        self.assertTrue(opened)
        self.assertTrue(all(fh.closed for fh in opened))
        tmp = self.home / "update_status.json.new"
        tmp.write_text('{"state": "ok"}')
        os.replace(tmp, path)  # what the updater does right after
        self.assertEqual(app_update.read_status_file(path), {"state": "ok"})


class RealUpdaterTests(InstalledCase):
    """The same calls against a copy of the real updater/update.py (signature check; no network, nothing started)."""
    updater_source = HERE.parent / "updater" / "update.py"

    def test_status_with_the_real_updater(self):
        # hermetic: the real updater's REPO is the published repo now, so the test sets a placeholder back and
        # blocks the network; a GitHub request here would be a bug in the test (and flaky offline)
        module = app_update.load_updater(self.home)
        with patch.object(module, "REPO", "OWNER/scalefox"), \
                patch.object(module.urllib.request, "urlopen",
                             side_effect=AssertionError("tests must not reach the network")) as urlopen:
            st = app_update.status()
        urlopen.assert_not_called()
        self.assertTrue(st["installed"])
        self.assertFalse(st["update_available"])
        self.assertIn("not configured", st["check_error"])  # placeholder repo: nothing was fetched
        self.assertFalse(st["update_running"])

    def test_apply_with_the_real_updater_spawns_update_py_detached(self):
        module = app_update.load_updater(self.home)
        with patch.object(module.subprocess, "Popen") as popen:
            popen.return_value = MagicMock(pid=999)
            out = app_update.apply()
        self.assertEqual(out["pid"], 999)
        cmd, kw = popen.call_args[0][0], popen.call_args[1]
        self.assertEqual(cmd[1:], [str((self.home / "update.py").resolve()), "--apply"])
        self.assertTrue(kw.get("start_new_session") or kw.get("creationflags"))
        self.assertTrue((self.data / "logs" / "update-run.log").exists())  # the data root's logs/, not elsewhere


class RouteTests(InstalledCase):
    def setUp(self):
        super().setUp()
        import app as appmod
        self.appmod = appmod
        self.client = tests_support.use_authed_client(appmod.app).test_client()

    def test_routes(self):
        r = self.client.get("/api/update/status")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["latest"], "v1.3.0")
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        with patch.object(self.appmod, "_is_admin", return_value=False):
            self.assertEqual(self.client.post("/api/update/apply", json={}).status_code, 403)
        self.assertFalse(any(c["call"] == "spawn" for c in self.calls()))
        r = self.client.post("/api/update/apply", json={})
        self.assertEqual(r.status_code, 202, r.get_json())
        self.wait_done()
        r = self.client.get("/api/update/progress")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["result"]["to"], "v1.3.0")
        with patch.object(app_update, "busy_reasons", return_value=["JioMart is busy"]):
            r = self.client.post("/api/update/apply", json={})
        self.assertEqual(r.status_code, 409)
        self.assertIn("JioMart", r.get_json()["error"])

    def test_routes_need_the_token(self):
        from flask.testing import FlaskClient
        self.appmod.app.test_client_class = FlaskClient
        try:
            c = self.appmod.app.test_client()
            for method, path in (("get", "/api/update/status"), ("post", "/api/update/apply"), ("get", "/api/update/progress"),
                                 ("put", "/api/settings/light-mode")):
                self.assertEqual(getattr(c, method)(path, base_url="http://127.0.0.1:5077", json={}).status_code, 401, path)
        finally:
            tests_support.use_authed_client(self.appmod.app)


class PortHostTests(unittest.TestCase):
    def setUp(self):
        import app as appmod
        self.app = appmod

    def test_port_order(self):
        rp = self.app.resolve_port
        self.assertEqual(rp([], {}, {}), 5077)
        self.assertEqual(rp([], {}, {"port": 5100}), 5100)
        self.assertEqual(rp([], {"PORT": "5200"}, {"port": 5100}), 5200)
        self.assertEqual(rp([], {"SCALEFOX_PORT": "5300", "PORT": "5200"}, {"port": 5100}), 5300)
        self.assertEqual(rp(["--port", "5400"], {"SCALEFOX_PORT": "5300"}, {}), 5400)
        self.assertEqual(rp(["--port=5401"], {}, {}), 5401)
        self.assertEqual(rp([], {"SCALEFOX_PORT": "nope", "PORT": "99999"}, {"port": True}), 5077)  # invalid skipped
        with self.assertRaises(SystemExit):
            rp(["--port", "x"], {}, {})

    def test_host_is_local_by_default(self):
        self.assertEqual(self.app.resolve_host({}, {}), "127.0.0.1")
        self.assertEqual(self.app.resolve_host({}, {"host": "127.0.0.1"}), "127.0.0.1")
        self.assertEqual(self.app.resolve_host({"HOST": "0.0.0.0"}, {"host": "127.0.0.1"}), "0.0.0.0")

    def test_main_serves_on_the_resolved_port_and_starts_the_idle_closer(self):
        import light_mode
        served = {}
        fake_waitress = MagicMock()
        fake_waitress.serve.side_effect = lambda app, host, port, threads: served.update(host=host, port=port)
        stubs = {name: MagicMock() for name in ("bulk_runner", "store_health", "daily_report", "order_tracking",
                                                 "rehearsals", "waitress")}
        stubs["waitress"] = fake_waitress
        stubs["bulk_runner"].recover_interrupted.return_value = 0
        env = {"SALEFOX_SERVER": "waitress", "SCALEFOX_PORT": "", "PORT": "", "HOST": ""}
        with patch.dict(sys.modules, stubs), patch.dict(os.environ, env), \
                patch.object(self.app.price_watch, "start_scheduler"), \
                patch.object(light_mode, "start_idle_closer") as closer, \
                patch.object(self.app, "_settings_json", return_value={"port": 5123, "host": "127.0.0.1"}):
            self.app.main([])
            self.assertEqual(os.environ["PORT"], "5123")  # security.py allows this port's Host header
        self.assertEqual(served, {"host": "127.0.0.1", "port": 5123})
        closer.assert_called_once()

    def test_health_reports_the_version(self):
        c = tests_support.use_authed_client(self.app.app).test_client()
        body = c.get("/health").get_json()
        self.assertEqual(body["status"], "ok")
        self.assertIn("version", body)


class GstWorkerTokenTests(unittest.TestCase):
    def test_worker_calls_its_own_port_with_the_token(self):
        import price_breakdown as pb
        import security
        with patch.dict(os.environ, {"PORT": "5123", "SCALEFOX_PORT": "5999"}):
            self.assertEqual(pb.app_api_base(), "http://127.0.0.1:5123")
        with patch.dict(os.environ, {"PORT": "", "SCALEFOX_PORT": ""}):
            self.assertEqual(pb.app_api_base(), "http://127.0.0.1:5077")
        self.assertEqual(pb.app_api_headers()[security.HEADER], security.get_token())

    def test_gst_check_worker_sends_the_token(self):
        import price_breakdown as pb
        import security
        sent = []

        class Resp:
            def __init__(self, body):
                self.body = body
            def read(self):
                return self.body
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake_open(req, timeout=0):
            sent.append((req.full_url, dict(req.header_items())))
            if req.full_url.endswith("/start"):
                return Resp(b'{"error": "stop here"}')
            return Resp(b"{}")
        opener = MagicMock()
        opener.open.side_effect = fake_open
        done = []
        with patch.dict(os.environ, {"PORT": "5123"}), \
                patch("urllib.request.build_opener", return_value=opener), \
                patch.object(pb, "_save_gst", side_effect=lambda k, v: done.append(v)):
            pb.start_gst_check("https://www.flipkart.com/x/p/itm1", account=1, gstin="27AAPFU0939F1ZV", product_name="x")
            end = time.time() + 10
            while len(done) < 2 and time.time() < end:
                time.sleep(0.05)
        self.assertTrue(sent)
        for url, headers in sent:
            self.assertTrue(url.startswith("http://127.0.0.1:5123/api/automation/flipkart"), url)
            tok = {k.lower(): v for k, v in headers.items()}.get(security.HEADER.lower())
            self.assertEqual(tok, security.get_token())


if __name__ == "__main__":
    unittest.main()
