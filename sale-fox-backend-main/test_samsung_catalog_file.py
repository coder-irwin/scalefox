"""A bad saved catalog file never crashes the app (client 28 Dec: GET /api/brands/samsung/status ->
JSONDecodeError "Expecting ',' delimiter" in _read_products, the Samsung scraper's file read while half written).

* app._read_products: a truncated / non-JSON / wrong-type / non-UTF-8 file is "no catalog" (count 0), a warning is
  logged once and a .bad copy is kept next to it; rows that are not objects are dropped. Every store, every reader
  (status, products, all products, export, per-query results).
* the Samsung scraper writes its catalog atomically (temp file + replace), so a reader never sees half a file, and its
  own fallback reader survives the same bad files.
Temporary catalog folder only; no network, no Chrome.
"""
import json
import logging
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402
import app as appmod  # noqa: E402

BAD = {
    "truncated": b'[{"title": "Galaxy S24", "price_num": 74999},\n {"title": "Galaxy',
    "missing comma": b'[{"title": "a" "price": 1}]',
    "object not list": b'{"products": [{"title": "a"}]}',
    "string": b'"just text"',
    "empty": b"",
    "not utf-8": b"\xff\xfe\x00[\x00{\x00",
}


class CatalogBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="samsung_catalog_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        p = patch.object(appmod, "DATA_DIR", self.root)
        p.start()
        self.addCleanup(p.stop)
        self.client = tests_support.use_authed_client(appmod.app).test_client()

    def plant(self, slug, raw, query=""):
        f = appmod._query_file(slug, query) if query else appmod._data_file(slug, "json")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(raw)
        return f


class AppReaders(CatalogBase):
    def test_samsung_status_survives_every_bad_file(self):
        for why, raw in BAD.items():
            with self.subTest(why):
                f = self.plant("samsung", raw)
                bad = f.with_name(f.name + ".bad")
                if bad.exists():
                    bad.unlink()
                with self.assertLogs("unified-scraper", level="WARNING") as logs:
                    r = self.client.get("/api/brands/samsung/status")
                self.assertEqual(r.status_code, 200, why)
                self.assertEqual(r.get_json()["count"], 0)
                self.assertTrue(any("samsung" in m and "catalog" in m for m in logs.output), logs.output)
                self.assertTrue(bad.is_file(), why)
                self.assertEqual(bad.read_bytes(), raw)
                self.assertEqual(f.read_bytes(), raw)  # the file itself is left for the next search to replace

    def test_warning_once_per_bad_file(self):
        self.plant("samsung", BAD["truncated"])
        with self.assertLogs("unified-scraper", level="WARNING") as logs:
            for _ in range(3):
                self.assertEqual(self.client.get("/api/brands/samsung/status").status_code, 200)
            logging.getLogger("unified-scraper").warning("end marker")
        self.assertEqual(sum("catalog" in m for m in logs.output), 1, logs.output)

    def test_rows_that_are_not_objects_are_dropped(self):
        self.plant("samsung", json.dumps([1, "x", None, {"title": "Galaxy S24", "price_num": 74999}]).encode())
        r = self.client.get("/api/brands/samsung/products")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([p["title"] for p in r.get_json()["products"]], ["Galaxy S24"])
        self.assertEqual(self.client.get("/api/products").status_code, 200)

    def test_every_store_and_every_reader(self):
        from scraper_registry import SCRAPERS
        for slug in SCRAPERS:
            self.plant(slug, BAD["truncated"])
            self.plant(slug, BAD["object not list"], query="galaxy s24")
        with self.assertLogs("unified-scraper", level="WARNING"):
            for slug in SCRAPERS:
                self.assertEqual(self.client.get(f"/api/brands/{slug}/status").status_code, 200, slug)
                r = self.client.get(f"/api/brands/{slug}/products?query=galaxy s24")
                self.assertEqual((r.status_code, r.get_json()["count"]), (200, 0), slug)
                self.assertEqual(self.client.get(f"/api/brands/{slug}/export/json").status_code, 404, slug)
            r = self.client.get("/api/products")
            self.assertEqual((r.status_code, r.get_json()["count"]), (200, 0))
            self.assertEqual(self.client.get("/api/export/json").status_code, 404)

    def test_good_file_still_read(self):
        self.plant("samsung", json.dumps([{"title": "Galaxy S24", "price_num": 74999}]).encode())
        self.assertEqual(self.client.get("/api/brands/samsung/status").get_json()["count"], 1)
        self.assertFalse(list(self.root.rglob("*.bad")))


class SamsungScraperFile(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="samsung_scraper_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        sys.path.insert(0, str(Path(__file__).resolve().parent / "scrapers" / "brand_scrapers" / "samsung"))
        from samsung_scraper import SamsungScraper
        self.s = SamsungScraper(data_dir=str(self.root))

    def test_catalog_write_is_atomic(self):
        good = [{"title": "Galaxy S24", "price_num": 74999}]
        self.s._write_catalog(good)
        self.assertEqual(json.loads(Path(self.s.json_path).read_text(encoding="utf-8")), good)
        with self.assertRaises(TypeError):
            self.s._write_catalog([{"title": "Galaxy S25"}, {"bad": object()}])  # fails half way through
        self.assertEqual(json.loads(Path(self.s.json_path).read_text(encoding="utf-8")), good)
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.endswith(".tmp")], [])

    def test_fallback_reader_survives_bad_files(self):
        for why, raw in {**BAD, "rows not objects": json.dumps([1, "x", {"title": "Galaxy S24 Ultra",
                                                                            "price_num": 99999}]).encode()}.items():
            with self.subTest(why):
                Path(self.s.json_path).write_bytes(raw)
                out = self.s.get_fallback_catalog("All")
                self.assertTrue(all(isinstance(p, dict) for p in out), out)


if __name__ == "__main__":
    unittest.main()
