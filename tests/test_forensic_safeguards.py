"""Cheap forensic safeguards (2026-12-16): finish_reason, docs policy,
unsolicited-removal guard. Mocks and local fixtures only; no network,
no model, no third-party code. Prompt tests prove the instruction is
present and narrow, never that a model follows it.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import search_floor as sf  # noqa: E402
import repoproof as rp  # noqa: E402
import subq_client as sc  # noqa: E402

OLD, NEW = "old_name", "new_name"
DEF = {"file": "a.py", "line": 1, "kind": "definition",
       "old_text": "def old_name", "new_text": "def new_name"}
CALL = {"file": "b.py", "line": 1, "kind": "call",
        "old_text": "old_name()", "new_text": "new_name()"}
FILES = {"a.py": "def old_name():\n    pass\n", "b.py": "x = old_name()\n"}


def make_repo(d, files=FILES):
    repo = Path(d) / "r"
    repo.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        (repo / rel).write_text(text)
    return repo


def stream(chunks):
    lines = [f"data: {json.dumps(c)}\n".encode() for c in chunks]
    lines.append(b"data: [DONE]\n")
    resp = mock.MagicMock()
    resp.__enter__.return_value = iter(lines)
    resp.__exit__.return_value = False
    return resp


def chat_with(chunks):
    with mock.patch.dict(os.environ, {"SUBQ_API_KEY": "test-dummy"}), \
            mock.patch.object(sc.urllib.request, "urlopen",
                              return_value=stream(chunks)):
        return sc.savant_chat("prompt")


def content_chunk(text):
    return {"choices": [{"delta": {"content": text},
                         "finish_reason": None}]}


def finish_chunk(reason):
    return {"choices": [{"delta": {}, "finish_reason": reason}]}


USAGE = {"choices": [], "usage": {"prompt_tokens": 10,
                                  "completion_tokens": 5,
                                  "total_tokens": 15}}


class FinishReason(unittest.TestCase):
    def test_stop_unknown_and_absent_are_recorded_not_refused(self):
        text, usage = chat_with([content_chunk("{}"), finish_chunk("stop"),
                                 USAGE])
        self.assertEqual((text, usage["finish_reason"]), ("{}", "stop"))
        self.assertEqual(usage["prompt_tokens"], 10)
        # An unknown benign label must not break a live run.
        _, usage = chat_with([content_chunk("{}"),
                              finish_chunk("end_turn"), USAGE])
        self.assertEqual(usage["finish_reason"], "end_turn")
        _, usage = chat_with([content_chunk("{}"), USAGE])
        self.assertIsNone(usage["finish_reason"])  # not supplied != stop

    def test_length_refuses_with_or_without_content_and_never_retries(self):
        for chunks in ([content_chunk('{"sites": ['),
                        finish_chunk("length"), USAGE],
                       [finish_chunk("length"), USAGE]):
            with self.assertRaises(sc.SubQError) as caught:
                chat_with(chunks)
            msg = str(caught.exception)
            self.assertIn("finish_reason=length", msg)
            # No caller may classify this as transient and re-roll it.
            for retryable in ("429", "rate", "concurrent", "no content"):
                self.assertNotIn(retryable, msg.lower())
        calls = []

        def fn(prompt, max_tokens=0):
            calls.append(prompt)
            raise rp.SubQError(msg)

        with self.assertRaises(rp.SubQError):
            rp._chat_with_retry(fn, "p", 10, "critique")
        self.assertEqual(len(calls), 1)

    def test_empty_stream_still_no_content(self):
        with self.assertRaises(sc.SubQError) as caught:
            chat_with([finish_chunk("stop"), USAGE])
        self.assertIn("no content", str(caught.exception))

    def test_usage_aggregation_keeps_reasons_in_call_order(self):
        total = {"prompt_tokens": 10, "finish_reason": "stop"}
        rp._add_usage(total, {"prompt_tokens": 3, "total_tokens": 4,
                              "finish_reason": None})
        rp._add_usage(total, {"finish_reasons": ["stop", "end_turn"]})
        self.assertEqual(total["prompt_tokens"], 13)
        self.assertEqual(total["finish_reasons"],
                         ["stop", None, "stop", "end_turn"])
        self.assertNotIn("finish_reason", total)
        plain = {}
        rp._add_usage(plain, {"prompt_tokens": 1})  # mocks/legacy usage
        self.assertEqual(plain, {"prompt_tokens": 1})

    def test_malformed_json_refuses(self):
        with self.assertRaises(rp.SubQError):
            rp._model_json("not json", "critique")
        with self.assertRaises(rp.SubQError):
            rp._model_json('["a list"]', "recovery")
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d)
            with self.assertRaises(rp.SubQError):
                rp.savant_pass(repo, [repo / "a.py"], {OLD: NEW},
                               chat_fn=lambda p, max_tokens=0: ("{bad", {}))
            # Malformed reconciliation answer decides nothing: the
            # ledger stays undecided and the run refuses.
            answers = iter([(json.dumps({"sites": [], "ledger": []}), {}),
                            ("{bad", {})])
            state = {}
            rp.savant_pass(repo, [repo / "a.py"], {OLD: NEW},
                           ledger_out=state, reconcile_rounds=1,
                           chat_fn=lambda p, max_tokens=0: next(answers))
            self.assertTrue(state["refused"])


class DocsPolicy(unittest.TestCase):
    def test_policy_in_every_model_prompt_and_narrow(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d)
            files = [repo / "a.py", repo / "b.py"]
            seen = []

            def enum_chat(prompt, max_tokens=0):
                seen.append(prompt)
                return json.dumps({
                    "sites": [["a.py", 1, "definition", "def old_name",
                               "def new_name", "C0001"],
                              ["b.py", 1, "call", "old_name()",
                               "new_name()", "C0002"]],
                    "ledger": [["C0001", "in", ""], ["C0002", "in", ""]]}), \
                    {"finish_reason": "stop"}

            rp.savant_pass(repo, files, {OLD: NEW}, chat_fn=enum_chat)

            def critique_chat(prompt, max_tokens=0):
                seen.append(prompt)
                return json.dumps({"verdict": "pass", "summary": "x"}), {}

            rp.critique_pass(repo, files, {OLD: NEW}, [DEF, CALL], [],
                             scope="s", contract="c",
                             chat_fn=critique_chat)
            seen.append(rp.build_recovery_prompt(
                repo, files, {OLD: NEW}, [DEF], [], issues=[],
                scope="s", contract="c"))
            seen.append(sf.ledger_prompt(
                sf.build_ledger(repo, files, {OLD: NEW})))
            for prompt in seen:
                self.assertIn(sf.DOCS_POLICY, prompt)
            # Narrowness: current docs stay in, versionchanged notes
            # included, a bare version/date triggers nothing, and the
            # ledger no longer calls historical text simply "out".
            self.assertIn("current docs", sf.DOCS_POLICY)
            self.assertIn("added/changed in version X", sf.DOCS_POLICY)
            self.assertIn("version number or a date alone does not "
                          "trigger", sf.DOCS_POLICY)
            self.assertIn("explicitly says whether", sf.DOCS_POLICY)
            self.assertNotIn("different thing / historical", seen[-1])


class RemovalGuard(unittest.TestCase):
    def _merge(self, repo, **kw):
        state = rp._floor_state(repo, [repo / r for r in FILES],
                                {OLD: NEW}, [DEF, CALL], [],
                                scope="files you include", source="model")
        return rp.merge_recovery_delta(
            repo, verified=[DEF, CALL], rejected=[], excluded=[],
            ledger_state=state, corpus_paths=set(FILES), **kw)

    def test_unsolicited_removal_kept_disputed_removal_works(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d)
            removal = {"removals": [{"file": "a.py", "line": 1,
                                     "old_text": "def old_name",
                                     "reason": "recovery's own idea"}]}
            out = self._merge(repo, delta=removal)
            self.assertEqual([s["file"] for s in out["verified"]],
                             ["a.py", "b.py"])
            self.assertIn("not in dispute",
                          out["record"]["delta_rejected"][0]["reason"])
            out = self._merge(repo, delta=removal,
                              removable_locs={("a.py", 1)})
            self.assertEqual([s["file"] for s in out["verified"]], ["b.py"])

    def test_rejected_citation_removal_needs_no_cover(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d)
            state = rp._floor_state(repo, [repo / r for r in FILES],
                                    {OLD: NEW}, [DEF, CALL], [],
                                    scope="files you include", source="model")
            bad = {"file": "a.py", "line": 2, "kind": "call",
                   "old_text": "ghost", "new_text": "x",
                   "reason": "old_text not on cited line"}
            out = rp.merge_recovery_delta(
                repo, verified=[DEF, CALL], rejected=[bad], excluded=[],
                ledger_state=state, corpus_paths=set(FILES),
                delta={"removals": [{"file": "a.py", "line": 2,
                                     "old_text": "ghost",
                                     "reason": "never existed"}]})
            self.assertEqual(out["rejected"], [])
            self.assertEqual(len(out["verified"]), 2)

    def test_loop_wiring_flagged_false_positive_still_converges(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d)
            files = [repo / r for r in FILES]
            state = rp._floor_state(repo, files, {OLD: NEW}, [DEF, CALL],
                                    [], scope="files you include",
                                    source="model")
            critiques = [
                {"verdict": "fail", "summary": "", "usage": {},
                 "missed_patterns": [],
                 "issues": [{"type": "false_positive", "file": "b.py",
                             "line": 1, "detail": "other API"}]},
                {"verdict": "pass", "summary": "clean", "usage": {},
                 "missed_patterns": [], "issues": []}]

            def fake_recovery(*a, **k):
                # Flagged b.py plus an unsolicited grab at a.py.
                return {"usage": {}, "delta": {"removals": [
                    {"file": "b.py", "line": 1, "old_text": "old_name()",
                     "reason": "other API"},
                    {"file": "a.py", "line": 1, "old_text": "def old_name",
                     "reason": "unsolicited"}]}}

            with mock.patch.object(rp, "critique_pass",
                                   side_effect=lambda *a, **k:
                                   critiques.pop(0)), \
                    mock.patch.object(rp, "recovery_pass", fake_recovery):
                result = rp.critique_recovery_loop(
                    repo, files, {OLD: NEW}, [DEF, CALL], [], state,
                    scope="s", contract="c", corpus_paths=set(FILES))
            self.assertEqual(result["verdict"], "pass")
            self.assertEqual([s["file"] for s in result["verified"]],
                             ["a.py"])


if __name__ == "__main__":
    unittest.main()
