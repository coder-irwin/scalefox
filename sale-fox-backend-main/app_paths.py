"""Where the app keeps the user's data: one data root, nothing outside it (27 Dec 2026, public app step 6).

Data root, first that is set:
  1. $SALEFOX_DATA_DIR   - set by the launcher to the install's data folder (~/ScalefoxData, %LOCALAPPDATA%\\ScalefoxData)
  2. $SCALEFOX_DATA_DIR  - the installer / updater name for the same folder
  3. <repo>/.local-data  - a developer run from a checkout (git-ignored)
The app never falls back to the home folder or to a path above the repository.

Layout under the root (CONTRACT.md "data root"):
  api_token, accounts.json, settings.json
  db/               salefox.sqlite3, price_watch/
  accounts/         people.json, contact_emails.json, delivery_addresses.json, store_answers.json,
                    guest_contact.json, profile_blocks.json, gst_checks.json
  cards/            cards.local.json (0600)
  chrome-profiles/  <store>/account_N (store logins), mailbox/<id> (mailbox logins)
  logs/             journal/<date>/, daily_reports/
  evidence/         <date>/*.png (local proof screenshots, never published)
  orders/           orders.csv, tracking.json, invoices/
  settings/         mail.env (0600)
  signin/           signin_status.json
  mailbox/          mailbox_ports.json
  run/              keep_signed_in/, rehearsals/, store_health/, heal_memory.json, reliance-search/
  catalog/          <store>/<store>_products.json, <store>_q_<hash>.json (search results)

Every file keeps its own explicit env override (AUTOMATION_ACCOUNTS_FILE, SALEFOX_DB, ...): `env_path` reads it first.
Standard library only; safe to import before anything else.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
REPO_DIR = BACKEND_DIR.parent
DEV_DATA_DIR = REPO_DIR / ".local-data"
ROOT_ENV_VARS = ("SALEFOX_DATA_DIR", "SCALEFOX_DATA_DIR")
SUBDIRS = ("db", "accounts", "cards", "chrome-profiles", "logs", "evidence", "orders", "settings", "signin", "mailbox",
           "run", "catalog")

try:  # a developer's sale-fox-backend-main/.env (see .env.example) counts before any path is read; set values win
    from dotenv import load_dotenv as _load_dotenv
    _load_dotenv(BACKEND_DIR / ".env", override=False)
except ImportError:  # python-dotenv missing: environment only
    pass


def data_root() -> Path:
    """The data root (read from the environment on every call, so a test or the launcher can point it anywhere)."""
    for var in ROOT_ENV_VARS:
        value = os.environ.get(var, "").strip()
        if value:
            return Path(value).expanduser()
    return DEV_DATA_DIR


def data_dir(*parts: str, create: bool = False) -> Path:
    """data_root() / parts. `create=True` makes the folder (only for folders; never call it with a file name)."""
    path = data_root().joinpath(*parts)
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def env_path(var: str, *parts: str) -> Path:
    """An explicit override in $var wins; otherwise data_dir(*parts)."""
    value = os.environ.get(var, "").strip()
    return Path(value).expanduser() if value else data_dir(*parts)


# ---- named locations (one place; modules keep their own env names) ------------------------------------------------
def token_file() -> Path:
    return env_path("SALEFOX_TOKEN_FILE", "api_token")


def accounts_file() -> Path:
    return env_path("AUTOMATION_ACCOUNTS_FILE", "accounts.json")


def cards_file() -> Path:
    """Where the dashboard saves cards (AUTOMATION_CARDS_FILE, when set, is what the payment code reads)."""
    return data_dir("cards", "cards.local.json")


def profile_root() -> Path:
    return env_path("AUTOMATION_PROFILE_ROOT", "chrome-profiles")


def store_profile(store_dir: str, account: int) -> Path:
    """Chrome profile folder of one store account, e.g. store_profile('reliance-digital', 1)."""
    return profile_root() / store_dir / f"account_{int(account)}"


def mailbox_profile_root() -> Path:
    return env_path("SALEFOX_MAILBOX_PROFILES", "chrome-profiles", "mailbox")


def evidence_root() -> Path:
    return env_path("SALEFOX_EVIDENCE_DIR", "evidence")


def evidence_day_dir() -> Path:
    """Today's evidence folder (not created here)."""
    return evidence_root() / time.strftime("%Y-%m-%d")


def orders_file() -> Path:
    return env_path("AUTOMATION_ORDERS_LOG", "orders", "orders.csv")


def db_file() -> Path:
    return data_dir("db", "salefox.sqlite3")


def signin_file() -> Path:
    return env_path("SALEFOX_SIGNIN_FILE", "signin", "signin_status.json")


def mail_env_file() -> Path:
    return env_path("SALEFOX_MAIL_ENV", "settings", "mail.env")


def contact_emails_file() -> Path:
    return env_path("SALEFOX_CONTACT_EMAILS", "accounts", "contact_emails.json")


def guest_contact_file() -> Path:
    return env_path("SALEFOX_GUEST_CONTACT", "accounts", "guest_contact.json")


def catalog_dir() -> Path:
    return env_path("SALEFOX_CATALOG_DIR", "catalog")


def daily_reports_dir() -> Path:
    return env_path("SALEFOX_DAILY_REPORT_DIR", "logs", "daily_reports")


def version() -> str:
    """The release this code is (the repository's VERSION file, written by scripts/release.py), as the tag 'vX.Y.Z' the
    updater expects from GET /health; 'dev' for a checkout without VERSION."""
    try:
        text = (REPO_DIR / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "dev"
    if not text:
        return "dev"
    return text if text.startswith("v") else f"v{text}"
