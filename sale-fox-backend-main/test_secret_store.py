"""secret_store: encryption at rest for cards and store passwords (28 Dec 2026, owner decision).

POSIX schemes (key file; macOS Keychain with a throwaway keychain file) run everywhere they can; the Windows DPAPI
tests run only on Windows (GitHub Windows CI). Made-up values only."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: E402,F401
import secret_store as ss  # noqa: E402

PLAIN = "Made-up pass phrase 4521 ₹ ünïcode"  # scan-secrets: allow (fake test value)
IS_WINDOWS = os.name == "nt"
HAS_SECURITY = sys.platform == "darwin" and os.path.exists(ss.SECURITY_TOOL)


class KeyFileBase(unittest.TestCase):
    """A private key file per test (forced key-file scheme: also on Windows / macOS)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="secret_store_"))
        self.key = self.dir / "keys" / "secret.key"
        self.env = patch.dict(os.environ, {ss.KEY_FILE_ENV: str(self.key), ss.BACKEND_ENV: "keyfile"})
        self.env.start()
        ss.reset_cache()

    def tearDown(self):
        self.env.stop()
        ss.reset_cache()
        shutil.rmtree(self.dir, ignore_errors=True)


class KeyFileTests(KeyFileBase):
    def test_round_trip_and_token_shape(self):
        for text in (PLAIN, "", "x", "a" * 5000, '{"number": "4111111111111111", "cvv": "123"}'):
            token = ss.protect(text)
            self.assertTrue(token.startswith(ss.KEYFILE_PREFIX))
            self.assertTrue(ss.is_protected(token))
            self.assertEqual(ss.unprotect(token), text)
            self.assertNotIn(text, token) if len(text) > 2 else None

    def test_every_token_is_different_and_length_is_bucketed(self):
        self.assertNotEqual(ss.protect(PLAIN), ss.protect(PLAIN))  # random nonce
        self.assertEqual(len(ss.protect("ab")), len(ss.protect("abcdefghijklmnop")))  # 32-byte buckets

    def test_is_protected(self):
        for value in (None, 12, "", "plain", "keyfile:v1:", "dpapi:", b"dpapi:v1:abc"):
            self.assertFalse(ss.is_protected(value), value)
        self.assertTrue(ss.is_protected("dpapi:v1:AAAA"))

    def test_tamper_is_detected(self):
        token = ss.protect(PLAIN)
        body = token[len(ss.KEYFILE_PREFIX):]
        import base64
        raw = bytearray(base64.urlsafe_b64decode(body))
        for pos in (5, 25, len(raw) // 2, len(raw) - 1):  # nonce, ciphertext, middle, tag
            bad = bytearray(raw)
            bad[pos] ^= 0x01
            with self.assertRaises(ss.SecretUnavailable) as ctx:
                ss.unprotect(ss.KEYFILE_PREFIX + base64.urlsafe_b64encode(bytes(bad)).decode())
            self.assertNotIn(PLAIN, str(ctx.exception))
        for junk in (ss.KEYFILE_PREFIX + "!!!", ss.KEYFILE_PREFIX + "AAAA", "plain text"):
            with self.assertRaises(ss.SecretUnavailable):
                ss.unprotect(junk)

    def test_another_key_cannot_read_it(self):
        token = ss.protect(PLAIN)
        other = self.dir / "other" / "secret.key"
        with patch.dict(os.environ, {ss.KEY_FILE_ENV: str(other)}):
            ss.reset_cache()
            ss.protect("make the other key")
            with self.assertRaises(ss.SecretUnavailable) as ctx:
                ss.unprotect(token)
            self.assertIn("another key", str(ctx.exception))
        ss.reset_cache()
        self.assertEqual(ss.unprotect(token), PLAIN)

    def test_missing_key_is_unavailable_not_a_crash(self):
        token = ss.protect(PLAIN)
        self.key.unlink()
        ss.reset_cache()
        with self.assertRaises(ss.SecretUnavailable):
            ss.unprotect(token)
        self.assertFalse(self.key.exists())  # reading never makes a new key

    def test_damaged_key_file_is_never_overwritten(self):
        self.key.parent.mkdir(parents=True)
        self.key.write_text("not a key\n")
        with self.assertRaises(ss.SecretStoreError):
            ss.protect(PLAIN)
        self.assertEqual(self.key.read_text(), "not a key\n")

    @unittest.skipIf(IS_WINDOWS, "POSIX mode bits")
    def test_key_file_is_private(self):
        ss.protect(PLAIN)
        self.assertEqual(stat.S_IMODE(self.key.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.key.parent.stat().st_mode), 0o700)

    def test_plaintext_never_in_a_stored_file(self):
        out = self.dir / "stored.json"
        out.write_text(json.dumps({"secret": ss.protect(PLAIN)}), encoding="utf-8")
        raw = out.read_bytes()
        self.assertNotIn(PLAIN.encode("utf-8"), raw)
        self.assertNotIn(b"4521", raw)
        self.assertNotIn(self.key.read_text().strip().encode(), raw)  # nor the key

    def test_dpapi_token_off_windows_is_unavailable(self):
        if IS_WINDOWS:
            self.skipTest("Windows reads DPAPI tokens")
        with self.assertRaises(ss.SecretUnavailable):
            ss.unprotect(ss.DPAPI_PREFIX + "AAAAAAAA")

    def test_protect_takes_text_only(self):
        with self.assertRaises(TypeError):
            ss.protect(b"bytes")


class BackendChoiceTests(unittest.TestCase):
    def test_forced_and_platform_defaults(self):
        with patch.dict(os.environ, {ss.BACKEND_ENV: "keyfile"}):
            self.assertEqual(ss.backend(), "keyfile")
        with patch.dict(os.environ, {ss.BACKEND_ENV: ""}):
            if IS_WINDOWS:
                self.assertEqual(ss.backend(), "dpapi")
            elif sys.platform != "darwin":
                self.assertEqual(ss.backend(), "keyfile")

    @unittest.skipUnless(sys.platform == "darwin", "macOS")
    def test_mac_sandboxed_home_or_key_file_never_uses_the_login_keychain(self):
        with patch.dict(os.environ, {ss.BACKEND_ENV: "", ss.KEY_FILE_ENV: "", "HOME": tempfile.gettempdir()}):
            self.assertEqual(ss.backend(), "keyfile")
        with patch.dict(os.environ, {ss.BACKEND_ENV: "", ss.KEY_FILE_ENV: "/somewhere/secret.key"}):
            self.assertEqual(ss.backend(), "keyfile")

    def test_default_key_file_is_outside_the_data_root(self):
        with patch.dict(os.environ, {ss.KEY_FILE_ENV: ""}):
            path = ss.key_file_path()
        import app_paths
        self.assertNotIn(str(app_paths.data_root().resolve()), str(path.resolve()))


class KeychainMockTests(unittest.TestCase):
    """The Keychain scheme with /usr/bin/security replaced by a fake (any OS): the key goes in on stdin only."""

    def setUp(self):
        self.store = {}
        self.calls = []
        self.env = patch.dict(os.environ, {ss.BACKEND_ENV: "keychain", ss.KEYCHAIN_FILE_ENV: ""})
        self.env.start()
        ss.reset_cache()

    def tearDown(self):
        self.env.stop()
        ss.reset_cache()

    def fake(self, args, stdin=None):
        self.calls.append((list(args), stdin))
        if args[0] == "find-generic-password":
            if "k" in self.store:
                return subprocess.CompletedProcess(args, 0, self.store["k"] + "\n", "")
            return subprocess.CompletedProcess(args, 44, "", "not found")
        if args == ["-i"]:
            self.store["k"] = stdin.split("-w ", 1)[1].split()[0]
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)

    def test_round_trip_and_key_never_on_a_command_line(self):
        with patch.object(ss, "_security", side_effect=self.fake):
            token = ss.protect(PLAIN)
            self.assertTrue(token.startswith(ss.KEYCHAIN_PREFIX))
            ss.reset_cache()
            self.assertEqual(ss.unprotect(token), PLAIN)
        key_hex = self.store["k"]
        self.assertEqual(len(key_hex), 64)
        for args, _stdin in self.calls:
            self.assertNotIn(key_hex, " ".join(args))

    def test_keychain_unusable_falls_back_to_the_key_file(self):
        tmp = Path(tempfile.mkdtemp(prefix="secret_store_kc_"))
        try:
            fail = lambda args, stdin=None: subprocess.CompletedProcess(args, 51, "", "User interaction is not allowed.")
            with patch.object(ss, "_security", side_effect=fail), \
                    patch.dict(os.environ, {ss.KEY_FILE_ENV: str(tmp / "secret.key")}):
                token = ss.protect(PLAIN)
                self.assertTrue(token.startswith(ss.KEYFILE_PREFIX))
                self.assertEqual(ss.unprotect(token), PLAIN)
                with self.assertRaises(ss.SecretUnavailable):  # a Keychain token with the Keychain unusable
                    ss.unprotect(ss.KEYCHAIN_PREFIX + "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(HAS_SECURITY, "macOS /usr/bin/security")
class RealKeychainTests(unittest.TestCase):
    """The real /usr/bin/security with a throwaway keychain file (never the login Keychain)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="secret_store_kc_"))
        self.kc = self.dir / "test.keychain-db"
        made = subprocess.run([ss.SECURITY_TOOL, "create-keychain", "-p", "made-up-test", str(self.kc)],
                              capture_output=True, text=True, timeout=30)
        if made.returncode != 0:
            self.skipTest(f"cannot create a test keychain: {made.stderr.strip()[:100]}")
        subprocess.run([ss.SECURITY_TOOL, "unlock-keychain", "-p", "made-up-test", str(self.kc)],
                       capture_output=True, timeout=30)
        self.env = patch.dict(os.environ, {ss.BACKEND_ENV: "keychain", ss.KEYCHAIN_FILE_ENV: str(self.kc)})
        self.env.start()
        ss.reset_cache()

    def tearDown(self):
        self.env.stop()
        ss.reset_cache()
        subprocess.run([ss.SECURITY_TOOL, "delete-keychain", str(self.kc)], capture_output=True, timeout=30)
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_round_trip_tamper_and_key_lives_in_the_keychain(self):
        token = ss.protect(PLAIN)
        self.assertTrue(token.startswith(ss.KEYCHAIN_PREFIX))
        ss.reset_cache()
        self.assertEqual(ss.unprotect(token), PLAIN)
        found = subprocess.run([ss.SECURITY_TOOL, "find-generic-password", "-s", ss.KEYCHAIN_SERVICE, "-a",
                                ss.KEYCHAIN_ACCOUNT, "-w", str(self.kc)], capture_output=True, text=True, timeout=30)
        self.assertEqual(len(found.stdout.strip()), 64)
        bad = token[:-6] + ("A" if token[-6] != "A" else "B") + token[-5:]
        with self.assertRaises(ss.SecretUnavailable):
            ss.unprotect(bad)


@unittest.skipUnless(IS_WINDOWS, "Windows DPAPI (runs on the Windows CI)")
class DpapiTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {ss.BACKEND_ENV: ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_round_trip(self):
        self.assertEqual(ss.backend(), "dpapi")
        for text in (PLAIN, "", "a" * 3000):
            token = ss.protect(text)
            self.assertTrue(token.startswith(ss.DPAPI_PREFIX))
            self.assertEqual(ss.unprotect(token), text)

    def test_tamper_and_wrong_entropy_fail(self):
        import base64
        token = ss.protect(PLAIN)
        raw = bytearray(base64.urlsafe_b64decode(token[len(ss.DPAPI_PREFIX):]))
        raw[len(raw) // 2] ^= 0x01
        with self.assertRaises(ss.SecretUnavailable):
            ss.unprotect(ss.DPAPI_PREFIX + base64.urlsafe_b64encode(bytes(raw)).decode())
        blob = base64.urlsafe_b64decode(token[len(ss.DPAPI_PREFIX):])
        with self.assertRaises(ss.SecretUnavailable):  # another program (other entropy) cannot read our blobs
            ss._dpapi_unprotect(blob, entropy=b"another program")

    def test_plaintext_never_in_the_stored_file(self):
        d = Path(tempfile.mkdtemp(prefix="secret_store_dpapi_"))
        try:
            f = d / "stored.json"
            f.write_text(json.dumps({"secret": ss.protect(PLAIN)}), encoding="utf-8")
            self.assertNotIn(PLAIN.encode("utf-8"), f.read_bytes())
            self.assertNotIn(b"4521", f.read_bytes())
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
