"""Search-floor tests. No model, no network, no bench ground truth.

The fixture is shaped like the public bench task structure (a framework
hook with overrides, string dispatch, docs, a private helper, an _async
sibling, historical notes) but written from scratch with a different name.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import search_floor as sf  # noqa: E402
import repoproof as rp  # noqa: E402

OLD, NEW = "handle_item_output", "handle_item_results"
FILES = {
    "pkg/core.py": (
        "class Middleware:\n"
        f"    def {OLD}(self, items):\n        return items\n"
        f"    def {OLD}_async(self, items):\n        return items\n"
        f"def _get_{OLD}(mw):\n    return getattr(mw, '{OLD}')\n"),
    "pkg/ext.py": (
        "from pkg.core import Middleware\n"
        "class Loud(Middleware):\n"
        f"    def {OLD}(self, items):\n"
        f"        return super().{OLD}(items)\n"
        f"HOOKS = {{'{OLD}': Loud}}\n"
        "BUILT = 'handle_item_' + 'output'\n"),
    "docs/faq.rst": f"Override ``{OLD}`` to filter items.\n",
    "docs/news.rst": f"2019: {OLD} was introduced.\n",
    "tests/test_core.py": (
        f"def {OLD}(items):  # free helper, same name only\n"
        "    return items\n"
        "def test_hook(mw):\n"
        f"    assert mw.{OLD}([1]) == [1]\n"),
}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        for rel, text in FILES.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        self.files = [self.repo / r for r in FILES]
        self.ledger = sf.build_ledger(self.repo, self.files, {OLD: NEW})

    def tearDown(self):
        self.tmp.cleanup()


class Ledger(Fixture):
    def test_every_literal_occurrence_has_an_id(self):
        import re
        expected = sum(len(re.findall(rf"\b{OLD}\b", t))
                       for t in FILES.values())
        exact = [e for e in self.ledger if e["kind"] == "exact"]
        self.assertEqual(len(exact), expected)
        self.assertEqual(len({e["id"] for e in self.ledger}),
                         len(self.ledger))

    def test_lookalikes_and_constructed_are_candidates(self):
        kinds = {(e["kind"], e["match"]) for e in self.ledger}
        self.assertIn(("substring", f"{OLD}_async"), kinds)
        self.assertIn(("substring", f"_get_{OLD}"), kinds)
        self.assertTrue(any(e["kind"] == "constructed"
                            for e in self.ledger))

    def test_prompt_demands_every_id(self):
        prompt = sf.ledger_prompt(self.ledger)
        for e in self.ledger:
            self.assertIn(e["id"], prompt)


class Reconcile(Fixture):
    def _classify_all(self, entries):
        rows, sites = [], []
        for e in entries:
            out = e["kind"] == "substring" or "news" in e["file"]
            rows.append([e["id"], "out" if out else "in",
                         "lookalike/history" if out else ""])
            if not out:
                sites.append({"file": e["file"], "line": e["line"],
                              "kind": "call", "old_text": e["match"],
                              "new_text": NEW, "ledger_id": e["id"]})
        return {"sites": sites, "ledger": rows}

    def test_missing_ids_fed_back_and_merged_additively(self):
        first = self._classify_all(self.ledger[:3])  # model did 3, stopped
        asked = []

        def ask(missing, rnd):
            asked.append([e["id"] for e in missing])
            return self._classify_all(missing)

        r = sf.reconcile(self.ledger, first["sites"], [],
                         sf.parse_classifications(first["ledger"]), ask)
        self.assertEqual(r["refused"], [])
        # mandatory (exact+constructed) only: substrings are excluded
        # by the disclosed rule and are never fed back for hand-labelling
        mandatory = [e for e in self.ledger if e["kind"] != "substring"]
        done = {e["id"] for e in self.ledger[:3]}
        self.assertEqual(asked[0],
                         [e["id"] for e in mandatory if e["id"] not in done])
        # earlier sites survived the later round
        for s in first["sites"]:
            self.assertIn(s, r["sites"])
        self.assertTrue(sf.exclusions_from(self.ledger, r["classifications"]))

    def test_silence_refuses_after_bounded_rounds(self):
        r = sf.reconcile(self.ledger, [], [], {},
                         lambda missing, rnd: {}, max_rounds=2)
        self.assertTrue(r["refused"])
        # No-progress stop: silence is not re-asked at full-context cost.
        self.assertEqual(len(r["rounds"]), 1)

    def test_in_without_a_site_is_uncovered(self):
        rows = [[e["id"], "in", ""] for e in self.ledger]
        self.assertEqual(len(sf.uncovered(
            self.ledger, [], [], sf.parse_classifications(rows))),
            len(self.ledger))

    def test_uncertain_blocks(self):
        rows = [[e["id"], "uncertain", "cannot tell"] for e in self.ledger]
        r = sf.reconcile(self.ledger, [], [],
                         sf.parse_classifications(rows),
                         lambda m, rnd: {"ledger": rows})
        self.assertTrue(any("uncertain" in x for x in r["refused"]))


class Repair(Fixture):
    def test_unique_basename_path_typo_repaired_and_disclosed(self):
        site = {"file": "docs/topics/faq.rst", "line": 1, "kind": "doc",
                "old_text": OLD, "new_text": NEW}
        verified, rejected = rp.verify_sites(
            self.repo, [site], set(FILES))
        self.assertEqual(rejected, [])
        self.assertEqual(verified[0]["file"], "docs/faq.rst")
        self.assertEqual(verified[0]["path_repair"]["cited"],
                         "docs/topics/faq.rst")

    def test_ambiguous_basename_stays_rejected(self):
        (self.repo / "other").mkdir()
        (self.repo / "other/faq.rst").write_text(f"{OLD} here too\n")
        site = {"file": "docs/topics/faq.rst", "line": 1, "kind": "doc",
                "old_text": OLD, "new_text": NEW}
        verified, rejected = rp.verify_sites(
            self.repo, [site], set(FILES) | {"other/faq.rst"})
        self.assertEqual(verified, [])
        self.assertEqual(len(rejected), 1)

    def test_wrong_line_text_never_repaired(self):
        site = {"file": "docs/topics/faq.rst", "line": 1, "kind": "doc",
                "old_text": "not_on_that_line", "new_text": NEW}
        verified, _ = rp.verify_sites(self.repo, [site], set(FILES))
        self.assertEqual(verified, [])


class EngineIntegration(Fixture):
    def test_savant_pass_ledger_and_targeted_reconciliation(self):
        calls = []

        def fake_chat(prompt, max_tokens=None):
            calls.append(prompt)
            if len(calls) == 1:  # lazy first pass: classify nothing
                return json.dumps({"sites": [], "excluded": []}), {}
            missing = [e for e in self.ledger if e["id"] in prompt]
            rows = [[e["id"], "out", "fixture"] for e in missing]
            return json.dumps({"sites": [], "ledger": rows}), {}

        state = {}
        rp.savant_pass(self.repo, self.files, {OLD: NEW},
                       chat_fn=fake_chat, ledger_out=state)
        self.assertIn("CANDIDATE LEDGER", calls[0])
        self.assertEqual(len(calls), 2)          # one targeted round
        self.assertEqual(state["uncovered"], [])
        self.assertEqual(state["refused"], [])


class Gates(Fixture):
    def test_supplied_tests_are_a_hard_gate(self):
        done = {e["id"]: {"verdict": "out", "reason": "x"}
                for e in self.ledger}
        self.assertEqual(sf.ledger_gate(self.ledger, [], [], done,
                                        test_cmd="pytest")["status"],
                         "blocked")  # supplied but not run
        self.assertEqual(sf.ledger_gate(
            self.ledger, [], [], done, test_cmd="pytest",
            validation=[{"name": "tests", "exit_code": 1}])["status"],
            "blocked")
        self.assertEqual(sf.ledger_gate(
            self.ledger, [], [], done, test_cmd="pytest",
            validation=[{"name": "tests", "exit_code": 0}])["status"],
            "ready")
        # engine gate agrees: failing tests never reach PR
        g = rp.evaluate_gates(test_cmd="pytest", edits_applied=True,
                              commit_created=True,
                              validation=[{"name": "tests", "exit_code": 1}])
        self.assertFalse(g["can_pr"])
        self.assertEqual(g["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
