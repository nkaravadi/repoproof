"""Critique-delta recovery loop + strategy-critique amendments.

Local fixtures and mocks only: no model, no network, no third-party code
or ground truth.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import search_floor as sf  # noqa: E402
import repoproof as rp  # noqa: E402

OLD, NEW = "old_name", "new_name"
DEF = {"file": "a.py", "line": 1, "kind": "definition",
       "old_text": "def old_name", "new_text": "def new_name"}


def make_repo(d, files):
    repo = Path(d) / "r"
    repo.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    return repo


def paths(repo, files):
    return [repo / r for r in files]


def entry(repo, files, file, line):
    return [e for e in sf.build_ledger(repo, paths(repo, files), {OLD: NEW})
            if (e["file"], e["line"]) == (file, line)
            and e["kind"] == "exact"][0]


def clean(**kw):
    return {"verdict": "pass", "issues": [], "missed_patterns": [],
            "summary": "clean", "usage": {"prompt_tokens": 10,
                                           "completion_tokens": 2}, **kw}


def run_loop(repo, files, sites, critiques, recoveries, **kw):
    calls = {"critique": [], "recovery": []}
    critique_rows = list(critiques)
    recovery_rows = list(recoveries)

    def fake_critique(*a, **k):
        calls["critique"].append(k)
        return critique_rows.pop(0)

    def fake_recovery(*a, **k):
        calls["recovery"].append(k)
        row = recovery_rows.pop(0)
        return row(k) if callable(row) else row

    state = rp._floor_state(repo, paths(repo, files), {OLD: NEW}, sites, [],
                            scope="files you include", source="model")
    with mock.patch.object(rp, "critique_pass", fake_critique), \
            mock.patch.object(rp, "recovery_pass", fake_recovery):
        result = rp.critique_recovery_loop(
            repo, paths(repo, files), {OLD: NEW}, sites, [], state,
            scope="s", contract="c", corpus_paths=set(files), **kw)
    return result, calls


class ParsingAndPrompts(unittest.TestCase):
    def test_structured_and_old_format_and_patterns(self):
        parsed = rp.parse_critique_response({
            "missing": [["b.py", 1, "call", "C0002"]],
            "false_positives": [["a.py", 1, "other"]],
            "wrong_edits": [], "scope_violations": [],
            "dynamic_risks": [["b.py", 2, "getattr"]],
            "uncertain": [], "missed_patterns": ["calls in tests"]})
        self.assertEqual([i["type"] for i in parsed["issues"]],
                         ["missed", "false_positive", "dynamic_risk"])
        self.assertEqual(parsed["issues"][0]["ledger_id"], "C0002")
        self.assertEqual(parsed["missed_patterns"], ["calls in tests"])
        old = rp.parse_critique_response(
            {"issues": [["missed", "b.py", 1, "gap"]]})
        self.assertEqual(old["issues"][0]["type"], "missed")
        only = rp.parse_critique_response(
            {"missed_patterns": ["mock specs"]})
        self.assertEqual(only["issues"][0]["type"], "missed_pattern")

    def test_fixed_checklist_rotating_lens_and_prior_patterns(self):
        with tempfile.TemporaryDirectory() as d:
            files = {"a.py": "def old_name():\n    pass\n"}
            repo = make_repo(d, files)
            seen = []

            def chat(prompt, max_tokens=0):
                seen.append(prompt)
                return json.dumps({"verdict": "pass", "summary": "x"}), {}

            rp.critique_pass(repo, paths(repo, files), {OLD: NEW}, [DEF], [],
                             scope="s", contract="c", chat_fn=chat,
                             prior_patterns=["mock spec strings"],
                             round_no=2)
            self.assertIn("FIXED CATEGORY CHECKLIST", seen[0])
            self.assertIn("docs, docstrings, comments, tests", seen[0])
            self.assertIn("mock spec strings", seen[0])
            self.assertIn("additive", seen[0])
            self.assertIn("DYNAMIC DISPATCH LENS", seen[0])

    def test_recovery_prompt_is_code_assembled_delta(self):
        with tempfile.TemporaryDirectory() as d:
            files = {"a.py": "def old_name():\n    pass\n",
                     "b.py": "x = old_name()\n"}
            repo = make_repo(d, files)
            e = entry(repo, files, "b.py", 1)
            prompt = rp.build_recovery_prompt(
                repo, paths(repo, files), {OLD: NEW}, [DEF], [],
                issues=[{"type": "missed", "file": "b.py", "line": 1,
                         "detail": "call", "ledger_id": e["id"],
                         "line_text": "x = old_name()"}],
                missed_patterns=["direct calls in modules"],
                ledger_uncovered=[e], scope="s", contract="c")
            self.assertIn("RETURN ONLY THE DELTA", prompt)
            self.assertIn("direct calls in modules", prompt)
            self.assertIn("Search the WHOLE corpus for more", prompt)
            self.assertIn(e["id"], prompt)
            self.assertIn('"file": "b.py"', prompt)
            self.assertIn("do NOT re-list", prompt)


class VerifiedCritique(unittest.TestCase):
    def test_anomalies_not_blockers_and_line_text_attached(self):
        with tempfile.TemporaryDirectory() as d:
            files = {"a.py": "def old_name():\n    pass\n",
                     "b.py": "x = old_name()\n"}
            repo = make_repo(d, files)
            state = rp._floor_state(repo, paths(repo, files), {OLD: NEW},
                                    [DEF], [], scope="s", source="model")
            decided = entry(repo, files, "a.py", 1)
            kept, anomalies = rp.verify_critique_issues(repo, set(files), [
                {"type": "missed", "file": "ghost.py", "line": 1,
                 "detail": "hallucinated"},
                {"type": "missed", "file": "b.py", "line": 99,
                 "detail": "hallucinated line"},
                {"type": "false_positive", "file": "b.py", "line": 1,
                 "detail": "no site there"},
                {"type": "missed", "file": "a.py", "line": 1,
                 "detail": "already in", "ledger_id": decided["id"]},
                {"type": "missed", "file": "b.py", "line": 1,
                 "detail": "real call"},
                {"type": "scope_violation", "file": "a.py", "line": 1,
                 "detail": "dispute stays", "ledger_id": decided["id"]},
            ], state, [DEF])
            self.assertEqual([i["type"] for i in kept],
                             ["missed", "scope_violation"])
            self.assertEqual(kept[0]["line_text"], "x = old_name()")
            self.assertEqual(len(anomalies), 4)
            self.assertTrue(any("already decided" in a["anomaly"]
                                for a in anomalies))


class DeltaMerge(unittest.TestCase):
    FILES = {"a.py": "def old_name():\n    pass\n",
             "b.py": "x = old_name()\n",
             "c.py": "y = old_name()\n"}

    def _state(self, repo, sites):
        return rp._floor_state(repo, paths(repo, self.FILES), {OLD: NEW},
                               sites, [], scope="s", source="model")

    def test_merge_never_loses_verified_and_counts_duplicates(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, self.FILES)
            e = entry(repo, self.FILES, "b.py", 1)
            out = rp.merge_recovery_delta(
                repo, verified=[DEF], rejected=[], excluded=[],
                ledger_state=self._state(repo, [DEF]),
                delta={"added_sites": [
                    ["a.py", 1, "definition", "def old_name",
                     "def new_name", ""],
                    ["b.py", 1, "call", "old_name()", "new_name()",
                     e["id"]]],
                    "ledger": [[e["id"], "in", ""]]},
                corpus_paths=set(self.FILES))
            self.assertEqual([s["file"] for s in out["verified"]],
                             ["a.py", "b.py"])   # omitted c never a site
            self.assertEqual(out["record"]["counts"]["noncompliance"], 1)

    def test_false_positive_removal_only_with_reason_and_tombstone(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, self.FILES)
            site = {**DEF, "ledger_id": entry(repo, self.FILES,
                                              "a.py", 1)["id"]}
            state = self._state(repo, [site])
            kept = rp.merge_recovery_delta(
                repo, verified=[site], rejected=[], excluded=[],
                ledger_state=state, corpus_paths=set(self.FILES),
                delta={"removals": [{"file": "a.py", "line": 1,
                                     "old_text": "def old_name",
                                     "reason": ""}]})
            self.assertEqual(len(kept["verified"]), 1)
            gone = rp.merge_recovery_delta(
                repo, verified=[site], rejected=[], excluded=[],
                ledger_state=state, corpus_paths=set(self.FILES),
                removable_locs={("a.py", 1)},
                delta={"removals": [{"file": "a.py", "line": 1,
                                     "old_text": "def old_name",
                                     "reason": "unrelated hierarchy"}]})
            self.assertEqual(gone["verified"], [])
            history = gone["ledger_state"]["id_history"][site["ledger_id"]]
            self.assertTrue(history[-1]["tombstone"])
            self.assertEqual(history[-1]["actor"], "recovery_removal")
            self.assertEqual(history[-1]["to"], "out")
            self.assertNotIn(site["ledger_id"],
                             gone["ledger_state"]["uncovered"])

    def test_second_flip_is_terminal_uncertain(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, self.FILES)
            cid = entry(repo, self.FILES, "a.py", 1)["id"]
            site = {**DEF, "ledger_id": cid}
            first = rp.merge_recovery_delta(
                repo, verified=[site], rejected=[], excluded=[],
                ledger_state=self._state(repo, [site]),
                corpus_paths=set(self.FILES),
                removable_locs={("a.py", 1)},
                delta={"removals": [{"file": "a.py", "line": 1,
                                     "old_text": "def old_name",
                                     "reason": "other API"}]})
            second = rp.merge_recovery_delta(
                repo, verified=first["verified"], rejected=[],
                excluded=first["excluded"],
                ledger_state=first["ledger_state"],
                corpus_paths=set(self.FILES), disputed_ids={cid},
                delta={"added_sites": [["a.py", 1, "definition",
                                        "def old_name", "def new_name",
                                        cid]],
                       "ledger": [[cid, "in", "actually ours"]]})
            cls = second["ledger_state"]["classifications"][cid]
            self.assertEqual(cls["verdict"], "uncertain")
            self.assertIn("terminal", cls["reason"])
            self.assertEqual(second["record"]["terminal_uncertain"], [cid])
            self.assertIn(cid, second["ledger_state"]["uncovered"])

    def test_untrusted_known_ids_and_conflicting_edits(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, self.FILES)
            cid = entry(repo, self.FILES, "a.py", 1)["id"]
            out = rp.merge_recovery_delta(
                repo, verified=[DEF], rejected=[], excluded=[],
                ledger_state=self._state(repo, [DEF]),
                corpus_paths=set(self.FILES),
                delta={"ledger": [[cid, "out", "sneaky flip"]],
                       "added_sites": [
                           ["b.py", 1, "call", "old_name()",
                            "new_name()", ""],
                           ["b.py", 1, "call", "old_name()",
                            "other_name()", ""]]})
            self.assertEqual(
                out["ledger_state"]["classifications"][cid]["verdict"], "in")
            self.assertEqual([s["file"] for s in out["verified"]], ["a.py"])
            self.assertEqual(len(out["record"]["uncertain"]), 1)
            self.assertGreaterEqual(
                out["record"]["counts"]["noncompliance"], 2)

    def test_syntax_gate_before_tests(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, {"a.py": "def old_name():\n    pass\n",
                                 "old.py": "def broken(:\n"})
            _plan, failures = rp.preflight_sites(repo, [
                {**DEF, "new_text": "def new_name(:"}])
            self.assertTrue(any(x.get("type") == "syntax_error"
                                for x in failures))
            _plan, failures = rp.preflight_sites(repo, [
                {"file": "old.py", "line": 1, "kind": "doc",
                 "old_text": "broken", "new_text": "fixed"}])
            self.assertFalse(any(x.get("type") == "syntax_error"
                                 for x in failures))


class Loop(unittest.TestCase):
    FILES = {"a.py": "def old_name():\n    pass\n",
             "b.py": "x = old_name()\n"}

    def test_final_critique_gets_recovery_then_clean_stop(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, self.FILES)
            e = entry(repo, self.FILES, "b.py", 1)
            result, calls = run_loop(
                repo, self.FILES, [DEF],
                [{"verdict": "fail", "summary": "gap",
                  "issues": [{"type": "missed", "file": "b.py", "line": 1,
                              "detail": "call", "ledger_id": e["id"]},
                             {"type": "missed", "file": "ghost.py",
                              "line": 1, "detail": "fiction"}],
                  "missed_patterns": ["direct calls"],
                  "usage": {"prompt_tokens": 100, "completion_tokens": 5}},
                 clean()],
                [{"delta": {"added_sites": [["b.py", 1, "call",
                                             "old_name()", "new_name()",
                                             e["id"]]],
                            "ledger": [[e["id"], "in", ""]]},
                  "usage": {"prompt_tokens": 90, "completion_tokens": 4}}],
                max_rounds=1)
            self.assertEqual((result["verdict"], result["stop_reason"]),
                             ("pass", "clean"))
            self.assertEqual((len(calls["critique"]), len(calls["recovery"])),
                             (2, 1))
            self.assertEqual(calls["recovery"][0]["missed_patterns"],
                             ["direct calls"])
            self.assertEqual(len(result["verified"]), 2)
            conv = result["convergence"][0]
            self.assertEqual(conv["delta_added"], 1)
            self.assertEqual(conv["usage"]["recovery"]["prompt_tokens"], 90)
            self.assertEqual(len(conv["critique_anomalies"]), 1)
            self.assertIn("bookkeeping",
                          result["claims"]["residual_zero"])
            self.assertIn("SAME model", result["claims"]["clean_critique"])

    def test_no_progress_by_state_hash_refuses_and_lists(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, self.FILES)
            result, _ = run_loop(
                repo, self.FILES, [DEF],
                [{"verdict": "fail", "summary": "gap", "issues": [],
                  "missed_patterns": [], "usage": {}}],
                [{"delta": {}, "usage": {}}], max_rounds=5)
            self.assertEqual((result["verdict"], result["stop_reason"]),
                             ("fail", "no_progress"))
            rec = result["rounds"][0]
            self.assertEqual(rec["state_hash_before"],
                             rec["state_hash_after"])
            self.assertIn("hash", rec["no_progress_basis"])
            self.assertTrue(result["unresolved"])

    def test_safety_cap_and_token_budget(self):
        files = {**self.FILES, "c.py": "y = old_name()\n"}
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, files)
            b, c = entry(repo, files, "b.py", 1), entry(repo, files,
                                                        "c.py", 1)
            miss = lambda *es: {"verdict": "fail", "summary": "g",
                                "missed_patterns": [], "usage": {},
                                "issues": [{"type": "missed",
                                            "file": e["file"],
                                            "line": 1, "detail": "x",
                                            "ledger_id": e["id"]}
                                           for e in es]}
            result, _ = run_loop(
                repo, files, [DEF], [miss(b, c), miss(c)],
                [{"delta": {"added_sites": [["b.py", 1, "call",
                                             "old_name()", "new_name()",
                                             b["id"]]],
                            "ledger": [[b["id"], "in", ""]]},
                  "usage": {}}], max_rounds=1)
            self.assertEqual(result["stop_reason"], "safety_cap")
            self.assertTrue(result["unresolved"])
            result, calls = run_loop(
                repo, files, [DEF],
                [{**miss(b), "usage": {"prompt_tokens": 100}}], [],
                max_rounds=5, token_budget=50)
            self.assertEqual(result["stop_reason"], "token_budget")
            self.assertEqual(calls["recovery"], [])

    def test_wrong_edit_corrected_and_rejected_citation_repaired(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, {"a.py": "def old_name():\n    pass\n"})
            result, _ = run_loop(
                repo, {"a.py": ""}, [{**DEF, "new_text": "def wrong"}],
                [{"verdict": "fail", "summary": "w", "missed_patterns": [],
                  "usage": {}, "issues": [{"type": "wrong_edit",
                                           "file": "a.py", "line": 1,
                                           "detail": "wrong name"}]},
                 clean()],
                [{"delta": {"corrected_edits": [
                    {"file": "a.py", "line": 1, "old_text": "def old_name",
                     "new_text": "def new_name",
                     "reason": "contract name"}]}, "usage": {}}],
                max_rounds=2)
            self.assertEqual(result["verdict"], "pass")
            self.assertEqual(result["verified"][0]["new_text"],
                             "def new_name")
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, self.FILES)
            e = entry(repo, self.FILES, "b.py", 1)
            bad = {"file": "b.py", "line": 99, "kind": "call",
                   "old_text": "old_name()", "new_text": "new_name()"}
            result, _ = run_loop(
                repo, self.FILES, [DEF, bad],
                [{"verdict": "pass", "summary": "", "issues": [],
                  "missed_patterns": [], "usage": {}}, clean()],
                [{"delta": {"corrected_edits": [
                    {"file": "b.py", "line": 99, "old_text": "old_name()",
                     "corrected_line": 1, "ledger_id": e["id"],
                     "reason": "cited line did not exist"}],
                    "ledger": [[e["id"], "in", ""]]}, "usage": {}}],
                max_rounds=2)
            self.assertEqual(result["verdict"], "pass")
            self.assertEqual(result["rejected"], [])

    def test_dynamic_refutation_and_uncertain_blocks(self):
        files = {"a.py": "def old_name():\n    pass\n",
                 "b.py": "z = getattr(m, name)\n"}
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, files)
            issue = {"type": "dynamic_risk", "file": "b.py", "line": 1,
                     "detail": "variable dispatch"}
            result, _ = run_loop(
                repo, files, [DEF],
                [{"verdict": "fail", "summary": "", "issues": [issue],
                  "missed_patterns": ["getattr dispatch"], "usage": {}},
                 clean()],
                [{"delta": {"refutations": [
                    {"type": "dynamic_risk", "file": "b.py", "line": 1,
                     "reason": "name is a config key in this fixture"}]},
                  "usage": {}}], max_rounds=2)
            self.assertEqual(result["verdict"], "pass")
            result, _ = run_loop(
                repo, files, [DEF],
                [{"verdict": "fail", "summary": "", "missed_patterns": [],
                  "usage": {}, "issues": [{**issue, "type": "uncertain"}]}],
                [{"delta": {"uncertain": [
                    {"file": "b.py", "line": 1,
                     "detail": "corpus cannot decide"}]}, "usage": {}}],
                max_rounds=3)
            self.assertEqual(result["verdict"], "fail")
            self.assertTrue(any(i["type"] == "uncertain"
                                for i in result["unresolved"]))

    def test_partitioned_shard_delta_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            files = {"a.py": "def old_name():\n    pass\nx = old_name()\n"}
            repo = make_repo(d, files)
            e = entry(repo, files, "a.py", 3)
            plan = {"mode": "C", "contract_packet": {"text": "packet"},
                    "shards": [{"id": "shard-1", "files": ["a.py"],
                                "file_hashes": {"a.py": "x"},
                                "estimated_tokens": 10}]}
            spec = rp.build_change_spec(preset_id="rename-contract",
                                        maps={OLD: NEW}, scope="s",
                                        contract="c")
            critiques = [{"verdict": "fail", "summary": "", "usage": {},
                          "missed_patterns": ["calls"],
                          "issues": [{"type": "missed", "file": "a.py",
                                      "line": 3, "detail": "call",
                                      "ledger_id": e["id"]}]}, clean()]
            with mock.patch.object(rp, "savant_pass",
                                   return_value=([DEF], {}, 0.0, [])), \
                    mock.patch.object(rp, "critique_pass",
                                      side_effect=critiques), \
                    mock.patch.object(rp, "recovery_pass", return_value={
                        "delta": {"added_sites": [["a.py", 3, "call",
                                                   "old_name()",
                                                   "new_name()", e["id"]]],
                                  "ledger": [[e["id"], "in", ""]]},
                        "usage": {}}), \
                    mock.patch.object(rp, "global_critique", return_value={
                        "verdict": "pass", "issues": [], "summary": "",
                        "usage": {}, "scope": "findings"}):
                _s, _u, _e, _x, critique = rp.partitioned_pass(
                    repo, plan, {OLD: NEW}, scope="s", contract="c",
                    preset="rename-contract", goal="", target="",
                    change_spec=spec, max_tokens=100, rounds=1,
                    cache_dir=str(Path(d) / "cache"))
            self.assertEqual(critique["verdict"], "pass")
            self.assertEqual(critique["shards"][0]["recovery_passes"], 1)
            self.assertIn("PER SHARD", critique["claims"]["partitioned"])

    def test_cli_rounds_defaults(self):
        self.assertEqual(rp.DEFAULT_CRITIQUE_ROUNDS, 5)
        self.assertEqual(rp.MAX_CRITIQUE_ROUNDS, 10)


if __name__ == "__main__":
    unittest.main()
