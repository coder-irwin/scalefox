"""18 Dec 2026: heal_memory (learned press order per store + intent) and its use in heal.act. No browser, no store.
The memory file lives in a throw-away folder under data/ (removed at exit); SALEFOX_HEAL_MEMORY points there for the
whole process, so test_heal run in the same command never writes data/heal_memory.json either."""
import atexit, json, os, shutil, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "automation"))
(ROOT / "data").mkdir(exist_ok=True)
_TMP = tempfile.mkdtemp(prefix="_test_heal_memory_", dir=str(ROOT / "data"))
atexit.register(shutil.rmtree, _TMP, True)
os.environ["SALEFOX_HEAL_MEMORY"] = os.path.join(_TMP, "process.json")

import heal  # noqa: E402
import heal_memory as hm  # noqa: E402

DEFAULT = ["click", "real mouse", "script click", "pointer on top", "Enter key"]


class MemoryFile(unittest.TestCase):
    def setUp(self):
        self.n = getattr(MemoryFile, "_n", 0) + 1; MemoryFile._n = self.n
        self.path = Path(_TMP) / f"t{self.n}_{self._testMethodName}.json"
        self.env = mock.patch.dict(os.environ, {"SALEFOX_HEAL_MEMORY": str(self.path)})
        self.env.start(); hm.reset_cache()

    def tearDown(self):
        self.env.stop(); hm.reset_cache()


class HealMemoryUnit(MemoryFile):
    def test_nothing_learnt_until_two_successes(self):
        self.assertEqual(hm.best("amazon", "checkout")["methods"], [])
        hm.record("amazon", "checkout", "real mouse", "proceed to buy", True)
        self.assertEqual(hm.best("amazon", "checkout"), {"methods": [], "labels": [], "demoted_methods": [], "demoted_labels": []})
        hm.record("amazon", "checkout", "real mouse", "proceed to buy", True)
        b = hm.best("amazon", "checkout")
        self.assertEqual(b["methods"], ["real mouse"]); self.assertEqual(b["labels"], ["proceed to buy"])

    def test_ranked_by_success_rate(self):
        for ok in (True, True, False, True, False):  # 3/5
            hm.record("croma", "pay step", "script click", "", ok)
        for ok in (True, True):  # 2/2
            hm.record("croma", "pay step", "real mouse", "", ok)
        hm.record("croma", "pay step", "click", "", True)  # 1 success: not yet learnt
        self.assertEqual(hm.best("croma", "pay step")["methods"], ["real mouse", "script click"])

    def test_three_fails_in_a_row_demote_and_a_success_restores(self):
        for _ in range(3):
            hm.record("", "continue", "real mouse", "continue", True)
        for _ in range(3):
            hm.record("", "continue", "real mouse", "continue", False)
        b = hm.best("", "continue")
        self.assertEqual(b["methods"], []); self.assertEqual(b["demoted_methods"], ["real mouse"])
        self.assertEqual(b["labels"], []); self.assertEqual(b["demoted_labels"], ["continue"])
        hm.record("", "continue", "real mouse", "continue", True)
        b = hm.best("", "continue")
        self.assertEqual(b["methods"], ["real mouse"]); self.assertEqual(b["demoted_methods"], [])

    def test_intent_store_and_label_are_normalised(self):
        hm.record(" Amazon ", "  Go   to\tCheckout ", "real mouse", "  Proceed  to Buy ", True)
        hm.record("amazon", "go to checkout", "real mouse", "proceed to buy", True)
        b = hm.best("AMAZON", "go to checkout ")
        self.assertEqual(b["methods"], ["real mouse"]); self.assertEqual(b["labels"], ["proceed to buy"])
        self.assertEqual(hm.best("flipkart", "go to checkout")["methods"], [])  # stores kept apart

    def test_persisted_atomically_and_reloaded(self):
        hm.record("jiomart", "checkout", "pointer on top", "checkout", True)
        hm.record("jiomart", "checkout", "pointer on top", "checkout", True)
        raw = json.loads(self.path.read_text())
        self.assertEqual(raw["entries"]["jiomart|checkout"]["methods"]["pointer on top"]["s"], 2)
        self.assertEqual([p.name for p in self.path.parent.glob(f".{self.path.name}*")], [])  # no temp file left
        hm.reset_cache()
        self.assertEqual(hm.best("jiomart", "checkout")["methods"], ["pointer on top"])

    def test_never_raises(self):
        self.path.write_text("{not json")
        self.assertEqual(hm.best("a", "b")["methods"], [])
        hm.record("a", "b", "click", "x", True)  # broken file replaced, no exception
        bad_dir = self.path.parent / f"dir_{self.n}"; bad_dir.mkdir()
        with mock.patch.dict(os.environ, {"SALEFOX_HEAL_MEMORY": str(bad_dir)}):  # path is a folder: unwritable
            hm.reset_cache()
            hm.record("a", "b", "click", "x", True); hm.record("a", "b", "click", "x", True)
            self.assertEqual(hm.best("a", "b")["methods"], ["click"])  # still learnt in this process
        hm.record(None, None, None, None, True)  # garbage in: ignored
        self.assertEqual(hm.best(object(), 12)["methods"], [])

    def test_bounded(self):
        with mock.patch.object(hm, "MAX_KEYS", 3), mock.patch.object(hm, "MAX_LABELS", 2):
            for i in range(5):
                hm.record("s", f"intent {i}", "click", "", True)
            for i in range(4):
                hm.record("s", "intent 4", "", f"label {i}", True)
            data = json.loads(self.path.read_text())["entries"]
            self.assertEqual(len(data), 3)
            self.assertNotIn("s|intent 0", data)  # least recently used dropped
            self.assertEqual(len(data["s|intent 4"]["labels"]), 2)
        for _ in range(hm.MAX_COUNT + 5):
            hm.record("s", "many", "click", "", True)
        s = json.loads(self.path.read_text())["entries"]["s|many"]["methods"]["click"]
        self.assertLessEqual(s["s"] + s["f"], hm.MAX_COUNT)

    def test_order_keeps_the_same_set(self):
        self.assertEqual(hm.order(DEFAULT, [], []), DEFAULT)
        self.assertEqual(hm.order(DEFAULT, ["pointer on top", "made up"], ["click"]),
                         ["pointer on top", "real mouse", "script click", "Enter key", "click"])

    def test_default_path_and_tests_never_write_data(self):
        env = {k: v for k, v in os.environ.items() if k != "SALEFOX_HEAL_MEMORY"}
        with mock.patch.dict(os.environ, env, clear=True):
            import app_paths  # the default is in the data root (27 Dec 2026), never the code folder
            want = app_paths.data_dir("run", "heal_memory.json")
            mods = {k: v for k, v in sys.modules.items() if k != "tests_support"}
            with mock.patch.dict(sys.modules, mods, clear=True):
                self.assertEqual(hm._path(), want)
            with mock.patch.dict(sys.modules, {"tests_support": object()}):
                self.assertIsNone(hm._path())


class FakeDriver:
    def execute_script(self, script, *args):
        return "BUTTON" if "tagName" in script else None


class ActUsesMemory(MemoryFile):
    """heal.act with find / _state / _click_methods / dismiss_overlays replaced: which press runs first, what is refused."""

    def run_act(self, candidates, succeed_on=None, intent="go to checkout", store="amazon", labels=("checkout",), **kw):
        pressed = []  # (method, text)
        state = {"moved": False}

        def make(name):
            def press(c):
                pressed.append((name, c["text"]))
                if succeed_on and succeed_on(name, c["text"]):
                    state["moved"] = True
                return True
            return press
        methods = [(n, make(n)) for n in DEFAULT]
        with mock.patch.object(heal, "find", lambda d, l, s=None: [dict(c) for c in candidates]), \
                mock.patch.object(heal, "_click_methods", lambda d: list(methods)), \
                mock.patch.object(heal, "dismiss_overlays", lambda *a, **k: []), \
                mock.patch.object(heal, "_state", lambda d: ("u", 1, 0, 1)), \
                mock.patch.object(heal.time, "sleep", lambda s: None):
            r = heal.act(FakeDriver(), None, intent, list(labels), expect=lambda d: state["moved"],
                         store=store, settle=0.01, **kw)
        return r, pressed

    def cand(self, text):
        return {"el": object(), "text": text, "disabled": False}

    def test_default_order_without_memory(self):
        r, pressed = self.run_act([self.cand("checkout")], succeed_on=lambda m, t: m == "script click")
        self.assertTrue(r["ok"]); self.assertFalse(r["learned"])
        self.assertEqual([m for m, _ in pressed], ["click", "real mouse", "script click"])

    def test_learned_method_tried_first_and_success_recorded(self):
        for _ in range(2):
            hm.record("Amazon", "Go to  checkout", "pointer on top", "", True)
        r, pressed = self.run_act([self.cand("checkout")], succeed_on=lambda m, t: m == "pointer on top")
        self.assertTrue(r["ok"]); self.assertTrue(r["learned"]); self.assertEqual(r["how"], "pointer on top")
        self.assertEqual(pressed, [("pointer on top", "checkout")])
        self.assertEqual(hm.best("amazon", "go to checkout")["labels"], [])  # label has 1 success so far
        raw = json.loads(self.path.read_text())["entries"]["amazon|go to checkout"]
        self.assertEqual(raw["methods"]["pointer on top"]["s"], 3); self.assertEqual(raw["labels"]["checkout"]["s"], 1)

    def test_learned_method_failing_falls_back_to_all_others(self):
        for _ in range(2):
            hm.record("amazon", "go to checkout", "pointer on top", "", True)
        r, pressed = self.run_act([self.cand("checkout")], succeed_on=lambda m, t: m == "Enter key")
        self.assertTrue(r["ok"]); self.assertEqual(r["how"], "Enter key")
        self.assertEqual([m for m, _ in pressed], ["pointer on top", "click", "real mouse", "script click", "Enter key"])
        raw = json.loads(self.path.read_text())["entries"]["amazon|go to checkout"]["methods"]
        self.assertEqual(raw["pointer on top"]["f"], 1); self.assertEqual(raw["click"]["f"], 1)

    def test_learned_label_preferred(self):
        for _ in range(2):
            hm.record("amazon", "go to checkout", "", "Proceed to Buy", True)
        r, pressed = self.run_act([self.cand("checkout"), self.cand("proceed to buy")], succeed_on=lambda m, t: True)
        self.assertTrue(r["ok"]); self.assertEqual(r["text"], "proceed to buy")
        self.assertEqual(pressed, [("click", "proceed to buy")])

    def test_failed_acts_are_recorded_and_demote(self):
        for _ in range(3):
            r, _ = self.run_act([self.cand("checkout")], succeed_on=None)
            self.assertFalse(r["ok"])
        b = hm.best("amazon", "go to checkout")
        self.assertEqual(sorted(b["demoted_methods"]), sorted(DEFAULT)); self.assertEqual(b["demoted_labels"], ["checkout"])
        # all demoted: still every way is tried (nothing dropped), and a success lifts it again
        r, pressed = self.run_act([self.cand("checkout")], succeed_on=lambda m, t: m == "Enter key")
        self.assertTrue(r["ok"]); self.assertEqual([m for m, _ in pressed], DEFAULT)
        # only 'click' keeps failing: it goes last
        for _ in range(3):
            hm.record("flipkart", "cancel", "click", "", False)
        r, pressed = self.run_act([self.cand("cancel")], succeed_on=lambda m, t: m == "click", store="flipkart",
                                  intent="cancel", labels=("cancel",))
        self.assertTrue(r["ok"])
        self.assertEqual([m for m, _ in pressed], ["real mouse", "script click", "pointer on top", "Enter key", "click"])

    def test_place_your_order_still_refused_even_if_learnt(self):
        for _ in range(5):  # even a memory that (wrongly) says this label worked cannot make it pressable
            hm.record("amazon", "next", "click", "Place your order", True)
        r, pressed = self.run_act([self.cand("place your order")], succeed_on=lambda m, t: True, intent="next",
                                  labels=("place your order",))
        self.assertFalse(r["ok"]); self.assertEqual(pressed, [])
        self.assertIn("payment action", " ".join(r["tries"]))
        r, pressed = self.run_act([self.cand("place your order"), self.cand("continue")], succeed_on=lambda m, t: True,
                                  intent="next", labels=("place your order", "continue"))
        self.assertTrue(r["ok"]); self.assertEqual(pressed, [("click", "continue")])
        r, pressed = self.run_act([self.cand("save card"), self.cand("pay now")], succeed_on=lambda m, t: True,
                                  intent="next", labels=("save card", "pay now"))
        self.assertFalse(r["ok"]); self.assertEqual(pressed, [])

    def test_memory_never_widens_the_candidate_set(self):
        for _ in range(3):
            hm.record("amazon", "go to checkout", "", "fourth", True)
        cands = [self.cand(t) for t in ("one", "two", "three", "fourth")]
        r, pressed = self.run_act(cands, succeed_on=None)
        self.assertFalse(r["ok"])
        self.assertNotIn("fourth", {t for _, t in pressed})  # only the top 3 found are ever tried


if __name__ == "__main__":
    unittest.main()
