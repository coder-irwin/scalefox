"""29 Dec 2026 (pipeline audit G5): the updater installs a release that publishes SHA256SUMS only from its verified
Scalefox-<tag>.tar.gz asset; a mismatch, or a tarball missing from SHA256SUMS, stops at the download step with nothing
changed. A release without SHA256SUMS (made before v1.0.7) still comes from GitHub's source tarball.

A local fake GitHub on 127.0.0.1 answers like api.github.com / github.com (the shape of the CI fake in
.github/workflows/support/windows_setup_e2e.py): release JSON with assets[] {name, size, digest "sha256:<hex>",
browser_download_url}, /<repo>/releases/download/<tag>/<asset>, /repos/<repo>/tarball/<tag>."""
from __future__ import annotations

import hashlib
import http.server
import io
import json
import shutil
import sys
import tarfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import SMOKE_OK, STUB_APP, FakeInstaller, UpdaterTestCase, snapshot, update
from helpers import setUpModule, tearDownModule  # noqa: F401  (unittest module hooks)

REPO = "acme/scalefox"


def tarball(tag: str, top: str, mode: str = "ok") -> bytes:
    """A release tarball like release_assets.py builds: ONE top folder, the stub app, its smoke test, a lock file."""
    files = {"backend/app.py": STUB_APP.replace("__TAG__", tag).replace("__MODE__", mode),
             "backend/test_smoke_ok.py": SMOKE_OK, "requirements.lock": f"# none for {tag}\n"}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": "c0ffee"}) as tar:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def sums_text(hashes: dict) -> str:
    return "".join(f"{hashes[n]}  {n}\n" for n in sorted(hashes))


class FakeGitHub:
    def __init__(self):
        self.assets = {}     # tag -> {name: bytes}
        self.tarballs = {}   # tag -> bytes (GitHub's source tarball)
        self.digests = {}    # tag -> {name: "sha256:..."} overrides
        self.released = []
        self.hits = []
        gh = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                gh.hits.append(self.path)
                api, web = f"/api/repos/{REPO}", f"/{REPO}"
                body, code = None, 200
                if self.path == api + "/releases/latest" and gh.released:
                    body = json.dumps(gh.release(gh.released[-1])).encode()
                elif self.path.startswith(api + "/releases/tags/") and self.path.rsplit("/", 1)[1] in gh.released:
                    body = json.dumps(gh.release(self.path.rsplit("/", 1)[1])).encode()
                elif self.path.startswith(api + "/tarball/"):
                    body = gh.tarballs.get(self.path.rsplit("/", 1)[1])
                elif self.path.startswith(web + "/releases/download/"):
                    tag, name = self.path[len(web + "/releases/download/"):].split("/", 1)
                    body = gh.assets.get(tag, {}).get(name)
                if body is None:
                    code, body = 404, b'{"message": "Not Found"}'
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def release(self, tag):
        assets = [{"name": n, "size": len(b),
                   "digest": self.digests.get(tag, {}).get(n, "sha256:" + hashlib.sha256(b).hexdigest()),
                   "browser_download_url": f"{self.base}/{REPO}/releases/download/{tag}/{n}"}
                  for n, b in sorted(self.assets.get(tag, {}).items())]
        return {"tag_name": tag, "draft": False, "prerelease": False, "assets": assets}

    def publish(self, tag, mode="ok", with_sums=True, sums_override=None):
        """A v1.0.7+ release (assets + SHA256SUMS), or an older one (with_sums=False: source tarball only)."""
        self.released.append(tag)
        self.tarballs[tag] = tarball(tag, f"acme-scalefox-{tag}", mode)
        if with_sums:
            tgz = tarball(tag, f"scalefox-{tag.lstrip('v')}", mode)
            files = {update.release_tarball_name(tag): tgz, "Scalefox-Setup.bat": b"@echo off\r\n"}
            hashes = {n: hashlib.sha256(b).hexdigest() for n, b in files.items()}
            hashes.update(sums_override or {})
            hashes = {n: h for n, h in hashes.items() if h is not None}
            self.assets[tag] = dict(files, SHA256SUMS=sums_text(hashes).encode("ascii"))


class ChecksumSourceTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.addCleanup(self.gh.close)
        self.src = update.GitHubSource(REPO, api=self.gh.base + "/api")
        import tempfile
        from helpers import TMP_ROOT
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        case = Path(tempfile.mkdtemp(prefix="sums-", dir=str(TMP_ROOT)))
        self.addCleanup(shutil.rmtree, str(case), True)
        self.dest = case / "release"
        self.logs = []

    def fetch(self, tag):
        return self.src.fetch(tag, self.dest, lambda m, *a: self.logs.append(m))

    def test_release_with_sums_is_installed_from_its_verified_asset(self):
        self.gh.publish("v1.0.7")
        self.assertTrue(self.src.is_published("v1.0.7"))
        info = self.fetch("v1.0.7")
        self.assertEqual(info["sha256"], hashlib.sha256(self.gh.assets["v1.0.7"]["Scalefox-v1.0.7.tar.gz"]).hexdigest())
        self.assertIn("asset Scalefox-v1.0.7.tar.gz", info["source"])
        self.assertTrue((self.dest / "backend" / "app.py").is_file())  # top folder scalefox-1.0.7/ stripped
        self.assertFalse(any("/tarball/" in h for h in self.gh.hits), self.gh.hits)
        self.assertEqual(sum("/releases/tags/v1.0.7" in h for h in self.gh.hits), 1)  # reused, not asked again
        self.assertIn("matches the release's SHA256SUMS", self.logs[-1])

    def test_mismatch_is_refused(self):
        self.gh.publish("v1.0.7", sums_override={"Scalefox-v1.0.7.tar.gz": "0" * 64})
        with self.assertRaises(update.ChecksumError) as cm:
            self.fetch("v1.0.7")
        self.assertEqual(cm.exception.step, "fetch")
        self.assertIn("does not match the release's SHA256SUMS", cm.exception.reason)
        self.assertFalse((self.dest / "backend").exists())

    def test_tarball_missing_from_sums_is_refused(self):
        self.gh.publish("v1.0.7", sums_override={"Scalefox-v1.0.7.tar.gz": None})
        with self.assertRaises(update.ChecksumError) as cm:
            self.fetch("v1.0.7")
        self.assertIn("is not listed in the release's SHA256SUMS", cm.exception.reason)

    def test_github_digest_mismatch_is_refused(self):
        self.gh.publish("v1.0.7")
        self.gh.digests["v1.0.7"] = {"Scalefox-v1.0.7.tar.gz": "sha256:" + "1" * 64}
        with self.assertRaises(update.ChecksumError) as cm:
            self.fetch("v1.0.7")
        self.assertIn("GitHub's digest", cm.exception.reason)

    def test_malformed_sums_is_refused(self):
        self.gh.publish("v1.0.7")
        self.gh.assets["v1.0.7"]["SHA256SUMS"] = b"not a checksum line\n"
        with self.assertRaises(update.ChecksumError):
            self.fetch("v1.0.7")

    def test_older_release_without_sums_uses_the_source_tarball(self):
        self.gh.publish("v1.0.6", with_sums=False)
        info = self.fetch("v1.0.6")
        self.assertTrue((self.dest / "backend" / "app.py").is_file())
        self.assertNotIn("sha256", info)
        self.assertTrue(any(h.endswith("/tarball/v1.0.6") for h in self.gh.hits), self.gh.hits)
        self.assertIn("publishes no SHA256SUMS", self.logs[0])


class ChecksumUpdateTests(UpdaterTestCase):
    def setUp(self):
        super().setUp()
        self.gh = FakeGitHub()
        self.addCleanup(self.gh.close)

    def up(self):
        return update.Updater(layout=self.layout, source=update.GitHubSource(REPO, api=self.gh.base + "/api"),
                              installer=FakeInstaller(), restarter=self.launcher, live_health_timeout=12,
                              selftest_health_timeout=15, stop_timeout=10)

    def test_tampered_download_stops_the_update_with_nothing_changed(self):
        self.gh.publish("v1.0.6", with_sums=False)
        self.assertTrue(self.up().apply()["ok"])
        self.assertEqual(self.live_version(), (200, "v1.0.6"))
        before, events = snapshot(self.data), len(self.launcher.events)
        self.gh.publish("v1.0.7", sums_override={"Scalefox-v1.0.7.tar.gz": "f" * 64})
        res = self.up().apply()
        self.assertFalse(res["ok"])
        self.assertEqual(res["step"], "fetch")
        self.assertIn("did not match the checksum published with the release", res["message"])
        self.assertIn("Scalefox v1.0.6 is still running, unchanged", res["message"])
        self.assertIn("does not match the release's SHA256SUMS", res["reason"])
        self.assertEqual(self.layout.current_tag(), "v1.0.6")
        self.assertEqual(self.live_version(), (200, "v1.0.6"))
        self.assertEqual(len(self.launcher.events), events)  # the live app was never stopped
        self.assertEqual(snapshot(self.data), before)
        self.assertFalse(self.layout.release_dir("v1.0.7").exists())
        self.assertEqual(json.loads(self.layout.status_file.read_text(encoding="utf-8"))["state"], "failed")

    def test_good_release_with_sums_updates(self):
        self.gh.publish("v1.0.6", with_sums=False)
        self.assertTrue(self.up().apply()["ok"])
        self.gh.publish("v1.0.7")
        res = self.up().apply()
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.live_version(), (200, "v1.0.7"))
        meta = json.loads((self.layout.release_dir("v1.0.7") / ".scalefox-release.json").read_text())
        self.assertEqual(meta["sha256"],
                         hashlib.sha256(self.gh.assets["v1.0.7"]["Scalefox-v1.0.7.tar.gz"]).hexdigest())
        log = (self.data / "logs" / "update.log").read_text(encoding="utf-8")
        self.assertIn("Scalefox-v1.0.7.tar.gz: sha256", log)


class WindowsChecksumUpdateTests(ChecksumUpdateTests):
    windows = True


if __name__ == "__main__":
    unittest.main()
