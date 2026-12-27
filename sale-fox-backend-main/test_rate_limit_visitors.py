"""18 Dec 2026: share-link visitors (all via the tunnel = 127.0.0.1) get their own rate-limit buckets."""
import os, sys, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import tests_support  # noqa: F401,E402
import security  # noqa: E402


class Req:
    def __init__(self, addr, cf=None):
        self.remote_addr = addr
        self.headers = {"CF-Connecting-IP": cf} if cf else {}


class VisitorBucketTests(unittest.TestCase):
    def setUp(self):
        security._hits.clear()
        self.env = mock.patch.dict(os.environ, {"SALEFOX_RATE_LIMIT": "1"}); self.env.start()

    def tearDown(self):
        self.env.stop(); security._hits.clear()

    def test_address_choice(self):
        self.assertEqual(security.client_address(Req("127.0.0.1", "203.0.113.7")), "203.0.113.7")
        self.assertEqual(security.client_address(Req("127.0.0.1")), "127.0.0.1")
        self.assertEqual(security.client_address(Req("10.0.0.5", "203.0.113.7")), "10.0.0.5")  # header only behind the tunnel
        self.assertEqual(security.client_address(Req("127.0.0.1", "x; drop")), "127.0.0.1")  # junk ignored

    def test_test_logins_do_not_lock_out_the_client(self):
        me = security.client_address(Req("127.0.0.1"))
        for _ in range(10):
            security.rate_limited("/login", me)
        self.assertTrue(security.rate_limited("/login", me))  # my own bucket is full
        client = security.client_address(Req("127.0.0.1", "203.0.113.7"))
        self.assertFalse(security.rate_limited("/login", client))  # the client still logs in


if __name__ == "__main__":
    unittest.main()
