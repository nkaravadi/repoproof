#!/usr/bin/env python3
"""The recorded Django run, as it was run.

This script produced the earlier Django result, before today's search
ledger and approval flow: 133 verified Django places changed and 19
added test cases, kept separate. 133 is not a completeness total. That
run missed one in-scope comment,
django/db/migrations/autodetector.py:1240, and its prompt and the added
file's labels pointed toward the 19 cases (see AUDIT.md). The prompt
below is unchanged so the record can be read as it ran.

Target: Django 5.1.4 (BSD-3-Clause), obtained as a PyPI sdist. Rename
deconstruct() to serialize_for_migration() with no compatibility alias,
in the included django/ package (879 files) plus
fixture/shadow_downstream.py. Django's test suite was updated by a
plain word-boundary rename and used to judge the result; it was not in
the included files.

Stages: savant, snap, apply, test. This is a historical record, not
the supported product path; use repoproof.py.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DJANGO = ROOT / "work" / "Django-5.1.4"
FIXTURE = ROOT / "fixture" / "shadow_downstream.py"
OLD, NEW = "deconstruct", "serialize_for_migration"

sys.path.insert(0, str(ROOT))
from subq_client import savant_chat, snap_decide  # noqa: E402


def corpus_files() -> list[Path]:
    return sorted((DJANGO / "django").rglob("*.py"))


def build_corpus() -> str:
    parts = []
    for f in corpus_files():
        rel = f.relative_to(DJANGO)
        lines = f.read_text(errors="replace").splitlines()
        numbered = "\n".join(f"{i+1}: {ln}" for i, ln in enumerate(lines))
        parts.append(f"\n===== FILE: {rel} =====\n{numbered}")
    lines = FIXTURE.read_text().splitlines()
    numbered = "\n".join(f"{i+1}: {ln}" for i, ln in enumerate(lines))
    parts.append(f"\n===== FILE: fixture/shadow_downstream.py =====\n{numbered}")
    return "\n".join(parts)


def grep_baseline() -> dict:
    def count(pattern, *paths):
        out = subprocess.run(
            ["rg", pattern, *paths, "-g", "*.py"],
            capture_output=True, text=True, cwd=DJANGO,
        ).stdout
        return len([ln for ln in out.splitlines() if ln.strip()])

    return {
        "naive_call_grep_pkg": count(r"\.deconstruct\(", "django"),
        "naive_call_grep_fixture": count(r"\.deconstruct\(", str(FIXTURE)),
        "word_lines_pkg": count(r"\bdeconstruct\b", "django"),
        "defs_pkg": count(r"def deconstruct\b", "django"),
    }


PROMPT = """You are the migration engine for RepoProof. Below is the ENTIRE Django 5.1.4
package (879 Python files, line-numbered) plus one downstream fixture file
(fixture/shadow_downstream.py) that simulates user code depending on the API.

MIGRATION SPEC (breaking change, no compatibility alias):
Rename the migration-serialization method `deconstruct` to
`serialize_for_migration` EVERYWHERE it must change for the codebase to keep
working identically. That includes, without exception:
- every method definition `def deconstruct(...)` (including nested ones and
  the one inside the @deconstructible decorator factory),
- every call site (direct, super(), bound-method alias, partial, lambda),
- every override in subclasses,
- attribute assignments that inject the method (e.g. `klass.deconstruct = ...`),
- string references used for dispatch: hasattr/getattr names, config-registry
  values, mock specs, default argument values, callback tables,
- constructed strings that build the name at runtime (e.g. "decon" + "struct"
  must become a construction of the new name),
- docstrings/comments that name the method as an API (kind="doc").

Do NOT rename: `deconstructible` (the decorator keeps its name), the module
django/utils/deconstruct.py, or English prose uses of the verb that are not
the method name (e.g. "Cannot deconstruct a ForeignKey" error messages stay).

Return ONLY a JSON object, no markdown fences, COMPACT (arrays, not objects),
with this shape:
{"symbol_map":"2-3 sentences",
 "sites":[["django/db/models/fields/__init__.py",123,"definition","def deconstruct","def serialize_for_migration"]],
 "risks":["..."]}
Site array = [file, line, kind, old_text, new_text]. Kind is one of:
definition, override, call, super_call, attribute_assignment,
string_dispatch, config_string, mock_spec, constructed_string, bound_alias,
partial, doc. Keep reasoning brief; spend output budget on completeness.

Rules: old_text must be an exact substring of the numbered line you cite.
One entry per site; if a line has two sites, emit two entries with distinct
old_text. Completeness is the entire point: a missed override or string
dispatch silently breaks migrations. Count carefully across all 880 files.

===== REPO BEGINS =====
"""


def stage_savant() -> dict:
    corpus = build_corpus()
    prompt = PROMPT + corpus
    print(f"corpus chars={len(corpus)} prompt chars={len(prompt)} "
          f"~tokens(chars/4)={len(prompt)//4}", flush=True)
    t0 = time.time()
    content, usage = savant_chat(prompt)
    elapsed = time.time() - t0
    (ROOT / "work" / "savant_raw.txt").write_text(content)
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    data = json.loads(text)
    data["sites"] = [
        {"file": s[0], "line": s[1], "kind": s[2],
         "old_text": s[3], "new_text": s[4]}
        if isinstance(s, list) else s
        for s in data["sites"]
    ]
    data["_usage"] = usage
    data["_prompt_chars"] = len(prompt)
    (ROOT / "work" / "savant_sites.json").write_text(json.dumps(data, indent=1))
    print(f"savant done usage={usage} sites={len(data['sites'])}")
    return data


def stage_snap(sites: list[dict]) -> dict:
    """Snap triage: classify each candidate file by dominant edit type."""
    by_file: dict[str, list[dict]] = {}
    for s in sites:
        by_file.setdefault(s["file"], []).append(s)
    files = sorted(by_file)
    state_lines = []
    questions = {}
    for i, f in enumerate(files):
        kinds = ", ".join(sorted({s["kind"] for s in by_file[f]}))
        state_lines.append(f"file_{i}: {f} ({len(by_file[f])} sites; kinds: {kinds})")
        questions[f"file_{i}"] = {
            "type": "choice",
            "instructions": (
                f"For {f}, what is the dominant migration edit type needed? "
                "Answer based on the site kinds listed in the state."
            ),
            "criteria": {
                "definition_or_override": "mostly method definitions/overrides",
                "call_sites": "mostly direct or super() calls",
                "dynamic_dispatch": "string/config/mock/constructed-name dispatch",
                "mixed": "a mix with no dominant type",
                "doc_only": "comments/docstrings only",
            },
        }
    answers = snap_decide("\n".join(state_lines), questions)
    triage = {files[i]: answers.get(f"file_{i}") for i in range(len(files))}
    (ROOT / "work" / "snap_triage.json").write_text(json.dumps(triage, indent=1))
    print(f"snap triage: {len(files)} files classified")
    return triage


def resolve(file: str) -> Path:
    if file.startswith("fixture/"):
        return ROOT / file
    return DJANGO / file


def stage_apply(sites: list[dict]) -> dict:
    applied, failed = [], []
    # Apply bottom-up per file so line numbers stay valid.
    for s in sorted(sites, key=lambda x: (x["file"], -x["line"])):
        path = resolve(s["file"])
        lines = path.read_text().splitlines(keepends=True)
        idx = s["line"] - 1
        if 0 <= idx < len(lines) and s["old_text"] in lines[idx]:
            lines[idx] = lines[idx].replace(s["old_text"], s["new_text"], 1)
            path.write_text("".join(lines))
            applied.append(s)
        else:
            # Fallback: unique occurrence in file.
            text = path.read_text()
            if text.count(s["old_text"]) == 1:
                path.write_text(text.replace(s["old_text"], s["new_text"], 1))
                applied.append({**s, "via": "unique-fallback"})
            else:
                failed.append(s)
    # Test harness: deterministic rename, oracle only (disclosed).
    test_files = 0
    for f in (DJANGO / "tests").rglob("*.py"):
        text = f.read_text(errors="replace")
        # Word-boundary rename, but never the module path django.utils.deconstruct.
        new = re.sub(r"(?<!utils\.)\bdeconstruct\b", NEW, text)
        if new != text:
            f.write_text(new)
            test_files += 1
    result = {"applied": len(applied), "failed": failed,
              "test_harness_files_renamed": test_files}
    (ROOT / "work" / "apply_result.json").write_text(json.dumps(result, indent=1))
    print(f"apply: {len(applied)} applied, {len(failed)} failed, "
          f"{test_files} test files renamed")
    return result


def stage_test() -> dict:
    env = {**os.environ, "PYTHONPATH": str(DJANGO)}
    py = str(ROOT / ".venv" / "bin" / "python")
    modules = ["field_deconstruction", "migrations", "constraints",
               "model_indexes", "expressions", "file_storage",
               "utils_tests.test_deconstruct", "model_fields"]
    t0 = time.time()
    proc = subprocess.run(
        [py, "runtests.py", *modules, "--parallel", "1", "-v", "1"],
        cwd=DJANGO / "tests", env=env, capture_output=True, text=True,
    )
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-6:]
    shadow = subprocess.run(
        [py, "-m", "unittest", "tests.test_shadow", "-v"],
        cwd=ROOT, capture_output=True, text=True,
    )
    result = {
        "django_modules": modules,
        "django_exit": proc.returncode,
        "django_tail": tail,
        "shadow_exit": shadow.returncode,
        "shadow_tail": (shadow.stdout + shadow.stderr).strip().splitlines()[-4:],
    }
    (ROOT / "work" / "test_result.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))
    return result


if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else "all"
    if stage in ("baseline", "all"):
        print(json.dumps(grep_baseline(), indent=1))
    if stage in ("savant", "all"):
        stage_savant()
    if stage in ("snap", "all"):
        data = json.loads((ROOT / "work" / "savant_sites.json").read_text())
        stage_snap(data["sites"])
    if stage in ("apply", "all"):
        data = json.loads((ROOT / "work" / "savant_sites.json").read_text())
        stage_apply(data["sites"])
    if stage in ("test", "all"):
        stage_test()
