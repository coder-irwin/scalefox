"""17 Dec 2026: /api/build-info is public and names the hashed bundle from DIST_DIR/index.html (read fresh each call)."""
import tempfile
import unittest
from pathlib import Path

import tests_support  # noqa: F401  (sets SALEFOX_API_TOKEN for this process)
from flask.testing import FlaskClient

import app as app_module
import security

BASE = "http://127.0.0.1:5077"
INDEX = """<!doctype html><html><head>
<script type="module" crossorigin src="/assets/{name}"></script>
<link rel="stylesheet" crossorigin href="/assets/index-DRl4WazV.css">
</head><body><div id="root"></div></body></html>"""


class RawClient(FlaskClient):
    """No token: what the page sends before (or without) signing in."""


class BuildInfoTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dist = Path(self._tmp.name)
        self._old_dist = app_module.DIST_DIR
        app_module.DIST_DIR = self.dist
        app_module.app.test_client_class = RawClient
        self.client = app_module.app.test_client()

    def tearDown(self):
        app_module.DIST_DIR = self._old_dist
        self._tmp.cleanup()

    def _write(self, name):
        (self.dist / "index.html").write_text(INDEX.format(name=name), encoding="utf-8")

    def test_listed_as_public(self):
        self.assertIn("/api/build-info", security.PUBLIC_PATHS)

    def test_public_and_returns_bundle_name(self):
        self._write("index-DEvDzYkR.js")
        r = self.client.get("/api/build-info", base_url=BASE)  # no X-SaleFox-Token header
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["frontend"], "index-DEvDzYkR.js")
        self.assertTrue(body["backend_started"])
        self.assertEqual(body["version"], f"index-DEvDzYkR.js|{body['backend_started']}")
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")

    def test_rebuild_is_noticed_without_restart(self):
        self._write("index-AAAAAAAA.js")
        first = self.client.get("/api/build-info", base_url=BASE).get_json()
        self._write("index-BBBBBBBB.js")
        second = self.client.get("/api/build-info", base_url=BASE).get_json()
        self.assertEqual(second["frontend"], "index-BBBBBBBB.js")
        self.assertNotEqual(first["version"], second["version"])
        self.assertEqual(first["backend_started"], second["backend_started"])

    def test_missing_index_gives_empty_frontend(self):
        r = self.client.get("/api/build-info", base_url=BASE)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["frontend"], "")

    def test_other_api_routes_still_need_token(self):
        self.assertEqual(self.client.get("/api/orders", base_url=BASE).status_code, 401)


if __name__ == "__main__":
    unittest.main()
