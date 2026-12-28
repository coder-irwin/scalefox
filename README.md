# Scalefox

Scalefox is a local shopping assistant for Indian online stores. It runs on your own computer
(http://127.0.0.1:5077) and:

- compares live prices and offers for a product across Amazon, Flipkart, JioMart, Croma, Reliance Digital and the
  brand stores (Apple, Samsung, vivo, OPPO, Mi);
- places single and bulk orders in your own signed-in store accounts. On an installed laptop every order (single and
  bulk, every store, Cash on Delivery too) stops at the store's final step and waits for you to press Approve: the
  order window opens with "Approve each order myself" ticked. Untick it for a run and Buy places Cash on Delivery
  orders directly and goes straight to the payment step for UPI, card and net banking. You always finish the payment
  yourself (QR / UPI app / bank page). It still waits for you when the total cannot be read or is far above the
  searched price, and a wrong quantity or delivery address on the store's page stops the order. The owner can change
  the default with `approve_each_order` in `settings.json` (see [docs/OWNER_GUIDE.md](docs/OWNER_GUIDE.md));
- keeps your orders, tracking, invoices and price alerts in one place.

Everything stays on your computer: your store accounts, cards, addresses and orders are saved only in your data
folder, and the app is reachable only from the computer itself. A saved card keeps its number, expiry, name and CVV
in the cards file on this computer, encrypted (Windows: for your Windows user only), so Scalefox fills in the whole
card at the store's payment step; you only type the bank's OTP. The dashboard shows the last 4 digits and "CVV saved",
never the CVV, and logs never contain it. A store sign-in password you choose to save is encrypted the same way and is
never shown again.

A new data folder opens a guided first-run setup (stores, accounts, sign-in, addresses, cards, GST). See
[docs/USER_GUIDE.md](docs/USER_GUIDE.md) and, for the person who installs and supports the app,
[docs/OWNER_GUIDE.md](docs/OWNER_GUIDE.md).

## Install

Windows: download the [windows ZIP](https://github.com/coder-irwin/scalefox/archive/refs/heads/windows.zip), Extract All, double-click `INSTALL_WINDOWS.bat` (see [WINDOWS_SETUP.md](WINDOWS_SETUP.md)). Other systems and options: [installer/README.md](installer/README.md) (Google Chrome is required).
Updates come from this repository's published releases through the updater (`updater/`, copied into the install
folder as `update.py`). The dashboard shows **Update available** with an **Update** button that starts it; the
button waits while a checkout runs. An update backs up the data folder first and rolls back by itself if it fails.
In the data folder it writes only its backups and logs, except when it puts a backup back after a failed update.

## Where your data lives

| | macOS | Windows |
|---|---|---|
| App (code) | `~/Scalefox` | `%LOCALAPPDATA%\Scalefox` |
| Your data | `~/ScalefoxData` | `%LOCALAPPDATA%\ScalefoxData` |

The app reads every data path from one folder (`SALEFOX_DATA_DIR`, see `sale-fox-backend-main/app_paths.py`).
A developer run without it uses `.local-data/` inside the repository (git-ignored).

## Developer run

Requirements: Python 3.12, a current Node.js LTS (only to build or develop the dashboard), Google Chrome.

```sh
# backend
cd sale-fox-backend-main
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt          # Windows: .venv\Scripts\pip install -r requirements.txt
PORT=5077 .venv/bin/python app.py                  # data goes to ../.local-data unless SALEFOX_DATA_DIR is set

# dashboard (second terminal)
cd sale-fox-frontend-main
npm install
npm run dev                                        # http://127.0.0.1:5173, proxies /api to port 5077
```

Optional settings are listed (without values) in [.env.example](.env.example).

### Background jobs and Chrome ports (environment switches)

| Variable | Default | Effect |
|---|---|---|
| `STORE_HEALTH_INTERVAL_HOURS` | `6` | Background store check (a test search on every store). `0` = off everywhere. In an installed app (`SCALEFOX_HOME` set) it runs only when `settings.json` has `"store_health": true` (the "Check stores every 6 hours" switch in the sidebar), and the first check waits one full interval. A developer run keeps it on, first check 60 s after start. |
| `PRICE_WATCH_INTERVAL_MIN` | `30` | Price-alert checks (minutes); `0` = off. |
| `ORDER_TRACKING_INTERVAL_HOURS` | `1` | Order tracking (hours); `0` = off. |
| `ORDER_TRACKING_AFTER_ORDER` | on | Tracking reads 3 / 30 min after an order; `0` = off. |
| `SALEFOX_DAILY_REPORT_AT` | `23:55` | Nightly report time; `off` = off. |
| `AUTOMATION_DEVTOOLS_BASE_PORT` | derived | First Chrome DevTools port. By default each data folder gets its own block in 15000-25700 (derived from the data folder path), so two installs or a test copy never share ports. The app only ever attaches to a Chrome it started on its own profile folder; any other Chrome on the port is refused and a free port is used instead. |

Test or second copies on a computer that already runs Scalefox: give them their own `SALEFOX_DATA_DIR` and set the
switches above to `0` / `off`.

Tests (backend, standard `unittest`; no real store, profile or data folder is used):

```sh
cd sale-fox-backend-main
.venv/bin/python -m unittest $(ls test_*.py | sed 's/\.py$//')
```

Browser end-to-end tests are opt-in (`SALEFOX_E2E=1`). Before committing, run
`python scripts/scan_secrets.py --strict` (no secrets or personal data may be committed).

Releases: see [docs/RELEASING.md](docs/RELEASING.md).

## License

All rights reserved. The source is public for viewing and evaluation only. Installing and running the official
releases is allowed only for people the owner authorises; no copying, modification, redistribution or commercial use
without written permission. See [LICENSE](LICENSE).
