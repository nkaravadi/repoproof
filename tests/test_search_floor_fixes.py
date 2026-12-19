"""Search-floor P0/P1 regressions (2026-12-16 integration prereg §2).

Local fixtures and mocks only: no model, no network, no third-party code.
One test class per documented leak.
"""
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import search_floor as sf  # noqa: E402
import repoproof as rp  # noqa: E402

OLD, NEW = "old_name", "new_name"
ROOT = Path(__file__).resolve().parent.parent


def make_repo(d, files, git=False):
    repo = Path(d) / "r"
    repo.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    if git:
        for c in (["init", "-q", "-b", "main"],
                  ["config", "user.email", "t@t"],
                  ["config", "user.name", "t"], ["add", "-A"],
                  ["commit", "-qm", "init"]):
            subprocess.run(["git", "-C", str(repo), *c], check=True)
    return repo


def ledger_for(repo, files):
    return sf.build_ledger(repo, [repo / r for r in files], {OLD: NEW})


def site(e, old_text=None, **kw):
    return {"file": e["file"], "line": e["line"], "kind": "call",
            "old_text": old_text or e["match"], "new_text": NEW, **kw}


class PerOccurrence(unittest.TestCase):  # P0-4, P1-7/8/9
    FILES = {"a.py": "x = old_name() + old_name()\n"
                     "def _get_old_name(m): return getattr(m, 'old_name')\n"
                     "BUILT = 'old_' + 'name'\n"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(self.tmp.name, self.FILES)
        self.ledger = ledger_for(self.repo, self.FILES)
        self.mandatory = [e for e in self.ledger if e["kind"] != "substring"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_second_occurrence_on_a_covered_line_blocks(self):
        first, second = self.mandatory[:2]
        self.assertEqual((first["line"], second["line"]), (1, 1))
        rest = {e["id"]: {"verdict": "out", "reason": "fixture"}
                for e in self.mandatory[2:]}
        cls = {**rest, first["id"]: {"verdict": "in", "reason": ""}}
        missing = sf.uncovered(self.ledger, [site(first, ledger_id=first["id"])],
                               [["a.py", 1, OLD, "line list decides nothing"]],
                               cls)
        self.assertEqual([e["id"] for e in missing], [second["id"]])

    def test_in_answered_only_by_exclusion_or_wrong_site_blocks(self):
        e = self.mandatory[0]
        cls = {x["id"]: {"verdict": "out", "reason": "x"}
               for x in self.mandatory}
        cls[e["id"]] = {"verdict": "in", "reason": ""}
        self.assertEqual(
            [x["id"] for x in sf.uncovered(
                self.ledger, [], [["a.py", 1, OLD, "excluded"]], cls)],
            [e["id"]])
        wrong = site(e, old_text="x = ", ledger_id=e["id"])  # no overlap
        self.assertEqual([x["id"] for x in sf.uncovered(
            self.ledger, [wrong], [], cls)], [e["id"]])

    def test_span_fallback_unique_only(self):
        a, b = self.mandatory[:2]
        cls = {x["id"]: {"verdict": "out", "reason": "x"}
               for x in self.mandatory[2:]}
        cls.update({a["id"]: {"verdict": "in", "reason": ""},
                    b["id"]: {"verdict": "in", "reason": ""}})
        ambiguous = site(a, old_text="old_name()")   # twice on the line
        self.assertEqual(len(sf.uncovered(self.ledger, [ambiguous], [], cls)), 2)
        spanning = site(a, old_text="old_name() + old_name()")
        self.assertEqual(sf.uncovered(self.ledger, [spanning], [], cls), [])

    def test_substring_rule_promotion_and_uncertain(self):
        sub = [e for e in self.ledger if e["kind"] == "substring"][0]
        cls = {x["id"]: {"verdict": "out", "reason": "x"}
               for x in self.mandatory}
        self.assertEqual(sf.uncovered(self.ledger, [], [], cls), [])  # by rule
        for bad in ({"verdict": "uncertain", "reason": "?"},
                    {"verdict": "in", "reason": ""},
                    {"verdict": "in", "reason": "must change"}):  # no site
            self.assertEqual([e["id"] for e in sf.uncovered(
                self.ledger, [], [], {**cls, sub["id"]: bad})], [sub["id"]])
        ok = {**cls, sub["id"]: {"verdict": "in", "reason": "must change"}}
        self.assertEqual(sf.uncovered(
            self.ledger, [site(sub, ledger_id=sub["id"])], [], ok), [])

    def test_empty_out_reason_duplicate_conflict_unknown(self):
        a, b = self.mandatory[:2]
        rows = [[a["id"], "out", ""], [b["id"], "in", ""],
                [b["id"], "out", "other"], ["C9999", "out", "x"],
                ["junk"], [a["id"], "out", ""]]
        cls, anomalies = sf.parse_classifications_detailed(rows, self.ledger)
        self.assertNotIn(b["id"], cls)          # conflict decides nothing
        self.assertEqual(anomalies["duplicate_conflicts"], 1)
        self.assertEqual(anomalies["unknown_ids"], 1)
        self.assertGreaterEqual(anomalies["empty_out_reasons"], 1)
        self.assertIn(a["id"], [e["id"] for e in
                                sf.uncovered(self.ledger, [], [], cls)])

    def test_prompt_has_col_and_match_centred_snippet(self):
        with tempfile.TemporaryDirectory() as d:
            line = "x = " + "a" * 300 + " + old_name() + " + "b" * 300 + "\n"
            repo = make_repo(d, {"a.py": line})
            (e,) = [x for x in ledger_for(repo, ["a.py"])
                    if x["kind"] == "exact"]
            self.assertIn(OLD, e["text"])
            self.assertLess(len(e["text"]), 220)
            row = json.loads([x for x in sf.ledger_prompt([e]).splitlines()
                              if x.startswith('["C')][0])
            self.assertEqual(row[3], e["col"])


class Package(unittest.TestCase):  # P0-5
    def test_py_modules_cover_engine_imports(self):
        data = tomllib.loads((ROOT / "pyproject.toml").read_text())
        modules = data["tool"]["setuptools"]["py-modules"]
        self.assertEqual(set(modules),
                         {"repoproof", "subq_client", "search_floor"})
        for m in modules:
            self.assertTrue((ROOT / f"{m}.py").exists())


class NoSilentBypass(unittest.TestCase):  # P0-6, P0-3
    FILES = {"a.py": "def old_name():\n    return 1\n",
             "b.py": "x = old_name()\ny = old_name_helper\n"}

    def _from_sites(self, d, payload):
        repo = make_repo(d, self.FILES, git=True)
        out = Path(d) / "out"; out.mkdir()
        (out / "sites.json").write_text(json.dumps(payload))
        code = rp.main(["migrate", "--repo", str(repo), "--old", OLD,
                        "--new", NEW, "--from-sites", str(out / "sites.json"),
                        "--no-critique", "--plan-only",
                        "--plan", str(out / "plan.json"),
                        "--evidence", str(out / "e.json"),
                        "--pr-body", str(out / "p.md")])
        return code, json.loads((out / "e.json").read_text())

    def test_from_sites_uncovered_refuses_and_receipt_shows_it(self):
        with tempfile.TemporaryDirectory() as d:
            code, ev = self._from_sites(d, {"sites": [
                {"file": "a.py", "line": 1, "kind": "definition",
                 "old_text": "def old_name", "new_text": "def new_name"}]})
            self.assertEqual(code, 3)
            self.assertEqual(ev["gates"]["status"], "blocked")
            self.assertFalse(ev["gates"]["can_apply"])
            floor = ev["search_floor"]
            self.assertTrue(floor["applied"])
            self.assertEqual(floor["source"], "from-sites")
            self.assertEqual(floor["scope"], "files you include")
            self.assertTrue(floor["refused"] and floor["uncovered"])
            self.assertEqual(floor["uncovered_entries"][0]["file"], "b.py")
            self.assertTrue(any(x.get("type") == "ledger_refused"
                                for x in ev["failed"]))

    def test_from_sites_complete_receipt_fields(self):
        with tempfile.TemporaryDirectory() as d:
            code, ev = self._from_sites(d, {
                "sites": [{"file": "a.py", "line": 1, "kind": "definition",
                           "old_text": "def old_name",
                           "new_text": "def new_name"}],
                "excluded": [["b.py", 1, OLD, "other API in fixture"]]})
            self.assertEqual(code, 0)
            f = ev["search_floor"]
            self.assertEqual(f["counts"], {"exact": 2, "constructed": 0,
                                           "substring": 1,
                                           "substring_identifiers": 1,
                                           "mandatory": 2})
            self.assertEqual(f["decided"], {"in": 1, "out": 1, "uncertain": 0,
                                            "unclassified": 0})
            self.assertEqual(f["substring_groups"], {"old_name_helper": 1})
            self.assertIn("deterministically excluded", f["substring_rule"])
            self.assertEqual(len(f["ledger_sha256"]), 64)
            self.assertEqual(len(f["ledger"]), 3)
            self.assertNotIn("line_text", f["ledger"][0])
            self.assertEqual(f["exclusions"][0][4], "other API in fixture")
            self.assertIn("classification_anomalies", f)
            self.assertIn("passes", f)

    def test_reconcile_rounds_zero_still_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, self.FILES)
            calls = []

            def lazy(prompt, max_tokens=None):
                calls.append(prompt)
                return json.dumps({"sites": [], "excluded": []}), {}

            state = {}
            rp.savant_pass(repo, [repo / r for r in self.FILES], {OLD: NEW},
                           chat_fn=lazy, ledger_out=state, reconcile_rounds=0)
            self.assertEqual(len(calls), 1)      # asked nothing extra
            self.assertTrue(state["refused"] and state["uncovered"])


class CritiqueReenumeration(unittest.TestCase):  # P0-1, delta loop
    def test_refusal_survives_delta_recovery_and_empty_delta(self):
        files = {"a.py": "def old_name():\n    return 1\n",
                 "b.py": "x = old_name()\n"}
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, files, git=True)
            out = Path(d) / "out"; out.mkdir()
            only_a = [{"file": "a.py", "line": 1, "kind": "definition",
                       "old_text": "def old_name", "new_text": "def new_name"}]
            passes = []

            def fake_pass(repo_, files_, maps, **kw):
                passes.append(kw)
                kw["ledger_out"].update(rp._floor_state(
                    repo_, files_, maps, only_a, [],
                    scope=kw["ledger_scope"], source="model"))
                return list(only_a), {}, 0.0, []

            critiques = [{"verdict": "fail",
                          "issues": [{"type": "missed", "file": "b.py",
                                      "line": 1, "detail": "missed"}],
                          "summary": "missed", "usage": {}}]
            recoveries = []
            # b.py excluded by nobody: residual would also flag it, so the
            # critique mock is the model's word only; the floor refusal
            # must be in failed regardless of what critique says.
            with mock.patch.dict(os.environ, {"SUBQ_VIA_CONNECTOR": "1"}), \
                    mock.patch.object(rp, "savant_pass", fake_pass), \
                    mock.patch.object(rp, "critique_pass",
                                      side_effect=critiques), \
                    mock.patch.object(
                        rp, "recovery_pass",
                        side_effect=lambda *a, **k: (
                            recoveries.append(k)
                            or {"delta": {}, "usage": {}})):
                code = rp.main(["migrate", "--repo", str(repo), "--old", OLD,
                                "--new", NEW, "--critique-rounds", "2",
                                "--plan-only", "--plan", str(out / "plan.json"),
                                "--evidence", str(out / "e.json"),
                                "--pr-body", str(out / "p.md")])
            ev = json.loads((out / "e.json").read_text())
            self.assertEqual(len(passes), 1)     # never re-enumerated
            self.assertEqual(len(recoveries), 1)  # one delta recovery
            self.assertTrue(recoveries[0]["ledger_uncovered"])
            self.assertEqual(ev["critique"]["stop_reason"], "no_progress")
            self.assertTrue(all("ledger_out" in k for k in passes))
            self.assertEqual(code, 3)
            self.assertTrue(any(x.get("type") == "ledger_refused"
                                for x in ev["failed"]))
            self.assertTrue(ev["search_floor"]["refused"])
            self.assertFalse(ev["gates"]["can_apply"])


class Partitioned(unittest.TestCase):  # P0-2
    def _run(self, d, rounds=0, cache=None):
        repo = Path(d) / "r"
        if not repo.exists():
            repo = make_repo(d, {"a.py": "def old_name():\n    pass\n"
                                         "x = old_name()\n"})
        plan = {"mode": "C", "contract_packet": {"text": "packet"},
                "shards": [{"id": "shard-1", "files": ["a.py"],
                            "file_hashes": {"a.py": "x"},
                            "estimated_tokens": 10}]}
        spec = rp.build_change_spec(preset_id="rename-contract",
                                    maps={OLD: NEW}, scope="s", contract="c")
        only_def = [{"file": "a.py", "line": 1, "kind": "definition",
                     "old_text": "def old_name", "new_text": "def new_name"}]
        fake = mock.Mock(return_value=(only_def, {}, 0.0, []))
        with mock.patch.object(rp, "savant_pass", fake):
            result = rp.partitioned_pass(
                repo, plan, {OLD: NEW}, scope="s", contract="c",
                preset="rename-contract", goal="", target="",
                change_spec=spec, max_tokens=100, rounds=rounds,
                cache_dir=str(cache or Path(d) / "cache"))
        return fake, result

    def test_shard_refusal_blocks_even_with_zero_critique_rounds(self):
        with tempfile.TemporaryDirectory() as d:
            _fake, (_s, _u, _e, _x, critique) = self._run(d, rounds=0)
            self.assertEqual(critique["verdict"], "fail")   # not "skipped"
            self.assertTrue(critique["ledger_refused"])
            floor = critique["search_floor"]
            self.assertTrue(floor["applied"] and floor["refused"])
            self.assertIn("affected code", floor["scope"])
            self.assertEqual(floor["shards"][0]["counts"]["mandatory"], 2)
            self.assertIn("shard-cache-v6-docs-history-guard",
                          (ROOT / "repoproof.py").read_text())

    def test_cache_without_ledger_receipt_is_never_reused(self):
        with tempfile.TemporaryDirectory() as d:
            cache = Path(d) / "cache"
            self._run(d, cache=cache)
            fake, _ = self._run(d, cache=cache)
            fake.assert_not_called()             # v6 hit, receipt present
            (cached,) = list(cache.rglob("*.json"))
            rec = json.loads(cached.read_text())
            del rec["search_floor"]
            cached.write_text(json.dumps(rec))
            fake, _ = self._run(d, cache=cache)
            fake.assert_called()                 # rerun, never trusted


if __name__ == "__main__":
    unittest.main()
