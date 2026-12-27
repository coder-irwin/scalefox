"""Browser QA for the version watcher against tests/versionWatch.serve.mjs (fake /api/build-info, no backend).
Fresh headless Chromium context (no store profile). Usage:
    <python with playwright> tests/versionWatch_e2e.py http://127.0.0.1:5199 <screenshot dir>
"""
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1].rstrip("/")
SHOTS = Path(sys.argv[2])
SHOTS.mkdir(parents=True, exist_ok=True)
loads = []
T0 = time.time()


def log(msg):
    print(f"[{time.time() - T0:6.1f}s] {msg}", flush=True)


def ctl(path):
    urllib.request.urlopen(urllib.request.Request(BASE + path, method="POST")).read()


def bar_text(page):
    el = page.query_selector('[data-testid="update-waiting-banner"]')
    return el.inner_text().replace("\n", " ") if el else None


def main_heading(page):
    return page.evaluate("""() => { const h = [...document.querySelectorAll('main h1, main h2, h1, h2')]
        .find(x => x.offsetParent); return h ? h.textContent.trim() : null }""")


def wait_watch(page, seconds, expect_loads):
    """Wait (pumping Playwright events), reporting bar state; True if load count stayed as expected."""
    end = time.time() + seconds
    while time.time() < end:
        page.wait_for_timeout(5000)
        log(f"loads={len(loads)} bar={bar_text(page)!r}")
    return len(loads) == expect_loads


results = {}
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.on("framenavigated", lambda f: f == page.main_frame and loads.append(time.time()))
    ctl("/__set?frontend=")  # same bundle as the page
    page.goto(BASE + "/?q=keep#here")
    page.wait_for_selector("#root *", timeout=15000)
    page.wait_for_timeout(3000)
    results["1 same version: no bar"] = bar_text(page) is None
    log(f"step1 bar={bar_text(page)!r} url={page.url}")

    # navigate to Orders through the sidebar so the view restore can be checked later
    home_heading = main_heading(page)
    try:
        page.locator("aside, nav").get_by_text("Store Health", exact=True).first.click(timeout=5000)
        page.wait_for_timeout(1500)
    except Exception as e:  # noqa: BLE001
        log(f"could not click Store Health: {e}")
    view_heading = main_heading(page)
    log(f"home heading={home_heading!r} -> after sidebar click heading={view_heading!r}")
    page.screenshot(path=str(SHOTS / "0-view-before-reload.png"))

    # "deploy": backend down 4 s (fetch fails and is ignored), then reports a new bundle
    page.wait_for_timeout(5500)
    ctl("/__down?ms=4000")
    page.evaluate("window.dispatchEvent(new Event('focus'))")  # failed fetch -> ignored
    page.wait_for_timeout(5500)
    page.wait_for_timeout(2000)
    ctl("/__set?frontend=index-NEWBUILD1.js")
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_timeout(2000)
    results["2 new version + recent input: bar, no reload"] = bar_text(page) is not None and len(loads) == 1
    page.screenshot(path=str(SHOTS / "1-bar-waiting.png"))
    log(f"step2 bar={bar_text(page)!r}")

    # typed text in a text box blocks the reload even after 60 s without input
    box = page.query_selector('input[type="text"], input:not([type]), input[type="search"]')
    if box:
        box.click()
        page.keyboard.type("iphone 16")
        page.mouse.click(5, 790)  # blur
        log("typed into a text box, blurred")
        results["3 typed text blocks reload (75 s)"] = wait_watch(page, 75, 1)
        box.click()
        page.keyboard.press("ControlOrMeta+a")
        page.keyboard.press("Backspace")
        page.mouse.click(5, 790)
        log("cleared the text box")
    else:
        log("no text box on this screen; skipping typed-text check")

    # an open dialog blocks the reload
    page.evaluate("""() => { const d = document.createElement('div'); d.id = 'qa-dialog'; d.setAttribute('role', 'dialog');
        d.textContent = 'QA dialog'; d.style.cssText = 'position:fixed;top:40%;left:40%;background:#fff;padding:20px;border:1px solid';
        document.body.appendChild(d); }""")
    log("opened a role=dialog")
    results["4 open dialog blocks reload (75 s)"] = wait_watch(page, 75, 1)
    page.screenshot(path=str(SHOTS / "2-dialog-open-still-waiting.png"))
    page.evaluate("document.getElementById('qa-dialog').remove()")
    log("closed the dialog; idle now (last input > 60 s ago) -> expect reload within ~15 s")
    before = len(loads)
    end = time.time() + 25
    while time.time() < end and len(loads) == before:
        page.wait_for_timeout(500)
    log(f"reload seen {len(loads) - before} time(s)")
    results["5 idle -> reloads by itself"] = len(loads) == before + 1
    page.wait_for_selector("#root *", timeout=15000)
    page.wait_for_timeout(3000)
    log(f"after reload url={page.url} bar={bar_text(page)!r}")
    results["6 url kept (path+search+hash)"] = page.url.endswith("/?q=keep#here")
    results["7 view restored (same heading as before reload)"] = view_heading != home_heading and main_heading(page) == view_heading
    log(f"heading after reload={main_heading(page)!r}")
    page.screenshot(path=str(SHOTS / "3-after-reload-stuck-bar.png"))

    # same old bundle came back (our server never changes it) -> no loop, bar says Load now
    results["8 old bundle after reload: stuck bar shown"] = "Load now" in (bar_text(page) or "")
    results["9 no reload loop (90 s, idle)"] = wait_watch(page, 90, 2)

    # Load now still works (user choice)
    page.click('[data-testid="update-load-now"]')
    page.wait_for_load_state("load")
    page.wait_for_selector("#root *", timeout=15000)
    page.wait_for_timeout(3000)
    results["10 Load now reloads"] = len(loads) == 3
    log(f"after Load now bar={bar_text(page)!r}")

    # server back on the page's bundle -> bar goes away
    ctl("/__set?frontend=")
    page.wait_for_timeout(6000)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_timeout(2000)
    results["11 rollback to same bundle: bar hidden"] = bar_text(page) is None
    browser.close()

for k, v in results.items():
    print(("PASS " if v else "FAIL ") + k)
print(f"page loads: {len(loads)}")
