"""Live-view hand-off (17 Dec 2026, client order at the bank's OTP page): the dashboard's live view is a picture of the
store's Chrome window; clicks on the picture and text typed under it are replayed in that window.

click_at(driver, x, y, w, h): (x, y) is where the person clicked inside the displayed image of size w x h. The image is
Selenium's viewport screenshot (window.innerWidth x innerHeight CSS pixels, drawn at devicePixelRatio), so the click maps
to CSS pixels as x / w * innerWidth, y / h * innerHeight; the devicePixelRatio cancels out because the displayed image
is scaled from the full-resolution capture. The click is a real pointer click (ActionBuilder), so it also lands inside
the bank's iframes, which document.elementFromPoint() from the top document cannot reach.

type_text(driver, text, enter): keyboard input into whatever element the window has focused (after a click). The text
is never logged here; callers log only the number of characters.
"""
from __future__ import annotations

from typing import Any, Dict

MAX_TEXT = 500
_METRICS_JS = "return [window.innerWidth, window.innerHeight, window.devicePixelRatio || 1];"
_TARGET_JS = """
var el = document.elementFromPoint(arguments[0], arguments[1]);
if (!el) { return ''; }
var tag = (el.tagName || '').toLowerCase();
var bits = [tag];
if (el.id) { bits.push('#' + el.id); }
if (el.name) { bits.push('[name=' + el.name + ']'); }
if (el.type) { bits.push('[type=' + el.type + ']'); }
var txt = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').trim();
if (tag === 'input' || tag === 'textarea') { txt = (el.getAttribute('placeholder') || el.getAttribute('aria-label') || ''); }
if (txt.length > 40) { txt = txt.slice(0, 40) + '...'; }
if (txt) { bits.push('"' + txt + '"'); }
return bits.join('');
"""


def _number(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number.")
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"{name} must be a number.")
    return number


def window_metrics(driver) -> Dict[str, float]:
    """{'inner_width', 'inner_height', 'dpr'} of the store window's viewport (CSS pixels, device pixel ratio)."""
    inner_w, inner_h, dpr = driver.execute_script(_METRICS_JS)
    return {"inner_width": float(inner_w), "inner_height": float(inner_h), "dpr": float(dpr or 1)}


def map_point(x: float, y: float, w: float, h: float, inner_width: float, inner_height: float) -> tuple[int, int]:
    """Displayed-image coordinates -> viewport CSS pixels. Pure, so the arithmetic is unit-testable without Chrome."""
    if w <= 0 or h <= 0:
        raise ValueError("The displayed image size (w, h) must be positive.")
    if not (0 <= x <= w and 0 <= y <= h):
        raise ValueError("The click is outside the displayed image.")
    css_x = int(round(x / w * inner_width))
    css_y = int(round(y / h * inner_height))
    css_x = max(0, min(css_x, int(inner_width) - 1))
    css_y = max(0, min(css_y, int(inner_height) - 1))
    return css_x, css_y


def click_at(driver, x: Any, y: Any, w: Any, h: Any) -> Dict[str, Any]:
    """Click the store window where the person clicked on the live-view image. Returns what was hit (best effort)."""
    x, y, w, h = (_number(x, "x"), _number(y, "y"), _number(w, "w"), _number(h, "h"))
    metrics = window_metrics(driver)
    css_x, css_y = map_point(x, y, w, h, metrics["inner_width"], metrics["inner_height"])
    try:
        target = str(driver.execute_script(_TARGET_JS, css_x, css_y) or "")
    except Exception:  # a cross-origin frame or a page mid-navigation: the click still goes through
        target = ""
    try:
        from selenium.webdriver.common.actions.action_builder import ActionBuilder
        actions = ActionBuilder(driver)
        actions.pointer_action.move_to_location(css_x, css_y).click()
        actions.perform()
    except Exception as exc:  # fall back to a synthetic click on the element under the point
        clicked = driver.execute_script(
            "var el = document.elementFromPoint(arguments[0], arguments[1]); if (!el) { return false; }"
            "if (el.focus) { el.focus(); } el.click(); return true;", css_x, css_y)
        if not clicked:
            raise RuntimeError(f"Could not click the store window: {str(exc).splitlines()[0][:120]}")
    return {"css_x": css_x, "css_y": css_y, "target": target, **metrics}


def type_text(driver, text: Any, enter: bool = False) -> Dict[str, Any]:
    """Type into the focused element of the store window; press Enter afterwards when asked. Never logs the text."""
    text = str(text if text is not None else "")
    if not text and not enter:
        raise ValueError("Nothing to type.")
    if len(text) > MAX_TEXT:
        raise ValueError(f"Type at most {MAX_TEXT} characters at a time.")
    from selenium.webdriver.common.action_chains import ActionChains
    from selenium.webdriver.common.keys import Keys
    chain = ActionChains(driver)
    if text:
        chain = chain.send_keys(text)
    if enter:
        chain = chain.send_keys(Keys.ENTER)
    chain.perform()
    return {"typed": len(text), "enter": bool(enter)}
