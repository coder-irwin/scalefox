"""CAPTCHA hand-off (16 Dec 2026, client: "captcha ka dekh lijiye"). The app never solves or bypasses a CAPTCHA.
When a store shows one, the run pauses, the dashboard says so (live view), and a person solves it in the store window;
the run goes on when the challenge is gone, or stops honestly after WAIT_MINUTES. Detection = the store's own widgets."""
from __future__ import annotations

import re
import time

WAIT_MINUTES = 5
POLL_SECONDS = 2.0

_CAPTCHA_JS = r"""// 16 Dec 2026 21:00 (Croma payment page): the passive reCAPTCHA BADGE (iframe titled reCAPTCHA, ~70x60 / 256x60)
// is not a challenge. Only a visible challenge frame (the big puzzle popup) or a store's own character page counts.
const big = (e) => { const r = e.getBoundingClientRect(); return r.width >= 200 && r.height >= 200; };
const frames = [['iframe[src*="recaptcha/api2/bframe"]', 'recaptcha challenge'], ['iframe[src*="hcaptcha.com"]', 'hcaptcha challenge'],
                ['iframe[src*="challenges.cloudflare.com"]', 'cloudflare challenge']];
for (const [sel, name] of frames) { for (const e of document.querySelectorAll(sel)) { if (big(e) && !e.closest('.grecaptcha-badge')) return name; } }
for (const sel of ['#captchacharacters', 'form[action*="validateCaptcha"]']) { const e = document.querySelector(sel); if (e && e.getClientRects().length) return 'amazon captcha page'; }
for (const e of document.querySelectorAll('img[src*="captcha" i]')) { const r = e.getBoundingClientRect(); if (r.width > 80 && r.height > 20) return 'captcha image'; }
const t = (document.body ? document.body.innerText : '') || '';
const m = t.match(/enter the characters you see|type the characters you see|verify (that )?you are (a )?human|i'?m not a robot|solve this puzzle|unusual traffic/i);
return m ? m[0] : '';"""


_MARKERS = ("recaptcha challenge", "hcaptcha challenge", "cloudflare challenge", "amazon captcha page", "captcha image")
_WORDS = re.compile(r"^(enter the characters you see|type the characters you see|verify (that )?you are (a )?human|i'?m not a robot|"
                    r"solve this puzzle|unusual traffic)$", re.I)


def captcha_visible(driver) -> str:
    """The store's own CAPTCHA widget or wording when one is on screen, else ''. Never raises.
    Only the detector's own answers count (a fake driver that echoes page text for any script is never a CAPTCHA)."""
    try:
        found = driver.execute_script(_CAPTCHA_JS)
    except Exception:  # noqa: BLE001
        return ""
    if not isinstance(found, str) or not found or len(found) > 80:
        return ""
    return found if (found in _MARKERS or _WORDS.match(found.strip())) else ""


def wait_for_person(driver, engine, where: str, minutes: float = WAIT_MINUTES) -> bool:
    """If a CAPTCHA is on screen: pause here, tell the dashboard, wait for a person to solve it in the live view.
    True when the run may continue (no CAPTCHA, or solved); raises RuntimeError when nobody solved it in time."""
    seen = captcha_visible(driver)
    if not seen:
        return True
    store = getattr(engine, "brand", "The store")
    engine.log(f"{store} shows a CAPTCHA at {where} ({seen[:60]}). Solve it in the live view; the run continues by itself "
               f"(waiting up to {int(minutes)} min). The app never solves CAPTCHAs.", "HANDOFF")
    try:
        with engine.lock:
            engine.state["captcha"] = {"where": where, "since": time.time(), "detail": seen[:80]}
            engine.state["notification"] = {"brand": store, "status": "CAPTCHA: solve it in the live view",
                                            "reason": f"{store} asks for a CAPTCHA at {where}. Nothing was ordered.",
                                            "time": time.strftime("%H:%M:%S")}
    except Exception:  # noqa: BLE001
        pass
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        raise_if_cancelled = getattr(engine, "raise_if_cancelled", None)
        if raise_if_cancelled:
            raise_if_cancelled()
        time.sleep(POLL_SECONDS)
        if not captcha_visible(driver):
            engine.log("CAPTCHA solved; continuing.", "SUCCESS")
            try:
                with engine.lock:
                    engine.state["captcha"] = None
            except Exception:  # noqa: BLE001
                pass
            return True
    try:
        with engine.lock:
            engine.state["captcha"] = None
    except Exception:  # noqa: BLE001
        pass
    raise RuntimeError(f"{store} asked for a CAPTCHA at {where} and nobody solved it within {int(minutes)} minutes. "
                       "Nothing was ordered; solve it in the live view and press Buy again.")
