"""16 Dec 2026 19:24 (Flow 13): two people searching at once made the second one's store chips 'Busy, try again'.
Same query -> the running job is shared; a different query waits for the slot; a store never contacted."""
import threading, time, unittest
from unittest.mock import patch
import tests_support  # noqa: F401
import app as appmod
from app import app


class ScrapeSlotTests(unittest.TestCase):
    def setUp(self):
        self.client = tests_support.use_authed_client(app).test_client()
        self.release = threading.Event()

    def slow_scraper(self, slug, payload, progress_callback=None):
        self.release.wait(10)  # the first search is 'running' until the test releases it
        return [{"title": f"{payload['query']} phone", "price": 9999, "price_num": 9999, "url": "https://x/1"}]

    def test_same_query_shares_the_running_job_and_other_query_waits(self):
        with patch.object(appmod, "run_scraper", self.slow_scraper), patch.object(appmod, "_save_products", lambda *a, **k: None), \
                patch.object(appmod, "SCRAPE_SLOT_WAIT_SECONDS", 5.0):
            first = self.client.post("/api/brands/flipkart/scrape", json={"query": "vivo t4 lite"})
            self.assertEqual(first.status_code, 202)
            time.sleep(0.3)
            same = self.client.post("/api/brands/flipkart/scrape", json={"query": "vivo t4 lite"})
            self.assertEqual(same.status_code, 202, same.get_json())  # not 409: the client polls the same job
            self.assertIn("already running", same.get_json()["message"])
            done = {}

            def other():
                t0 = time.time()
                r = self.client.post("/api/brands/flipkart/scrape", json={"query": "redmi 15"})
                done["code"], done["wait"] = r.status_code, time.time() - t0
            t = threading.Thread(target=other); t.start()
            time.sleep(1.0)
            self.release.set()  # the first search finishes; the waiting one gets the slot
            t.join(8)
            self.assertEqual(done.get("code"), 202, done)
            self.assertGreater(done["wait"], 0.8)  # it waited instead of answering 'busy'
            for _ in range(40):
                if appmod.jobs["flipkart"]["status"] != "running":
                    break
                time.sleep(0.25)

    def test_still_busy_after_the_wait_is_a_clear_409(self):
        with patch.object(appmod, "run_scraper", self.slow_scraper), patch.object(appmod, "_save_products", lambda *a, **k: None), \
                patch.object(appmod, "SCRAPE_SLOT_WAIT_SECONDS", 0.5):
            self.assertEqual(self.client.post("/api/brands/amazon/scrape", json={"query": "a"}).status_code, 202)
            time.sleep(0.2)
            busy = self.client.post("/api/brands/amazon/scrape", json={"query": "b"})
            self.assertEqual(busy.status_code, 409)
            self.release.set()
            for _ in range(40):
                if appmod.jobs["amazon"]["status"] != "running":
                    break
                time.sleep(0.25)


if __name__ == "__main__":
    unittest.main()
