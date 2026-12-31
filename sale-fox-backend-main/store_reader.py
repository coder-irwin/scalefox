"""Read a store page inside the store's own browser profile, opening it in the background when it is not open
(31 Dec 2026, owner: "build everything, test it ... verify it").

The live offer readers for Croma and Reliance Digital (price_breakdown) and the Croma details reader (product_details)
read the page inside the store's own Chrome profile, because both stores answer plain requests with HTTP 403. Until
now they gave up with "The croma browser profile is not open (it opens with a checkout run)", so in normal use the
offer comparison showed no offers for them. Now the profile is opened the same way the Reliance search already opens
it (headless, --use-mock-keychain/--password-store=basic through chrome_session.launch_profile_cmd, counted against
light mode's store-window limit) and closed again afterwards unless that store's checkout took it over meanwhile.

Only THIS data root's own profile folders are used (app_paths), never a Chrome of another install.
"""
from __future__ import annotations

import contextlib
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterator, Optional

BACKEND_ROOT = Path(__file__).resolve().parent
if str(BACKEND_ROOT / "automation") not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT / "automation"))

# profile folder name -> checkout engine key (light_mode.store_window_in_use)
ENGINE_KEYS = {"croma": "croma", "reliance-digital": "reliance", "jiomart": "jiomart", "amazon": "amazon",
               "flipkart": "flipkart", "vivo": "vivo"}


def _profiles(store_dir: str):
    """(account, folder) of every profile folder of this store in THIS data root, lowest account first."""
    import app_paths
    root = app_paths.profile_root() / store_dir
    out = []
    try:
        for entry in root.iterdir():
            m = re.fullmatch(r"account_(\d+)", entry.name)
            if m and entry.is_dir():
                out.append((int(m.group(1)), entry))
    except OSError:
        pass
    return sorted(out)


def _close(proc, driver, store_dir: str, log: Callable[[str], None]) -> None:
    """Close the Chrome this reader opened, unless the store's checkout engine now uses it."""
    if proc is None or proc.poll() is not None:
        return
    try:
        import light_mode
        if light_mode.store_window_in_use(ENGINE_KEYS.get(store_dir, store_dir)):
            return
    except ImportError:
        pass
    if driver is not None:
        try:
            driver.execute_cdp_cmd("Browser.close", {})  # a normal shutdown: the profile (sign-in) is saved
        except Exception:  # noqa: BLE001
            pass
    try:
        proc.wait(10)
    except Exception:  # noqa: BLE001 - still running
        proc.terminate()
        try:
            proc.wait(10)
        except Exception:  # noqa: BLE001
            proc.kill()
    log(f"Closed the {store_dir} window opened to read offers (the store sign-in is kept).")


@contextlib.contextmanager
def profile_tab(store_dir: str, label: str, log: Optional[Callable[[str], None]] = None,
                page_load_timeout: float = 30.0) -> Iterator[object]:
    """Yields a driver on a NEW tab of the store's own profile Chrome. Raises RuntimeError when the store has no profile
    on this computer, or when light mode kept every window slot busy."""
    import chrome_session
    say = log or (lambda _m: None)
    profiles = _profiles(store_dir)
    if not profiles:
        raise RuntimeError(f"There is no {store_dir} profile on this computer (add one in Account Setup).")
    opened = next(((a, f) for a, f in profiles if chrome_session.own_devtools_port(f) is not None), None)
    proc = None
    with contextlib.ExitStack() as stack:
        if opened is None:
            import light_mode
            if not stack.enter_context(light_mode.search_window_slot(label, log=say)):
                raise RuntimeError(f"Light mode: every store window is in use, so the {label} could not open "
                                   f"{store_dir} now. Try again in a moment.")
            account, folder = profiles[0]
            port = chrome_session.launch_port(chrome_session.debug_port(store_dir, account), log=say)
            proc = subprocess.Popen(
                chrome_session.launch_profile_cmd(folder, port, headless=True, extra=(
                    "--window-size=1440,1000", f"--user-agent={chrome_session.desktop_user_agent('142.0.0.0')}",
                    "about:blank")),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **chrome_session.oscompat.detached_kwargs())
            for _ in range(40):
                time.sleep(0.5)
                if chrome_session.owns_port(port, folder):
                    break
            else:
                proc.terminate()
                raise RuntimeError(f"The {store_dir} window did not start for the {label}.")
            say(f"Opened the {store_dir} profile {account} in the background for the {label}.")
            driver = chrome_session.attach_to_profile(folder, port)
        else:
            driver = chrome_session.attach_to_profile(opened[1])
        driver.set_page_load_timeout(page_load_timeout)
        driver.switch_to.new_window("tab")
        try:
            yield driver
        finally:
            try:
                if len(driver.window_handles) > 1:
                    driver.close()
                    driver.switch_to.window(driver.window_handles[0])
            except Exception:  # noqa: BLE001
                pass
            if proc is not None:
                _close(proc, driver, store_dir, say)
            try:
                chrome_session.end_session(driver)
            except Exception:  # noqa: BLE001
                pass
