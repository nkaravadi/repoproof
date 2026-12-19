"""CLI unit tests: verification rejects bad citations, PR body renders."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import repoproof as rp  # noqa: E402


class TestVerify(unittest.TestCase):
    def test_rejects_unverified(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            (repo / "a.py").write_text("def deconstruct():\n    pass\n")
            sites = [
                {"file": "a.py", "line": 1, "kind": "definition",
                 "old_text": "def deconstruct", "new_text": "def new_name"},
                {"file": "a.py", "line": 99, "kind": "call",
                 "old_text": "x.deconstruct()", "new_text": "x.new_name()"},
            ]
            verified, rejected = rp.verify_sites(repo, sites)
            self.assertEqual(len(verified), 1)
            self.assertEqual(len(rejected), 1)

    def test_hidden_from_grep_counts_sites_not_lines(self):
        # Django proof shape: 63 grep-visible call/super sites sit on
        # 61 lines (two lines carry two calls) and grep reports 62
        # lines total (one is a comment). Hidden = 152 - 63 = 89,
        # never 152 - 62 = 90 (that subtracts lines from sites).
        sites = ([{"kind": "call"}] * 24
                 + [{"kind": "super_call"}] * 39
                 + [{"kind": "override"}] * 62
                 + [{"kind": "definition"}] * 7
                 + [{"kind": "string_dispatch"}] * 6
                 + [{"kind": "doc"}] * 5
                 + [{"kind": "attribute_assignment"}] * 4
                 + [{"kind": k} for k in
                    ("bound_alias", "constructed_string",
                     "config_string", "partial", "mock_spec")])
        self.assertEqual(len(sites), 152)
        self.assertEqual(rp.hidden_from_grep(sites), 89)

    def test_cost_math(self):
        c = rp.cost_math({"prompt_tokens": 1_617_755,
                          "completion_tokens": 43_076})
        self.assertAlmostEqual(c["estimated_cost_usd"], 0.1833, places=4)


if __name__ == "__main__":
    unittest.main()


class TestMultiMap(unittest.TestCase):
    def test_baseline_multi(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            (repo / "a.py").write_text(
                "class F:\n    def to_python(self, v): pass\n"
                "x = f.to_python(1)\ny = g.get_prep_value(2)\n")
            b = rp.grep_baseline_multi(
                repo, [repo / "a.py"],
                {"to_python": "parse_value",
                 "get_prep_value": "prepare_value"})
            self.assertEqual(b["naive_call_grep_lines"], 2)
            self.assertEqual(b["word_lines"], 3)
            self.assertEqual(
                b["per_symbol"]["to_python"]["word_lines"], 2)


class TestPresets(unittest.TestCase):
    def test_catalog(self):
        self.assertEqual(len(rp.PRESETS), 12)
        for pid in ("rename-contract", "deprecation-sweep",
                    "security-sweep", "library-swap",
                    "dead-code-flag-cleanup", "config-cleanup",
                    "sync-async-audit", "type-strictness-audit",
                    "license-sweep", "api-signature", "module-move", "free-text"):
            self.assertIn(pid, rp.PRESETS)
            self.assertIn(rp.PRESETS[pid]["mode"], ("apply", "audit"))
            self.assertTrue(rp.PRESETS[pid]["inputs"])

    def test_audit_spec_forbids_edits(self):
        spec = rp.preset_spec("security-sweep", {"x": "x"},
                              "every raw-SQL sink", "")
        self.assertIn("AUDIT MODE", spec)
        self.assertIn("new_text MUST equal old_text", spec)

    def test_rename_spec_has_map(self):
        spec = rp.preset_spec("rename-contract", {"a": "b"}, "", "")
        self.assertIn("`a` -> `b`", spec)


class TestIntentCritique(unittest.TestCase):
    def test_heuristic_intent(self):
        i = rp.classify_intent("find every raw sql sink", use_snap=False)
        self.assertEqual(i["preset"], "security-sweep")
        self.assertEqual(i["method"], "heuristic")
        self.assertTrue(i["scope"] and i["contract"])
        j = rp.classify_intent("make the billing flow nicer",
                               use_snap=False)
        self.assertEqual(j["preset"], "free-text")

    def test_snap_intent_parsing(self):
        fake = lambda state, q: {"preset": {"probabilities":
            {"rename-contract": 0.82, "api-signature": 0.1}}}
        i = rp.classify_intent("rename x to y", snap_fn=fake)
        self.assertEqual(i["preset"], "rename-contract")
        self.assertEqual(i["method"], "snap")
        self.assertEqual(i["alternatives"][0]["preset"], "api-signature")

    def test_snap_failure_falls_back_labeled(self):
        def boom(state, q):
            raise RuntimeError("no key")
        i = rp.classify_intent("rename x to y", snap_fn=boom)
        self.assertEqual(i["method"], "heuristic")
        self.assertIn("Snap unavailable", i["rationale"])

    def test_critique_pass_and_fail(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            (repo / "a.py").write_text("def old(): pass\n")
            sites = [{"file": "a.py", "line": 1, "kind": "definition",
                      "old_text": "def old", "new_text": "def new"}]
            ok = rp.critique_pass(
                repo, [repo / "a.py"], {"old": "new"}, sites, [],
                scope="s", contract="c",
                chat_fn=lambda prompt, max_tokens=0: (
                    '{"verdict":"pass","issues":[],"summary":"clean"}',
                    {"prompt_tokens": 10}))
            self.assertEqual(ok["verdict"], "pass")
            bad = rp.critique_pass(
                repo, [repo / "a.py"], {"old": "new"}, sites, [],
                scope="s", contract="c",
                chat_fn=lambda prompt, max_tokens=0: (
                    '{"verdict":"pass","issues":[["missed","a.py",1,'
                    '"override missed"]],"summary":"gap"}', {}))
            # issues present => fail regardless of claimed verdict
            self.assertEqual(bad["verdict"], "fail")
            self.assertIn("override missed",
                          rp.critique_feedback(bad["issues"]))


class TestSafety(unittest.TestCase):
    def _repo(self, d):
        import subprocess
        repo = Path(d) / "r"; repo.mkdir()
        (repo / "a.py").write_text("def old(): pass\nx = old()\n")
        for c in (["init", "-q", "-b", "main"], ["add", "-A"],
                  ["-c", "user.email=t@t", "-c", "user.name=t",
                   "commit", "-qm", "init"]):
            subprocess.run(["git", "-C", str(repo), *c], check=True)
        return repo

    def test_backup_and_worktree_and_rollback(self):
        import tempfile, types, json
        with tempfile.TemporaryDirectory() as d:
            repo = self._repo(d)
            bk = rp.backup_snapshot(repo, "repoproof/old-to-new")
            self.assertTrue(bk["branch"].startswith("repoproof-backup/"))
            self.assertTrue(Path(bk["bundle"]).exists())
            wt = rp.make_worktree(repo, "repoproof/old-to-new", None)
            self.assertTrue((wt / "a.py").exists())
            # original checkout untouched, still on main
            cur = rp.git(repo, "rev-parse", "--abbrev-ref",
                          "HEAD").stdout.strip()
            self.assertEqual(cur, "main")
            ev = Path(d) / "ev.json"
            ev.write_text(json.dumps(
                {"branch": "repoproof/old-to-new", "base": "main",
                 "safety": {"worktree": str(wt), "backup": bk}}))
            args = types.SimpleNamespace(
                repo=str(repo), evidence=str(ev), branch=None,
                base=None, worktree=None, force=False,
                drop_backup=False)
            self.assertEqual(rp.cmd_rollback(args), 0)
            self.assertFalse(wt.exists())
            branches = rp.git(repo, "branch", "--list").stdout
            self.assertNotIn("repoproof/old-to-new", branches)
            self.assertIn("repoproof-backup/", branches)  # kept


class TestTrustFixes(unittest.TestCase):
    def _repo(self, d, text="def old():\n    return 1\n"):
        import subprocess
        repo = Path(d) / "r"; repo.mkdir()
        (repo / "a.py").write_text(text)
        for c in (["init", "-q", "-b", "main"],
                  ["config", "user.email", "t@t"],
                  ["config", "user.name", "t"], ["add", "-A"],
                  ["commit", "-qm", "init"]):
            subprocess.run(["git", "-C", str(repo), *c], check=True)
        return repo

    def _run(self, d, repo, sites, *extra):
        import json
        sites_path = Path(d) / "sites.json"
        sites_path.write_text(json.dumps({"sites": sites}))
        evidence = Path(d) / "evidence.json"
        code = rp.main([
            "migrate", "--repo", str(repo), "--old", "old", "--new", "new",
            "--from-sites", str(sites_path), "--evidence", str(evidence),
            "--pr-body", str(Path(d) / "pr.md"), *extra])
        return code, json.loads(evidence.read_text())

    GOOD = {"file": "a.py", "line": 1, "kind": "definition",
            "old_text": "def old", "new_text": "def new"}

    def test_critique_error_blocks_and_sees_rejected(self):
        import os, tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            repo = self._repo(d)
            seen = {}
            def boom(*args, **kwargs):
                seen["rejected"] = kwargs["rejected"]
                raise rp.SubQError("fake critique failure")
            bad = {**self.GOOD, "line": 99}
            with mock.patch.dict(os.environ, {"SUBQ_VIA_CONNECTOR": "1"}), \
                    mock.patch.object(rp, "critique_pass", boom):
                code, ev = self._run(d, repo, [self.GOOD, bad],
                                     "--critique-rounds", "1")
            self.assertEqual(code, 3)
            self.assertEqual(ev["critique"]["verdict"], "error")
            self.assertEqual(len(seen["rejected"]), 1)
            self.assertIn("def old", (repo / "a.py").read_text())

    def test_rejected_citation_blocks_apply(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = self._repo(d)
            code, ev = self._run(d, repo, [self.GOOD, {**self.GOOD, "line": 99}],
                                 "--no-critique")
            self.assertEqual((code, ev["gates"]["status"], ev["applied"]),
                             (3, "blocked", 0))

    def test_ambiguous_traversal_and_hash(self):
        import tempfile, hashlib
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d); (repo / "a.py").write_text("old(); old()\n")
            site = {"file": "a.py", "line": 1, "kind": "call",
                    "old_text": "old()", "new_text": "new()"}
            self.assertIn("ambiguous", rp.preflight_sites(repo, [site])[1][0]["reason"])
            ok, bad = rp.verify_sites(repo, [{**site, "file": "../a.py"}], {"a.py"})
            self.assertEqual((len(ok), len(bad)), (0, 1))
            good = {**site, "old_text": "old(); old()", "new_text": "new(); new()"}
            result = rp.apply_sites(repo, [good], {"a.py": "0" * 64})
            self.assertEqual(result["applied"], 0)
            self.assertIn("hash changed", result["failed"][0]["reason"])

    def test_corpus_manifest_safety_and_ceiling(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d)
            (repo / "a.py").write_text("x = 1\n")
            (repo / "settings.toml").write_text("x=1\n")
            (repo / ".env").write_text("EXAMPLE=not-a-real-value\n")
            (repo / "blob.txt").write_bytes(b"a\0b")
            files, manifest = rp.select_corpus(repo, repo)
            self.assertEqual({x["path"] for x in manifest["files"]},
                             {"a.py", "settings.toml"})
            reasons = {x["path"]: x["reason"] for x in manifest["exclusions"]}
            self.assertIn("secret", reasons[".env"])
            self.assertIn("binary", reasons["blob.txt"])
            self.assertTrue(manifest["sha256"])
            with self.assertRaisesRegex(ValueError, "Nothing was cut off"):
                rp.select_corpus(repo, repo, max_tokens=1)

    def test_failing_tests_block_pr_and_missing_tests_unvalidated(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = self._repo(d)
            code, ev = self._run(
                d, repo, [self.GOOD], "--no-critique", "--test-cmd", "false",
                "--create-pr", "--github", "example/example")
            self.assertEqual(code, 3)
            self.assertEqual(ev["gates"]["status"], "blocked")
            self.assertFalse(ev["gates"]["can_pr"])
            self.assertTrue(ev["commit_created"])
            self.assertEqual([x["name"] for x in ev["validation"]],
                             ["compile", "tests"])
        with tempfile.TemporaryDirectory() as d:
            repo = self._repo(d)
            code, ev = self._run(d, repo, [self.GOOD], "--no-critique")
            self.assertEqual((code, ev["gates"]["status"]), (0, "unvalidated"))
            self.assertFalse(ev["gates"]["can_pr"])
            self.assertEqual(ev["spec"]["corpus"]["sha256"],
                             ev["corpus"]["sha256"])

    def test_plugin_gate_logic(self):
        import json, subprocess
        gates = Path(__file__).resolve().parent.parent / "vscode-extension/gates.js"
        script = (
            f"const {{gateState}}=require({json.dumps(str(gates))});"
            "console.log(JSON.stringify(["
            "gateState({branch:'b',commit_created:true,gates:{status:'ready',reasons:[],can_pr:true}}),"
            "gateState({branch:'b',commit_created:true,gates:{status:'blocked',reasons:['tests'],can_pr:false}}),"
            "gateState({branch:'b',commit_created:true})]))")
        out = subprocess.run(["node", "-e", script], check=True,
                             capture_output=True, text=True)
        ready, blocked, legacy = json.loads(out.stdout)
        self.assertTrue(ready["canPr"])
        self.assertFalse(blocked["canPr"])
        self.assertFalse(legacy["canPr"])


class TestCorpusCeiling(unittest.TestCase):
    def _repo(self, d):
        repo = Path(d)
        (repo / "pkg").mkdir(); (repo / "other").mkdir()
        (repo / "pkg" / "a.py").write_text("x = 1\n" * 200)
        (repo / "other" / "b.py").write_text("y = 2\n" * 200)
        (repo / ".env").write_text("EXAMPLE=1\n")
        return repo

    def test_oversized_refused_never_truncated(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = self._repo(d)
            with self.assertRaises(ValueError) as cm:
                rp.select_corpus(repo, repo, include=["*.py"], max_tokens=10)
            msg = str(cm.exception)
            for phrase in ("stopped before any model call", "Nothing was cut off",
                           "--execution-mode auto", "--path-prefix",
                           "those files only", "exclusion reason"):
                self.assertIn(phrase, msg)

    def test_preflight_report_and_hard_cap(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = self._repo(d)
            _f, corpus = rp.select_corpus(
                repo, repo, include=["*.py"], max_tokens=99_000_000,
                refuse_oversized=False)
            report = rp.corpus_preflight(corpus)
            self.assertTrue(report["fits"])
            self.assertEqual(report["max_corpus_tokens"], 3_500_000)
            self.assertEqual(report["savant_context_tokens"], 4_000_000)
            self.assertEqual(report["requested_max_corpus_tokens"], 99_000_000)
            self.assertTrue(report["largest_top_level"])
            self.assertIn("secret/credential file", report["exclusion_counts"])
            self.assertTrue(any("separate" in x for x in report["how_to_narrow"]))

    def test_narrowing_changes_declared_scope(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = self._repo(d)
            _f, corpus = rp.select_corpus(repo, repo / "pkg", include=["*.py"])
            self.assertEqual([x["path"] for x in corpus["files"]], ["pkg/a.py"])
            self.assertEqual(corpus["root"], "pkg")

    def test_bundled_engine_matches_source(self):
        root = Path(__file__).resolve().parent.parent
        for name in ("repoproof.py", "subq_client.py"):
            self.assertEqual((root / name).read_bytes(),
                             (root / "vscode-extension" / "engine" / name).read_bytes(),
                             f"bundled {name} drifted from source")


class TestExecutionModes(unittest.TestCase):
    def _corpus(self, repo, ceiling):
        return rp.select_corpus(repo, repo, include=["*.py"],
                                max_tokens=ceiling, refuse_oversized=False)[1]
    def _repo(self, d):
        repo = Path(d)
        (repo / "pkg").mkdir(); (repo / "other").mkdir()
        (repo / "pkg" / "__init__.py").write_text("__all__ = ['Base']\n")
        (repo / "pkg" / "base.py").write_text(
            "class Base:\n    def old_name(self): return 1\n" + "# pad\n" * 300)
        (repo / "pkg" / "sub.py").write_text(
            "from pkg.base import Base\nclass Sub(Base):\n"
            "    def old_name(self): return 2\n" + "# pad\n" * 300)
        (repo / "pkg" / "dyn.py").write_text(
            "def f(x): return getattr(x, 'old_' + 'name')()\n" + "# pad\n" * 300)
        (repo / "other" / "trap.py").write_text(
            "class Unrelated:\n    def old_name(self): return 3\n" + "# pad\n" * 300)
        (repo / "other" / "quiet.py").write_text("z = 1\n" + "# quiet\n" * 2000)
        return repo

    def test_modes_a_b_c_d_e_and_invariants(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = self._repo(d); cache = str(Path(d) / "cache")
            plan = lambda ceiling, **kw: rp.plan_execution(
                repo, self._corpus(repo, ceiling), preset_id=kw.pop("preset", "rename-contract"),
                maps={"old_name": "new_name"}, cache_dir=cache, **kw)
            self.assertEqual(plan(3_500_000)["mode"], "A")
            b = plan(3000)
            self.assertIn(b["mode"], "BC")
            self.assertIn("pkg/dyn.py", b["savant_files"])  # quoted fragments
            self.assertIn("other/trap.py", b["savant_files"])  # same-name seen
            self.assertIn("other/quiet.py", b["tripwire_only_files"])
            c = plan(1200, requested="partitioned-closure")
            self.assertEqual(c["mode"], "C")
            primary = [p for s in c["shards"] for p in s["files"]]
            self.assertEqual(sorted(primary), c["savant_files"])
            self.assertEqual(len(primary), len(set(primary)))  # exactly once
            self.assertTrue(all(s["file_hashes"] for s in c["shards"]))
            dplan = plan(1200, preset="security-sweep")
            self.assertEqual(dplan["mode"], "D")
            self.assertEqual(sorted(p for s in dplan["shards"] for p in s["files"]),
                             sorted(x["path"] for x in self._corpus(repo, 1200)["files"]))
            self.assertEqual(plan(1200, requested="single")["mode"], "E")
            self.assertEqual(plan(1200, requested="refuse")["mode"], "E")

    def test_parse_failure_lowers_confidence_to_full(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = self._repo(d)
            (repo / "other" / "broken.py").write_text("def broken(:\n")
            p = rp.plan_execution(repo, self._corpus(repo, 1200),
                                  preset_id="rename-contract",
                                  maps={"old_name": "new_name"},
                                  cache_dir=str(Path(d) / "c"))
            self.assertEqual(p["atlas"]["confidence"], "low")
            self.assertEqual(p["mode"], "D")

    def test_residual_exact_term_backstop(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d); (repo / "a.py").write_text(
                "def old_name():\n    pass\nx = old_name()\nold_name_extra = 1\n")
            sites = [{"file": "a.py", "line": 1}]
            iss = rp.residual_term_issues(repo, [repo / "a.py"],
                                          {"old_name": "new_name"}, sites, [])
            self.assertEqual([(i["file"], i["line"]) for i in iss], [("a.py", 3)])
            self.assertEqual(rp.residual_term_issues(
                repo, [repo / "a.py"], {"old_name": "new_name"}, sites,
                [["a.py", 3, "old_name", "excluded"]]), [])
