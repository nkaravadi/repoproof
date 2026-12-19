"""Clean-critique prompt-schema fixes (2026-12-16, between diagnostic
repos, disclosed). Local fixtures/mocks only."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import repoproof as rp  # noqa: E402


class PromptSchema(unittest.TestCase):
    def test_first_prompt_ledger_authoritative_and_compact_object(self):
        t = rp.PROMPT_TEMPLATE
        self.assertIn("one compact JSON object", t)
        self.assertIn("arrays\nof arrays", t)
        self.assertIn('"ledger"\ndecisions are authoritative', t)
        self.assertIn('ONLY for non-ledger', t)
        self.assertIn("code accepts string or list", t)

    def test_critique_rows_optional_identity_backward_compatible(self):
        p = rp.parse_critique_response({
            "false_positives": [["a.py", 1, "other", "C0001",
                                 "old_name", "call"],
                                ["a.py", 2, "old shape"]],
            "wrong_edits": [{"file": "a.py", "line": 3, "detail": "x",
                             "ledger_id": "C0003", "old_text": "old_name",
                             "kind": "doc"}]})
        a, b, c = p["issues"]
        self.assertEqual((a["ledger_id"], a["old_text"], a["kind"]),
                         ("C0001", "old_name", "call"))
        self.assertNotIn("ledger_id", b)
        self.assertEqual((c["ledger_id"], c["kind"]), ("C0003", "doc"))

    def test_risks_and_refutation_identity_in_later_prompts(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d); (repo / "a.py").write_text("def old_name():\n    pass\n")
            seen = []
            def chat(prompt, max_tokens=0):
                seen.append(prompt)
                return json.dumps({"verdict": "pass", "summary": "x"}), {}
            rp.critique_pass(repo, [repo / "a.py"], {"old_name": "new_name"},
                             [], [], scope="s", contract="c", chat_fn=chat,
                             first_risks=["maybe a registry"])
            self.assertIn("FIRST-PASS RISKS", seen[0])
            self.assertIn("maybe a registry", seen[0])
            prompt = rp.build_recovery_prompt(
                repo, [repo / "a.py"], {"old_name": "new_name"}, [], [],
                issues=[], scope="s", contract="c",
                first_risks=["maybe a registry"])
            self.assertIn("maybe a registry", prompt)
            self.assertIn('"ledger_id":"C0001","old_text":"","kind":""',
                          prompt)


if __name__ == "__main__":
    unittest.main()
