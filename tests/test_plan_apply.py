"""Plan/apply/finalize contract + trust fixes (2026-12-14).

No model calls anywhere: --from-sites fixtures, mocks that fail if a
model path is reached, and direct unit calls.
"""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import repoproof as rp  # noqa: E402

SITES = [
    {"file": "a.py", "line": 1, "kind": "definition",
     "old_text": "def old_name", "new_text": "def new_name"},
    {"file": "b.py", "line": 1, "kind": "bound_alias",
     "old_text": "old_name", "new_text": "new_name"},
    {"file": "b.py", "line": 3, "kind": "call",
     "old_text": "old_name()", "new_text": "new_name()"},
    {"file": "c.py", "line": 1, "kind": "string_dispatch",
     "old_text": "old_name", "new_text": "new_name"},
]
ARTIFACT_CMD = "python3 -c \"open('artifact.txt','w').write('x')\""


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


class PlanApplyBase(unittest.TestCase):
    def make_repo(self, d):
        repo = Path(d) / "r"
        repo.mkdir()
        (repo / "a.py").write_text("def old_name():\n    return 1\n")
        (repo / "b.py").write_text(
            "from a import old_name\n\nvalue = old_name()\n")
        (repo / "c.py").write_text("NAME = 'old_name'\n")
        for c in (["init", "-q", "-b", "main"],
                  ["config", "user.email", "t@t"],
                  ["config", "user.name", "t"], ["add", "-A"],
                  ["commit", "-qm", "init"]):
            subprocess.run(["git", "-C", str(repo), *c], check=True)
        return repo

    def make_plan(self, d, repo=None, sites=SITES, test_cmd=ARTIFACT_CMD,
                  extra=(), excluded=None):
        repo = repo or self.make_repo(d)
        out = Path(d) / "out"
        out.mkdir(exist_ok=True)
        sites_path = out / "sites.json"
        sites_path.write_text(json.dumps(
            {"sites": sites,
             "excluded": excluded if excluded is not None else [
                 {"file": "c.py", "line": 1, "text": "other",
                  "reason": "same-name trap"}]}))
        argv = ["migrate", "--repo", str(repo), "--old", "old_name",
                "--new", "new_name", "--from-sites", str(sites_path),
                "--no-critique", "--plan-only", "--plan", str(out / "plan.json"),
                "--evidence", str(out / "evidence.json"),
                "--pr-body", str(out / "pr.md"), *extra]
        if test_cmd:
            argv += ["--test-cmd", test_cmd]
        code = rp.main(argv)
        plan = json.loads((out / "plan.json").read_text()) \
            if (out / "plan.json").exists() else None
        return code, repo, out, plan

    def decisions(self, out, plan, approved, rejected=(), run_id=None):
        path = Path(out) / "decisions.json"
        path.write_text(json.dumps({
            "run_id": run_id or plan["run_id"],
            "approved_site_ids": list(approved),
            "rejected_site_ids": list(rejected)}))
        return path

    def apply(self, out, plan, approved, rejected=(), extra=(), run_id=None):
        return rp.main([
            "apply-plan", "--plan", str(Path(out) / "plan.json"),
            "--decisions", str(self.decisions(out, plan, approved,
                                              rejected, run_id)),
            "--evidence", str(Path(out) / "applied.json"),
            "--pr-body", str(Path(out) / "applied.md"), *extra])

    @staticmethod
    def ids(plan, *files):
        return [s["id"] for s in plan["sites"] if s["file"] in files]


class TestPlanOnly(PlanApplyBase):
    def test_plan_only_leaves_repo_byte_identical_and_no_branch(self):
        with tempfile.TemporaryDirectory() as d:
            repo = self.make_repo(d)

            def snapshot():
                tree = {str(p.relative_to(repo)):
                        hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in sorted(repo.rglob("*")) if p.is_file()
                        and ".git" not in p.relative_to(repo).parts}
                return (tree, git(repo, "rev-parse", "HEAD"),
                        git(repo, "branch", "--list"),
                        git(repo, "status", "--porcelain"),
                        git(repo, "worktree", "list"))
            before = snapshot()
            code, _r, out, plan = self.make_plan(d, repo=repo)
            self.assertEqual(code, 0)
            self.assertEqual(snapshot(), before)  # byte-identical, no branch
            self.assertEqual(plan["schema"], "repoproof.plan/1")
            self.assertTrue(plan["run_id"] and plan["created_at"].endswith("Z"))
            self.assertEqual(plan["repo"]["head"], before[1])
            self.assertEqual(plan["repo"]["base_branch"], "main")
            self.assertEqual([s["id"] for s in plan["sites"]],
                             ["s0001", "s0002", "s0003", "s0004"])
            self.assertTrue(all(set(s) == {"id", "file", "line", "kind",
                                           "old_text", "new_text"}
                                for s in plan["sites"]))
            self.assertEqual(plan["excluded"][0]["reason"], "same-name trap")
            self.assertEqual({x["path"] for x in plan["corpus_files"]},
                             {"a.py", "b.py", "c.py"})
            self.assertTrue(all(len(x["sha256"]) == 64
                                for x in plan["corpus_files"]))
            self.assertEqual(plan["evidence"]["run_id"], plan["run_id"])
            self.assertEqual(plan["evidence"]["created_at"], plan["created_at"])
            self.assertTrue(plan["gates"]["can_apply"])
            self.assertIn(plan["run_id"], (out / "pr.md").read_text())
            self.assertIn("Plan only: no repo code was written",
                          (out / "pr.md").read_text())

    def test_uncertain_carries_rejected_with_reason(self):
        with tempfile.TemporaryDirectory() as d:
            bad = {**SITES[0], "line": 99}
            code, _r, _o, plan = self.make_plan(d, sites=SITES + [bad])
            self.assertEqual(code, 3)  # gates blocked, plan still written
            self.assertFalse(plan["gates"]["can_apply"])
            self.assertEqual(len(plan["uncertain"]), 1)
            self.assertTrue(plan["uncertain"][0]["reason"])


class TestApplyFinalize(PlanApplyBase):
    def test_approved_subset_only_rejected_untouched_then_finalize(self):
        with tempfile.TemporaryDirectory() as d:
            code, repo, out, plan = self.make_plan(d)
            self.assertEqual(code, 0)
            wt = Path(d) / "wt"
            approved, rejected = self.ids(plan, "a.py", "c.py"), self.ids(plan, "b.py")
            self.assertEqual(self.apply(out, plan, approved, rejected,
                                        extra=["--worktree", str(wt)]), 0)
            ev = json.loads((out / "applied.json").read_text())
            self.assertEqual(ev["run_id"], plan["run_id"])
            self.assertEqual(ev["approved_site_ids"], approved)
            self.assertEqual(ev["rejected_site_ids"], rejected)
            self.assertEqual(ev["changed_files"], ["a.py", "c.py"])
            self.assertEqual(ev["apply_root"], str(wt))
            self.assertFalse(ev["commit_created"])
            self.assertTrue(ev["gates"]["can_commit"])
            self.assertIn("def new_name", (wt / "a.py").read_text())
            self.assertIn("new_name", (wt / "c.py").read_text())
            # Rejected site file byte-identical; original checkout too.
            self.assertEqual((wt / "b.py").read_bytes(),
                             (repo / "b.py").read_bytes())
            self.assertIn("def old_name", (repo / "a.py").read_text())
            self.assertEqual(git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
                             "main")
            self.assertTrue((wt / "artifact.txt").exists())  # test artifact
            self.assertEqual(git(wt, "rev-parse", "HEAD"),
                             plan["repo"]["head"])  # apply did not commit
            # Separate commit approval stages only planned changed files.
            self.assertEqual(rp.main(
                ["finalize-plan", "--evidence", str(out / "applied.json"),
                 "--commit"]), 0)
            ev = json.loads((out / "applied.json").read_text())
            self.assertTrue(ev["commit_created"] and ev["commit_sha"])
            self.assertEqual(ev["run_id"], plan["run_id"])
            committed = git(wt, "show", "--name-only", "--format=", "HEAD")
            self.assertEqual(sorted(committed.split()), ["a.py", "c.py"])
            self.assertNotIn("artifact.txt", committed)
            self.assertTrue((wt / "artifact.txt").exists())  # left untracked
            # Second finalize refuses.
            self.assertNotEqual(rp.main(
                ["finalize-plan", "--evidence", str(out / "applied.json"),
                 "--commit"]), 0)

    def test_apply_on_branch_without_worktree(self):
        with tempfile.TemporaryDirectory() as d:
            _c, repo, out, plan = self.make_plan(d, test_cmd="true")
            self.assertEqual(self.apply(out, plan, self.ids(plan, "a.py"),
                                        extra=["--branch", "rp/custom"]), 0)
            self.assertEqual(git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
                             "rp/custom")
            self.assertEqual(git(repo, "rev-parse", "HEAD"),
                             plan["repo"]["head"])  # uncommitted
            self.assertEqual(rp.main(
                ["finalize-plan", "--evidence", str(out / "applied.json"),
                 "--commit"]), 0)
            self.assertEqual(git(repo, "show", "--name-only", "--format=",
                                 "HEAD"), "a.py")

    def test_validation_failure_exits_3_and_blocks_commit(self):
        with tempfile.TemporaryDirectory() as d:
            _c, _r, out, plan = self.make_plan(d, test_cmd="false")
            self.assertEqual(self.apply(
                out, plan, self.ids(plan, "a.py"),
                extra=["--worktree", str(Path(d) / "wt")]), 3)
            ev = json.loads((out / "applied.json").read_text())
            self.assertEqual(ev["gates"]["status"], "blocked")
            self.assertFalse(ev["gates"]["can_commit"])
            self.assertNotEqual(rp.main(
                ["finalize-plan", "--evidence", str(out / "applied.json"),
                 "--commit"]), 0)

    def test_refusals(self):
        cases = {}

        def hash_mismatch(d, repo, out, plan):
            doc = json.loads((out / "plan.json").read_text())
            doc["corpus_files"][0]["sha256"] = "0" * 64
            (out / "plan.json").write_text(json.dumps(doc))
            return self.ids(plan, "a.py"), (), {}

        def head_changed(d, repo, out, plan):
            (repo / "new.py").write_text("x = 1\n")
            git(repo, "add", "new.py"); git(repo, "commit", "-qm", "move")
            return self.ids(plan, "a.py"), (), {}

        def dirty(d, repo, out, plan):
            (repo / "a.py").write_text("def old_name():\n    return 2\n")
            return self.ids(plan, "a.py"), (), {}

        def existing_branch(d, repo, out, plan):
            git(repo, "branch", plan["branch"])
            return self.ids(plan, "a.py"), (), {}
        cases = {
            "hash mismatch": hash_mismatch,
            "HEAD changed": head_changed,
            "dirty": dirty,
            "existing branch": existing_branch,
            "unknown id": lambda d, r, o, p: (["s9999"], (), {}),
            "empty approval": lambda d, r, o, p: ([], (), {}),
            "run_id mismatch": lambda d, r, o, p: (
                self.ids(p, "a.py"), (), {"run_id": "rp-other"}),
        }
        for name, setup in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as d:
                _c, repo, out, plan = self.make_plan(d)
                approved, rejected, kw = setup(d, repo, out, plan)
                self.assertNotEqual(
                    self.apply(out, plan, approved, rejected, **kw), 0, name)
                ev = json.loads((out / "applied.json").read_text())
                self.assertEqual(ev["gates"]["status"], "blocked")
                self.assertEqual(ev["run_id"], plan["run_id"])
                self.assertFalse(ev["commit_created"])

    def test_audit_plan_and_gated_plan_refused(self):
        with tempfile.TemporaryDirectory() as d:
            repo = self.make_repo(d)
            out = Path(d) / "out"; out.mkdir()
            finding = {"file": "a.py", "line": 1, "kind": "definition",
                       "old_text": "def old_name", "new_text": "def old_name"}
            (out / "sites.json").write_text(json.dumps({"sites": [finding]}))
            code = rp.main([
                "migrate", "--repo", str(repo), "--preset", "security-sweep",
                "--goal", "every old_name sink", "--from-sites",
                str(out / "sites.json"), "--no-critique", "--plan-only",
                "--plan", str(out / "plan.json"),
                "--evidence", str(out / "evidence.json"),
                "--pr-body", str(out / "pr.md")])
            self.assertEqual(code, 0)
            plan = json.loads((out / "plan.json").read_text())
            self.assertEqual(plan["preset_mode"], "audit")
            self.assertNotEqual(self.apply(out, plan, ["s0001"]), 0)
        with tempfile.TemporaryDirectory() as d:
            _c, _r, out, plan = self.make_plan(
                d, sites=SITES + [{**SITES[0], "line": 99}])
            self.assertFalse(plan["gates"]["can_apply"])
            self.assertNotEqual(self.apply(out, plan, ["s0001"]), 0)


class TestTrustFixes20261214(PlanApplyBase):
    def test_audit_failure_error_unresolved_not_ready(self):
        for critique in ({"verdict": "fail", "unresolved": [{"detail": "x"}]},
                         {"verdict": "error", "unresolved": [{"detail": "x"}]},
                         {"verdict": "pass", "unresolved": [{"detail": "x"}]}):
            gates = rp.evaluate_gates(preset_mode="audit", critique=critique,
                                      critique_requested=2)
            self.assertEqual(gates["status"], "blocked", critique)
            self.assertFalse(gates["can_apply"])
        self.assertEqual(rp.evaluate_gates(
            preset_mode="audit", rejected=[{"reason": "bad"}])["status"],
            "blocked")
        self.assertEqual(rp.evaluate_gates(
            preset_mode="audit",
            critique={"verdict": "pass", "unresolved": []},
            critique_requested=2)["status"], "ready")

    def test_mode_aware_pr_text(self):
        base = {"run_id": "rp-x", "created_at": "2026-12-14T00:00:00Z",
                "maps": {"old": "new"}, "old": "old", "preset": "rename-contract",
                "preset_mode": "apply", "verified_sites": 3,
                "hidden_from_grep": 1, "applied": 0, "failed": [],
                "rejected": [], "files_changed": 0, "files_in_corpus": 10,
                "baseline": {"naive_call_grep_lines": 2},
                "cost": {"prompt_tokens": 5, "estimated_cost_usd": 0.01},
                "gates": {"status": "ready", "reasons": []},
                "critique": {"rounds": [{"round": 1}], "verdict": "pass",
                             "unresolved": []},
                "critique_requested_rounds": 2,
                "analysis_source": "model"}
        partitioned = {**base,
                       "execution": {"mode": "C", "declared_files": 10,
                                     "savant_files": ["a.py", "b.py"],
                                     "tripwire_only_files": ["c.py"],
                                     "shards": [{"id": "shard-1"},
                                                {"id": "shard-2"}]},
                       "model_passes": {"enumeration": 1, "critique": 1,
                                        "reconciliation": 1, "cache_hits": 1,
                                        "shards": 2}}
        text = rp.pr_description(partitioned)
        for phrase in ("Mode C (affected code split into parts)", "across 2 parts",
                       "not in one context", "scanned for warning",
                       "each part was checked",
                       "not re-read the files", "resume cache",
                       "all model passes this run"):
            self.assertIn(phrase, text)
        self.assertNotIn("in one enumeration request", text)
        self.assertNotIn("one Savant pass", text)
        self.assertNotIn("whole-repo round", text)
        single = rp.pr_description({**base, "execution": {
            "mode": "A", "declared_files": 10, "savant_files": [],
            "tripwire_only_files": [], "shards": []},
            "model_passes": {"enumeration": 2, "critique": 2}})
        self.assertIn("in one request", single)
        self.assertIn("additional model passes", single)
        blocked = rp.pr_description({**base, "preset_mode": "audit",
                                     "execution": {"mode": "E"},
                                     "gates": {"status": "blocked",
                                               "reasons": ["x"]}})
        self.assertIn("Mode E (stopped)", blocked)
        self.assertIn("no model pass ran", blocked)
        self.assertIn("Audit mode: findings only", blocked)
        self.assertIn("Safety checks stopped", blocked)

    def test_dirty_refuses_before_any_model_call(self):
        with tempfile.TemporaryDirectory() as d:
            repo = self.make_repo(d)
            (repo / "a.py").write_text("dirty = True\n")
            out = Path(d) / "out"; out.mkdir()
            boom = mock.Mock(side_effect=AssertionError("model called"))
            with mock.patch.dict(os.environ, {"SUBQ_VIA_CONNECTOR": "1"}), \
                    mock.patch.object(rp, "savant_pass", boom), \
                    mock.patch.object(rp, "classify_intent", boom), \
                    mock.patch.object(rp, "critique_pass", boom):
                code = rp.main([
                    "migrate", "--repo", str(repo), "--preset", "auto",
                    "--goal", "rename old_name to new_name", "--yes",
                    "--evidence", str(out / "e.json"),
                    "--pr-body", str(out / "p.md")])
            self.assertEqual(code, 2)
            boom.assert_not_called()
            ev = json.loads((out / "e.json").read_text())
            self.assertTrue(ev["run_id"] and ev["created_at"])
            self.assertEqual(ev["gates"]["status"], "blocked")
            self.assertIn("dirty", ev["gates"]["reasons"][0])

    def test_existing_branch_direct_refused_not_reset(self):
        with tempfile.TemporaryDirectory() as d:
            repo = self.make_repo(d)
            git(repo, "branch", "repoproof/old_name-to-new_name")
            tip = git(repo, "rev-parse", "repoproof/old_name-to-new_name")
            out = Path(d) / "out"; out.mkdir()
            (out / "sites.json").write_text(json.dumps({"sites": SITES}))
            code = rp.main([
                "migrate", "--repo", str(repo), "--old", "old_name",
                "--new", "new_name", "--from-sites", str(out / "sites.json"),
                "--no-critique", "--evidence", str(out / "e.json"),
                "--pr-body", str(out / "p.md")])
            self.assertEqual(code, 2)
            self.assertEqual(git(repo, "rev-parse",
                                 "repoproof/old_name-to-new_name"), tip)
            self.assertEqual(git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
                             "main")
            self.assertIn("never silently resets",
                          json.loads((out / "e.json").read_text())
                          ["gates"]["reasons"][0])

    def test_legacy_commit_stages_only_changed_files(self):
        with tempfile.TemporaryDirectory() as d:
            repo = self.make_repo(d)
            out = Path(d) / "out"; out.mkdir()
            (out / "sites.json").write_text(json.dumps({"sites": SITES[:1], "excluded": [
                ["b.py", 1, "old_name", "fixture: left alone"],
                ["b.py", 3, "old_name", "fixture: left alone"],
                ["c.py", 1, "old_name", "fixture: left alone"]]}))
            code = rp.main([
                "migrate", "--repo", str(repo), "--old", "old_name",
                "--new", "new_name", "--from-sites", str(out / "sites.json"),
                "--no-critique", "--test-cmd", ARTIFACT_CMD,
                "--evidence", str(out / "e.json"),
                "--pr-body", str(out / "p.md")])
            self.assertEqual(code, 0)
            self.assertEqual(git(repo, "show", "--name-only", "--format=",
                                 "HEAD"), "a.py")
            self.assertTrue((repo / "artifact.txt").exists())
            ev = json.loads((out / "e.json").read_text())
            self.assertEqual(ev["changed_files"], ["a.py"])
            self.assertTrue(ev["run_id"] and ev["commit_sha"])

    def test_partitioned_residual_exact_term_accounting(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "r"; repo.mkdir()
            (repo / "a.py").write_text("def old_name():\n    pass\n"
                                       "x = old_name()\n")
            site = {"file": "a.py", "line": 1, "kind": "definition",
                    "old_text": "def old_name", "new_text": "def new_name"}
            plan = {"mode": "C",
                    "contract_packet": {"text": "packet"},
                    "shards": [{"id": "shard-1", "files": ["a.py"],
                                "file_hashes": {"a.py": "x"},
                                "estimated_tokens": 10}]}
            spec = rp.build_change_spec(
                preset_id="rename-contract", maps={"old_name": "new_name"},
                scope="s", contract="c")
            with mock.patch.object(
                    rp, "savant_pass",
                    return_value=([site], {}, 0.0, [])), \
                    mock.patch.object(
                        rp, "critique_pass",
                        return_value={"verdict": "pass", "issues": [],
                                      "summary": "clean", "usage": {}}), \
                    mock.patch.object(
                        rp, "recovery_pass",
                        return_value={"delta": {}, "usage": {}}), \
                    mock.patch.object(
                        rp, "global_critique",
                        return_value={"verdict": "pass", "issues": [],
                                      "summary": "", "usage": {},
                                      "scope": "findings"}):
                _s, _u, _e, _x, critique = rp.partitioned_pass(
                    repo, plan, {"old_name": "new_name"}, scope="s",
                    contract="c", preset="rename-contract", goal="",
                    target="", change_spec=spec, max_tokens=100,
                    rounds=1, cache_dir=str(Path(d) / "cache"))
            self.assertEqual(critique["verdict"], "fail")
            # residual line backstop AND the per-shard search floor
            self.assertEqual(
                [(i["type"], i["file"], i["line"])
                 for i in critique["unresolved"]],
                [("residual_exact_term", "a.py", 3),
                 ("ledger_refused", "shard-1", None)])
            self.assertTrue(critique["search_floor"]["refused"])

    def test_config_retirement_old_equals_new_via_cli(self):
        self.assertIn("`OLD_KEY` -> RETIRE", rp.preset_spec(
            "config-cleanup", {"OLD_KEY": "OLD_KEY"}, "retire it", ""))
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "r"; repo.mkdir()
            (repo / "settings.py").write_text("OLD_KEY = True\nOTHER = 1\n")
            for c in (["init", "-q", "-b", "main"],
                      ["config", "user.email", "t@t"],
                      ["config", "user.name", "t"], ["add", "-A"],
                      ["commit", "-qm", "init"]):
                subprocess.run(["git", "-C", str(repo), *c], check=True)
            _f, corpus = rp.select_corpus(repo, repo)
            planned = rp.plan_execution(
                repo, corpus, preset_id="config-cleanup",
                maps={"OLD_KEY": "OLD_KEY"})
            self.assertEqual(planned["terms"], ["OLD_KEY"])
            self.assertEqual(len(rp.residual_term_issues(
                repo, [repo / "settings.py"], {"OLD_KEY": "OLD_KEY"}, [],
                [], include_identity=True)), 1)
            out = Path(d) / "out"; out.mkdir()
            (out / "sites.json").write_text(json.dumps({"sites": [
                {"file": "settings.py", "line": 1, "kind": "config_string",
                 "old_text": "OLD_KEY = True", "new_text": "# retired"}]}))
            for name, old_new in (("same", ["--old", "OLD_KEY",
                                            "--new", "OLD_KEY"]),
                                  ("alone", ["--old", "OLD_KEY"])):
                with self.subTest(name=name):
                    code = rp.main([
                        "migrate", "--repo", str(repo),
                        "--preset", "config-cleanup", *old_new,
                        "--goal", "retire OLD_KEY",
                        "--from-sites", str(out / "sites.json"),
                        "--no-critique", "--plan-only",
                        "--plan", str(out / f"{name}.json"),
                        "--evidence", str(out / f"{name}-e.json"),
                        "--pr-body", str(out / f"{name}.md")])
                    self.assertEqual(code, 0)
                    plan = json.loads((out / f"{name}.json").read_text())
                    self.assertEqual(plan["evidence"]["maps"],
                                     {"OLD_KEY": "OLD_KEY"})
                    self.assertEqual(len(plan["sites"]), 1)

    def test_windows_shell_and_posix_paths(self):
        self.assertEqual(rp.validation_shell("pytest -q", os_name="nt"),
                         ("pytest -q", True))  # cmd.exe, never bash -lc
        cmd, shell = rp.validation_shell("pytest -q", os_name="posix")
        self.assertFalse(shell)
        self.assertIn(cmd[1], ("-lc", "-c"))
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d); (repo / "pkg").mkdir()
            (repo / "pkg" / "a.py").write_text("def old(): pass\n")
            ok, bad = rp.verify_sites(repo, [
                {"file": "pkg\\a.py", "line": 1, "kind": "definition",
                 "old_text": "def old", "new_text": "def new"}], {"pkg/a.py"})
            self.assertEqual((len(ok), len(bad), ok[0]["file"]),
                             (1, 0, "pkg/a.py"))

    def test_dry_run_help_is_honest(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), \
                self.assertRaises(SystemExit):
            rp.main(["migrate", "--help"])
        # argparse may wrap at a hyphen ("--plan- only")
        text = " ".join(buf.getvalue().split()).replace("- ", "-")
        self.assertIn("no-repository-write preview, exact alias for "
                      "--plan-only", text)
        self.assertIn("direct migrate for an apply-capable preset "
                      "applies and may commit locally", text)
        self.assertNotIn("LEGACY local-only alias", text)

    def _dry_run_argv(self, d, repo, extra=(), plan=True):
        out = Path(d) / "out"
        out.mkdir(exist_ok=True)
        sites_path = out / "sites.json"
        sites_path.write_text(json.dumps({"sites": SITES, "excluded": []}))
        argv = ["migrate", "--repo", str(repo), "--old", "old_name",
                "--new", "new_name", "--from-sites", str(sites_path),
                "--no-critique", "--dry-run",
                "--test-cmd", ARTIFACT_CMD,
                "--evidence", str(out / "evidence.json"),
                "--pr-body", str(out / "pr.md"), *extra]
        if plan:
            argv += ["--plan", str(out / "plan.json")]
        return argv, out

    @staticmethod
    def _repo_snapshot(repo):
        tree = {str(p.relative_to(repo)):
                hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(repo.rglob("*")) if p.is_file()
                and ".git" not in p.relative_to(repo).parts}
        return (tree, git(repo, "rev-parse", "HEAD"),
                git(repo, "branch", "--list"),
                git(repo, "status", "--porcelain"),
                git(repo, "worktree", "list"))

    def test_dry_run_is_plan_only_and_writes_no_repository_files(self):
        with tempfile.TemporaryDirectory() as d:
            repo = self.make_repo(d)
            before = self._repo_snapshot(repo)
            argv, out = self._dry_run_argv(d, repo)
            self.assertEqual(rp.main(argv), 0)
            # Byte-identical tree, same HEAD/branches/worktrees; the
            # artifact-writing test command never ran.
            self.assertEqual(self._repo_snapshot(repo), before)
            plan = json.loads((out / "plan.json").read_text())
            ev = plan["evidence"]
            self.assertEqual(ev["mode"], "plan-only")
            self.assertEqual(ev["applied"], 0)
            self.assertFalse(ev["commit_created"])
            self.assertTrue(ev["safety"]["dry_run"])
            self.assertTrue(ev["safety"]["plan_only"])
            self.assertFalse(ev["safety"]["dry_run_default"])
            self.assertEqual(len(plan["sites"]), len(SITES))

    def test_dry_run_conflicts_refuse_before_any_model_call(self):
        def boom(*a, **k):
            raise AssertionError("model path reached")
        with tempfile.TemporaryDirectory() as d:
            repo = self.make_repo(d)
            before = self._repo_snapshot(repo)
            cases = (self._dry_run_argv(d, repo, plan=False),
                     self._dry_run_argv(d, repo, extra=("--create-pr",)))
            for argv, out in cases:
                err = io.StringIO()
                with mock.patch.object(rp, "savant_pass", boom), \
                        mock.patch.object(rp, "classify_intent", boom), \
                        contextlib.redirect_stderr(err):
                    self.assertEqual(rp.main(argv), 2)
                self.assertIn("--dry-run", err.getvalue())
                self.assertFalse((out / "plan.json").exists())
                self.assertFalse((out / "evidence.json").exists())
            self.assertEqual(self._repo_snapshot(repo), before)


if __name__ == "__main__":
    unittest.main()
