"""Daily health report (18 Dec 2026): what the app measured on one day, nothing estimated.

Sections:
  a) checkout attempts per store x payment method from the order log, classified with the same rules as
     /api/run-health (placed / store said no / app-side failure / stopped);
  b) the runs that failed that day and where they stopped (run journal FAILURE records);
  c) self-heals that day (journal lines starting "Healed" or "Closed the store's");
  d) the latest store-health canary results (store_health.latest());
  e) expected vs seen at checkout milestones: the page a milestone line's own words promise against the 'seen_page'
     the journal recorded (page_model), per store; messages with no fixed expectation are counted as unmapped.

Usage:  python daily_report.py [YYYY-MM-DD] [--write]
        --write saves DAILY_REPORT_<date>.md in <data root>/logs/daily_reports (app_paths; SALEFOX_DAILY_REPORT_DIR).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

BACKEND_ROOT = Path(__file__).resolve().parent
for _p in (BACKEND_ROOT, BACKEND_ROOT / "automation"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app_paths  # noqa: E402


def reports_dir() -> Path:
    """Where the daily reports go: <data root>/logs/daily_reports (SALEFOX_DAILY_REPORT_DIR overrides)."""
    return app_paths.daily_reports_dir()


KINDS = ("placed", "store_said_no", "app_failed", "stopped")
KIND_LABELS = {"placed": "Placed", "store_said_no": "Store said no", "app_failed": "App-side failure", "stopped": "Stopped"}
HEAL_PREFIXES = ("Healed", "Closed the store's")

# Copied from /api/run-health in app.py (18 Dec 2026): keep the two in step.
STORE_SIDE = re.compile(r"out of stock|currently unavailable|not deliverable|cod not available|unavailable for this payment|"
                        r"not available|limit|quantity limit|sold out|not answering|did not accept gstin|signed out|"
                        r"not signed in|did not show its otp screen", re.I)
PLACED_STATUSES = ("Confirmed", "Cancelled", "Cancellation requested", "Returned", "Refunded")
STOPPED_STATUSES = ("Stopped", "Rehearsed", "Not placed", "Payment pending", "Awaiting confirmation", "Awaiting bank login")  # 18 Dec: Rehearsed = Test only, never a failure

# 18 Dec 2026 (phase 2.4): milestone lines = run_journal.record's rule (level HANDOFF or one of these prefixes); keep
# the two in step. Each rule: (kind, label, level it needs or None, message regex, pages the step's words promise).
# A milestone line that matches no rule, or more than one, is 'unmapped' and never compared (no guessing).
MILESTONE_PREFIXES = ("Arrived on", "Advanced from", "Clicked 'Buy Now'", "Submitted the")
MILESTONE_RULES: Tuple[Tuple[str, str, Optional[str], "re.Pattern[str]", Tuple[str, ...]], ...] = (
    ("arrived_payment", "Arrived on the payment stage", None,
     re.compile(r"^Arrived on .*\bpayment (stage|page)\b", re.I), ("payment",)),
    ("advanced_checkout", "Advanced from the cart to checkout", None,
     re.compile(r"^Advanced from .*\bcart to checkout\b", re.I), ("address", "order_summary", "payment", "login")),
    ("buy_now", "Clicked 'Buy Now'", None,
     re.compile(r"^Clicked 'Buy Now'"), ("cart", "address", "order_summary", "login", "product")),
    ("submitted_card", "Submitted the card", None,
     re.compile(r"^Submitted the\b.*\bcard\b", re.I), ("bank_otp", "off_store", "payment")),
    ("handoff_bank_otp", "Hand-off: bank OTP", "HANDOFF",
     re.compile(r"\bbank(?:'s)?\b[^.]*\bOTP\b", re.I), ("bank_otp", "off_store")),
    ("handoff_upi_qr", "Hand-off: UPI / QR", "HANDOFF",
     re.compile(r"\bUPI\b|\bQR\b"), ("upi_qr", "payment")),
    # 18 Dec 2026: the two most frequent real milestone lines (all of today's were 'unmapped' without these)
    ("final_step", "Final step reached (stopped before submit)", "HANDOFF",
     re.compile(r"^FINAL STEP REACHED\b"), ("payment", "order_summary")),
    ("bulk_waits_payment", "Bulk order waits for payment", "HANDOFF",
     re.compile(r"^Bulk B-\w+: order \d+ waits for payment\b"), ("payment", "bank_otp", "upi_qr", "off_store")),
)
MILESTONE_OUTCOMES = ("match", "mismatch", "not_recorded")


def classify(row: Dict[str, Any]) -> str:
    """placed / stopped / store_said_no / app_failed - same rules as /api/run-health."""
    status, details = str(row.get("status") or ""), str(row.get("details") or "")
    if status in PLACED_STATUSES and row.get("order_id"):
        return "placed"
    if status in STOPPED_STATUSES:
        return "stopped"
    if status == "COD not available" or STORE_SIDE.search(details):
        return "store_said_no"
    return "app_failed"


def store_key(store: str) -> str:
    store = str(store or "")
    return "reliance" if store.lower().startswith("reliance") else store.lower()


def _empty_counts() -> Dict[str, int]:
    return {"runs": 0, **{k: 0 for k in KINDS}}


def _orders_section(day: str) -> Dict[str, Any]:
    import order_log
    by_store: Dict[str, Dict[str, Any]] = {}
    totals = _empty_counts()
    not_placed: List[Dict[str, str]] = []
    for row in order_log.read_orders():
        if str(row.get("recorded_at") or "")[:10] != day:
            continue
        key = store_key(row.get("store"))
        method = str(row.get("payment_method") or "").strip().lower() or "(none)"
        kind = classify(row)
        rec = by_store.setdefault(key, {"store": str(row.get("store") or key), "total": _empty_counts(), "methods": {}})
        for counts in (rec["total"], rec["methods"].setdefault(method, _empty_counts()), totals):
            counts["runs"] += 1
            counts[kind] += 1
        if kind != "placed":
            not_placed.append({"time": str(row.get("recorded_at") or "")[11:19], "store": key, "method": method,
                               "kind": kind, "status": str(row.get("status") or ""),
                               "details": str(row.get("details") or "")[:160]})
    not_placed.sort(key=lambda r: r["time"])
    return {"totals": totals, "stores": dict(sorted(by_store.items())), "not_placed": not_placed}


def _journal_section(day: str) -> Dict[str, Any]:
    """FAILURE records and self-heal lines of one day, read from data/journal/<day>/*.jsonl (run_journal format)."""
    import run_journal
    folder = run_journal._root() / day
    failures: List[Dict[str, Any]] = []
    heals: List[Dict[str, Any]] = []
    runs = 0
    if folder.is_dir():
        for f in sorted(folder.glob("*.jsonl")):
            runs += 1
            store = f.name.split("_")[0]
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                msg = str(e.get("msg") or "")
                if e.get("level") == "FAILURE":
                    failures.append({"time": e.get("t", ""), "store": store, "run": f.name, "page": e.get("page", ""),
                                     "url": e.get("url", ""), "where": e.get("where", ""), "message": msg,
                                     "screenshot": e.get("screenshot", "")})
                elif msg.startswith(HEAL_PREFIXES):
                    heals.append({"time": e.get("t", ""), "store": store, "run": f.name, "level": e.get("level", ""),
                                  "message": msg})
    failures.sort(key=lambda r: (r["time"], r["run"]))
    heals.sort(key=lambda r: (r["time"], r["run"]))
    heal_counts: Dict[str, int] = {}
    for h in heals:
        heal_counts[h["store"]] = heal_counts.get(h["store"], 0) + 1
    return {"folder": str(folder), "folder_exists": folder.is_dir(), "run_files": runs,
            "failures": failures, "heals": heals, "heals_by_store": dict(sorted(heal_counts.items()))}


def _journal_entries(path: Path) -> Iterator[Dict[str, Any]]:
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            yield e


def is_milestone(level: str, msg: str) -> bool:
    return level == "HANDOFF" or msg.startswith(MILESTONE_PREFIXES)


def milestone_rule(level: str, msg: str):
    """The one MILESTONE_RULES entry this line matches, or None (no rule, or ambiguous: several rules)."""
    hits = [r for r in MILESTONE_RULES if (r[2] is None or r[2] == level) and r[3].search(msg)]
    return hits[0] if len(hits) == 1 else None


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.")
    except Exception:  # noqa: BLE001
        return ""


def _milestones_section(day: str) -> Dict[str, Any]:
    """Expected vs seen at the checkout's milestone lines of one day (run journal 'seen_page' / 'seen_url')."""
    import run_journal
    folder = run_journal._root() / day
    stores: Dict[str, Dict[str, Any]] = {}
    totals = {"milestones": 0, **{k: 0 for k in MILESTONE_OUTCOMES}, "unmapped": 0}
    mismatches: List[Dict[str, Any]] = []
    unmapped: List[Dict[str, Any]] = []
    if folder.is_dir():
        for f in sorted(folder.glob("*.jsonl")):
            store = f.name.split("_")[0]
            for e in _journal_entries(f):
                level, msg = str(e.get("level") or ""), str(e.get("msg") or "")
                if not is_milestone(level, msg):
                    continue
                rec = stores.setdefault(store, {"kinds": {}, "milestones": 0, **{k: 0 for k in MILESTONE_OUTCOMES},
                                                "unmapped": 0})
                rec["milestones"] += 1
                totals["milestones"] += 1
                rule = milestone_rule(level, msg)
                if rule is None:
                    rec["unmapped"] += 1
                    totals["unmapped"] += 1
                    unmapped.append({"time": e.get("t", ""), "store": store, "run": f.name, "level": level,
                                     "message": msg[:200]})
                    continue
                kind, label, _, _, expected = rule
                k = rec["kinds"].setdefault(kind, {"label": label, "expected": list(expected),
                                                   **{o: 0 for o in MILESTONE_OUTCOMES}})
                seen = str(e.get("seen_page") or "").strip()  # older lines have no seen_page
                outcome = "not_recorded" if not seen else ("match" if seen in expected else "mismatch")
                for counts in (k, rec, totals):
                    counts[outcome] += 1
                if outcome == "mismatch":
                    url = str(e.get("seen_url") or "")
                    mismatches.append({"time": e.get("t", ""), "store": store, "run": f.name, "kind": kind,
                                       "label": label, "expected": list(expected), "message": msg[:200],
                                       "seen_page": seen, "seen_url": url, "host": _host(url)})
    mismatches.sort(key=lambda r: (r["time"], r["run"]))
    unmapped.sort(key=lambda r: (r["time"], r["run"]))
    return {"folder": str(folder), "folder_exists": folder.is_dir(), "stores": dict(sorted(stores.items())),
            "totals": totals, "mismatches": mismatches, "unmapped": unmapped}


def _canary_section(day: str) -> Dict[str, Any]:
    import store_health
    data = store_health.latest()
    stores = {}
    for name, r in sorted((data.get("stores") or {}).items()):
        stores[name] = {"status": r.get("status"), "query": r.get("query"), "products": r.get("products"),
                        "with_price": r.get("with_price"), "reasons": list(r.get("reasons") or []),
                        "expectations": list(r.get("expectations") or []), "checked_at": r.get("checked_at")}
    alerts = [a for a in (data.get("alerts") or []) if str(a.get("time") or "").startswith(day)]
    checked_at = data.get("checked_at")
    return {"checked_at": checked_at, "checked_on_day": bool(checked_at and str(checked_at).startswith(day)),
            "stores": stores, "alerts_on_day": alerts}


def _section(fn, day: str) -> Dict[str, Any]:
    try:
        return fn(day)
    except Exception as exc:  # a missing source must not hide the other sections
        return {"error": f"{type(exc).__name__}: {exc}"}


def build_report(day: Optional[str] = None) -> Dict[str, Any]:
    day = day or datetime.now().strftime("%Y-%m-%d")
    datetime.strptime(day, "%Y-%m-%d")  # ValueError for a bad date
    return {"day": day, "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "orders": _section(_orders_section, day), "journal": _section(_journal_section, day),
            "canaries": _section(_canary_section, day), "milestones": _section(_milestones_section, day)}


def _cell(value: Any) -> str:
    return str(value if value not in (None, "") else "-").replace("|", "/").replace("\n", " ")


def _table(headers: List[str], rows: List[List[Any]]) -> List[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(_cell(v) for v in row) + " |" for row in rows]
    return out


def render_markdown(report: Dict[str, Any]) -> str:
    day = report["day"]
    lines = [f"# Daily report {day}", "",
             f"Generated {report['generated_at']}. Every number below is read from the app's own records "
             "(order log, run journal, store-health results); nothing is estimated.", ""]

    # a) orders
    o = report.get("orders") or {}
    lines += ["## 1. Checkout attempts (order log)", ""]
    if "error" in o:
        lines += [f"Order log could not be read: {o['error']}", ""]
    elif not o.get("totals", {}).get("runs"):
        lines += [f"No checkout attempts recorded on {day}.", ""]
    else:
        t = o["totals"]
        lines += [f"{t['runs']} attempt(s): {t['placed']} placed, {t['store_said_no']} store said no, "
                  f"{t['app_failed']} app-side failure(s), {t['stopped']} stopped.", ""]
        rows = []
        for key, rec in o["stores"].items():
            for method, c in sorted(rec["methods"].items()):
                rows.append([key, method, c["runs"], c["placed"], c["store_said_no"], c["app_failed"], c["stopped"]])
            c = rec["total"]
            rows.append([f"**{key} total**", "", c["runs"], c["placed"], c["store_said_no"], c["app_failed"], c["stopped"]])
        lines += _table(["Store", "Payment method", "Attempts", "Placed", "Store said no", "App-side failure", "Stopped"], rows)
        lines += [""]
        if o.get("not_placed"):
            lines += ["Attempts that did not place an order:", ""]
            lines += _table(["Time", "Store", "Method", "Class", "Status", "Details"],
                            [[r["time"], r["store"], r["method"], KIND_LABELS[r["kind"]], r["status"], r["details"]]
                             for r in o["not_placed"]])
            lines += [""]

    # b) failures, c) heals
    j = report.get("journal") or {}
    lines += ["## 2. Failed runs and where they stopped (run journal)", ""]
    if "error" in j:
        lines += [f"Run journal could not be read: {j['error']}", ""]
    elif not j.get("folder_exists"):
        lines += [f"No run journal for {day} ({j.get('folder')}).", ""]
    else:
        lines += [f"{j['run_files']} run file(s) in the journal; {len(j['failures'])} failure record(s).", ""]
        if j["failures"]:
            lines += _table(["Time", "Store", "Page", "Where it stopped", "Message", "Screenshot"],
                            [[f["time"], f["store"], f["page"], f["where"][:160], f["message"][:120], f["screenshot"]]
                             for f in j["failures"]])
            lines += [""]
    lines += ["## 3. Self-heals (run journal)", ""]
    if "error" in j:
        lines += [f"Run journal could not be read: {j['error']}", ""]
    elif not j.get("heals"):
        lines += [f"No self-heal lines in the journal on {day}.", ""]
    else:
        per = ", ".join(f"{s} {n}" for s, n in j["heals_by_store"].items())
        lines += [f"{len(j['heals'])} self-heal line(s): {per}.", ""]
        lines += _table(["Time", "Store", "What the app did"], [[h["time"], h["store"], h["message"][:200]] for h in j["heals"]])
        lines += [""]

    # d) canaries
    c = report.get("canaries") or {}
    lines += ["## 4. Store-health canaries (latest check)", ""]
    if "error" in c:
        lines += [f"Store-health results could not be read: {c['error']}", ""]
    elif not c.get("stores"):
        lines += ["No store-health check has been recorded yet.", ""]
    else:
        when = c.get("checked_at")
        lines += [f"Last check: {when}" + ("" if c.get("checked_on_day") else f" (not on {day})") + ".", ""]
        rows = []
        for name, s in c["stores"].items():
            exp = "; ".join(f"'{e.get('query')}' {e.get('got')}/{e.get('min')}" for e in s["expectations"]) or "-"
            rows.append([name, s["status"], s["query"], s["products"], s["with_price"], exp, "; ".join(s["reasons"]) or "-"])
        lines += _table(["Store", "Status", "Query", "Products", "With price", "Expected queries (got/min)", "Reasons"], rows)
        lines += [""]
        alerts = c.get("alerts_on_day") or []
        lines += [f"Alerts on {day}: {len(alerts)}."]
        for a in alerts:
            lines += [f"- {a.get('time')} {a.get('store')}: {a.get('from')} -> {a.get('to')}: {'; '.join(a.get('reasons') or [])}"]
        lines += [""]

    # e) expected vs seen
    m = report.get("milestones") or {}
    lines += ["## 5. Expected vs seen at checkout milestones (run journal)", ""]
    if "error" in m:
        lines += [f"Run journal could not be read: {m['error']}", ""]
    elif not m.get("folder_exists"):
        lines += [f"No run journal for {day} ({m.get('folder')}).", ""]
    elif not m.get("totals", {}).get("milestones"):
        lines += [f"No milestone lines in the journal on {day}.", ""]
    else:
        t = m["totals"]
        lines += [f"{t['milestones']} milestone line(s): {t['match']} seen page as expected, {t['mismatch']} not as "
                  f"expected, {t['not_recorded']} seen page not recorded, {t['unmapped']} unmapped (no expected page "
                  "for that message; not compared).", ""]
        rows = []
        for store, rec in m["stores"].items():
            for k in rec["kinds"].values():
                rows.append([store, k["label"], ", ".join(k["expected"]), k["match"], k["mismatch"], k["not_recorded"], ""])
            rows.append([f"**{store} total**", "", "", rec["match"], rec["mismatch"], rec["not_recorded"], rec["unmapped"]])
        lines += _table(["Store", "Milestone", "Expected page(s)", "As expected", "Not as expected", "Not recorded",
                         "Unmapped"], rows)
        lines += [""]
        if m.get("mismatches"):
            lines += ["Milestones where the app saw a different page:", ""]
            lines += _table(["Time", "Store", "Run file", "Message", "Expected", "Seen page", "URL host"],
                            [[r["time"], r["store"], r["run"], r["message"][:120], ", ".join(r["expected"]),
                              r["seen_page"], r["host"]] for r in m["mismatches"]])
            lines += [""]
        if m.get("unmapped"):
            lines += ["Unmapped milestone lines (not compared):", ""]
            lines += _table(["Time", "Store", "Run file", "Level", "Message"],
                            [[r["time"], r["store"], r["run"], r["level"], r["message"][:120]] for r in m["unmapped"]])
            lines += [""]
    return "\n".join(lines).rstrip() + "\n"


def write_report(report: Dict[str, Any], docs_dir: Optional[Path] = None) -> Path:
    folder = Path(docs_dir) if docs_dir else reports_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"DAILY_REPORT_{report['day']}.md"
    path.write_text(render_markdown(report), encoding="utf-8")
    return path


_scheduler_started = False


def start_scheduler(at: str = "23:55") -> Optional["threading.Thread"]:
    """Write today's report every day at `at` (local time) to <data root>/logs/daily_reports/DAILY_REPORT_<date>.md (18 Dec 2026, owner: the
    report must not need asking). SALEFOX_DAILY_REPORT_AT=off disables it. Never raises."""
    import os
    import threading
    import time as _time
    from datetime import datetime as _dt, timedelta as _td
    global _scheduler_started
    at = os.environ.get("SALEFOX_DAILY_REPORT_AT", at)
    if _scheduler_started or str(at).lower() in ("off", "0", "", "none"):
        return None
    try:
        hour, minute = (int(x) for x in str(at).split(":"))
    except ValueError:
        return None

    def loop():
        while True:
            now = _dt.now()
            nxt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if nxt <= now:
                nxt += _td(days=1)
            _time.sleep(max(1.0, (nxt - _dt.now()).total_seconds()))
            try:
                write_report(build_report(nxt.strftime("%Y-%m-%d")))
            except Exception:  # noqa: BLE001 - a report must never take the app down
                pass
            _time.sleep(61)

    _scheduler_started = True
    thread = threading.Thread(target=loop, name="daily-report", daemon=True)
    thread.start()
    return thread


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Daily health report (measured numbers only).")
    parser.add_argument("day", nargs="?", help="YYYY-MM-DD (default: today)")
    parser.add_argument("--write", action="store_true", help="save DAILY_REPORT_<date>.md in the data root (logs/daily_reports)")
    args = parser.parse_args(argv)
    try:
        report = build_report(args.day)
    except ValueError:
        parser.error(f"not a date (YYYY-MM-DD): {args.day}")
    print(render_markdown(report))
    if args.write:
        print(f"Saved {write_report(report)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
