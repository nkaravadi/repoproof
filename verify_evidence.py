#!/usr/bin/env python3
"""Check RepoProof's recorded numbers, with no key.

  python3 verify_evidence.py            # drift-check numbers.json vs evidence/
  python3 verify_evidence.py --write    # regenerate numbers.json from evidence/

Deterministic only: no model call, no network, no API key. Every headline
number is recomputed from the recorded evidence JSONs (site lists counted,
not summary fields trusted, wherever a site list exists) and compared with
numbers.json. Evidence files are SHA-256 hashed; a changed evidence file
fails the check until numbers.json is deliberately regenerated.

What this cannot do: it cannot re-check lines against Django or
Pygments sources (not bundled here), re-run their test suites, or show
a model would repeat a run. It does re-check the added test cases
against the bundled file, the split run's locations against the
recorded Django locations, and the Sphinx summary record for internal
consistency (that record carries counts and hashes, not a site list).

Migration Bench rows live in evidence/bench/ and are checked like
everything else. Local paths in the evidence copies are replaced with
placeholders and clock fields omitted; counts are unchanged.
"""
import argparse, collections, hashlib, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EV = ROOT / "evidence"
VISIBLE = {"call", "super_call"}   # kinds a `.old(` call-site grep can see
BENCH_REQUIRED = ["repo", "change", "corpus_files", "prompt_tokens",
                  "sites", "verified_sites", "hidden_from_grep",
                  "baselines", "tests", "status_tiers", "failures"]

def load(n): return json.loads((EV / n).read_text())
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def hidden(sites): return sum(s["kind"] not in VISIBLE for s in sites)
def ran(tail):
    m = re.search(r"Ran (\d+) tests", " ".join(tail)); return int(m.group(1))

CHECKS = []
def check(name, ok, detail=""):
    CHECKS.append((name, bool(ok), detail)); return bool(ok)

def compute():
    r, v = load("proof1-results.json"), load("proof1-verify.json")
    p3 = load("proof3-pygments.json")
    pp, pf = load("proof-partitioned.json"), load("full-django-preflight.json")
    cr, gui = load("critique-seeded-eval.json"), load("gui-synthetic.json")
    dec = load("gui-decisions.json")
    sp = load("sphinx-proof.json")
    s = r["sites"]
    nat = [x for x in s if not x["file"].startswith("fixture/")]
    fx  = [x for x in s if x["file"].startswith("fixture/")]

    # --- deterministic checks -------------------------------------------
    lines = (EV / "fixture-shadow_downstream.py").read_text().splitlines()
    check("added test cases match the bundled file exactly",
          all(x["old_text"] in lines[x["line"]-1] for x in fx), f"{len(fx)} sites")
    check("Django verify list == results list", v["sites"] == s)
    check("not-direct-calls = places - call/super_call (not search lines)",
          hidden(s) == r["completeness"]["hidden_from_call_grep"] == v["hidden_from_grep"])
    check("proof1 kinds recount", dict(collections.Counter(x["kind"] for x in s))
          == r["completeness"]["by_kind"])
    known = {(x["file"], x["line"]) for x in nat}
    got   = {(x["file"], x["line"]) for x in pp["sites"]}
    check("partitioned locations == proof1 natural locations",
          known == got, f"{len(known)} locations, {len(pp['sites'])} sites")
    check("critique defects recount",
          len(cr["defects"]) == 20 and all(d["caught"] for d in cr["defects"])
          and cr["catch_rate_overall"] == {"caught": 20, "seeded": 20, "catch_rate": 1.0})
    check("pygments gates blocked, nothing applied",
          p3["gates"]["status"] == "blocked" and p3["applied"] == 0
          and p3["critique"]["verdict"] == "fail")
    check("gui approved ids == sites, tests exit 0",
          len(dec["approved_site_ids"]) == len(gui["sites"]) == 15
          and gui["tests"]["exit_code"] == 0)
    check("no live >4M: full-Django file is preflight only",
          pf["fits"] is False and "sites" not in pf)

    _a = sp["arms"][0]
    check("Sphinx summary: 50 right, 0 wrong, 83/83 decided, plan-only",
          _a["right"] == 50 and _a["wrong"] == 0 and _a["missed"] == 0
          and _a["decided"] == "83/83" and sp["scope"]["applied"] == 0
          and sp["scope"]["files_included"] == 1385)
    check("Sphinx comparisons present (call, word, BM25)",
          len(sp["arms"]) == 4 and sp["arms"][1]["right"] == 45
          and sp["arms"][2]["wrong"] == 33 and sp["arms"][3]["right"] == 22)
    bench_files = sorted((EV / "bench").glob("*.json")) if (EV / "bench").exists() else []
    bench_rows = []
    for f in bench_files:
        d = json.loads(f.read_text())
        missing = [k for k in BENCH_REQUIRED if k not in d]
        check(f"bench {f.name} required fields", not missing, f"missing={missing}")
        if not missing:
            check(f"bench {f.name} hidden recount",
                  hidden(d["sites"]) == d["hidden_from_grep"])
            bench_rows.append({k: d[k] for k in BENCH_REQUIRED if k != "sites"}
                              | {k: d[k] for k in ("product", "ground_truth",
                                   "first_enumeration_tokens", "product_tokens",
                                   "corpus_estimated_tokens", "notes") if k in d}
                              | {"file": f.name, "site_count": len(d["sites"])})

    return {
      "generated_by": "verify_evidence.py --write (deterministic, no key)",
      "provenance": "evidence/ recorded runs through 2026-12-18; local paths "
                    "replaced with placeholders and clock fields omitted, counts unchanged",
      "evidence_sha256": {str(p.relative_to(ROOT)): sha(p)
                          for p in sorted(EV.rglob("*")) if p.is_file()},
      "proof1_django_deconstruct": {
        "natural_sites": len(nat), "planted_fixture_sites": len(fx),
        "total_sites_never_call_this_natural": len(s),
        "call_grep_lines": r["baseline"]["naive_call_grep_lines_total"],
        "word_grep_lines_incl_fixture": v["baseline"]["word_lines"],
        "hidden_from_call_grep_sites": hidden(s), "django_only_non_call_sites": hidden(nat),
        "citation_verified": v["verified_sites"], "applied": r["completeness"]["applied"],
        "natural_files_touched": len({x["file"] for x in nat}),
        "corpus_files": r["corpus"]["files"],
        "prompt_tokens": r["corpus"]["savant_prompt_tokens"],
        "django_tests_ran": ran(r["tests"]["django_tail"]),
        "django_test_tail": r["tests"]["django_tail"][1:3],
        "kept_out_occurrences": len(v["excluded"]),
        "scope_note": f"{len(nat)} = verified Django places changed, not a "
          "completeness total. The search ledger decided every occurrence "
          f"in the included files: {len(s)} sites applied, and the kept-out "
          "occurrences (module-name references, English-prose uses, and one "
          "recorded keep decision on a fixture line that states the rename "
          "mapping itself) are listed in the evidence as exclusions. "
          "django/db/migrations/serializer.py:395 is one of the kept-out "
          "prose uses.",
        "status_tiers": ["enumerated","citation-verified","approved",
                         "applied","tests-green"],
        "tiers_not_earned": ["critique-passed (the checking rounds flagged "
                             "one fixture line; it was settled by a recorded "
                             "keep decision, not by a passing round)",
                             "residual-clean (the same fixture line is kept "
                             "out by that recorded decision)"]},
      "critique_seeded_eval": {
        "seeded": len(cr["defects"]), "caught": sum(d["caught"] for d in cr["defects"]),
        "unseeded_issues": len(cr["unseeded_issues"]), "verdict": cr["critique_verdict"],
        "prompt_tokens": cr["usage"]["prompt_tokens"], "rounds": 1,
        "status_tiers": ["enumerated"], "note": cr["limits"]},
      "pygments_refusal": {
        "corpus_files": p3["files_in_corpus"], "sites_proposed": len(p3["sites"]),
        "applied": p3["applied"], "gates": p3["gates"]["status"],
        "residual_issues_final": len(p3["critique"]["unresolved"]),
        "attempt2_tests_failed": 53,
        "status_tiers": ["enumerated","citation-verified","refused"],
        "tiers_not_earned": ["critique-passed","residual-clean","applied","tests-green"]},
      "forced_partition": {
        "ceiling_tokens_forced": pp["execution"]["ceiling_tokens"],
        "closure_files": len(pp["execution"]["savant_files"]),
        "shards": len(pp["execution"]["shards"]),
        "tripwire_only_files": len(pp["execution"]["tripwire_only_files"]),
        "sites": len(pp["sites"]), "known_locations_found": len(got & known),
        "known_locations": len(known), "missed": len(known - got), "extra": len(got - known),
        "applied": pp["applied"],
        "critique_verdict": pp["critique"]["verdict"],
        "status_tiers": ["enumerated","citation-verified"]
                        + (["critique-passed"] if pp["critique"]["verdict"] == "pass" else []),
        "tiers_not_earned": ([] if pp["critique"]["verdict"] == "pass" else
                             ["critique-passed (a checking pass flagged the "
                              "cross-part @deconstructible injection question "
                              "and stopped with places undecided)"])
                            + ["applied","tests-green",
                               "live >4M (ceiling was forced down to 300K)"]},
      "full_django_preflight_only": {
        "estimated_tokens": pf["estimated_tokens"], "files": pf["file_count"],
        "mode": pf["execution"]["mode"], "live_run": False, "status_tiers": []},
      "gui_synthetic": {
        "corpus_files": gui["corpus"]["file_count"], "sites": len(gui["sites"]),
        "approved": len(dec["approved_site_ids"]), "excluded": len(gui["excluded"]),
        "tests_ran": ran(gui["tests"]["tail"]), "prompt_tokens": gui["cost"]["prompt_tokens"],
        "status_tiers": ["enumerated","citation-verified","critique-passed",
                         "approved","applied","tests-green"],
        "note": "small example repo created by us, 10 files/133 lines, Linux Xvfb; "
                "the recorded approval run, and the smallest included set here"},
      "migration_bench": {
        "status": "receipted" if bench_rows else "not_yet_receipted",
        "rows": bench_rows,
        "note": "three unseen repos, rules set in advance; RepoProof refused "
                "all three. The BM25 comparison searched once with a diluted "
                "query and is not a win over searching"},
      "sphinx_proof": sp | {"record": "summary counts and hashes, checked "
        "for consistency here; one task, 1,385 included files, not the "
        "whole sdist, plan-only, no tests, no dynamic sites in the answer "
        "key, recovery steps not needed"},
      "checks": [{"name": n, "ok": o, "detail": d} for n, o, d in CHECKS],
    }

def diff(a, b, path=""):
    out = []
    if type(a) is not type(b): return [f"{path}: {a!r} != {b!r}"]
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b: out.append(f"{path}.{k}: missing on one side")
            else: out += diff(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        if a != b: out.append(f"{path}: {a!r} != {b!r}")
    elif a != b: out.append(f"{path}: numbers.json={a!r} evidence={b!r}")
    return out

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--write", action="store_true")
    a = ap.parse_args(); fresh = compute()
    failed = [c for c in CHECKS if not c[1]]
    for n, o, d in CHECKS: print(f"{'PASS' if o else 'FAIL'}  {n}" + (f"  ({d})" if d else ""))
    if a.write:
        (ROOT / "numbers.json").write_text(json.dumps(fresh, indent=1) + "\n")
        print(f"\nwrote numbers.json ({len(fresh['evidence_sha256'])} evidence files hashed)")
    else:
        saved = json.loads((ROOT / "numbers.json").read_text())
        drift = diff(saved, fresh)
        if drift:
            print("\nDRIFT — numbers.json disagrees with evidence:"); [print(" ", x) for x in drift]
            return 1
        print("\nno drift: every headline number recomputes from evidence/")
    p = fresh["proof1_django_deconstruct"]
    print(f"Django: {p['natural_sites']} verified places changed + "
          f"{p['planted_fixture_sites']} added test cases, "
          f"{p['call_grep_lines']} call-search lines, "
          f"{p['django_only_non_call_sites']} of the Django places not direct calls, "
          f"{p['django_tests_ran']} tests, {p['prompt_tokens']} prompt tokens; "
          f"{p['kept_out_occurrences']} kept-out occurrences listed as exclusions")
    print(f"bench: {fresh['migration_bench']['status']}")
    return 1 if failed else 0

if __name__ == "__main__": sys.exit(main())
