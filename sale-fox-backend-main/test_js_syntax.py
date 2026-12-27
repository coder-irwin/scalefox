"""Every JavaScript snippet the bot sends to a store must at least parse (16 Dec 2026: a Python escape turned "\\n" into
a real line break inside a JS regex - "Invalid regular expression: missing /" - and every JioMart order failed).
Each string constant that looks like page JavaScript is compiled in a real browser with new Function(code) - compiled
only, never run. Nothing is contacted."""
import os, sys, types, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "automation"))
import tests_support  # noqa: F401,E402

MODULES = ["unified_automation", "review_guard", "bulk_quantity", "upi_watch", "payment_systems.amazon_payment",
           "payment_systems.flipkart_payment", "payment_systems.jiomart_payment", "payment_systems.croma_payment",
           "payment_systems.reliance_payment",
           # 24 Dec 2026: the brand stores' payment step and their own payment pages (vivo cashier / Paytm, OPPO)
           "payment_systems.brand_payment", "payment_systems.brand_pay_pages"]
HINTS = ("document.", "querySelector", "innerText", "arguments[0]", "location.")


def snippets():
    import importlib
    seen = {}

    def walk(co, where):
        for c in co.co_consts:
            if isinstance(c, str) and any(h in c for h in HINTS) and len(c) > 25:
                seen.setdefault(c, where)
            elif isinstance(c, types.CodeType):
                walk(c, f"{where}.{c.co_name}")

    for name in MODULES:
        mod = importlib.import_module(name)
        for attr, obj in vars(mod).items():
            if isinstance(obj, str) and any(h in obj for h in HINTS) and len(obj) > 25:
                seen.setdefault(obj, f"{name}.{attr}")
            if isinstance(obj, types.FunctionType) and obj.__module__ == mod.__name__:
                walk(obj.__code__, f"{name}.{attr}")
            if isinstance(obj, type) and obj.__module__ == mod.__name__:
                for k, v in vars(obj).items():
                    f = v.__func__ if isinstance(v, (staticmethod, classmethod)) else v
                    if isinstance(f, types.FunctionType):
                        walk(f.__code__, f"{name}.{attr}.{k}")
                    elif isinstance(v, str) and any(h in v for h in HINTS) and len(v) > 25:
                        seen.setdefault(v, f"{name}.{attr}.{k}")
    return seen


@unittest.skipIf(os.environ.get("SKIP_BROWSER_TESTS"), "browser tests disabled")
class JsSyntaxTests(unittest.TestCase):
    def test_every_snippet_parses(self):
        from selenium import webdriver
        found = snippets()
        self.assertGreater(len(found), 50)
        o = webdriver.ChromeOptions(); o.add_argument("--headless=new")
        d = webdriver.Chrome(options=o)
        bad = []
        try:
            d.get("data:text/html,<p>x</p>")
            for code, where in found.items():
                if code.lstrip().startswith("<") or "%s" in code or "{" not in code and "(" not in code:
                    continue  # Python format templates / plain text, not page JavaScript
                if any(ch in code for ch in "\x08\x0b\x0c\x07"):  # 16 Dec: '\\b' in a non-raw string became a backspace
                    bad.append(f"{where}: control character in page JavaScript (use a raw string) :: {code[:90]!r}")
                    continue
                err = d.execute_script("try { new Function(arguments[0]); return ''; } catch (e) { return String(e); }", code)
                if err:
                    bad.append(f"{where}: {err} :: {code[:90]!r}")
        finally:
            d.quit()
        self.assertEqual(bad, [], "\n".join(bad))


if __name__ == "__main__":
    unittest.main()
