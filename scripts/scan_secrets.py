#!/usr/bin/env python3
"""Secret / personal-data scanner for this repository (standard library only).

Usage:
    python scripts/scan_secrets.py [PATH ...] [--denylist FILE] [--strict] [--quiet] [--all]
    python scripts/scan_secrets.py --self-test

With no PATH the whole repository (parent of scripts/) is scanned, skipping SKIP_DIRS (.git, node_modules, venvs,
dist, logs, data, ...) and *_profiles folders. With explicit PATHs (e.g. an unzipped log bundle) EVERYTHING under
them is scanned, logs/ and data/ included. --all scans everything in the default repository scan too.
Image/font/archive/database files (SKIP_EXT) and binary files are never read. Files ending in .gz are decompressed
and scanned too. Exit code 0 = clean, 1 = at least one finding, 2 = usage error.

Rules (each finding prints file:line, the rule name and a MASKED value; real values are never printed):
  private-key, aws-key, github-token, slack-token, google-api-key, stripe-key, jwt, bearer-token,
  assigned-secret (password/token/api_key/secret = "<literal>"), smtp-app-password,
  card-number (Luhn-valid 13-19 digits, public test numbers and labelled order numbers allowed), cvv (cvv = <digits> other than test values),
  upi-id, phone-in (Indian mobile 6-9 + 9 digits, placeholder numbers allowed), email (non-example addresses),
  gstin (Indian GST number), tunnel-url (cloudflared / ngrok / localtunnel ...), denylist (literal terms),
  owner-path (absolute home-directory paths such as /Users/<name>/; a warning unless --strict).

Allow a single line by adding the marker  scan-secrets: allow  in a comment on that line.

Deny-list: plain-text file, one literal per line (case-insensitive), e.g. real names, address fragments, IDs.
Keep it OUTSIDE the repository (or git-ignored); pass it with --denylist or SCAN_SECRETS_DENYLIST=/path.

Pre-commit hook example (.git/hooks/pre-commit):
    #!/bin/sh
    exec python3 scripts/scan_secrets.py
"""

from __future__ import annotations

import gzip
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "logs", "data", ".pytest_cache", "_tmp"}
SKIP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".eot", ".pdf", ".zip",
            ".sqlite3", ".db", ".pyc"}
SELF = Path(__file__).resolve()
ALLOW_MARK = "scan-secrets: allow"

# ---------- allow-lists (placeholders / public test values) ----------
TEST_CARDS = {
    "4111111111111111", "4242424242424242", "4000056655665556", "4012888888881881", "4222222222222",
    "4000000000000002", "4000000000000077", "4000000000003220", "4000000000009995", "4111111111111",
    "5555555555554444", "5105105105105100", "5200828282828210", "2223003122003222",
    "378282246310005", "371449635398431", "6011111111111117", "6011000990139424",
    "3056930009020004", "36227206271667", "3566002020360505", "6200000000000005",
    "6070000000000006", "3530111333300000",
}
# public helpline / WhatsApp numbers printed on the stores' own pages (saved fixtures), not personal numbers
PUBLIC_NUMBERS = {"9871502777", "9958808080", "9289643388", "8860396039"}
TEST_CVV = {"000", "111", "123", "321", "999", "1234", "0000"}
EMAIL_SAFE_DOMAINS = re.compile(
    r"(^|\.)(example\.(com|org|net|in)|invalid|test|localhost|example|x\.com|y\.com|b\.com|b\.in|company\.com|"
    r"users\.noreply\.github\.com|"
    # public corporate / support / standards addresses that appear in saved store pages
    r"apple\.com|vivo\.com|oppo\.com|samsung\.com|flipkart\.com|amazon\.(in|com)|mi\.com|xiaomi\.com|croma\.com|"
    r"jiomart\.com|ril\.com|reliancedigital\.in|reliancedigital\.com|tatadigital\.com|xtracover\.com|w3\.org|"
    r"sentry\.io|sentry-next\.wixpress\.com|razorpay\.com|paytm\.com|juspay\.in|payu\.in|billdesk\.com|"
    r"gmail\.com\.invalid)$",
    re.I,
)
WEBMAIL = re.compile(r"(^|\.)(gmail|googlemail|rediffmail|rediff|yahoo|ymail|outlook|hotmail|live|icloud|me|"
                     r"proton|protonmail|zoho|aol|gmx)\.(com|in|co\.in|me)$", re.I)
GENERIC_LOCAL = re.compile(
    r"^(someone|someone\.else|one|two|three|other|another|a|b|c|x|y|z|u|e|s|name|a\.b|sender|recipient|owner|"
    r"own|person|keep|old|new|fallback|guest|buyer|req|addr|ops\d*|support|info|noreply|no-reply|mailbox|"
    r"inbox(client|admin|user)?|client\d*|admin\d*|operator\d*|viewer\d*|e2e|demo\d*|user\d*|test[\w.+-]*|"
    r"example[\w.+-]*|[a-z]\d{1,2}|dummy[\w.+-]*|fake[\w.+-]*|placeholder[\w.+-]*)$",
    re.I,
)
FILE_TLDS = {"png", "jpg", "jpeg", "svg", "webp", "gif", "js", "css", "avif", "ico", "mjs", "json", "html", "woff2"}
UPI_HANDLES = (
    "ybl|ibl|axl|okhdfcbank|okicici|oksbi|okaxis|paytm|pthdfc|ptsbi|ptyes|ptaxis|apl|yapl|rapl|upi|icici|"
    "hdfcbank|sbi|axisbank|axisb|kotak|idfcbank|jupiteraxis|fbl|ikwik|freecharge|waaxis|wahdfcbank|waicici|"
    "wasbi|abfspay|pingpay|timecosmos|slc|superyes|naviaxis|yesbank|yesbankltd|indus|federal|aubank|dbs|"
    "barodampay|unionbank|pnb|boi|cnrb|allbank|airtel|jio|postbank|mairtel|ezeepay|axisbank|kmbl|hsbc|sc|citi"
)
UPI_SAFE_LOCAL = re.compile(r"^(test|success|failure|example|user|demo|name|someone|x|abc|yourname|"
                            r"your[\w.-]*|test[\w.-]*|90000\d{5}|merchant|payee|vpa)$", re.I)

RULES_SIMPLE = [
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY")),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("slack-token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("stripe-key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{16,}")),
    ("openai-anthropic-key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{32,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("tunnel-url", re.compile(r"https?://[A-Za-z0-9-]+\.(?:trycloudflare\.com|ngrok(?:-free)?\.(?:io|app|dev)|"
                              r"loca\.lt|localtunnel\.me|bore\.pub|serveo\.net|localhost\.run|lhr\.life|"
                              r"pinggy\.(?:io|link)|tunnelmole\.net)", re.I)),
]
BEARER = re.compile(r"\bBearer\s+([A-Za-z0-9_\-.=]{24,})")
ASSIGNED = re.compile(
    r"""(?ix)\b(password|passwd|pwd|smtp_pass|api[_-]?key|api[_-]?token|secret[_-]?key|client[_-]?secret|
    auth[_-]?token|access[_-]?token|salefox_api_token)\b["']?\s*[:=]\s*["']([^"'\s]{8,})["']""")
ASSIGNED_SAFE = re.compile(r"(?i)^(\$\{.*\}|<.*>|\{\{.*\}\}|changeme.*|change-me.*|example.*|test.*|dummy.*|fake.*|"
                           r"placeholder.*|x{6,}|\*{6,}|your[-_].*|redacted.*|secret[-_]?\d*|password\d*|"
                           r"correct[-_ ]horse.*|hunter2.*|s3cret.*|pa55.*|pass[-_]?word.*|wrong.*|right.*|"
                           r"new[-_].*|old[-_].*|admin[-_].*|client[-_].*|viewer[-_].*|operator[-_].*|"
                           r"tok[-_].*|token[-_].*|e2e[-_].*|secret[-_].*|abc.*|xyz.*|[a-z]+[-_](pw|pass|pwd)([-_]?\d+)?)$")
SMTP_APP_PW = re.compile(r"(?i)(smtp|app[_ -]?pass|mail[_ -]?pass)[^\n]{0,40}[\"']([a-z]{4}\s?[a-z]{4}\s?[a-z]{4}\s?[a-z]{4})[\"']")
CARD = re.compile(r"(?<![\w.\-/])((?:\d[ -]?){12,18}\d)(?![\w\-/])")
# A number right after an order label is a store order id, not a card (Mi order numbers are 16 digits and some pass
# Luhn): "order number 5…", "Order ID: 5…", "orderNo 5…", "Order #5…", "?order=5…", '"order_id": "5…"'.
ORDER_BEFORE = re.compile(r"""(?i)\border[\s_-]*(?:id|no\.?|num(?:ber)?|#)?["']?\s*[:#=]?\s*["']?\s*$""")
CVV = re.compile(r"""(?i)\b(?:cvv|cvc|cvv2|card_?code|security_?code)\b["']?\s*[:=]\s*["']?(\d{3,4})\b""")
UPI = re.compile(r"(?<![\w.\-])([\w.\-]{2,})@(" + UPI_HANDLES + r")\b(?![.\-@]\w)", re.I)
PHONE = re.compile(r"(?<![\w.\-/#])(?:\+?91[ \-]?)?([6-9]\d{4}[ \-]?\d{5})(?![\w\-/])")
EMAIL = re.compile(r"(?<![\w.%+\-])([A-Za-z0-9._%+\-]+)@([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,})")
GSTIN = re.compile(r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b")
GSTIN_SAFE = re.compile(r"^(\d\d[A-Z]{5}0000[A-Z]\dZ[0-9A-Z]|\d\d([A-Z])\2{4}\d{4}[A-Z]\dZ[0-9A-Z]|22AAAAA0000A1Z5|27AAPFU0939F1ZV|29ABCDE1234F1Z5|07AAAAA0000A1Z5|\d\dAAAAA\d{4}A1Z\w|"
                        r"\d\dABCDE\d{4}F1Z\w|99[A-Z]{5}9999[A-Z]9Z9)$")
OWNER_PATH = re.compile(r"(?<![\w.\-])(?:/Users/|/home/|[A-Za-z]:\\\\?Users\\\\?)([A-Za-z0-9._\-]+)")
OWNER_PATH_SAFE = {"you", "user", "username", "runner", "me", "name", "someone", "example", "salefox", "shared",
                   "public", "default", "<you>", "x", "test", "u"}
# Fictional home-directory owners used by the test suites (e.g. "C:\\Users\\Asha Rao" in installer tests, "Asha Verma"
# in checkout fixtures). Keep this list explicit and short; single-letter names (/Users/a) are treated as placeholders.
FAKE_TEST_HOME_USERS = {"asha"}
# SSH git remotes look like e-mail addresses (git@github.com:owner/repo.git) but are not personal data.
GIT_SSH_HOSTS = {"github.com", "gitlab.com", "bitbucket.org"}


def mask(v: str) -> str:
    v = v.strip()
    if len(v) <= 4:
        return "*" * len(v)
    keep = 2 if len(v) < 10 else 3
    return v[:keep] + "*" * (len(v) - keep - 2) + v[-2:]


def luhn_ok(d: str) -> bool:
    total, alt = 0, False
    for ch in reversed(d):
        n = ord(ch) - 48
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


def synthetic_card(d: str) -> bool:
    """Obvious fixture numbers: a run of 6+ zeros, or the last three 4-digit groups identical (4000 1234 1234 1234)."""
    return "000000" in d or (len(d) == 16 and d[4:8] == d[8:12] == d[12:16])


def placeholder_phone(d: str) -> bool:
    return (len(set(d)) <= 2 or d in {"9876543210", "9123456789", "6789012345", "7890123456", "8765432109"}
            or d in PUBLIC_NUMBERS or re.fullmatch(r"90000\d{5}|98765432\d\d|9{5}\d{5}|[6-9]0{5}\d{4}|[6-9]\d0{8}|[6-9]{2}0{7}\d", d) is not None)


def load_denylist(path: str | None) -> list[str]:
    path = path or os.environ.get("SCAN_SECRETS_DENYLIST")
    if not path:
        return []
    terms = []
    for line in Path(path).expanduser().read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and len(line) >= 4:
            terms.append(line.lower())
    return sorted(set(terms), key=len, reverse=True)


def scan_text(rel: str, text: str, deny: list[str], strict: bool):
    findings, warnings = [], []
    for no, line in enumerate(text.splitlines(), 1):
        if ALLOW_MARK in line:
            # A deliberately fake test value may be allowed on its line, but a REAL personal value never is:
            # the deny-list (real names/phones/emails from the owner's data) is still checked on allowed lines.
            low = OWNER_PATH.sub("/<home>/", line).lower()
            for term in deny:
                if term in low:
                    findings.append((rel, no, "denylist", mask(term)))
            continue
        if len(line) > 20000:  # minified HTML: scan in chunks so regexes stay linear-ish
            chunks = [line[i:i + 20000] for i in range(0, len(line), 19000)]
        else:
            chunks = [line]
        seen = set()
        for chunk in chunks:
            for rule, rx in RULES_SIMPLE:
                for m in rx.finditer(chunk):
                    seen.add((rule, m.group(0)))
            for m in BEARER.finditer(chunk):
                if not ASSIGNED_SAFE.match(m.group(1)):
                    seen.add(("bearer-token", m.group(1)))
            for m in ASSIGNED.finditer(chunk):
                v = m.group(2)
                if not ASSIGNED_SAFE.match(v) and not re.match(r"^(os\.|env|process\.|self\.|args\.|\w+\()", v):
                    seen.add(("assigned-secret", v))
            for m in SMTP_APP_PW.finditer(chunk):
                if m.group(2).replace(" ", "") == "abcdefghijklmnop":
                    continue
                seen.add(("smtp-app-password", m.group(2)))
            for m in CARD.finditer(chunk):
                raw = m.group(1)
                d = re.sub(r"[ -]", "", raw)
                if not (13 <= len(d) <= 19) or d[0] not in "23456":
                    continue
                if raw != d and not re.fullmatch(r"\d{4}([ -]\d{4}){2,3}([ -]\d{1,3})?|\d{4}[ -]\d{6}[ -]\d{4,5}", raw):
                    continue  # spaced digits that are not card-shaped (e.g. "2026 12 18 10 ...")
                if d[0] == "2" and not (len(d) == 16 and 222100 <= int(d[:6]) <= 272099):
                    continue  # Mastercard 2-series only; long numeric ids / nonces are not cards
                if len(set(d)) <= 2 or d in TEST_CARDS or not luhn_ok(d) or synthetic_card(d):
                    continue
                if ORDER_BEFORE.search(chunk[max(0, m.start() - 24):m.start()]):
                    continue  # a labelled store order number
                seen.add(("card-number", d))
            for m in CVV.finditer(chunk):
                if m.group(1) not in TEST_CVV:
                    seen.add(("cvv", m.group(1)))
            for m in UPI.finditer(chunk):
                local = m.group(1)
                if not UPI_SAFE_LOCAL.match(local) and not (local.isdigit() and placeholder_phone(local[-10:])):
                    seen.add(("upi-id", m.group(0)))
            for m in PHONE.finditer(chunk):
                d = re.sub(r"[ \-]", "", m.group(1))
                before = chunk[max(0, m.start() - 14):m.start()]
                if re.search(r"(node=|\+44 ?|serverName\":\"|[?&]id=)$", before):
                    continue  # Amazon browse-node ids, UK fictional numbers, server ids
                if not placeholder_phone(d):
                    seen.add(("phone-in", d))
            for m in EMAIL.finditer(chunk):
                local, dom = m.group(1), m.group(2)
                if local == "git" and dom.lower() in GIT_SSH_HOSTS and chunk[m.end():m.end() + 1] == ":":
                    continue  # git SSH remote, not an e-mail address
                if dom.rsplit(".", 1)[-1].lower() in FILE_TLDS or re.search(r"@\d+x\.", m.group(0)):
                    continue
                if EMAIL_SAFE_DOMAINS.search(dom):
                    continue
                if re.fullmatch(r"(?i)[\w.-]+\.(png|jpg|svg|webp)", local):
                    continue
                if WEBMAIL.search(dom) and GENERIC_LOCAL.match(local):
                    continue
                if not WEBMAIL.search(dom) and GENERIC_LOCAL.match(local) and re.fullmatch(r"[a-z]\.[a-z]{2,3}", dom):
                    continue
                if re.search(r"(?i)^(npm|core-js|babel|types|vitejs|react|eslint|rolldown|oxc|esbuild)", local):
                    continue
                seen.add(("email", f"{local}@{dom}"))
            for m in GSTIN.finditer(chunk):
                if not GSTIN_SAFE.match(m.group(1)):
                    seen.add(("gstin", m.group(1)))
            # home-directory paths are reported by the owner-path rule; keep them out of the deny-list check
            low = OWNER_PATH.sub("/<home>/", chunk).lower()
            for term in deny:
                if term in low:
                    seen.add(("denylist", term))
            for m in OWNER_PATH.finditer(chunk):
                user = m.group(1).lower()
                if user not in OWNER_PATH_SAFE and user not in FAKE_TEST_HOME_USERS and len(user) > 1:
                    seen.add(("owner-path", m.group(0)))
        for rule, val in sorted(seen):
            item = (rel, no, rule, mask(val))
            if rule == "owner-path" and not strict:
                warnings.append(item)
            else:
                findings.append(item)
    return findings, warnings


def iter_files(paths, skip_dirs: bool = True):
    """Files under paths. skip_dirs=False: every folder is walked (explicit paths, --all)."""
    for p in paths:
        p = Path(p).resolve()
        if p.is_file():
            yield p
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            if skip_dirs:
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.endswith("_profiles")]
            for f in filenames:
                if skip_dirs and f == ".git":  # a git worktree's pointer file (gitdir: <path>), never tracked
                    continue
                yield Path(dirpath) / f


def scan_roots(args, scan_all: bool = False):
    """(paths, skip_dirs): explicit paths are scanned whole; the default repo scan skips SKIP_DIRS unless --all."""
    if args:
        return list(args), False
    return [ROOT], not scan_all


def read(path: Path) -> str | None:
    if path.suffix.lower() in SKIP_EXT:
        return None
    data = path.read_bytes()
    if path.suffix == ".gz":
        try:
            data = gzip.decompress(data)
        except OSError:
            return None
    if b"\x00" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def self_test() -> int:
    """Explicit paths scan logs/ and data/; the default repo scan skips them unless --all. Temp folder outside the
    repository (<project>/.scalefox-test-tmp, or SCALEFOX_TEST_TMP), removed afterwards."""
    import contextlib
    import io
    import shutil
    import tempfile
    base = Path(os.environ.get("SCALEFOX_TEST_TMP") or (ROOT.parent / ".scalefox-test-tmp"))
    base.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="scan-selftest-", dir=str(base)))
    problems = []

    def check(cond, what):
        if not cond:
            problems.append(what)

    try:
        token = "gh" + "p_" + "Q7" * 18  # built at runtime: this file holds no token-shaped literal
        bundle = tmp / "bundle"
        files = {"logs/launcher.log": token, "data/settings.json": token, "store_profiles/x.txt": token,
                 "node_modules/pkg/a.js": token, "summary.txt": "nothing secret here"}
        for rel, body in files.items():
            (bundle / rel).parent.mkdir(parents=True, exist_ok=True)
            (bundle / rel).write_text(f"value = {body}\n", encoding="utf-8")
        every = {p.relative_to(bundle).as_posix() for p in iter_files([bundle], skip_dirs=False)}
        check(every == set(files), f"explicit walk saw {sorted(every)}")
        skipped = {p.relative_to(bundle).as_posix() for p in iter_files([bundle], skip_dirs=True)}
        check(skipped == {"summary.txt"}, f"default walk saw {sorted(skipped)}")
        check(scan_roots([str(bundle)]) == ([str(bundle)], False), "explicit path must not skip folders")
        check(scan_roots([]) == ([ROOT], True), "default repo scan must skip SKIP_DIRS")
        check(scan_roots([], scan_all=True) == ([ROOT], False), "--all must scan every folder")
        for argv in ([str(bundle), "--quiet"], ["--all", str(bundle), "--quiet"]):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(argv)
            fails = [ln for ln in out.getvalue().splitlines() if ln.startswith("FAIL") and "github-token" in ln]
            check(code == 1 and len(fails) == 4, f"main({argv[:-1]}) exit {code}, {len(fails)} findings (want 4)")
            check(token not in out.getvalue() + err.getvalue(), "a raw value was printed")
            check("5 files" in err.getvalue(), f"main({argv[:-1]}) summary: {err.getvalue().strip()}")
        # a Luhn-valid number after an order label is an order id; the same number after "card" is a card
        num = next(p + c for p in ["526122700100000"] for c in "0123456789" if luhn_ok(p + c))
        for line, want in ((f"(order number {num})", []), (f'"order_id": "{num}"', []), (f"?order={num}&x=1", []),
                           (f"card {num}", ["card-number"])):
            got = [f[2] for f in scan_text("t.txt", line, [], True)[0]]
            check(got == want, f"order-label rule: {got} for a {line.split(num)[0]!r} line (want {want})")
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)
        with contextlib.suppress(OSError):
            base.rmdir()
    for p in problems:
        print(f"self-test FAIL: {p}", file=sys.stderr)
    print("scan_secrets self-test: " + ("OK" if not problems else f"{len(problems)} problem(s)"), file=sys.stderr)
    return 0 if not problems else 1


def main(argv):
    args, deny_path, strict, quiet, scan_all = [], None, False, False, False
    it = iter(argv)
    for a in it:
        if a == "--denylist":
            deny_path = next(it, None)
        elif a == "--strict":
            strict = True
        elif a == "--quiet":
            quiet = True
        elif a == "--all":
            scan_all = True
        elif a == "--self-test":
            return self_test()
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0
        elif a.startswith("-"):
            print(f"unknown option {a}", file=sys.stderr)
            return 2
        else:
            args.append(a)
    missing = [a for a in args if not Path(a).exists()]
    if missing:
        print(f"scan_secrets: path not found: {', '.join(missing)}", file=sys.stderr)
        return 2
    deny = load_denylist(deny_path)
    findings, warnings, nfiles = [], [], 0
    roots, skip_dirs = scan_roots(args, scan_all)
    for path in iter_files(roots, skip_dirs=skip_dirs):
        if path.resolve() == SELF:
            continue
        text = read(path)
        if text is None:
            continue
        nfiles += 1
        try:
            rel = str(path.resolve().relative_to(ROOT))
        except ValueError:
            rel = str(path)
        f, w = scan_text(rel, text, deny, strict)
        findings += f
        warnings += w
    for rel, no, rule, val in warnings:
        if not quiet:
            print(f"WARN  {rel}:{no}: {rule}: {val}")
    for rel, no, rule, val in findings:
        print(f"FAIL  {rel}:{no}: {rule}: {val}")
    print(f"scan_secrets: {nfiles} files, {len(findings)} finding(s), {len(warnings)} warning(s)"
          f"{', deny-list terms: ' + str(len(deny)) if deny else ''}", file=sys.stderr)
    if nfiles == 0:
        print("scan_secrets: nothing was scanned", file=sys.stderr)
        return 2
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
