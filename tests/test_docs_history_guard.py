"""Deterministic docs/history guard tests.

Synthetic fixtures only: no model, network, bench corpus, or ground
truth. The shape is the failure that mattered -- current documentation
explaining an old-version name, a model excluding it plausibly, and no
code stop -- with counterexamples that must remain decidable.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import search_floor as sf  # noqa: E402
import repoproof as rp  # noqa: E402

OLD, NEW = "handle_output", "handle_results"
FILES = {
    "docs/guide.rst": (
        "Universal middleware\n"
        "--------------------\n\n"
        f"In Framework 2.6.3 and lower, ``{OLD}()`` must be synchronous.\n\n"
        "To support those versions and higher versions in the same\n"
        f"middleware, define a synchronous ``{OLD}()`` method to be used\n"
        "by 2.6.3 and lower versions.\n\n"
        "For example:\n\n"
        "    class Universal:\n"
        f"        def {OLD}(self, response, result):\n"
        "            yield from result\n"),
    "docs/news.rst": f"2.0: {OLD} was introduced.\n",
    "CHANGELOG.md": f"- Added {OLD} in the first release.\n",
    "docs/other.rst": f"The reporting package also has a {OLD} helper.\n",
    "docs/api.rst": (
        ".. versionchanged:: 2.20.0\n\n"
        f"The unrelated reporting {OLD} helper accepts a timeout.\n"),
    "docs/upgrading.rst": (
        "Migration guide\n"
        "---------------\n\n"
        f"Existing integrations call {OLD}().\n"),
    "pkg/shim.py": f"def {OLD}(*args):\n    return handle_results(*args)\n",
}


class DocsHistoryGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        for rel, text in FILES.items():
            p = self.repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.files = [self.repo / r for r in FILES]
        self.ledger = sf.build_ledger(self.repo, self.files, {OLD: NEW})

    def tearDown(self):
        self.tmp.cleanup()

    def entries(self, file):
        return [e for e in self.ledger if e["file"] == file
                and e["kind"] == "exact"]

    def state_for(self, entries, reason, policy="ask"):
        classifications = {e["id"]: {"verdict": "out", "reason": reason}
                           for e in entries}
        return sf.ledger_state(entries, [], classifications,
                               history_policy=policy)

    def test_scrapy_shaped_current_docs_outs_become_uncertain(self):
        entries = self.entries("docs/guide.rst")
        self.assertEqual(len(entries), 3)
        reasons = [
            "old-version compatibility note for Framework 2.6.3 and lower",
            "old-version compatibility method name",
            "old-version compatibility example",
        ]
        classifications = {
            e["id"]: {"verdict": "out", "reason": r}
            for e, r in zip(entries, reasons)}
        # The raw gate stops them before state is even built.
        self.assertEqual([e["id"] for e in sf.uncovered(
            entries, [], [], classifications)],
            [e["id"] for e in entries])
        self.assertEqual(sf.exclusions_from(entries, classifications), [])
        state = sf.ledger_state(entries, [], classifications)
        self.assertEqual(state["uncovered"], [e["id"] for e in entries])
        self.assertTrue(all(c["verdict"] == "uncertain"
                            for c in state["classifications"].values()))
        receipt = sf.receipt(state)
        self.assertEqual(receipt["docs_history_policy"], "ask")
        self.assertEqual(len(receipt["docs_history_guard"]), 3)
        self.assertEqual(receipt["decided"]["uncertain"], 3)
        self.assertNotIn("context_text", receipt["ledger"][0])
        self.assertTrue(state["refused"])

    def test_evasive_reason_still_caught_by_nearby_context(self):
        example = self.entries("docs/guide.rst")[-1]
        state = self.state_for([example], "example method")
        self.assertEqual(state["classifications"][example["id"]]["verdict"],
                         "uncertain")
        self.assertIn("current documentation",
                      state["docs_history_guard"][0]["basis"])

    def test_true_history_containers_stay_out(self):
        for file in ("docs/news.rst", "CHANGELOG.md"):
            entries = self.entries(file)
            state = self.state_for(entries, "historical release entry")
            self.assertEqual(state["uncovered"], [], file)
            self.assertEqual(state["docs_history_guard"], [], file)

    def test_same_name_and_bare_versionchanged_docs_stay_out(self):
        for file in ("docs/other.rst", "docs/api.rst"):
            entries = self.entries(file)
            state = self.state_for(
                entries, "different reporting package helper")
            self.assertEqual(state["uncovered"], [], file)
            self.assertEqual(state["docs_history_guard"], [], file)

    def test_migration_notes_and_code_shim_need_policy_call(self):
        migration = self.entries("docs/upgrading.rst")
        self.assertEqual(self.state_for(
            migration, "guide example")["uncovered"],
            [migration[0]["id"]])
        shim = self.entries("pkg/shim.py")
        self.assertEqual(self.state_for(
            shim, "legacy compatibility alias")["uncovered"],
            [shim[0]["id"]])

    def test_preserve_is_explicit_and_in_is_never_guarded(self):
        entries = self.entries("docs/guide.rst")
        preserved = self.state_for(entries, "old-version compatibility",
                                   policy="preserve")
        self.assertEqual(preserved["uncovered"], [])
        self.assertEqual(preserved["docs_history_policy"], "preserve")

        e = entries[0]
        site = {"file": e["file"], "line": e["line"], "kind": "doc",
                "old_text": OLD, "new_text": NEW, "ledger_id": e["id"]}
        state = sf.ledger_state(
            [e], [site], {e["id"]: {"verdict": "in", "reason": ""}})
        self.assertEqual(state["uncovered"], [])
        self.assertEqual(state["docs_history_guard"], [])

    def test_repeated_model_out_cannot_reconcile_itself_away(self):
        entries = self.entries("docs/guide.rst")
        rows = [[e["id"], "out", "old-version compatibility"]
                for e in entries]
        result = sf.reconcile(
            entries, [], [], sf.parse_classifications(rows),
            lambda missing, rnd: {"ledger": rows}, max_rounds=2)
        self.assertEqual(len(result["uncovered"]), 3)
        self.assertTrue(result["refused"])

    def test_engine_pass_records_uncertain_not_excluded(self):
        guide = self.repo / "docs/guide.rst"
        ledger = sf.build_ledger(self.repo, [guide], {OLD: NEW})
        rows = [[e["id"], "out", "old-version compatibility"]
                for e in ledger]

        def fake_chat(prompt, max_tokens=None):
            return json.dumps({"sites": [], "excluded": [],
                               "ledger": rows}), {}

        state = {}
        rp.savant_pass(self.repo, [guide], {OLD: NEW}, chat_fn=fake_chat,
                       ledger_out=state, reconcile_rounds=1)
        self.assertEqual(len(state["uncovered"]), 3)
        self.assertEqual(len(state["docs_history_guard"]), 3)
        self.assertTrue(all(c["verdict"] == "uncertain"
                            for c in state["classifications"].values()))


if __name__ == "__main__":
    unittest.main()
