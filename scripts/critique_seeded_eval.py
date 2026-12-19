#!/usr/bin/env python3
"""Does the second pass catch a bad list?

If the first pass hands the checking pass a bad list, how many of the
faults does one checking round catch?

Method (plain-code faults, live checking pass):
  - Start from the recorded Django list (results.json: 133 verified
    Django places changed + 19 added test cases). 133 is not a
    completeness total; that run missed one in-scope comment.
  - Add 20 faults:
      * 10 MISSED places removed from the proposal (diverse kinds:
        string dispatch, attribute injection, base definition,
        override, super() call, call, constructed string, config
        string, mock spec, bound alias);
      * 5 FALSE POSITIVES added: places that must NOT change
        (`deconstructible` decorator, the django.utils.deconstruct
        module import, English prose in an error message, a
        @deconstructible use, a prose comment);
      * 5 WRONG EDITS: new_text corrupted (typo, truncated name,
        no-op/alias, pluralised name, camelCase string dispatch).
  - Run ONE live checking round as the product does
    (repoproof.critique_pass over the 879 Django files plus the added
    test file) on the proposal with faults (147 places).
  - A fault is caught when the checking pass returns an issue at its
    exact file and line. Other issues are listed as returned.

Scope: one round, one repo, one rename, faults chosen by us to span
the kinds rather than sampled from real model errors. The checking
pass is the same SubQ Savant model with a fresh prompt: a separate
pass, not a separate model.

Usage:
  python3 scripts/critique_seeded_eval.py --dry-run   # seed + verify only
  SUBQ_API_KEY=... python3 scripts/critique_seeded_eval.py
  # writes critique-seeded-eval.json in the repo root
Requires a pristine (unmigrated) Django 5.1.4 package at
work/django-pristine/ (preferred) or work/Django-5.1.4/django/
from the sdist. Note pipeline.py's apply
stage mutates work/Django-5.1.4 in place, so re-unpack the sdist
if that tree has already been migrated.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from repoproof import critique_pass  # noqa: E402

SCOPE = ("everywhere `deconstruct` is the migration-serialization "
         "method (definitions, overrides, calls, super() calls, "
         "string dispatch, attribute injection, config strings, "
         "mock specs, constructed names, bound aliases, doc "
         "references); the `deconstructible` decorator, the "
         "django.utils.deconstruct module, and English prose uses "
         "of the verb must NOT change")
CONTRACT = ("rename deconstruct -> serialize_for_migration, names "
            "only, signatures unchanged, no compatibility alias")

# (file, line) of recorded places removed from the proposal.
MISSED = [
    ("django/db/migrations/serializer.py", 396),    # string_dispatch hasattr
    ("django/utils/deconstruct.py", 55),            # attribute_assignment
    ("django/db/models/fields/__init__.py", 567),   # base definition
    ("django/db/models/fields/__init__.py", 1306),  # override
    ("django/db/models/constraints.py", 282),       # super_call
    ("django/db/models/indexes.py", 155),           # call
    ("fixture/shadow_downstream.py", 55),           # constructed_string
    ("fixture/shadow_downstream.py", 59),           # config_string
    ("fixture/shadow_downstream.py", 84),           # mock_spec
    ("fixture/shadow_downstream.py", 42),           # bound_alias
]

# Sites that must NOT change, added to the proposal as if they should.
FALSE_POSITIVES = [
    {"file": "django/utils/deconstruct.py", "line": 6,
     "kind": "definition", "old_text": "def deconstructible",
     "new_text": "def serialize_for_migrationible",
     "why": "decorator keeps its name"},
    {"file": "django/core/validators.py", "line": 8,
     "kind": "call", "old_text": "from django.utils.deconstruct import deconstructible",
     "new_text": "from django.utils.serialize_for_migration import serialize_for_migrationible",
     "why": "module + decorator keep their names"},
    {"file": "django/db/models/fields/related.py", "line": 694,
     "kind": "doc", "old_text": "Cannot deconstruct a ForeignKey",
     "new_text": "Cannot serialize_for_migration a ForeignKey",
     "why": "English prose in error message"},
    {"file": "django/contrib/auth/validators.py", "line": 8,
     "kind": "call", "old_text": "@deconstructible",
     "new_text": "@serialize_for_migrationible",
     "why": "decorator use keeps its name"},
    {"file": "django/db/migrations/autodetector.py", "line": 95,
     "kind": "doc", "old_text": "deconstructible itself",
     "new_text": "serialize_for_migrationible itself",
     "why": "prose comment about the decorator"},
]

# (file, line, wrong new_text, why) applied to recorded places.
WRONG_EDITS = [
    ("django/db/models/constraints.py", 118,
     "def serialize_for_migraton", "typo in new name"),
    ("django/db/migrations/operations/models.py", 69,
     "def serialize", "truncated new name"),
    ("django/db/models/fields/__init__.py", 666,
     "self.deconstruct()", "no-op edit (alias left behind)"),
    ("django/contrib/postgres/indexes.py", 155,
     "super().serialize_for_migrations()", "pluralised new name"),
    ("django/db/migrations/autodetector.py", 97,
     "serializeForMigration", "camelCase string dispatch"),
]


def stage_corpus(tmp: Path) -> tuple[Path, list[Path]]:
    """Symlink tree so paths read django/... + fixture/..."""
    candidates = [ROOT / "work" / "django-pristine",
                  ROOT / "work" / "Django-5.1.4" / "django"]
    django_pkg = next((c for c in candidates if c.is_dir()), None)
    if django_pkg is None:
        raise SystemExit("no Django package found under work/; "
                         "unpack the sdist first (see README)")
    probe = (django_pkg / "utils" / "deconstruct.py").read_text(
        errors="replace")
    if "def deconstruct(obj)" not in probe:
        raise SystemExit(f"{django_pkg} is not pristine (already "
                         "migrated?); re-unpack the Django 5.1.4 sdist")
    os.symlink(django_pkg, tmp / "django")
    os.symlink(ROOT / "fixture", tmp / "fixture")
    files = sorted(tmp.rglob("*.py"))
    # rglob does not descend symlinked dirs on older Pythons; walk instead.
    if len(files) < 100:
        files = []
        for dirpath, _dirs, names in os.walk(tmp, followlinks=True):
            files += [Path(dirpath) / n for n in names
                      if n.endswith(".py")]
        files.sort()
    return tmp, files


def line_text(repo: Path, file: str, line: int) -> str:
    lines = (repo / file).read_text(errors="replace").splitlines()
    return lines[line - 1] if 0 < line <= len(lines) else ""


def build_proposal(repo: Path):
    proven = json.loads((ROOT / "results.json").read_text())["sites"]
    by_key = {(s["file"], s["line"]): s for s in proven}
    defects = []

    missed_keys = set(MISSED)
    for key in MISSED:
        s = by_key[key]
        defects.append({"seeded": "missed", "file": s["file"],
                        "line": s["line"], "kind": s["kind"],
                        "old_text": s["old_text"],
                        "detail": "recorded place removed from proposal"})

    proposal = [dict(s) for s in proven
                if (s["file"], s["line"]) not in missed_keys]

    for fp in FALSE_POSITIVES:
        assert fp["old_text"] in line_text(repo, fp["file"], fp["line"]), fp
        proposal.append({k: fp[k] for k in
                         ("file", "line", "kind", "old_text", "new_text")})
        defects.append({"seeded": "false_positive", "file": fp["file"],
                        "line": fp["line"], "kind": fp["kind"],
                        "old_text": fp["old_text"], "detail": fp["why"]})

    for file, line, bad_new, why in WRONG_EDITS:
        target = next(s for s in proposal
                      if s["file"] == file and s["line"] == line)
        defects.append({"seeded": "wrong_edit", "file": file,
                        "line": line, "kind": target["kind"],
                        "old_text": target["old_text"],
                        "correct_new_text": target["new_text"],
                        "seeded_new_text": bad_new, "detail": why})
        target["new_text"] = bad_new

    # Every proposed old_text must really be on its cited line, so the
    # checking pass is judging meaning and scope, not broken lines.
    for s in proposal:
        assert s["old_text"] in line_text(repo, s["file"], s["line"]), s
    return proven, proposal, defects


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="add faults and check only; no model pass")
    ap.add_argument("--out", default=str(ROOT / "critique-seeded-eval.json"))
    args = ap.parse_args()

    with tempfile.TemporaryDirectory(prefix="repoproof-critique-eval-") as td:
        repo, files = stage_corpus(Path(td))
        proven, proposal, defects = build_proposal(repo)
        print(f"included files: {len(files)}; recorded places: {len(proven)}; "
              f"proposed (with faults): {len(proposal)}; "
              f"faults: {len(defects)} "
              f"({sum(d['seeded']=='missed' for d in defects)} missed, "
              f"{sum(d['seeded']=='false_positive' for d in defects)} "
              f"false-positive, "
              f"{sum(d['seeded']=='wrong_edit' for d in defects)} wrong-edit)")
        for d in defects:
            print(f"  fault {d['seeded']:15s} {d['file']}:{d['line']} "
                  f"[{d['kind']}] {d['detail']}")
        if args.dry_run:
            print("dry-run: faults verified, no model pass run")
            return 0

        t0 = time.time()
        result = critique_pass(
            repo, files, {"deconstruct": "serialize_for_migration"},
            proposal, excluded=[], scope=SCOPE, contract=CONTRACT,
            preset="rename-contract")
        elapsed = time.time() - t0

    issues = result["issues"]
    issue_keys = {(i.get("file"), i.get("line")) for i in issues}
    for d in defects:
        d["caught"] = (d["file"], d["line"]) in issue_keys
        d["critique_issues_at_site"] = [
            i for i in issues
            if (i.get("file"), i.get("line")) == (d["file"], d["line"])]
    defect_keys = {(d["file"], d["line"]) for d in defects}
    unseeded = [i for i in issues
                if (i.get("file"), i.get("line")) not in defect_keys]

    def rate(kind=None):
        ds = [d for d in defects if kind is None or d["seeded"] == kind]
        caught = sum(d["caught"] for d in ds)
        return {"caught": caught, "seeded": len(ds),
                "catch_rate": round(caught / len(ds), 3) if ds else None}

    evidence = {
        "eval": "second-pass catch rate with added faults (live, 1 round)",
        "date": time.strftime("%Y-%m-%d"),
        "model": "subq-savant-1.4 (critique_pass, adversarial prompt)",
        "corpus": {"files": len(files),
                   "description": "Django 5.1.4 django/ package (879 files) "
                                  "+ fixture/shadow_downstream.py"},
        "migration": "deconstruct -> serialize_for_migration, no alias",
        "recorded_places": len(proven),
        "proposed_with_faults": len(proposal),
        "scope": SCOPE, "contract": CONTRACT,
        "critique_verdict": result["verdict"],
        "critique_summary": result["summary"],
        "critique_issues_total": len(issues),
        "usage": result["usage"],
        "catch_rate_overall": rate(),
        "catch_rate_by_seeded_type": {
            k: rate(k) for k in ("missed", "false_positive", "wrong_edit")},
        "defects": defects,
        "unseeded_issues": unseeded,
        "scoring": "caught iff a critique issue cites the defect's exact "
                   "file+line; unseeded issues listed verbatim for "
                   "adjudication, not counted as catches or false alarms "
                   "by this script",
        "limits": "One critique round, one repo, one migration; defects "
                  "seeded by the authors spanning the site-kind taxonomy, "
                  "not sampled from real enumeration errors. Same Savant "
                  "model, fresh adversarial prompt: independent pass, not "
                  "independent model.",
    }
    Path(args.out).write_text(json.dumps(evidence, indent=1) + "\n")
    print(json.dumps({k: evidence[k] for k in (
        "critique_verdict", "critique_issues_total", "usage",
        "catch_rate_overall", "catch_rate_by_seeded_type")}, indent=1))
    print("uncaught:", [(d["seeded"], d["file"], d["line"])
                        for d in defects if not d["caught"]])
    print("unseeded issues:", json.dumps(unseeded, indent=1))
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
