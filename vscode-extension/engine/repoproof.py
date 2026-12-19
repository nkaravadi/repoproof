#!/usr/bin/env python3
"""RepoProof CLI — included-files migration with auditable evidence.

Given a local git repo and a rename spec (old symbol -> new symbol), this:
  1. counts the naive grep baseline (`.old(` call sites),
  2. plans execution deterministically (A single-pass / B closure+
     negative-space / C partitioned closure / D full-corpus partitioned /
     E blocked; docs/execution-strategy.md) and sends the declared
     corpus or closure (line-numbered; see evidence manifest) to SubQ
     Savant — whole corpus in one enumeration request only in mode A,
     across shards in C/D, closure plus tripwire-scanned negative
     space in B/C —
     asking for every site that must change: definitions, overrides,
     calls, string dispatch, attribute injection, config strings, mock
     specs, constructed names, docs. Critique rounds are further passes,
  3. verifies every cited `old_text` as an exact substring of the cited
     line (unverified sites are dropped and reported, never applied),
  4. either writes a reviewable plan only (`--plan-only --plan <path>`:
     NO repo code writes, branch, worktree, or commit; then
     `apply-plan` applies only user-approved site ids and
     `finalize-plan --commit` commits as a separate approval), or, in
     the direct CLI path, applies verified edits deterministically
     on a new git branch,
  5. on an applying path, runs your test command (the oracle),
  6. writes an evidence JSON + PR description, and — only with
     --create-pr and a GITHUB_TOKEN — pushes the branch and opens the PR.

`--dry-run` is a true no-repository-write alias for `--plan-only`
(it requires `--plan <path>` and refuses `--create-pr`): no repo code
writes, branch, backup, worktree, commit, or push; only the plan and
the caller-specified evidence/PR-body files are written. Without
`--plan-only`/`--dry-run`/`--verify-only`, direct CLI `migrate` for an
apply-capable preset is the applying path (audit presets stay
verify-only): if the gates pass it applies verified edits on a new
local branch (or worktree; in place if not a git repo) and may commit
them locally, with no per-site approval step; it pushes/opens a PR
only with `--create-pr`. The VS Code flow never uses that direct path.

BYOK: your SubQ key comes from the SUBQ_API_KEY environment variable only.
It is never logged, stored, or written to evidence output.
Dev fallback: SUBQ_VIA_CONNECTOR=1 (author's credential helper; not needed
for normal use).

Examples:
  export SUBQ_API_KEY=...
  python3 repoproof.py migrate --repo ~/code/myrepo \
      --old deconstruct --new serialize_for_migration \
      --test-cmd "python -m pytest -q" --dry-run --plan /tmp/plan.json

  # presets: deprecation-sweep, security-sweep (audit), library-swap,
  # dead-code-flag-cleanup (audit), config-cleanup, sync-async-audit,
  # type-strictness-audit, license-sweep (audit), api-signature,
  # module-move — see PRESETS in this file / extension README catalog.
  python3 repoproof.py migrate --repo ~/code/myrepo \
      --preset security-sweep --goal "every raw-SQL sink" --verify-only

  # reuse a previous site list (no Savant pass), e.g. the Django proof:
  python3 repoproof.py migrate --repo work/django-pristine \
      --old deconstruct --new serialize_for_migration \
      --from-sites results.json --verify-only --include "*.py" --no-critique
"""
from __future__ import annotations

import argparse
import copy
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timezone
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from subq_client import SubQError, savant_chat, snap_decide  # noqa: E402
import search_floor  # noqa: E402

# SubQ published pricing (2026-12): input $0.10/1M, output $0.50/1M.
PRICE_IN_PER_M = 0.10
PRICE_OUT_PER_M = 0.50

SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules",
             ".tox", ".mypy_cache", "dist", "build", ".eggs", "vendor",
             "vendored", "third_party", ".next", "coverage", "htmlcov"}
# Kept for callers that explicitly ask for the historical Python-only
# corpus. New runs use select_corpus()'s safe included files instead.
DEFAULT_GLOBS = ["*.py"]
DEFAULT_CORPUS_EXTENSIONS = {
    ".py", ".pyi", ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg",
    ".conf", ".xml", ".html", ".htm", ".jinja", ".jinja2", ".j2",
    ".sql", ".sh", ".bash", ".zsh", ".md", ".rst", ".txt"}
DEFAULT_CORPUS_NAMES = {"Dockerfile", "Makefile", "Procfile", "MANIFEST.in"}
LOCKFILES = {"poetry.lock", "uv.lock", "Pipfile.lock", "package-lock.json",
             "yarn.lock", "pnpm-lock.yaml", "Cargo.lock", "Gemfile.lock",
             "composer.lock"}
SECRET_NAMES = {".npmrc", ".pypirc", ".netrc", "credentials",
                "credentials.json", "id_rsa", "id_dsa", "id_ecdsa",
                "id_ed25519"}
SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore"}
MAX_CORPUS_FILE_BYTES = 512 * 1024
# Savant's context is 4M tokens. The corpus ceiling is deliberately
# lower: instructions, the change spec, line numbers already in the
# estimate, and the model's output all need room. A user may lower the
# ceiling, but raising --max-corpus-tokens cannot raise this hard cap.
SAVANT_CONTEXT_TOKENS = 4_000_000
DEFAULT_MAX_CORPUS_TOKENS = 3_500_000
KNOWN_SITE_KINDS = {
    "definition", "override", "call", "super_call",
    "attribute_assignment", "string_dispatch", "config_string",
    "mock_spec", "constructed_string", "bound_alias", "partial", "doc",
    "signature"}


def run(cmd, cwd=None, check=False, env=None, shell=False):
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                          env=env, shell=shell)
    if check and proc.returncode != 0:
        label = cmd if isinstance(cmd, str) else " ".join(map(str, cmd))
        raise RuntimeError(f"{label} failed: "
                           f"{proc.stderr.strip()[:500]}")
    return proc


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def new_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"rp-{stamp}-{uuid.uuid4().hex[:12]}"


def posix_rel(value) -> str:
    """Repo-relative path in POSIX form, on every OS. Model/fixture
    output and Windows paths may carry backslashes; corpus, plan, and
    evidence paths never do."""
    return str(value).replace("\\", "/")


# ---------------------------------------------------------------- corpus

def repo_files(repo: Path, globs: list[str]) -> list[Path]:
    out = []
    for dirpath, dirnames, filenames in os.walk(repo, followlinks=True):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            p = Path(dirpath) / name
            if any(fnmatch.fnmatch(name, g) for g in globs):
                out.append(p)
    return sorted(out)


def _matches_patterns(rel_repo: str, rel_root: str, name: str,
                      patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(x, pat)
               for pat in patterns for x in (rel_repo, rel_root, name))


def _secret_file(path: Path) -> bool:
    name = path.name.lower()
    return (name == ".env" or name.startswith(".env.")
            or name in SECRET_NAMES or path.suffix.lower() in SECRET_SUFFIXES
            or "credential" in name or "secret" in name
            or name.startswith(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")))


def select_corpus(repo: Path, corpus_root: Path,
                  include: list[str] | None = None,
                  exclude: list[str] | None = None,
                  max_tokens: int = DEFAULT_MAX_CORPUS_TOKENS,
                  refuse_oversized: bool = True
                  ) -> tuple[list[Path], dict]:
    """Select and describe the exact corpus sent to Savant.

    Defaults are tracked, safe text files relevant to a Python project
    (a walk is used outside git). Explicit --include patterns replace
    the default extension set, but never override safety exclusions.
    Single-pass selection refuses oversized corpora and never truncates.
    ``refuse_oversized=False`` lets deterministic execution planning
    choose closure/partitioned/blocked modes; preflight sends nothing.
    """
    repo, corpus_root = repo.resolve(), corpus_root.resolve()
    if not corpus_root.is_dir() or not corpus_root.is_relative_to(repo):
        raise ValueError(f"corpus root is not a directory inside repo: {corpus_root}")
    include, exclude = list(include or []), list(exclude or [])
    requested_max_tokens = max_tokens
    max_tokens = min(max_tokens, DEFAULT_MAX_CORPUS_TOKENS)
    candidates: list[Path] = []
    source = "walk"
    if not include:
        proc = run(["git", "-C", str(repo), "ls-files", "-z", "--cached"])
        if proc.returncode == 0:
            source = "git-tracked"
            candidates = [repo / x for x in proc.stdout.split("\0") if x]
    if source == "walk":
        for dirpath, dirnames, filenames in os.walk(corpus_root, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            candidates += [Path(dirpath) / n for n in filenames]
    files, included, exclusions = [], [], []
    for path in sorted(set(candidates)):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            rel_repo = path.resolve().relative_to(repo).as_posix()
            rel_root = path.resolve().relative_to(corpus_root).as_posix()
        except ValueError:
            continue
        reason = None
        parts = set(Path(rel_repo).parts[:-1])
        if parts & SKIP_DIRS:
            reason = "build/vendor directory"
        elif exclude and _matches_patterns(rel_repo, rel_root, path.name, exclude):
            reason = "user --exclude"
        elif _secret_file(path):
            reason = "secret/credential file"
        elif path.name in LOCKFILES:
            reason = "lockfile"
        elif ".min." in path.name.lower():
            reason = "minified file"
        elif include and not _matches_patterns(rel_repo, rel_root, path.name, include):
            reason = "outside --include patterns"
        elif not include and path.suffix.lower() not in DEFAULT_CORPUS_EXTENSIONS \
                and path.name not in DEFAULT_CORPUS_NAMES:
            reason = "unsupported default file type"
        data = b""
        if reason is None:
            data = path.read_bytes()
            if len(data) > MAX_CORPUS_FILE_BYTES:
                reason = f"oversized file (>{MAX_CORPUS_FILE_BYTES} bytes)"
            elif b"\0" in data:
                reason = "binary file"
            else:
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    reason = "binary/non-UTF-8 file"
        if reason:
            exclusions.append({"path": rel_repo, "reason": reason})
            continue
        files.append(path)
        included.append({
            "path": rel_repo, "bytes": len(data),
            "lines": len(text.splitlines()),
            "sha256": hashlib.sha256(data).hexdigest()})
    total_bytes = sum(x["bytes"] for x in included)
    total_lines = sum(x["lines"] for x in included)
    # Line numbers + file headers included; deliberately labelled estimate.
    estimated = (total_bytes + total_lines * 7 + len(files) * 48 + 3) // 4
    digest = hashlib.sha256()
    for x in included:
        digest.update(f"{x['path']}\0{x['sha256']}\n".encode())
    manifest = {
        "scope": ("explicit --include corpus" if include else
                  f"{source} safe Python-project text corpus"),
        "source": source,
        "root": corpus_root.relative_to(repo).as_posix() or ".",
        "include_patterns": include,
        "exclude_patterns": exclude,
        "default_extensions": sorted(DEFAULT_CORPUS_EXTENSIONS) if not include else [],
        "file_count": len(files), "total_bytes": total_bytes,
        "total_lines": total_lines, "estimated_tokens": estimated,
        "max_corpus_tokens": max_tokens,
        "requested_max_corpus_tokens": requested_max_tokens,
        "savant_context_tokens": SAVANT_CONTEXT_TOKENS,
        "sha256": digest.hexdigest(),
        "files": included, "exclusions": exclusions,
        "exclusion_counts": dict(Counter(x["reason"] for x in exclusions)),
    }
    if estimated > max_tokens and refuse_oversized:
        raise ValueError(oversized_corpus_message(manifest))
    return files, manifest


def oversized_corpus_message(corpus: dict) -> str:
    """One plain-language refusal used by CLI, preflight, and plugin."""
    return (
        f"RepoProof stopped before any model call: the set of files you include is "
        f"~{corpus['estimated_tokens']:,} estimated tokens, above the "
        f"{corpus['max_corpus_tokens']:,}-token size limit "
        f"(Savant context: {SAVANT_CONTEXT_TOKENS:,} tokens; the rest is "
        "reserved for instructions, the change spec, and output). "
        "Nothing was cut off. Use --execution-mode auto to split a large job "
        "into parts, or narrow the "
        "files included to the package/service that owns the change with "
        "--path-prefix, --include, and/or --exclude (in VS Code: "
        "repoproof.include / repoproof.exclude), then run the size check again. "
        "The result then covers those files only, and the record "
        "records every included file and exclusion reason.")


def corpus_preflight(corpus: dict) -> dict:
    """Local, no-key size report. Sends no source anywhere."""
    by_dir: dict[str, dict] = {}
    for x in corpus["files"]:
        top = x["path"].split("/", 1)[0] if "/" in x["path"] else "."
        d = by_dir.setdefault(top, {"path": top, "files": 0, "bytes": 0,
                                    "lines": 0})
        d["files"] += 1; d["bytes"] += x["bytes"]; d["lines"] += x["lines"]
    largest = sorted(by_dir.values(), key=lambda d: -d["bytes"])[:8]
    for d in largest:
        d["estimated_tokens"] = (d["bytes"] + d["lines"] * 7
                                 + d["files"] * 48 + 3) // 4
    fits = corpus["estimated_tokens"] <= corpus["max_corpus_tokens"]
    return {
        "fits": fits,
        "estimated_tokens": corpus["estimated_tokens"],
        "max_corpus_tokens": corpus["max_corpus_tokens"],
        "requested_max_corpus_tokens": corpus["requested_max_corpus_tokens"],
        "savant_context_tokens": SAVANT_CONTEXT_TOKENS,
        "file_count": corpus["file_count"],
        "total_lines": corpus["total_lines"],
        "total_bytes": corpus["total_bytes"],
        "scope": corpus["scope"], "root": corpus["root"],
        "include_patterns": corpus["include_patterns"],
        "exclude_patterns": corpus["exclude_patterns"],
        "exclusion_counts": corpus["exclusion_counts"],
        "excluded_file_count": len(corpus["exclusions"]),
        "largest_top_level": largest,
        "sha256": corpus["sha256"],
        "estimate_note": ("Deterministic local estimate (bytes + line "
                          "numbers + headers, /4), not a tokenizer count; "
                          "the API-reported prompt tokens in evidence are "
                          "the measured number."),
        "message": ("The files you include fit the size limit. The claim "
                    "will cover these files; the record lists "
                    "included files and exclusion reasons."
                    if fits else "Too large for one pass. The local size "
                    "check chooses how to split the work, or stops. "
                    "Nothing is cut off."),
        "how_to_narrow": [
            "CLI: --path-prefix services/billing",
            "CLI: --include 'src/**/*.py' --include 'tests/**/*.py'",
            "CLI: --exclude 'tests/fixtures/*' --exclude 'generated/*'",
            "VS Code: set repoproof.include / repoproof.exclude, then run "
            "RepoProof: Check included-file size again",
            "Split a monorepo by owning package/service and run separate "
            "migrations over the files you include; do not read one run's record "
            "as a whole-monorepo claim.",
        ],
    }


# ------------------------------------------------ execution strategy
# Formal spec: docs/execution-strategy.md. Modes A-E are chosen by a
# deterministic local preflight, never by a model and never silently.
# A single-pass; B closure+negative-space; C partitioned closure;
# D full-corpus partitioned; E blocked/needs decision.
EXECUTION_MODES = {
    "A": "one pass", "B": "affected code + a check of the rest",
    "C": "affected code split into parts",
    "D": "everything split into parts", "E": "stopped"}
GLOBAL_PRESETS = {"security-sweep", "license-sweep", "type-strictness-audit"}
LOCALIZED_PRESETS = {"rename-contract", "api-signature", "config-cleanup",
                     "dead-code-flag-cleanup", "module-move",
                     "sync-async-audit"}
REFLECTION_MARKERS = ("getattr(", "hasattr(", "setattr(", "__getattr__",
                      "importlib", "globals(", "locals(", "eval(", "exec(",
                      "pickle", "marshal", "__reduce__", "entry_points")


def _file_tokens(x: dict) -> int:
    return (x["bytes"] + x["lines"] * 7 + 48 + 3) // 4


def _cache_dir(repo: Path, explicit=None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    if os.environ.get("REPOPROOF_CACHE_DIR"):
        return Path(os.environ["REPOPROOF_CACHE_DIR"]).expanduser()
    key = hashlib.sha256(str(repo.resolve()).encode()).hexdigest()[:16]
    return Path.home() / ".cache" / "repoproof" / key


def build_atlas(repo: Path, corpus: dict, cache_dir=None) -> dict:
    """Deterministic Python AST atlas, cached by corpus hash.

    Non-Python and unparseable files are recorded, not guessed about;
    they lower atlas confidence and can force full partitioning.
    """
    import ast as _ast
    cdir = _cache_dir(repo, cache_dir)
    cache = cdir / f"atlas-{corpus['sha256'][:24]}.json"
    if cache.exists():
        try:
            data = json.loads(cache.read_text())
            if data.get("corpus_sha256") == corpus["sha256"]:
                data["cache"] = "hit"; return data
        except (OSError, ValueError):
            pass
    files = {}
    for x in corpus["files"]:
        path, rec = x["path"], {"imports": [], "classes": [], "functions": [],
                                "exports": [], "parse": "not-python"}
        if path.endswith((".py", ".pyi")):
            try:
                tree = _ast.parse((repo / path).read_text(errors="replace"))
                rec["parse"] = "ok"
            except (SyntaxError, ValueError) as e:
                rec["parse"] = f"failed: {type(e).__name__}"; tree = None
            if tree is not None:
                for node in _ast.walk(tree):
                    if isinstance(node, _ast.Import):
                        rec["imports"] += [a.name for a in node.names]
                    elif isinstance(node, _ast.ImportFrom):
                        rec["imports"].append(node.module or "")
                    elif isinstance(node, _ast.ClassDef):
                        rec["classes"].append({
                            "name": node.name, "line": node.lineno,
                            "bases": [_ast.unparse(b) for b in node.bases],
                            "methods": [
                                {"name": n.name, "line": n.lineno,
                                 "signature": f"{n.name}({_ast.unparse(n.args)})"}
                                for n in node.body
                                if isinstance(n, (_ast.FunctionDef,
                                                  _ast.AsyncFunctionDef))]})
                    elif isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                        rec["functions"].append(
                            {"name": node.name, "line": node.lineno,
                             "signature": f"{node.name}({_ast.unparse(node.args)})"})
                    elif isinstance(node, _ast.Assign) and any(
                            isinstance(t, _ast.Name) and t.id == "__all__"
                            for t in node.targets):
                        try:
                            rec["exports"] = list(_ast.literal_eval(node.value))
                        except (ValueError, SyntaxError):
                            pass
        files[path] = rec
    py = [r for r in files.values() if r["parse"] != "not-python"]
    ok = sum(r["parse"] == "ok" for r in py)
    atlas = {"schema": 1, "corpus_sha256": corpus["sha256"], "files": files,
             "python_files": len(py), "parsed_files": ok,
             "parse_failures": sorted(p for p, r in files.items()
                                      if r["parse"].startswith("failed")),
             "non_python_files": len(files) - len(py), "cache": "miss"}
    atlas["confidence"] = ("high" if files and len(py) / len(files) >= 0.9
                           and (not py or ok / len(py) >= 0.98) else "low")
    try:
        cdir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(atlas))
    except OSError:
        atlas["cache"] = "unwritable"
    return atlas


def tripwire_scan(repo: Path, corpus: dict, terms: list[str]) -> dict:
    """Exhaustive deterministic scan of every declared file.

    This is NOT semantic reading. Any hit expands the closure that
    Savant does read in full; files with no hit are the negative space.
    """
    terms = sorted({t.split(".")[-1] for t in terms if t})
    texts = {x["path"]: (repo / x["path"]).read_text(errors="replace")
             for x in corpus["files"]}
    components = set()
    for t in terms:
        components |= {c for c in re.split(r"_|(?<=[a-z])(?=[A-Z])", t)
                       if len(c) >= 4}
    rare = {c for c in components
            if sum(c.lower() in v.lower() for v in texts.values())
            <= max(2, len(texts) * 0.15)}
    hits = {}
    for path, text in texts.items():
        low, kinds = text.lower(), set()
        for t in terms:
            if re.search(r"\b" + re.escape(t) + r"\b", text):
                kinds.add("exact-identifier-or-string")
            elif t.lower() in low:
                kinds.add("case-insensitive")
        if any(re.search(r"\b" + re.escape(c) + r"\b", text, re.I)
               for c in rare if c not in terms):
            kinds.add("rare-component")
        literals = re.findall(r"""['"]([^'"\n]{4,80})['"]""", text)
        if any(lit in t or t.startswith(lit) or t.endswith(lit)
               for lit in literals for t in terms if lit != t):
            kinds.add("quoted-fragment-or-generated-name")
        if kinds and any(m in text for m in REFLECTION_MARKERS):
            kinds.add("reflection-or-serialization-cooccurrence")
        if kinds and not path.endswith((".py", ".pyi")):
            kinds.add("config-or-non-python")
        if kinds:
            hits[path] = sorted(kinds)
    return {"terms": terms, "rare_components": sorted(rare), "hits": hits,
            "scanned_files": len(texts),
            "note": "deterministic tripwire scan, not semantic reading"}


def impact_closure(corpus: dict, atlas: dict, tripwires: dict) -> dict:
    """Tripwire hits plus target-class inheritance/package fixpoint.

    Inheritance is seeded only by classes that define a target term,
    not by every class in a hit file (that would swallow a framework).
    Name-based AST edges are deliberately over-inclusive on ambiguity.
    """
    closure, reasons = set(tripwires["hits"]), {}
    for p in closure:
        reasons[p] = ["tripwire:" + ",".join(tripwires["hits"][p])]
    paths = {x["path"] for x in corpus["files"]}
    terms = set(tripwires["terms"])
    relevant = {c["name"] for rec in atlas["files"].values()
                for c in rec.get("classes", [])
                if any(m["name"] in terms for m in c["methods"])}
    for _ in range(20):
        before, before_classes = set(closure), set(relevant)
        for p in paths:
            for c in atlas["files"].get(p, {}).get("classes", []):
                bases = {b.split(".")[-1] for b in c["bases"]}
                if c["name"] in relevant:
                    relevant |= bases
                    if p not in closure:
                        closure.add(p); reasons.setdefault(p, []).append("target-class-or-base")
                elif bases & relevant:
                    relevant.add(c["name"])
                    if p not in closure:
                        closure.add(p); reasons.setdefault(p, []).append("subclass-of-target-class")
        for p in list(closure):
            parts = p.split("/")[:-1]
            for i in range(1, len(parts) + 1):
                init = "/".join(parts[:i]) + "/__init__.py"
                if init in paths and init not in closure:
                    closure.add(init); reasons.setdefault(init, []).append("package-interface")
        if closure == before and relevant == before_classes:
            break
    return {"files": sorted(closure), "reasons": reasons,
            "relevant_classes": sorted(relevant)}

def contract_packet(atlas: dict, terms: list[str], closure: list[str],
                    tripwires: dict, max_chars: int = 48000) -> dict:
    """Shared context-only packet; never primary coverage."""
    terms = {t.split(".")[-1] for t in terms}
    lines, defs = [], []
    for path, rec in sorted(atlas["files"].items()):
        for c in rec.get("classes", []):
            for m in c["methods"]:
                if m["name"] in terms:
                    defs.append(f"{path}:{m['line']} {c['name']}"
                                f"({','.join(c['bases']) or 'object'})."
                                f"{m['signature']}")
        for f in rec.get("functions", []):
            if f["name"] in terms and not any(
                    f"{path}:{f['line']}" in d for d in defs):
                defs.append(f"{path}:{f['line']} {f['signature']}")
    lines += ["TARGET AND SAME-NAME DEFINITIONS (atlas; scope rule decides "
              "which are in scope):"] + (defs or ["(none extracted)"])
    lines.append("INHERITANCE / IMPORTS / EXPORTS IN CLOSURE:")
    for p in closure:
        rec = atlas["files"].get(p, {})
        edges = [f"{c['name']}<-{','.join(c['bases'])}"
                 for c in rec.get("classes", []) if c["bases"]]
        if edges or rec.get("exports"):
            lines.append(f"{p}: " + "; ".join(edges)
                         + (f" exports={rec['exports']}" if rec.get("exports") else ""))
    lines = lines[:250]
    lines.append(f"TRIPWIRES: terms={tripwires['terms']} "
                 f"rare={tripwires['rare_components']} "
                 f"hit_files={len(tripwires['hits'])}")
    text = "\n".join(lines)
    return {"text": text[:max_chars], "chars": min(len(text), max_chars),
            "estimated_tokens": min(len(text), max_chars) // 4,
            "truncated": len(text) > max_chars,
            "definitions": len(defs),
            "limits": ("AST-extracted definitions/inheritance/exports plus "
                       "tripwire summary only; dynamic registration, "
                       "generated code and non-Python semantics may be "
                       "absent. Context-only: packet files are not primary "
                       "coverage and sites may cite primary files only.")}


def partition_files(corpus: dict, paths: list[str], budget: int) -> list[dict]:
    """Directory-aware deterministic bin packing; primary exactly once."""
    meta = {x["path"]: x for x in corpus["files"]}
    groups = {}
    for p in sorted(paths):
        parts = p.split("/")[:-1]
        groups.setdefault("/".join(parts[:3]) or ".", []).append(p)
    units = []
    for name, ps in sorted(groups.items()):
        if sum(_file_tokens(meta[p]) for p in ps) <= budget:
            units.append(ps)
        else:  # split an oversized directory, preserving path order
            cur, size = [], 0
            for p in ps:
                n = _file_tokens(meta[p])
                if cur and size + n > budget:
                    units.append(cur); cur, size = [], 0
                cur.append(p); size += n
            if cur:
                units.append(cur)
    shards = []
    for unit in sorted(units, key=lambda u: (-sum(_file_tokens(meta[p]) for p in u), u[0])):
        n = sum(_file_tokens(meta[p]) for p in unit)
        target = next((s for s in shards if s["estimated_tokens"] + n <= budget), None)
        if target is None:
            target = {"files": [], "estimated_tokens": 0}; shards.append(target)
        target["files"] += unit; target["estimated_tokens"] += n
    for i, s in enumerate(shards, 1):
        s["files"].sort(); s["id"] = f"shard-{i}"
        s["file_hashes"] = {p: meta[p]["sha256"] for p in s["files"]}
        s["oversized_single_file"] = s["estimated_tokens"] > budget
    return shards


def plan_execution(repo: Path, corpus: dict, *, preset_id: str, maps: dict,
                   target: str = "", requested: str = "auto",
                   cache_dir=None) -> dict:
    ceiling = corpus["max_corpus_tokens"]
    # Identity maps are real targets for localized presets:
    # config-cleanup retires a key with --old KEY --new KEY. Dropping
    # o == n here made retirement runs unlocalized even though the key
    # was named explicitly. Identity tokens from goal-only global /
    # free-text runs still do not localize (they are not a named key).
    terms = sorted({*(o for o, n in maps.items()
                      if o and (o != n or preset_id in LOCALIZED_PRESETS)),
                    *([target] if target else [])})
    base = {"ceiling_tokens": ceiling,
            "savant_context_tokens": SAVANT_CONTEXT_TOKENS,
            "declared_files": corpus["file_count"],
            "declared_estimated_tokens": corpus["estimated_tokens"],
            "requested": requested, "terms": terms}
    if requested == "refuse" and corpus["estimated_tokens"] > ceiling:
        return {**base, "mode": "E", "mode_name": EXECUTION_MODES["E"],
                "why": "too large, and stopping was requested"}
    if corpus["estimated_tokens"] <= ceiling and requested in ("auto", "single"):
        return {**base, "mode": "A", "mode_name": EXECUTION_MODES["A"],
                "why": "the files you include fit the size limit",
                "savant_files": [x["path"] for x in corpus["files"]],
                "tripwire_only_files": [], "shards": [],
                "estimate": {
                    "enumeration_prompt_tokens":
                        corpus["estimated_tokens"],
                    "with_one_critique_tokens":
                        corpus["estimated_tokens"] * 2}}
    if requested == "single":
        return {**base, "mode": "E", "mode_name": EXECUTION_MODES["E"],
                "why": "one pass was requested, but the included files are too large"}
    atlas = build_atlas(repo, corpus, cache_dir)
    trip = tripwire_scan(repo, corpus, terms) if terms else {
        "terms": [], "rare_components": [], "hits": {},
        "scanned_files": corpus["file_count"],
        "note": "no localized terms"}
    localized = bool(terms) and preset_id not in GLOBAL_PRESETS and (
        preset_id in LOCALIZED_PRESETS or bool(maps) or bool(target))
    closure = impact_closure(corpus, atlas, trip) if localized else {
        "files": [], "reasons": {}}
    meta = {x["path"]: x for x in corpus["files"]}
    closure_tokens = sum(_file_tokens(meta[p]) for p in closure["files"])
    packet = contract_packet(atlas, terms, closure["files"], trip)
    shard_budget = max(10000, ceiling - packet["estimated_tokens"] - 4000)
    force_full = requested == "full-partitioned"
    if (not localized or atlas["confidence"] != "high" or force_full
            or not closure["files"]):
        paths, mode = [x["path"] for x in corpus["files"]], "D"
        why = ("splitting everything was requested" if force_full else
               "a wide change, or the affected code could not be "
               "narrowed down safely, so every included file is covered")
    elif closure_tokens <= ceiling and requested != "partitioned-closure":
        paths, mode, why = closure["files"], "B", (
            "a local change; the affected code fits, and a scan of the "
            "other included files found no warning signs left out")
    else:
        paths, mode, why = closure["files"], "C", (
            "the affected code is too large for one pass, or splitting it was requested")
    shards = partition_files(corpus, paths, shard_budget) if mode in "CD" else []
    if any(s["oversized_single_file"] and len(s["files"]) == 1
           and s["estimated_tokens"] > ceiling for s in shards):
        mode, why = "E", "one file is larger than the size limit"
    savant = sorted(paths)
    passes = len(shards) or 1
    est_prompt = (sum(_file_tokens(meta[p]) for p in savant)
                  + passes * packet["estimated_tokens"])
    return {**base, "mode": mode, "mode_name": EXECUTION_MODES[mode],
            "why": why, "atlas": {k: atlas[k] for k in
            ("schema", "python_files", "parsed_files", "parse_failures",
             "non_python_files", "confidence", "cache")},
            "tripwires": trip, "closure": closure,
            "closure_estimated_tokens": closure_tokens,
            "contract_packet": packet, "shard_budget_tokens": shard_budget,
            "shards": shards, "savant_files": savant,
            "tripwire_only_files": sorted(set(meta) - set(savant)),
            "estimate": {"enumeration_prompt_tokens": est_prompt,
                         "with_one_critique_tokens": est_prompt * 2,
                         "estimated_cost_usd_one_critique":
                         round(est_prompt * 2 * PRICE_IN_PER_M / 1e6, 4)},
            "claim": {
                "B": "Savant read the affected code; every other included "
                     "file was scanned for warning signs, not read for "
                     "meaning.",
                "C": "The affected code was covered across several parts, "
                     "not in one context; the rest was scanned for "
                     "warning signs, not read for meaning.",
                "D": "Every included file was covered across several "
                     "parts, not in one context.",
                "E": "Stopped before any model call."}.get(mode, "")}


def _add_usage(total: dict, usage: dict) -> None:
    usage = usage or {}
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        if usage.get(k):
            total[k] = total.get(k, 0) + usage[k]
    # Per-call finish reasons survive aggregation in call order (one
    # call carries "finish_reason", an aggregate "finish_reasons";
    # None means the API supplied none). Raw per-round usage keeps the
    # singular form, so evidence shows which pass ended how.
    def reasons(d):
        if d.get("finish_reasons") is not None:
            return list(d["finish_reasons"])
        return [d["finish_reason"]] if "finish_reason" in d else []
    if reasons(total) or reasons(usage) or "finish_reason" in usage:
        total["finish_reasons"] = reasons(total) + reasons(usage)
        total.pop("finish_reason", None)


def global_critique(plan: dict, sites: list, excluded: list, spec: str) -> dict:
    """Cross-shard consistency only; it did not re-read the corpus."""
    prompt = (
        "You are RepoProof's cross-shard reconciler. You did NOT re-read "
        "the corpus, so do not claim missed sites from unseen code. Check "
        "only inconsistencies visible in the spec, contract packet, shard "
        "manifest and findings: conflicting edits, scope violations, "
        "same-name traps handled inconsistently, definitions in the packet "
        "with no site or exclusion. Return ONLY JSON "
        '{"verdict":"pass"|"fail","issues":[["type","file",123,"detail"]],'
        '"summary":"..."}. Pass only if issues is empty.\nSPEC:\n' + spec
        + "\nPACKET:\n" + plan["contract_packet"]["text"]
        + "\nSHARDS:\n" + json.dumps(
            [{k: s[k] for k in ("id", "files", "estimated_tokens")}
             for s in plan["shards"]])
        + "\nSITES:\n" + json.dumps(sites)
        + "\nEXCLUDED:\n" + json.dumps(excluded))
    for attempt in range(1, 4):
        try:
            content, usage = savant_chat(prompt, max_tokens=48000); break
        except SubQError as e:
            if attempt == 3 or "no content" not in str(e).lower(): raise
            time.sleep(20 * attempt)
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
    data = json.loads(text)
    issues = [{"type": i[0], "file": i[1], "line": i[2], "detail": i[3]}
              if isinstance(i, list) and len(i) >= 4
              else {"type": "issue", "detail": str(i)}
              for i in data.get("issues", [])]
    return {"verdict": "pass" if not issues else "fail", "issues": issues,
            "summary": data.get("summary", ""), "usage": usage,
            "scope": "findings+packet+manifest; corpus not re-read"}


# ------------------------------------------------------- search floor wiring

def _site_from_row(x):
    """[file,line,kind,old,new] plus optional 6th ledger id / id list."""
    if isinstance(x, list) and len(x) in (5, 6):
        site = {"file": x[0], "line": x[1], "kind": x[2],
                "old_text": x[3], "new_text": x[4]}
        if len(x) == 6 and x[5]:
            site["ledger_ids" if isinstance(x[5], list)
                 else "ledger_id"] = x[5]
        return site
    return x


def _floor_applied(maps):
    return any(o and o != n for o, n in (maps or {}).items())


def _floor_state(repo, files, maps, sites, excluded, *, scope, source,
                 classifications=None, anomalies=None, history_policy="ask"):
    """Deterministic floor check of a site list nobody adjudicated here
    (reused --from-sites list, or a pass that returned no ledger state)."""
    if not _floor_applied(maps):
        return search_floor.ledger_state(
            [], sites, {}, scope=scope, source=source, applied=False,
            not_applied_reason="no rename terms (goal-only or identity "
            "map), so no candidate ledger exists; residual/critique "
            "checks still apply", history_policy=history_policy)
    ledger = search_floor.build_ledger(repo, files, maps)
    if classifications is None:
        classifications = search_floor.classifications_from_sites(
            ledger, sites, excluded)
    return search_floor.ledger_state(
        ledger, sites, classifications, scope=scope, source=source,
        anomalies=anomalies, history_policy=history_policy)


def _regate_ledger(state, sites):
    """Refusal recomputed against verified sites, path repairs merged."""
    repairs = list(state.get("path_repairs") or [])
    for site in sites or []:
        if isinstance(site, dict) and site.get("path_repair"):
            row = {**site["path_repair"], "line": site.get("line")}
            if row not in repairs:
                repairs.append(row)
    return search_floor.ledger_state(
        state.get("ledger") or [], sites,
        state.get("classifications") or {}, scope=state.get("scope"),
        source=state.get("source"), applied=state.get("applied", True),
        rounds=state.get("rounds") or (),
        anomalies=state.get("anomalies"), path_repairs=repairs,
        not_applied_reason=state.get("not_applied_reason"),
        id_history=state.get("id_history"),
        history_policy=state.get("docs_history_policy") or "ask",
        docs_history_guard=state.get("docs_history_guard") or ())


def _ensure_ledger(state, repo, files, maps, sites, excluded, *, scope,
                   source="model", history_policy="ask"):
    if state and "applied" in state:
        return _regate_ledger(state, sites)
    return _floor_state(repo, files, maps, sites, excluded, scope=scope,
                        source=source, history_policy=history_policy)


def _ledger_failures(refused):
    return [{"reason": r, "type": "ledger_refused"} for r in refused or []]


def _from_sites_state(repo, files, maps, sites, excluded, raw, *, scope,
                      history_policy="ask"):
    """Check a reused list; prior classifications count only when the
    ledger hash they were made against still matches this corpus."""
    classifications, anomalies = None, None
    if isinstance(raw, dict) and _floor_applied(maps):
        ledger = search_floor.build_ledger(repo, files, maps)
        prior = raw.get("search_floor") or {}
        current = search_floor.receipt(search_floor.ledger_state(
            ledger, [], {}, scope=scope, source="from-sites"))
        if (prior.get("classifications")
                and prior.get("ledger_sha256") == current["ledger_sha256"]):
            rows = [[k, v.get("verdict"), v.get("reason", "")]
                    for k, v in prior["classifications"].items()
                    if isinstance(v, dict)]
            classifications, anomalies = \
                search_floor.parse_classifications_detailed(rows, ledger)
    return _floor_state(repo, files, maps, sites, excluded, scope=scope,
                        source="from-sites",
                        classifications=classifications, anomalies=anomalies,
                        history_policy=history_policy)


def _aggregate_search_floor(records, mode):
    shards = [r.get("search_floor") or {} for r in records]
    applied = [x for x in shards if x.get("applied")]
    if not applied:
        return {"applied": False, "scope": f"partitioned mode {mode}",
                "not_applied_reason": (shards[0].get("not_applied_reason")
                                       if shards else "no shards"),
                "refused": [r for x in shards for r in x.get("refused") or []],
                "shards": shards}
    def total(section, key):
        return sum((x.get(section) or {}).get(key, 0) for x in applied)
    return {
        "applied": True,
        "scope": (f"mode {mode}, split into parts: one ledger for each part, "
                  "over that part's files"
                  + (" (affected code in parts; scanned files are not on the ledger)"
                     if mode == "C" else "")),
        "counts": {k: total("counts", k) for k in
                   ("exact", "constructed", "substring", "mandatory")},
        "decided": {k: total("decided", k) for k in
                    ("in", "out", "uncertain", "unclassified")},
        "uncovered": [f"{r['id']}:{cid}" for r, x in zip(records, shards)
                      for cid in x.get("uncovered") or []],
        "refused": [x for r in records for x in r.get("ledger_refused") or []],
        "classification_anomalies": {
            k: total("classification_anomalies", k) for k in
            ("duplicate_ids", "duplicate_conflicts", "unknown_ids",
             "empty_out_reasons", "invalid_rows")},
        "docs_history_policy": (applied[0].get("docs_history_policy")
                                if applied else "ask"),
        "docs_history_guard": [x for r in applied
                               for x in r.get("docs_history_guard") or []],
        "substring_rule": search_floor.SUBSTRING_RULE,
        "shards": [{"id": r["id"], **x} for r, x in zip(records, shards)],
    }


def partitioned_pass(repo, plan, maps, *, scope, contract, preset, goal,
                     target, change_spec, max_tokens, rounds, cache_dir=None,
                     token_budget=0, history_policy="ask"):
    """Serial shard enumeration/critique, resume cache, reconciliation."""
    usage, all_sites, all_excluded, records = {}, [], [], []
    t0 = time.time()
    spec_key = hashlib.sha256(json.dumps(
        # v5: per-shard search-floor ledger plus critique-delta
        # recovery (v4), finish-reason refusal, docs/compatibility
        # policy, and the unsolicited-removal guard; older shard
        # caches were decided under other prompts and must not be
        # reused as if these safeguards had run.
        ["shard-cache-v6-docs-history-guard", history_policy, change_spec,
         plan["contract_packet"]["text"], rounds],
        sort_keys=True, default=str).encode()).hexdigest()[:20]
    cdir = _cache_dir(repo, cache_dir) / spec_key
    for shard in plan["shards"]:
        key = hashlib.sha256(json.dumps(
            shard["file_hashes"], sort_keys=True).encode()).hexdigest()[:20]
        cache = cdir / f"{shard['id']}-{key}.json"
        rec = (json.loads(cache.read_text()) if cache.exists() else None)
        if rec is not None and not {"search_floor", "ledger_refused"} <= set(rec):
            rec = None  # no ledger receipt: never trust the shard
        if rec is not None:
            rec["cache"] = "hit"
            # Cached usage stays on the shard record; it is NOT added
            # to this run's usage/cost — the shard was not re-sent.
            print(f"{shard['id']}: reused from cache ({len(shard['files'])} files)",
                  flush=True)
        else:
            files = [repo / p for p in shard["files"]]
            packet = (f"MODE {plan['mode']} {shard['id']} of "
                      f"{len(plan['shards'])}. PRIMARY FILES (cite these "
                      f"only): {', '.join(shard['files'])}\nSHARED CONTRACT "
                      "PACKET (context-only, not coverage):\n"
                      + plan["contract_packet"]["text"])
            print(f"{shard['id']}/{len(plan['shards'])}: "
                  f"{len(files)} files in this part, "
                  f"~{shard['estimated_tokens']:,} tokens", flush=True)
            shard_scope = (f"shard {shard['id']} primary files "
                           f"(mode {plan['mode']})")
            ledger_state = {}
            sites, u, elapsed, excluded = savant_pass(
                repo, files, maps, scope=scope, contract=contract,
                max_tokens=max_tokens, preset=preset, goal=goal,
                target=target, change_spec=change_spec,
                context_packet=packet, ledger_out=ledger_state,
                ledger_scope=shard_scope,
                history_policy=history_policy)
            _add_usage(usage, u); shard_usage = dict(u)
            critiques, enumeration_passes = [], 1
            convergence, recovery_passes, stop_reason = [], 0, None
            if rounds:
                # Same critique -> delta recovery loop as single-pass,
                # over this shard's primary files: verified shard sites
                # persist, recovery returns only the delta, and the
                # shard stops clean, no-progress, capped, or in error.
                result = critique_recovery_loop(
                    repo, files, maps, sites, excluded, ledger_state,
                    scope=scope, contract=contract, preset=preset,
                    goal=goal, target=target, max_tokens=max_tokens,
                    change_spec=change_spec, context_packet=packet,
                    corpus_paths=set(shard["files"]), max_rounds=rounds,
                    include_identity=preset == "config-cleanup",
                    audit=PRESETS.get(preset, {}).get("mode") == "audit",
                    ledger_scope=shard_scope, label=shard["id"],
                    token_budget=token_budget,
                    history_policy=history_policy)
                sites, excluded = result["sites"], result["excluded"]
                ledger_state = result["ledger_state"]
                critiques = result["rounds"]
                convergence = result["convergence"]
                recovery_passes = result["recovery_passes"]
                stop_reason = result["stop_reason"]
                _add_usage(usage, result["usage"])
                _add_usage(shard_usage, result["usage"])
            # Final floor gate against verified shard sites, whether or
            # not critique rounds ran: rounds=0 has a gate too.
            verified_shard, _rej = verify_sites(
                repo, sites, set(shard["files"]))
            ledger_state = _ensure_ledger(
                ledger_state, repo, files, maps, verified_shard, excluded,
                scope=shard_scope, history_policy=history_policy)
            rec = {"id": shard["id"], "files": shard["files"],
                   "search_floor": search_floor.receipt(ledger_state,
                                                        verified_shard),
                   "ledger_refused": [f"{shard['id']}: {r}"
                                      for r in ledger_state["refused"]],
                   "file_hashes": shard["file_hashes"],
                   "estimated_tokens": shard["estimated_tokens"],
                   "sites": sites, "excluded": excluded,
                   "critiques": critiques, "cache": "miss",
                   "enumeration_passes": enumeration_passes,
                   "critique_passes": len(critiques),
                   "recovery_passes": recovery_passes,
                   "convergence": convergence, "stop_reason": stop_reason,
                   "usage": shard_usage}
            cdir.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(rec))
        records.append(rec); all_sites += rec["sites"]
        all_excluded += rec["excluded"]
    # Deterministic reconciliation: exact duplicates merge; conflicts block.
    seen, sites, conflicts = {}, [], []
    for s in all_sites:
        if not isinstance(s, dict):
            sites.append(s); continue
        key = (s.get("file"), s.get("line"), s.get("old_text"))
        if key in seen:
            if seen[key].get("new_text") != s.get("new_text"):
                conflicts.append({"type": "cross_shard_conflict",
                                  "file": key[0], "line": key[1],
                                  "detail": "same citation, different edits"})
            continue
        seen[key] = s; sites.append(s)
    issues = list(conflicts)
    for r in records:
        if r["critiques"] and r["critiques"][-1]["verdict"] != "pass":
            issues += [i for i in r["critiques"][-1]["issues"]
                       if i.get("type") != "ledger_refused"]
    ledger_issues = [{"type": "ledger_refused", "file": r["id"],
                      "line": None, "detail": x}
                     for r in records for x in r.get("ledger_refused") or []]
    issues += ledger_issues
    glob = None
    if rounds and not conflicts and not ledger_issues:
        try:
            glob = global_critique(plan, sites, all_excluded,
                                   render_change_spec(change_spec))
            _add_usage(usage, glob.pop("usage"))
            issues += glob["issues"]
        except Exception as e:  # model/JSON failure blocks, never passes
            glob = {"verdict": "error", "issues": [
                        {"type": "critique_error",
                         "detail": f"cross-shard reconciliation failed: {e}"}],
                    "summary": "cross-shard reconciliation error",
                    "scope": "findings+packet+manifest; corpus not re-read"}
            issues += glob["issues"]
    shard_error = any(r["critiques"]
                      and r["critiques"][-1]["verdict"] == "error"
                      for r in records) or (glob or {}).get("verdict") == "error"
    verdict = ("fail" if ledger_issues else "skipped" if not rounds else
               "error" if shard_error else
               "pass" if not issues else "fail")
    critique = {"rounds": [{"round": 1, "verdict": verdict,
                            "issues": issues,
                            "summary": "per-shard critique + cross-shard reconciliation"}],
                "verdict": verdict,
                "unresolved": issues, "shards": records,
                "global_reconciliation": glob, "conflicts": conflicts,
                "ledger_refused": [i["detail"] for i in ledger_issues],
                # Per-shard convergence; cross-shard reconciliation
                # issues get no recovery round (it never re-read the
                # corpus, so no shard owns them) and refuse as-is.
                "convergence": [{"shard": r["id"],
                                  "stop_reason": r.get("stop_reason"),
                                  "rounds": r.get("convergence") or []}
                                 for r in records],
                "claims": _critique_claims(
                    {"applied": _floor_applied(maps)}, partitioned=True),
                "search_floor": _aggregate_search_floor(records,
                                                        plan["mode"])}
    return sites, usage, time.time() - t0, all_excluded, critique


def build_corpus(repo: Path, files: list[Path]) -> str:
    parts = []
    for f in files:
        rel = f.relative_to(repo).as_posix()
        lines = f.read_text(errors="replace").splitlines()
        numbered = "\n".join(f"{i+1}: {ln}" for i, ln in enumerate(lines))
        parts.append(f"\n===== FILE: {rel} =====\n{numbered}")
    return "\n".join(parts)


def grep_baseline(repo: Path, files: list[Path], old: str) -> dict:
    return grep_baseline_multi(repo, files, {old: old})


def grep_baseline_multi(repo: Path, files: list[Path],
                        maps: dict[str, str]) -> dict:
    """Naive baselines a grep-driven codemod would find, per symbol and
    totalled: `.old(` call lines (under-count: misses definitions,
    overrides, string dispatch) and word lines (over-count when the same
    name exists on unrelated hierarchies that must NOT change)."""
    per = {}
    total_call = total_word = 0
    texts = [f.read_text(errors="replace").splitlines() for f in files]
    for old in maps:
        pat = re.compile(r"\." + re.escape(old) + r"\(")
        word = re.compile(r"\b" + re.escape(old) + r"\b")
        call_lines = sum(1 for lines in texts for ln in lines
                         if pat.search(ln))
        word_lines = sum(1 for lines in texts for ln in lines
                         if word.search(ln))
        per[old] = {"naive_call_grep_lines": call_lines,
                    "word_lines": word_lines}
        total_call += call_lines
        total_word += word_lines
    return {"naive_call_grep_lines": total_call, "word_lines": total_word,
            "per_symbol": per}


# Site kinds a `.old(` call-site grep can see. Everything else
# (definitions, overrides, string dispatch, injection, ...) is hidden.
GREP_VISIBLE_KINDS = {"call", "super_call"}


def hidden_from_grep(verified: list[dict]) -> int:
    """Verified sites invisible to call-site grep, counted in SITES.

    Do NOT compute this as len(verified) - naive_call_grep_lines: that
    subtracts grep LINES from sites. The Django proof shows why the units
    matter -- its 62 call-grep lines hold 63 true call/super sites, so
    the hidden count is 155 - 63 = 92, not 155 - 62 = 93.
    """
    return sum(1 for s in verified
               if s.get("kind") not in GREP_VISIBLE_KINDS)


# ------------------------------------------------------------- presets
# Each preset is a refactoring type the whole-repo engine can run.
# mode="apply": verified edits are applied on a branch, tests are oracle.
# mode="audit": verify-only — findings are enumerated + citation-verified,
#               never auto-applied (fixes need human judgment).
# inputs: what the user supplies (CLI flags / VS Code prompts).
PRESETS = {
    "rename-contract": {
        "title": "Rename / API contract migration", "mode": "apply",
        "inputs": ["old", "new", "scope (optional)", "contract (optional)",
                   "test-cmd"],
        "goal": "Rename the symbol(s) everywhere in scope, no alias left.",
        "scope": "everywhere the symbol is the migrated API; same-name "
                 "symbols on unrelated hierarchies must NOT change",
        "contract": "names only; signatures unchanged",
        "instructions": "Enumerate definitions, overrides, calls, super() "
                        "calls, bound aliases, partials, attribute "
                        "injection, string dispatch, config strings, mock "
                        "specs, constructed names, and API doc references.",
    },
    "api-signature": {
        "title": "API signature change", "mode": "apply",
        "inputs": ["target symbol", "goal (new signature)", "test-cmd"],
        "goal": "Change the target API's signature/contract as described; "
                "update every definition, override, and caller.",
        "scope": "every definition, override, caller, callback "
                 "registration, and **kwargs/partial forwarding site of "
                 "the target API; unrelated same-name APIs excluded",
        "contract": "as described in the goal (added/removed/renamed/"
                    "keyword-only parameters, return-shape changes)",
        "instructions": "Pay special attention to duck-typed callers, "
                        "partials, lambdas, registries referencing the "
                        "contract by name, and tests pinning the old shape.",
    },
    "deprecation-sweep": {
        "title": "Deprecation / version-upgrade sweep", "mode": "apply",
        "inputs": ["goal (framework from->to, removed APIs)",
                   "target (optional API)", "test-cmd"],
        "goal": "Replace every use of the deprecated/removed API(s) with "
                "the supported replacement for the target version.",
        "scope": "every use of the deprecated/removed API in the goal, "
                 "including dynamic access (getattr/importlib/string "
                 "names), config, and unexecuted branches; already-"
                 "migrated code excluded",
        "contract": "behavior preserved; only the deprecated surface "
                    "changes to its documented replacement",
        "instructions": "Deprecation warnings only fire on executed "
                        "paths — completeness across unexecuted branches "
                        "is the point. List sites with no mechanical "
                        "replacement under risks, do not invent one.",
    },
    "security-sweep": {
        "title": "Security sweep (audit)", "mode": "audit",
        "inputs": ["goal (dangerous pattern, e.g. raw SQL / pickle / "
                   "shell=True)", "target (optional sink)"],
        "goal": "Enumerate every source/sink of the dangerous pattern "
                "in the goal, including wrappers and aliases that "
                "rename it.",
        "scope": "every occurrence whose data flow reaches the dangerous "
                 "pattern, however indirect; safe parameterized/escaped "
                 "uses listed as excluded with reason",
        "contract": "audit only: new_text equals old_text; do not "
                    "propose fixes as edits",
        "instructions": "Pattern scanners match syntax, not behavior: "
                        "follow aliases, wrappers, and string-built "
                        "calls. Each finding needs an exact citation.",
    },
    "library-swap": {
        "title": "Library swap", "mode": "apply",
        "inputs": ["old library/module", "new library/module",
                   "goal (API mapping notes, optional)", "test-cmd"],
        "goal": "Replace the old library with the new one everywhere: "
                "imports, calls, config, mocks, and docs.",
        "scope": "every import and use of the old library; vendored "
                 "copies and same-name local modules excluded unless "
                 "they wrap the old library",
        "contract": "behavior preserved; map each old API to its new-"
                    "library equivalent, flag unmappable uses as risks",
        "instructions": "Include dynamic imports, string references in "
                        "config/settings, mock patch targets naming the "
                        "old library, and dependency manifests if in "
                        "the corpus.",
    },
    "dead-code-flag-cleanup": {
        "title": "Dead-code / feature-flag cleanup (audit)",
        "mode": "audit",
        "inputs": ["target symbol or flag", "goal (optional context)"],
        "goal": "Prove whether the target is truly dead: enumerate "
                "every reference that keeps it alive, or certify the "
                "empty set.",
        "scope": "every reference: calls, string dispatch, plugin/"
                 "config registries, hasattr gates, mock specs, docs; "
                 "the definition itself listed separately",
        "contract": "audit only: new_text equals old_text; deletion is "
                    "a human decision after the certificate",
        "instructions": "An empty sites list is a valid, valuable "
                        "result — but only if the whole corpus was "
                        "actually checked. Do not pad with prose matches.",
    },
    "config-cleanup": {
        "title": "Config / feature-flag cleanup", "mode": "apply",
        "inputs": ["old key/flag", "new key (or goal: retire it)",
                   "test-cmd"],
        "goal": "Retire or rename the config key/flag everywhere: code "
                "branches, defaults, settings files, string lookups, "
                "and tests pinned to the old behavior.",
        "scope": "every read/write of the key, including constructed "
                 "keys and config registries; unrelated keys with "
                 "similar names excluded",
        "contract": "the surviving behavior is the one described in "
                    "the goal; dead branches removed, not just renamed",
        "instructions": "One surviving branch resurrects dead behavior "
                        "per-deployment — enumerate defaults and "
                        "fallback paths too.",
    },
    "sync-async-audit": {
        "title": "Sync -> async audit", "mode": "audit",
        "inputs": ["target function/module (optional)",
                   "goal (what should become async)"],
        "goal": "Enumerate every blocking/sync call site in scope and "
                "every caller that would need to become async if it "
                "changed (the async contagion set).",
        "scope": "the target plus its transitive in-repo callers, "
                 "callbacks, and framework entry points; already-async "
                 "paths listed as excluded",
        "contract": "audit only: new_text equals old_text; conversion "
                    "is applied only after reviewing the contagion set",
        "instructions": "Hidden callers (registries, partials, string "
                        "dispatch) are the trap. Categorize sites by "
                        "how they bind: direct call, callback, override.",
    },
    "type-strictness-audit": {
        "title": "Type-strictness audit", "mode": "audit",
        "inputs": ["goal (e.g. eliminate Any / add annotations to X)",
                   "target module (optional)"],
        "goal": "Enumerate every site violating the type-strictness "
                "goal: untyped definitions, Any/ignore escapes, "
                "unchecked casts in scope.",
        "scope": "the target module/API and its in-repo callers whose "
                 "types depend on it; generated/vendored code excluded",
        "contract": "audit only: new_text equals old_text; annotations "
                    "are written by a human or a follow-up apply run",
        "instructions": "Include type: ignore / cast / Any escapes "
                        "that hide the untyped surface, not just bare "
                        "definitions.",
    },
    "license-sweep": {
        "title": "License / compliance sweep (audit)", "mode": "audit",
        "inputs": ["goal (license/header/dependency to find)",
                   "target (optional)"],
        "goal": "Enumerate every vendored snippet, attribution header, "
                "and license reference matching the goal, including "
                "copied code that no longer resembles its origin.",
        "scope": "whole corpus; files that kept their headers and "
                 "copied code with renamed symbols both count",
        "contract": "audit only: new_text equals old_text; compliance "
                    "review decides remediation",
        "instructions": "Header scanners only see files that kept "
                        "headers — flag suspicious copied blocks with "
                        "exact citations, state uncertainty in risks.",
    },
    "module-move": {
        "title": "Module move / package restructure", "mode": "apply",
        "inputs": ["old module path", "new module path", "test-cmd"],
        "goal": "Move the module/package: update every import, string "
                "reference, config entry, and mock patch target to "
                "the new path.",
        "scope": "every reference to the old module path, including "
                 "dynamic imports and dotted strings in config; "
                 "same-name unrelated modules excluded",
        "contract": "public names unchanged; only the module path "
                    "changes. NOTE: line edits update references — "
                    "the file move itself (git mv) is done by the "
                    "user/CI, not by this tool",
        "instructions": "Mock patch targets and settings strings name "
                        "modules by dotted path and break silently — "
                        "enumerate them explicitly.",
    },
    "free-text": {
        "title": "Describe the change (free text)", "mode": "apply",
        "inputs": ["goal (the change, in plain words)",
                   "target (optional symbol/selection)", "test-cmd"],
        "goal": "Carry out the change described in the goal across "
                "the whole repo, completely.",
        "scope": "everywhere the described change must land for the "
                 "codebase to keep working identically; same-name "
                 "symbols on unrelated hierarchies must NOT change "
                 "unless the goal says so",
        "contract": "exactly the change described in the goal; no "
                    "compatibility alias unless the goal asks for one",
        "instructions": "The goal is free text from the user: infer "
                        "the precise migration, then enumerate "
                        "definitions, overrides, calls, string "
                        "dispatch, config, mocks, and docs. If the "
                        "goal is an audit/certification, return "
                        "findings with new_text equal to old_text.",
    },
}
DEFAULT_PRESET = "rename-contract"
# Rename is the proven preset (Django proofs #1/#2). Deprecation,
# config and security have task-specific worked examples with stated
# limits (docs/claim-evidence-matrix.md), not proof of the current
# preset/gate path in general. Every other preset is experimental.
PROVEN_PRESETS = {"rename-contract"}
WORKED_EXAMPLE_PRESETS = {"deprecation-sweep", "config-cleanup",
                          "security-sweep"}


def preset_status(preset_id: str) -> str:
    if preset_id in PROVEN_PRESETS:
        return "proven"
    if preset_id in WORKED_EXAMPLE_PRESETS:
        return "worked example"
    if preset_id == "free-text":
        return "input method"
    return "experimental"


def preset_spec(preset_id, maps, goal, target):
    """Build the MIGRATION SPEC block for a preset run."""
    preset = PRESETS[preset_id]
    lines = [f"Preset: {preset_id} — {preset['title']} "
             f"({preset['mode']} mode, {preset_status(preset_id)})"]
    if goal:
        lines.append(f"Goal: {goal}")
    elif preset.get("goal"):
        lines.append(f"Goal: {preset['goal']}")
    if target:
        lines.append(f"Target: {target}")
    real_maps = {o: n for o, n in maps.items() if o != n}
    if real_maps:
        lines.append("Symbol map:")
        lines += [f"- `{o}` -> `{n}`" for o, n in real_maps.items()]
    identity = [o for o, n in maps.items() if o and o == n]
    if identity and preset_id == "config-cleanup":
        # --old KEY --new KEY (or --old KEY alone) is retirement, not
        # a rename to itself: the key is the named target.
        lines.append("Config key(s) to RETIRE (old == new on purpose; "
                     "remove/retire the key and its dead branches, do "
                     "not rename it to itself):")
        lines += [f"- `{o}` -> RETIRE" for o in identity]
    elif identity and preset_id in LOCALIZED_PRESETS:
        lines.append("Named target(s): "
                     + ", ".join(f"`{o}`" for o in identity))
    lines.append(f"Preset instructions: {preset['instructions']}")
    if preset["mode"] == "audit":
        lines.append("AUDIT MODE: enumerate findings only. For every "
                     "site, new_text MUST equal old_text exactly. "
                     "Nothing will be applied; the verified site "
                     "list is the deliverable.")
    return "\n".join(lines)


def build_change_spec(*, preset_id, maps, goal="", target="", scope="",
                      contract="", corpus=None, test_cmd=None,
                      static_cmd=None, overrides=None) -> dict:
    """The single explicit spec used by enumeration and critique."""
    preset = PRESETS[preset_id]
    return {
        "request": goal or preset["goal"], "target": target or None,
        "preset": preset_id, "preset_title": preset["title"],
        "mode": preset["mode"], "preset_status": preset_status(preset_id),
        "symbol_map": dict(maps), "scope": scope, "contract": contract,
        "invariants": [
            "preserve behavior except for the specified contract change",
            "do not change same-name symbols outside the scope rule",
            "every edit must cite exact text on its cited line"],
        "exclusions": [scope],
        "corpus": ({k: corpus.get(k) for k in
                    ("scope", "root", "file_count", "total_lines",
                     "estimated_tokens", "sha256", "include_patterns",
                     "exclude_patterns")} if corpus else None),
        "validation": {"compile_changed_python": True,
                       "test_cmd": test_cmd, "static_cmd": static_cmd},
        "overrides": dict(overrides or {}),
    }


def render_change_spec(spec: dict) -> str:
    return (preset_spec(spec["preset"], spec["symbol_map"],
                        spec["request"], spec.get("target") or "")
            + "\nCHANGE SPEC (authoritative JSON):\n"
            + json.dumps(spec, indent=1, sort_keys=True))



# ------------------------------------------------- intent evaluation
# Free-text goal -> preset + scope/contract spec. Snap choice when a key
# is available; deterministic keyword heuristic otherwise (labeled as
# such — never presented as a model decision). The user confirms the
# spec before any whole-repo pass runs (extension QuickPick / CLI tty
# prompt / --yes).
INTENT_KEYWORDS = [
    ("security-sweep", ["raw sql", "sql injection", "pickle", "shell=true",
                        "eval(", "exec(", "unsafe", "security", "sink",
                        "deserial", "md5", "secret"]),
    ("deprecation-sweep", ["deprecat", "removed api", "upgrade",
                           "migrate to django", "migrate to python",
                           "version", "extra()"]),
    ("dead-code-flag-cleanup", ["dead", "unused", "certify",
                                "is it used", "safe to delete"]),
    ("library-swap", ["replace requests", "swap", "httpx", "library",
                      "instead of", "moment", "log4j"]),
    ("config-cleanup", ["feature flag", "flag", "config key",
                        "setting", "retire"]),
    ("sync-async-audit", ["async", "blocking", "sync to"]),
    ("type-strictness-audit", ["type", "any", "annotation", "strict"]),
    ("license-sweep", ["license", "attribution", "vendored", "header"]),
    ("module-move", ["move module", "move package", "restructure",
                     "relocate"]),
    ("api-signature", ["signature", "parameter", "keyword-only",
                       "add timeout", "argument", "return shape"]),
    ("rename-contract", ["rename", "call it", "named"]),
]

def heuristic_intent(goal: str) -> tuple[str, float, str]:
    g = (goal or "").lower()
    best, hits = "free-text", 0
    for preset, words in INTENT_KEYWORDS:
        n = sum(1 for w in words if w in g)
        if n > hits:
            best, hits = preset, n
    if best == "free-text":
        return best, 0.3, "no preset keyword matched; free-text engine"
    return best, min(0.85, 0.45 + 0.2 * hits), f"keyword match x{hits}"

def _snap_choice_probs(answer) -> dict:
    """Robustly extract {option: probability} from a Snap choice answer."""
    if not isinstance(answer, dict):
        return {}
    for key in ("probabilities", "probability", "scores", "distribution"):
        v = answer.get(key)
        if isinstance(v, dict):
            return {k: float(x) for k, x in v.items()
                    if isinstance(x, (int, float))}
    choice = answer.get("choice") or answer.get("answer")
    if isinstance(choice, str):
        return {choice: float(answer.get("confidence", 0.8))}
    return {k: float(v) for k, v in answer.items()
            if isinstance(v, (int, float)) and k in PRESETS}

def classify_intent(goal: str, target: str = "",
                    use_snap: bool = True, snap_fn=None) -> dict:
    """Evaluate user intent: free-text goal -> preset + spec to confirm."""
    preset_id, conf, why = heuristic_intent(goal)
    method, alternatives = "heuristic", []
    if use_snap:
        fn = snap_fn or snap_decide
        criteria = {pid: f"{p['title']} ({p['mode']}): {p['goal']}"
                    for pid, p in PRESETS.items()}
        try:
            answers = fn(
                f"User selected/target: {target or '(none)'}\n"
                f"User request, verbatim: {goal}",
                {"preset": {
                    "type": "choice",
                    "instructions": "Which refactoring preset best "
                                    "matches the user's request? Pick "
                                    "free-text only if none fit.",
                    "criteria": criteria}})
            probs = _snap_choice_probs(answers.get("preset", {}))
            ranked = sorted(((k, v) for k, v in probs.items()
                             if k in PRESETS),
                            key=lambda x: -x[1])
            if ranked:
                preset_id, conf = ranked[0]
                method, why = "snap", "Snap choice over preset catalog"
                alternatives = [{"preset": k, "probability": round(v, 3)}
                                for k, v in ranked[1:4]]
        except Exception as e:  # no key / API down: labeled fallback
            why += f"; Snap unavailable ({str(e)[:80]}), heuristic used"
    preset = PRESETS[preset_id]
    return {"preset": preset_id, "preset_title": preset["title"],
            "mode": preset["mode"], "status": preset_status(preset_id),
            "confidence": round(float(conf), 3),
            "method": method, "rationale": why, "goal": goal,
            "target": target, "scope": preset["scope"],
            "contract": preset["contract"],
            "alternatives": alternatives}


# ---------------------------------------------------------------- savant

PROMPT_TEMPLATE = """You are the migration engine for RepoProof. Below is the ENTIRE declared
repository corpus ({n_files} files, line-numbered).

MIGRATION SPEC (breaking change, no compatibility alias unless the
spec says otherwise):
{spec}

SCOPE RULE (critical): {scope}

CONTRACT CHANGES beyond the names: {contract}

Apply the migration EVERYWHERE in scope it must change for the codebase
to keep working identically, including without exception:
- every definition and every override in subclasses,
- every call site (direct, super(), bound-method alias, partial, lambda),
  updating argument style where the contract changes require it,
- attribute assignments that inject a symbol,
- string references used for dispatch: hasattr/getattr names, config
  values, mock specs, default argument values, callback tables,
- constructed strings that build a name at runtime,
- docstrings/comments that name a symbol as an API (kind="doc"),
- internal references in error messages ONLY where they name the API
  method itself (not English prose).

Do NOT rename out-of-scope symbols (see scope rule), unrelated identifiers
that merely contain an old name as a substring, or English prose.

{docs_policy}

Return ONLY one compact JSON object, no markdown fences. Use arrays
of arrays for "sites", "excluded", and "ledger" (when supplied), with
this shape:
{{"symbol_map":"2-3 sentences",
 "sites":[["path/to/file.py",123,"definition","def old_name","def new_name","C0001"]],
 "excluded":[["path/to/file.py",45,"to_python","why out of scope"]],
 "risks":["..."]}}
Site array = [file, line, kind, old_text, new_text, ledger_id] where
ledger_id is the CANDIDATE LEDGER id the site answers: one id string,
"" for a non-ledger site, or (only when one span truly covers several
occurrences) a list of id strings; code accepts string or list.
Kind is one of:
definition, override, call, super_call, attribute_assignment,
string_dispatch, config_string, mock_spec, constructed_string, bound_alias,
partial, doc, signature. Keep reasoning brief; spend output budget on
completeness. When a CANDIDATE LEDGER is supplied, the "ledger"
decisions are authoritative: do NOT repeat ledger "out" decisions in
"excluded" (code derives those exclusions, with reasons, from the
ledger); use "excluded" ONLY for non-ledger out-of-scope locations.
Without a ledger, list every same-name line you deliberately leave. OUTPUT BUDGET IS TIGHT: old_text/new_text must be the
SHORTEST exact substring that identifies the edit (usually just the symbol
name, "def old", ".old(", or the signature segment being changed) — never
whole lines. No prose outside the JSON.

Rules: old_text must be an exact substring of the numbered line you cite,
and new_text its exact replacement on that line (preserve indentation and
all other code). One entry per site; if a line has two sites, emit two
entries with distinct old_text. Completeness is the entire point: a missed
override or string dispatch silently breaks the migration, and renaming an
out-of-scope same-name method breaks a different API. Count carefully
across all files.

===== REPO BEGINS =====
"""


def savant_pass(repo: Path, files: list[Path], maps: dict[str, str],
                scope: str = "everywhere the symbol is the migrated API",
                contract: str = "names only; signatures unchanged",
                max_retries: int = 5, max_tokens: int = 65536,
                raw_out: str | None = None,
                preset: str = DEFAULT_PRESET, goal: str = "",
                target: str = "", extra_instructions: str = "",
                change_spec: dict | None = None, context_packet: str = "",
                ledger_out: dict | None = None, reconcile_rounds: int = 1,
                ledger_scope: str = "files you include", chat_fn=None,
                history_policy: str = "ask"
                ) -> tuple[list[dict], dict, float, list]:
    corpus = build_corpus(repo, files)
    spec = (render_change_spec(change_spec) if change_spec else
            preset_spec(preset, maps, goal, target))
    prompt = PROMPT_TEMPLATE.format(n_files=len(files), spec=spec,
                                    scope=scope, contract=contract,
                                    docs_policy=search_floor.DOCS_POLICY)
    if context_packet:
        prompt = prompt.replace("ENTIRE declared\nrepository corpus",
                                "declared primary corpus for this execution mode")
        prompt += "\nEXECUTION CONTEXT:\n" + context_packet + "\n"
    if extra_instructions:
        prompt += "\nCRITIQUE FEEDBACK — fix every issue below; keep " \
                  "correct sites:\n" + extra_instructions + "\n"
    # Search floor: deterministic candidates first, model adjudicates.
    ledger = search_floor.build_ledger(repo, files, maps)
    if ledger:
        prompt += search_floor.ledger_prompt(ledger)
    prompt += corpus
    print(f"included files: {len(files)} files, {len(corpus)} characters, "
          f"~{len(prompt)//4} prompt tokens (chars/4)", flush=True)
    delay = 20
    for attempt in range(1, max_retries + 1):
        t0 = time.time()
        try:
            content, usage = (chat_fn or savant_chat)(prompt, max_tokens=max_tokens)
            break
        except SubQError as e:
            msg = str(e)
            retryable = ("429" in msg or "concurrent" in msg.lower()
                         or "rate" in msg.lower()
                         or "no content" in msg.lower())
            if not retryable or attempt == max_retries:
                raise
            print(f"Savant busy ({msg[:120]}); retry {attempt}/{max_retries} "
                  f"in {delay}s (serializing big passes)", flush=True)
            time.sleep(delay)
            delay = min(delay * 2, 300)
    elapsed = time.time() - t0
    if raw_out:
        Path(raw_out).parent.mkdir(parents=True, exist_ok=True)
        Path(raw_out).write_text(content)
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise SubQError(f"truncated/invalid JSON from Savant "
                        f"({len(text)} chars): {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("sites"), list):
        raise SubQError("Savant response has no sites list")
    sites = [_site_from_row(x) for x in data["sites"]]
    excluded = data.get("excluded", [])
    corpus_paths = {(Path(f).relative_to(repo).as_posix()
                     if Path(f).is_absolute() else posix_rel(f))
                    for f in files}
    # Repair unique path typos BEFORE the floor gates, so a repaired
    # citation can answer its ledger occurrence (disclosed either way).
    sites, repairs = search_floor.repair_citations(repo, sites, corpus_paths)
    classifications, anomalies = search_floor.parse_classifications_detailed(
        data.get("ledger"), ledger)
    rounds_done = []
    if ledger:
        def _ask(missing, rnd):
            ask_prompt = (
                "You are the migration engine for RepoProof, reconciliation "
                f"round {rnd}. The corpus follows. Classify ONLY these "
                "still-undecided ledger entries, per occurrence; emit a "
                "site with its ledger id for each \"in\" entry. Return "
                "ONLY compact JSON "
                "{\"sites\":[[file,line,kind,old_text,new_text,ledger_id]],"
                "\"ledger\":[[id,\"in\"|\"out\"|\"uncertain\",reason]]}.\n"
                f"MIGRATION SPEC:\n{spec}\nSCOPE RULE: {scope}\n"
                f"CONTRACT: {contract}\n"
                + search_floor.ledger_prompt(missing, required=True) + corpus)
            try:
                text2, usage2 = (chat_fn or savant_chat)(
                    ask_prompt, max_tokens=max_tokens)
            except SubQError as e:
                # A failed reconciliation round decides nothing; it
                # must not lose the enumeration. The places stay
                # undecided, the ledger refuses, and the user gets the
                # why plus a recovery prompt. Auth still stops the run.
                if any(x in str(e) for x in ("HTTP 401", "HTTP 403",
                                             "is not set")):
                    raise
                print(f"reconciliation round {rnd} failed ({e}); "
                      "places stay undecided", flush=True)
                return {}
            _add_usage(usage, usage2)
            text2 = text2.strip()
            if text2.startswith("```"):
                text2 = re.sub(r"^```(?:json)?\s*|\s*```$", "", text2)
            try:
                d2 = json.loads(text2)
            except json.JSONDecodeError:
                return {}
            fixed, more = search_floor.repair_citations(
                repo, [_site_from_row(x) for x in d2.get("sites", [])],
                corpus_paths)
            repairs.extend(r for r in more if r not in repairs)
            d2["sites"], d2["_usage"] = fixed, usage2
            return d2
        # reconcile_rounds=0 asks nothing but still refuses: no silent
        # bypass through a round count.
        result = search_floor.reconcile(
            ledger, sites, excluded, classifications, _ask,
            max_rounds=reconcile_rounds, anomalies=anomalies,
            history_policy=history_policy)
        sites, excluded = result["sites"], result["excluded"]
        classifications, anomalies = (result["classifications"],
                                      result["anomalies"])
        rounds_done = result["rounds"]
        # Explicit ledger exclusions are shown occurrence-level; a
        # second decided occurrence on one line is never hidden.
        for row in search_floor.exclusions_from(ledger, classifications,
                                                history_policy):
            if row not in excluded:
                excluded.append(row)
    state = search_floor.ledger_state(
        ledger, sites, classifications, scope=ledger_scope, source="model",
        applied=_floor_applied(maps), rounds=rounds_done,
        anomalies=anomalies, path_repairs=repairs,
        not_applied_reason=None if _floor_applied(maps) else
        "no rename terms (goal-only or identity map), so no candidate "
        "ledger exists; residual/critique checks still apply",
        history_policy=history_policy)
    state["first_prompt_risks"] = [str(x) for x in data.get("risks") or []
                                   if str(x).strip()]
    if ledger_out is not None:
        ledger_out.update(state)
    if state["refused"]:
        print("stopped - listed occurrences still need a decision: " + "; ".join(state["refused"]))
    print(f"savant done usage={usage} sites={len(sites)} "
          f"excluded={len(excluded)}")
    return sites, usage, elapsed, excluded



# ------------------------------------------------------ second checking pass
# After enumeration, an adversarial critique pass re-reads the WHOLE
# corpus plus the proposed site list and hunts for missed sites, false
# positives, and scope violations. Every critique that finds issues is
# followed by a DELTA recovery pass: code (not the model) assembles the
# exact unresolved ledger ids/locations, the critique issues, and the
# missed patterns, and the model returns only the delta (added sites,
# classifications, reasoned removals/corrections/refutations), never the
# whole list again. Whole-list re-enumeration was the Scrapy failure: it
# re-asked the exact task the model had just failed and reconciled 0 of
# 26 known gaps. Verified sites persist unless explicitly refuted with a
# reason. The loop stops only on (deterministic residual/ledger zero AND
# a fresh clean critique), no progress, an error, or the safety cap --
# the last three refuse. --critique-rounds N is the maximum number of
# critique->recovery cycles; a confirming fresh critique always runs
# after the last recovery, so there is no final-critique dead end where
# known issues are never sent back. Honest label: same Savant model,
# fresh adversarial prompts — independent passes, not an independent
# model.
MAX_CRITIQUE_ROUNDS = 10
DEFAULT_CRITIQUE_ROUNDS = 5

# Dynamic-dispatch lens, shared by critique and recovery. Deliberately a
# lens, not a deterministic candidate ledger: getattr/hasattr/monkeypatch
# occurrences number in the thousands in a large repo, nearly all
# unrelated to the change, and an arbitrary cap would bloat a 1.6-3.6M
# token prompt while implying coverage it does not have. Literal names
# are already ledgered by the search floor; what the lens adds is the
# variable-built dispatch search cannot see, and no completeness claim
# is made for it.
DYNAMIC_LENS = """DYNAMIC DISPATCH LENS (sites exact search cannot see): inspect
getattr/hasattr/setattr/delattr with variable or constructed names,
__getattr__/__getattribute__, monkeypatching and mock patch targets,
plugin/entry-point registries, callback and dispatch tables,
serialization (pickle, __reduce__, __getstate__, field-name maps),
vars()/globals()/locals() lookups, and string-built attribute access.
Report a location only when it plausibly reaches THIS change; a generic
getattr elsewhere is not an issue."""

# The fixed category checklist in the critique template runs EVERY round;
# missed patterns and this rotating extra focus are additive only, so a
# pattern found in round i cannot narrow round i+1 away from categories
# nobody has looked at yet (strategy critique 2026-12-16, D).
CRITIQUE_LENSES = (
    "definitions, overrides, and direct/super() calls",
    "docs, docstrings, comments, tests, mocks, and fixtures",
    "dynamic dispatch, registries, and serialization",
    "scope and discrimination: same-name symbols, wrong exclusions, "
    "and false positives",
    "config, string references, constructed names, and error messages")

CRITIQUE_TEMPLATE = """You are the adversarial critic for RepoProof. Below is the
ENTIRE declared repository corpus ({n_files} files, line-numbered), then a
proposed migration site list. Your job is to REFUTE completeness.

MIGRATION SPEC:
{spec}
SCOPE RULE: {scope}
CONTRACT: {contract}

Keep reasoning brief and return only located issues: the literal
ledger is already decided by code, so focus on non-literal sites,
wrong decisions and risks. Check the FIXED CATEGORY CHECKLIST below. It runs in
full every round; the missed patterns and rotating focus after it are
additive special notice, never a replacement for the checklist:
1. MISSED sites: definitions, overrides, calls, super() calls, bound
   aliases, partials, attribute injection, string dispatch, config
   strings, mock specs, constructed names, docs — anything in scope
   absent from the proposed list. The uncovered ledger entries below are
   already known deterministically; still name the KIND of location each
   one is in missed_patterns, and hunt for more like them.
2. FALSE POSITIVES: proposed sites that should NOT change.
3. SCOPE VIOLATIONS: same-name symbols on unrelated hierarchies that
   the proposal wrongly includes, or in-scope sites it wrongly
   excluded. Challenge a wrongly excluded decided ledger id HERE, as a
   scope violation naming its id in the detail; a "missing" claim for an
   already-decided id is resolved by code by id, not by prose.
4. WRONG EDITS: new_text that breaks semantics or the contract.
5. DYNAMIC RISKS and UNCERTAIN locations (lens below): a specific
   file+line that may reach this change at runtime, or that the corpus
   genuinely cannot decide. Uncertain blocks; never guess it away.

{dynamic_lens}

{docs_policy}

ROTATING EXTRA FOCUS THIS ROUND (on top of the full checklist):
{rotating_lens}
PRIOR MISSED PATTERNS (additive special notice, not the whole job):
{prior_patterns}

MISSED PATTERNS are load-bearing: for every kind of location that was
missed or left undecided, name the pattern in one short phrase needing
special notice next round (e.g. "mock spec strings in tests",
"subclass overrides in plugins", "docstring API mentions"). Derive them
only from actual gaps; empty when nothing was missed.

Return ONLY compact JSON, no fences:
{{"verdict":"pass"|"fail",
 "missing":[["path/to/file.py",123,"short detail","C0001"]],
 "false_positives":[["path/to/file.py",123,"why it must not change","C0001","old_text","call"]],
 "wrong_edits":[["path/to/file.py",123,"what is wrong","C0001","old_text","call"]],
 "scope_violations":[["path/to/file.py",123,"short detail","C0001"]],
 "dynamic_risks":[["path/to/file.py",123,"how it may reach the change"]],
 "uncertain":[["path/to/file.py",123,"why the corpus cannot decide"]],
 "missed_patterns":["kind of location missed, needing special notice"],
 "summary":"1-2 sentences"}}
Issue rows are [file, line, detail, ledger_id, old_text, kind] with
the last three optional ("" / omitted when none applies); include
ledger_id, and for a proposed site its exact old_text and kind,
whenever they identify which occurrence or edit you mean. Verdict pass ONLY if every list above is empty. Do not invent
issues to look thorough; every issue needs a real file+line in the
included files -- code verifies each citation, attaches the actual
line text, and records unverifiable claims as anomalies, not blockers.
Prior
refutations below were already argued with reasons: re-raise one only
with new evidence in the detail. No prose outside JSON.

===== PROPOSED SITES (file,line,kind,old,new,ledger_id) =====
{sites}
===== EXCLUDED (claimed out of scope) =====
{excluded}
===== UNCOVERED LEDGER ENTRIES (deterministic, undecided) =====
{ledger_uncovered}
===== DETERMINISTICALLY REJECTED / PATCH FAILURES =====
{rejected}
===== PRIOR REFUTATIONS (reasoned; re-raise only with new evidence) =====
{prior_refutations}
===== FIRST-PASS RISKS (check each; report a located issue above only
if the corpus shows a real one -- a prose risk alone is not a blocker) =====
{first_risks}
===== REPO BEGINS =====
"""

def residual_term_issues(repo, files, maps, sites, excluded,
                         include_identity=False):
    """Deterministic backstop: every exact old-term line in the files
    Savant read must be a site or an explicit exclusion. Learned live
    on Pygments (Dec 13): a critique round passed while re-enumeration
    had dropped six lines; tests caught it, this catches it earlier.
    Tripwire accounting, not semantic reading. Identity maps count
    only when include_identity (config key retirement: --old K --new
    K), never for goal-only degenerate tokens."""
    covered = {(posix_rel(x.get("file")), x.get("line")) for x in sites
               if isinstance(x, dict)}
    for x in excluded or []:
        if isinstance(x, dict):
            covered.add((posix_rel(x.get("file")), x.get("line")))
        elif isinstance(x, (list, tuple)) and len(x) >= 2:
            covered.add((posix_rel(x[0]), x[1]))
    issues = []
    for old, new in maps.items():
        if not old or (old == new and not include_identity):
            continue
        pat = re.compile(r"\b" + re.escape(old) + r"\b")
        for f in files:
            rel = (Path(f).relative_to(repo).as_posix()
                   if Path(f).is_absolute() else posix_rel(f))
            try:
                lines = (repo / rel).read_text(errors="replace").splitlines()
            except OSError:
                continue
            for i, line in enumerate(lines, 1):
                if pat.search(line) and (rel, i) not in covered:
                    issues.append({"type": "residual_exact_term",
                                   "file": rel, "line": i,
                                   "detail": f"exact '{old}' line is neither a site nor an explicit exclusion"})
    return issues


_CRITIQUE_FIELDS = {"missing": "missed", "false_positives": "false_positive",
                    "wrong_edits": "wrong_edit",
                    "scope_violations": "scope_violation",
                    "dynamic_risks": "dynamic_risk", "uncertain": "uncertain"}


def _issue_row(row, issue_type):
    """One structured critique row -> issue dict, or None if unusable."""
    if isinstance(row, dict):
        issue = {"type": row.get("type") or issue_type,
                 "file": row.get("file"), "line": row.get("line"),
                 "detail": str(row.get("detail") or row.get("reason") or "")}
        for key in ("ledger_id", "old_text", "kind"):
            if row.get(key):
                issue[key] = row[key]
        return issue
    if isinstance(row, (list, tuple)) and len(row) >= 3:
        issue = {"type": issue_type, "file": row[0], "line": row[1],
                 "detail": str(row[2] or "")}
        for i, key in ((3, "ledger_id"), (4, "old_text"), (5, "kind")):
            if len(row) > i and row[i]:
                issue[key] = row[i]
        return issue
    return None


def parse_critique_response(data) -> dict:
    """Structured critique -> (issues, missed_patterns).

    Accepts the current structured fields (missing / false_positives /
    wrong_edits / scope_violations / dynamic_risks / uncertain /
    missed_patterns) AND the old flat ``issues`` rows
    ([type, file, line, detail]), so a model that answers in the old
    shape still gates the run instead of silently passing. Patterns
    with no specific issue become missed_pattern issues of their own:
    a named kind of missed location is never dropped because the critic
    failed to cite one.
    """
    data = data if isinstance(data, dict) else {}
    issues = []
    for field, issue_type in _CRITIQUE_FIELDS.items():
        for row in data.get(field) or []:
            issue = _issue_row(row, issue_type)
            issues.append(issue or {"type": issue_type, "file": None,
                                    "line": None, "detail": str(row)})
    for row in data.get("issues") or []:      # old flat format
        if isinstance(row, (list, tuple)) and len(row) >= 4:
            issues.append({"type": row[0], "file": row[1], "line": row[2],
                           "detail": str(row[3] or "")})
        elif isinstance(row, dict):
            issues.append(_issue_row(row, "issue"))
        else:
            issues.append({"type": "issue", "file": None, "line": None,
                           "detail": str(row)})
    patterns = []
    for row in data.get("missed_patterns") or data.get("patterns") or []:
        text = (str(row.get("pattern") or row.get("detail") or "")
                if isinstance(row, dict) else str(row or "")).strip()
        if text and text not in patterns:
            patterns.append(text)
    if patterns and not issues:
        issues = [{"type": "missed_pattern", "file": None, "line": None,
                   "detail": p} for p in patterns]
    return {"issues": issues, "missed_patterns": patterns}


def _model_json(content, what):
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise SubQError(f"{what} returned invalid JSON: {e}") from e
    if not isinstance(data, dict):
        raise SubQError(f"{what} returned JSON that is not an object")
    return data


def _chat_with_retry(fn, prompt, max_tokens, what):
    for attempt in range(1, 4):  # transient empty streams / rate limits
        try:
            return fn(prompt, max_tokens=max_tokens)
        except SubQError as e:
            msg = str(e).lower()
            if attempt == 3 or not any(x in msg for x in
                                       ("no content", "429", "rate", "concurrent")):
                raise
            print(f"{what} transient error ({e}); retry {attempt}/3",
                  flush=True); time.sleep(20 * attempt)


def _site_lines(sites):
    return "\n".join(json.dumps(
        [x.get("file"), x.get("line"), x.get("kind"), x.get("old_text"),
         x.get("new_text"),
         x.get("ledger_id") or x.get("ledger_ids") or ""])
        for x in sites or [] if isinstance(x, dict))


def _public_ledger_entries(entries):
    return [{k: v for k, v in e.items() if k not in ("line_text", "context_text")}
            for e in entries or []]


def critique_pass(repo, files, maps, sites, excluded, scope, contract,
                  preset=DEFAULT_PRESET, goal="", target="",
                  max_tokens=65536, chat_fn=None, rejected=None,
                  change_spec=None, context_packet="",
                  ledger_uncovered=None, prior_refutations=None,
                  prior_patterns=(), round_no=1, first_risks=()):
    corpus = build_corpus(repo, files)
    spec = (render_change_spec(change_spec) if change_spec else
            preset_spec(preset, maps, goal, target))
    prompt = CRITIQUE_TEMPLATE.format(
        n_files=len(files), spec=spec, scope=scope, contract=contract,
        dynamic_lens=DYNAMIC_LENS, docs_policy=search_floor.DOCS_POLICY,
        rotating_lens=CRITIQUE_LENSES[(round_no - 1) % len(CRITIQUE_LENSES)],
        prior_patterns="\n".join(f"- {x}" for x in prior_patterns)
        or "- (none yet)",
        sites=_site_lines(sites) or "(none)",
        excluded=json.dumps(excluded or []),
        ledger_uncovered=json.dumps(
            _public_ledger_entries(ledger_uncovered)),
        rejected=json.dumps(rejected or []),
        prior_refutations=json.dumps(prior_refutations or []),
        first_risks=json.dumps(list(first_risks or [])))
    if context_packet:
        prompt += "\nEXECUTION CONTEXT (primary files below only):\n" + context_packet + "\n"
    prompt += corpus
    content, usage = _chat_with_retry(chat_fn or savant_chat, prompt,
                                      max_tokens, "critique")
    data = _model_json(content, "critique")
    parsed = parse_critique_response(data)
    return {"verdict": "pass" if not parsed["issues"] else "fail",
            "issues": parsed["issues"],
            "missed_patterns": parsed["missed_patterns"],
            "summary": data.get("summary", ""), "usage": usage}

def critique_feedback(issues) -> str:
    return "\n".join(
        f"- [{i.get('type')}] {i.get('file')}:{i.get('line')} "
        f"{i.get('detail')}" for i in issues)


def _critique_claims(ledger_state=None, *, partitioned=False):
    """What convergence does and does not prove (strategy critique C/G/H/I).

    Residual zero is bookkeeping, a clean critique is a same-model
    opinion, and dynamic/external risk is named rather than absorbed.
    """
    applied = bool((ledger_state or {}).get("applied"))
    claims = {
        "residual_zero": ("every literal occurrence in the declared "
                          "corpus was explicitly decided and is shown; "
                          "that proves bookkeeping, not that each "
                          "decision is correct, and never completeness"),
        "clean_critique": ("one clean adversarial pass by the SAME model "
                           "with a fresh prompt: an opinion with "
                           "correlated blind spots, not a proof or an "
                           "independent model"),
        "dynamic_and_external_risk": (
            "variable-built dispatch, duck-typed implementations, and "
            "monkeypatching are inspected through a critique lens, not "
            "deterministically enumerated; names in databases, client "
            "code, config outside the corpus, generated/vendor code "
            "excluded by corpus rules, and oversized files are outside "
            "what this repo can prove"),
        "search_floor": ("rename terms ledgered per literal occurrence"
                         if applied else
                         "NO search floor on this run (goal-only or "
                         "identity/non-rename preset): the loop is "
                         "verified critique plus residual checks only, "
                         "and no rename proof transfers to it"),
        "tests": ("supplied tests run after the syntax gate; test "
                  "failures block and may only ever add candidates in a "
                  "future round, never remove sites or override the "
                  "ledger (no test-failure recovery round is built)"),
        "removals": ("a verified site is removed in recovery only when "
                     "its location was in dispute that round and the "
                     "removal names it exactly with a reason, tombstoned "
                     "in the receipt; that is two same-model passes "
                     "agreeing, not independent confirmation, and "
                     "corrected edits are not quarantined this way"),
        "finish_reasons": ("each Savant call's finish_reason is recorded "
                           "in usage (null when the API supplies none); "
                           "finish_reason=length refuses the truncated "
                           "answer with no automatic retry"),
        "prompt_order": ("changing state still precedes the corpus; "
                         "cache-friendly stable-corpus-first ordering is "
                         "deferred untested, per-round tokens and wall "
                         "time are recorded instead"),
    }
    if partitioned:
        claims["partitioned"] = (
            "convergence is PER SHARD: patterns learned in one shard are "
            "not broadcast to others, a dispatch site and its definition "
            "can sit in different shards, and cross-shard reconciliation "
            "did not re-read the corpus and gets no recovery round")
    return claims


def verify_critique_issues(repo, corpus_paths, issues, ledger_state=None,
                           sites=()):
    """Critique held to enumeration's exact-citation standard.

    File must be among the files you include, the line must exist, and code
    attaches the ACTUAL line text. A "missed" claim naming an
    already-decided ledger id is resolved by id (a wrong exclusion is a
    scope violation, which stays a blocker); a false-positive/wrong-edit
    claim where no current site sits is unverifiable. Unverifiable
    claims become receipt anomalies -- never silent blockers and never
    facts in the retry prompt. Location-free missed patterns pass
    through as patterns.
    """
    ledger = (ledger_state or {}).get("ledger") or []
    by_id = {e["id"]: e for e in ledger}
    uncovered = set((ledger_state or {}).get("uncovered") or [])
    site_locs = {(x.get("file"), x.get("line")) for x in sites or []
                 if isinstance(x, dict)}
    cache, kept, anomalies = {}, [], []
    for raw in issues or []:
        issue = dict(raw) if isinstance(raw, dict) else {"type": "issue",
                                                          "detail": str(raw)}
        if issue.get("type") == "missed_pattern" and not issue.get("file"):
            kept.append(issue); continue
        entry = by_id.get(issue.get("ledger_id"))
        if issue.get("ledger_id") and entry is None and ledger:
            anomalies.append({**issue, "anomaly": "unknown ledger id"})
            continue
        if entry is not None:      # code resolves the location by id
            if (issue.get("type") == "missed"
                    and entry["id"] not in uncovered):
                anomalies.append({**issue, "file": entry["file"],
                                  "line": entry["line"],
                                  "anomaly": "missed claim already decided "
                                             "by ledger id"})
                continue
            issue["file"], issue["line"] = entry["file"], entry["line"]
        if isinstance(issue.get("file"), str):
            issue["file"] = posix_rel(issue["file"])
        file, line = issue.get("file"), issue.get("line")
        if (not isinstance(file, str) or file not in (corpus_paths or set())
                or isinstance(line, bool) or not isinstance(line, int)):
            anomalies.append({**issue, "anomaly": "file outside the "
                                                  "included files or "
                                                  "line not an integer"})
            continue
        if file not in cache:
            try:
                cache[file] = (repo / file).read_text(
                    errors="replace").splitlines()
            except OSError:
                cache[file] = []
        if not 1 <= line <= len(cache[file]):
            anomalies.append({**issue, "anomaly": "line does not exist"})
            continue
        if (issue.get("type") in ("false_positive", "wrong_edit")
                and (file, line) not in site_locs):
            anomalies.append({**issue, "line_text": cache[file][line - 1],
                              "anomaly": "no current site at the cited "
                                         "location"})
            continue
        issue["line_text"] = cache[file][line - 1]
        kept.append(issue)
    return kept, anomalies


# ------------------------------------------------- delta recovery round

def build_recovery_prompt(repo, files, maps, sites, excluded, *,
                          issues, missed_patterns=(), ledger_uncovered=(),
                          rejected=(), patch_failures=(), scope, contract,
                          preset=DEFAULT_PRESET, goal="", target="",
                          change_spec=None, context_packet="", round_no=1,
                          first_risks=()):
    """retry_prompt_(i+1), assembled by CODE, never by the model.

    Carries the exact unresolved ledger ids/locations, the critique
    issues, the deterministic rejections, and the missed patterns, and
    asks for ONLY the delta. The current verified list is shown so the
    model can avoid duplicates and name a false positive exactly; it is
    explicitly not asked to reproduce it.
    """
    spec = (render_change_spec(change_spec) if change_spec else
            preset_spec(preset, maps, goal, target))
    parts = [
        "You are the recovery engine for RepoProof, recovery round "
        f"{round_no}. Below is the ENTIRE declared repository corpus "
        f"({len(files)} files, line-numbered), the current verified site "
        "list, and exactly what is still unresolved. An adversarial "
        "critique and deterministic checks found the gaps below.\n\n"
        "RETURN ONLY THE DELTA. Do NOT re-list the current sites: code "
        "keeps every verified site unless you explicitly remove it with "
        "a reason, so reproducing the list wastes output and can only "
        "lose sites. An empty delta is an honest answer if nothing below "
        "can be resolved; the run then refuses rather than guessing.\n\n"
        f"MIGRATION SPEC:\n{spec}\nSCOPE RULE: {scope}\n"
        f"CONTRACT: {contract}\n\n"
        + search_floor.DOCS_POLICY + "\n\n"
        "Resolve by issue type:\n"
        "1. UNCOVERED LEDGER ID: classify that exact id in \"ledger\" -- "
        "\"in\" plus an added site carrying the id as its 6th element, "
        "\"out\" with a non-empty reason, or \"uncertain\" with a reason "
        "(uncertain blocks the run). Silence decides nothing.\n"
        "2. MISSED / SCOPE / RESIDUAL location: add the site, or classify "
        "its ledger id / exclude the line with a reason, or refute the "
        "issue with a reason grounded in the corpus.\n"
        "3. FALSE POSITIVE: remove the exact site (file, line, old_text) "
        "with a reason, or refute the critique with a reason. A removal "
        "without a reason is discarded by code, and so is a removal of "
        "a verified site whose location is not in the unresolved "
        "issues below: sites nobody asked about never vanish in "
        "recovery; the fresh critique can flag one properly.\n"
        "4. WRONG EDIT / REJECTED CITATION / PATCH FAILURE: emit a "
        "corrected_edits entry naming the current file/line/old_text, "
        "the correction, and a reason. old_text must be an exact, unique "
        "substring of the cited line; widen it (corrected_old_text) when "
        "the failure says ambiguous. Use corrected_file/corrected_line "
        "when the citation itself was wrong.\n"
        "5. DYNAMIC RISK: answer that specific location -- a site, a "
        "reasoned exclusion/refutation, or uncertain. Never a generic "
        "assurance.\n"
        "6. UNCERTAIN: resolve it from the corpus if you can; if you "
        "genuinely cannot, return it in \"uncertain\" and it blocks.\n\n"
        "MISSED PATTERNS -- kinds of location the critique found missed, "
        "needing special notice:\n"
        + ("\n".join(f"- {p}" for p in missed_patterns) or "- (none named)")
        + "\nSearch the WHOLE corpus for more locations like these, not "
        "only the cited ones: the cited gaps are samples of a pattern, "
        "and every additional in-scope location of that kind belongs in "
        "added_sites (with its ledger id when it has one). If a pattern "
        "has no further in-scope locations, refute it with a reason "
        "instead of staying silent.\n\n"
        + DYNAMIC_LENS + "\n\n"
        "Return ONLY compact JSON, no fences, with this shape (omit or "
        "leave empty what does not apply):\n"
        '{"added_sites":[["path/to/file.py",123,"call","old_text",'
        '"new_text","C0001"]],\n'
        ' "ledger":[["C0001","in",""],["C0002","out","other API"]],\n'
        ' "excluded":[["path/to/file.py",45,"term","why out of scope"]],\n'
        ' "removals":[{"file":"path/to/file.py","line":123,'
        '"old_text":"...","reason":"why it must not change"}],\n'
        ' "corrected_edits":[{"file":"path/to/file.py","line":123,'
        '"old_text":"current","new_text":"corrected","kind":"call",'
        '"ledger_id":"C0001","corrected_file":"","corrected_line":0,'
        '"corrected_old_text":"","reason":"what was wrong"}],\n'
        ' "refutations":[{"type":"missed","file":"path/to/file.py",'
        '"line":123,"ledger_id":"C0001","old_text":"","kind":"",'
        '"reason":"why the issue is not real"}],\n'
        ' "uncertain":[{"file":"path/to/file.py","line":123,'
        '"detail":"why the corpus cannot decide"}]}\n'
        "Site array = [file, line, kind, old_text, new_text, ledger_id]; "
        "kind is one of definition, override, call, super_call, "
        "attribute_assignment, string_dispatch, config_string, mock_spec, "
        "constructed_string, bound_alias, partial, doc, signature. "
        "old_text/new_text: the shortest exact substring that identifies "
        "the edit uniquely on its line, never whole lines. Every removal, "
        "correction, refutation, and \"out\" needs its reason. No prose "
        "outside the JSON. Already-decided ledger ids are ignored by "
        "code unless a verified critique issue disputes them or your "
        "refutation names the ledger_id with a reason; conflicting "
        "edits for one citation become uncertain with neither applied, "
        "and a second in/out flip of an id is terminally uncertain.\n\n"
        "===== UNRESOLVED LEDGER ENTRIES (exact ids/locations, decide "
        "every one) =====\n"
        + json.dumps(_public_ledger_entries(ledger_uncovered)) + "\n"
        "===== CRITIQUE / RESIDUAL ISSUES =====\n"
        + json.dumps(list(issues or [])) + "\n"
        "===== DETERMINISTICALLY REJECTED CITATIONS =====\n"
        + json.dumps(list(rejected or [])) + "\n"
        "===== PATCH FAILURES =====\n"
        + json.dumps(list(patch_failures or [])) + "\n"
        "===== CURRENT VERIFIED SITES (kept by code; do NOT re-list) "
        "(file,line,kind,old,new,ledger_id) =====\n"
        + (_site_lines(sites) or "(none)") + "\n"
        "===== CURRENT EXCLUDED =====\n"
        + json.dumps(excluded or []) + "\n"
        "===== FIRST-PASS RISKS (answer any that name a real located "
        "gap in the delta; prose alone blocks nothing) =====\n"
        + json.dumps(list(first_risks or [])) + "\n"]
    if context_packet:
        parts.append("EXECUTION CONTEXT (primary files below only):\n"
                     + context_packet + "\n")
    parts.append("===== REPO BEGINS =====\n")
    parts.append(build_corpus(repo, files))
    return "".join(parts)


def recovery_pass(repo, files, maps, sites, excluded, *,
                  issues, missed_patterns=(), ledger_uncovered=(),
                  rejected=(), patch_failures=(), scope, contract,
                  preset=DEFAULT_PRESET, goal="", target="",
                  max_tokens=65536, chat_fn=None, change_spec=None,
                  context_packet="", round_no=1, first_risks=()):
    """One whole-corpus delta recovery pass. Returns the raw delta dict
    plus usage; code verifies and merges it (merge_recovery_delta)."""
    prompt = build_recovery_prompt(
        repo, files, maps, sites, excluded, issues=issues,
        missed_patterns=missed_patterns,
        ledger_uncovered=ledger_uncovered, rejected=rejected,
        patch_failures=patch_failures, scope=scope, contract=contract,
        preset=preset, goal=goal, target=target, change_spec=change_spec,
        context_packet=context_packet, round_no=round_no,
        first_risks=first_risks)
    content, usage = _chat_with_retry(chat_fn or savant_chat, prompt,
                                      max_tokens, "recovery")
    return {"delta": _model_json(content, "recovery"), "usage": usage}


def _delta_rows(delta, *names):
    for name in names:
        rows = (delta or {}).get(name)
        if isinstance(rows, list) and rows:
            return rows
    return []


def _action_row(row):
    """A removal/correction/refutation as a dict, or None."""
    if isinstance(row, dict):
        return row
    if isinstance(row, (list, tuple)) and len(row) >= 3:
        return {"file": row[0], "line": row[1],
                "reason": str(row[3] or "") if len(row) > 3
                else str(row[2] or ""),
                "old_text": row[2] if len(row) > 3 else None,
                "detail": str(row[2] or "")}
    return None


def _find_site(sites, action):
    """Index of the site an action names exactly, or None. An action
    without old_text matches only when one site sits at the location."""
    matches = [i for i, s in enumerate(sites)
               if isinstance(s, dict)
               and s.get("file") == action.get("file")
               and s.get("line") == action.get("line")
               and (not action.get("old_text")
                    or s.get("old_text") == action["old_text"])]
    if len(matches) == 1:
        return matches[0]
    if matches and action.get("old_text"):
        return matches[0]
    return None


def merge_recovery_delta(repo, *, verified, rejected, excluded,
                         ledger_state, delta, corpus_paths=None,
                         audit=False, disputed_ids=(), removable_locs=()):
    """Merge one recovery delta additively; code, not the model, decides
    what survives.

    Invariants: a verified site persists unless a removal names it
    exactly WITH a reason AND its location was put in dispute this
    round (``removable_locs``: critique/residual issues, rejected
    citations, and patch failures, so
    a site nobody asked about never vanishes on a recovery pass's own
    initiative -- the fresh critique can flag it properly; a
    deterministically rejected citation needs no such cover). Its
    ledger occurrences then become reasoned
    "out", so removal cannot reopen the floor; added/corrected sites
    must pass the same exact-citation verification as enumeration and
    must not introduce a new patch failure; corrections and refutations
    without a reason are discarded and recorded; classifications are
    taken as given, including honest "uncertain" -- the loop detects
    non-shrinkage instead of editing the model's uncertainty away.

    Untrusted input (strategy critique B/E): a per-ID state machine
    records every transition; a removal writes a tombstone (out, reason,
    refuter) and a second in/out flip becomes terminally uncertain for
    the human. Decided ids are ignored unless disputed by a verified
    critique issue or named in a reasoned refutation, conflicting edits
    go to uncertain with neither applied, and non-compliance (re-listed
    sites, known ids, conflicts) is counted in the receipt.
    Returns the new state plus a JSON-serializable delta record.
    """
    delta = delta if isinstance(delta, dict) else {}
    verified = copy.deepcopy(list(verified or []))
    rejected = copy.deepcopy(list(rejected or []))
    excluded = copy.deepcopy(list(excluded or []))
    state = copy.deepcopy(ledger_state or {})
    ledger = state.get("ledger") or []
    classifications = dict(state.get("classifications") or {})
    record = {"added_sites": [], "removed_sites": [], "corrected_edits": [],
              "refutations": [], "classifications_changed": {},
              "exclusions_added": [], "uncertain": [],
              "delta_rejected": [], "noncompliance": [],
              "terminal_uncertain": []}
    id_history = copy.deepcopy(state.get("id_history") or {})
    decided_ids = ({e["id"] for e in ledger}
                   - set(state.get("uncovered") or []))
    disputed = set(disputed_ids or ())
    removable = {(f, l) for f, l in removable_locs or ()}

    def noncompliant(what, row, reason):
        record["noncompliance"].append(
            {"what": what, "row": row if isinstance(row, (dict, list))
             else str(row), "reason": reason})

    def transition(cid, new, actor, tombstone=False):
        current = classifications.get(cid)
        if current == new:
            return
        flip = bool(current and {current.get("verdict"),
                                 new.get("verdict")} == {"in", "out"})
        prior_flips = sum(1 for t in id_history.get(cid) or []
                          if t.get("flip"))
        terminal = flip and prior_flips >= 1
        if terminal:
            new = {"verdict": "uncertain",
                   "reason": "terminal: second in/out flip "
                             f"({current.get('verdict')} -> "
                             f"{new.get('verdict')}, {actor}: "
                             f"{new.get('reason') or 'no reason'}); "
                             "human review required"}
            if cid not in record["terminal_uncertain"]:
                record["terminal_uncertain"].append(cid)
        id_history.setdefault(cid, []).append(
            {"from": (current or {}).get("verdict"),
             "to": new.get("verdict"), "reason": new.get("reason", ""),
             "actor": actor, "flip": flip, "tombstone": bool(tombstone),
             "terminal": terminal})
        classifications[cid] = new
        record["classifications_changed"][cid] = new

    def patch_count(sites):
        return 0 if audit else len(preflight_sites(repo, sites)[1])

    def reject(what, row, reason):
        record["delta_rejected"].append(
            {"what": what, "row": row if isinstance(row, (dict, list))
             else str(row), "reason": reason})

    for row in _delta_rows(delta, "refutations", "refuted_issues"):
        action = _action_row(row)
        reason = str((action or {}).get("reason") or "").strip()
        if not action or not reason:
            reject("refutation", row, "refutation without a reason")
            continue
        record["refutations"].append(
            {"type": action.get("type"), "file": action.get("file"),
             "line": action.get("line"),
             "ledger_id": action.get("ledger_id"),
             "old_text": action.get("old_text") or "",
             "kind": action.get("kind") or "",
             "detail": str(action.get("detail") or ""), "reason": reason})

    refuted_ids = {r["ledger_id"] for r in record["refutations"]
                   if r.get("ledger_id")}
    refuted_ids |= {e["id"] for e in ledger for r in record["refutations"]
                    if (r.get("file"), r.get("line"))
                    == (e["file"], e["line"])}
    allowed_ids = disputed | refuted_ids

    for row in _delta_rows(delta, "removals", "removed_sites",
                           "false_positives"):
        action = _action_row(row)
        reason = str((action or {}).get("reason") or "").strip()
        if not action or not reason:
            reject("removal", row,
                   "false-positive removal without a reason; site kept")
            continue
        at = _find_site(verified, action)
        if at is not None and (verified[at].get("file"),
                               verified[at].get("line")) not in removable:
            reject("removal", row,
                   "verified site was not in dispute this round; "
                   "site kept, fresh critique can flag it properly")
            continue
        if at is not None:
            site = verified.pop(at)
            ids = list(search_floor.answered_by_sites(ledger, [site]))
            for cid in ids:   # tombstone: out + reason + refuter
                transition(cid, {"verdict": "out", "reason": reason},
                           "recovery_removal", tombstone=True)
            if not ids:
                row_out = [site.get("file"), site.get("line"),
                           site.get("old_text"), reason]
                if row_out not in excluded:
                    excluded.append(row_out)
                    record["exclusions_added"].append(row_out)
            record["removed_sites"].append({**site, "reason": reason})
            continue
        at = _find_site(rejected, action)
        if at is not None:
            record["removed_sites"].append(
                {**rejected.pop(at), "reason": reason, "was": "rejected"})
        else:
            reject("removal", row, "names no current site exactly")

    for row in _delta_rows(delta, "corrected_edits", "corrections"):
        action = _action_row(row)
        reason = str((action or {}).get("reason") or "").strip()
        if not action or not reason:
            reject("corrected_edit", row, "correction without a reason")
            continue
        at, where = _find_site(verified, action), "verified"
        if at is None:
            at, where = _find_site(rejected, action), "rejected"
        if at is None:
            reject("corrected_edit", row, "names no current site exactly")
            continue
        target = (verified if where == "verified" else rejected)[at]
        site = {k: v for k, v in target.items()
                if k not in ("reason", "path_repair")}
        site["file"] = action.get("corrected_file") or target.get("file")
        site["line"] = action.get("corrected_line") or target.get("line")
        site["old_text"] = (action.get("corrected_old_text")
                            or target.get("old_text"))
        for key in ("kind", "new_text"):
            if action.get(key):
                site[key] = action[key]
        if action.get("ledger_id"):
            site.pop("ledger_ids", None)
            site["ledger_id"] = action["ledger_id"]
        ok, bad = verify_sites(repo, [site], corpus_paths)
        if not ok:
            reject("corrected_edit", row,
                   f"corrected citation unverified: "
                   f"{(bad or [{}])[0].get('reason')}")
            continue
        tentative = list(verified)
        if where == "verified":
            tentative[at] = ok[0]
        else:
            tentative.append(ok[0])
        if patch_count(tentative) > patch_count(verified):
            reject("corrected_edit", row,
                   "correction introduces a new patch failure")
            continue
        verified = tentative
        if where == "rejected":
            rejected.pop(at)
        record["corrected_edits"].append(
            {"target": {k: target.get(k)
                        for k in ("file", "line", "old_text")},
             "was": where, "site": ok[0], "reason": reason})

    added_this_round = {}
    for row in _delta_rows(delta, "added_sites", "added", "sites"):
        site = _site_from_row(row)
        if not isinstance(site, dict):
            reject("added_site", row, "site is not an object or site array")
            continue
        ok, bad = verify_sites(repo, [site], corpus_paths)
        if not ok:
            reject("added_site", row,
                   f"citation unverified: {(bad or [{}])[0].get('reason')}")
            continue
        site = ok[0]
        site_ids = set(search_floor._site_ledger_ids(site))
        if (site_ids & decided_ids) - allowed_ids and not (
                site_ids <= {cid for cid in decided_ids
                             if (classifications.get(cid) or {})
                             .get("verdict") == "in"}):
            noncompliant("added_site", row,
                         "decided ledger id without a dispute or "
                         "reasoned refutation; ignored")
            continue
        key = (site["file"], site["line"], site["old_text"],
               site["new_text"])
        if key in {(s.get("file"), s.get("line"), s.get("old_text"),
                    s.get("new_text")) for s in verified}:
            noncompliant("added_site", row,
                         "duplicate of a kept site (delta must not "
                         "re-list the current list)")
            continue
        cite = (site["file"], site["line"], site["old_text"])
        conflict = [x for x in verified
                    if (x.get("file"), x.get("line"), x.get("old_text"))
                    == cite and x.get("new_text") != site["new_text"]]
        if conflict:
            # Conflicting edits: uncertain, neither new edit applied. A
            # site added earlier in this same delta is withdrawn too; a
            # previously verified site persists untouched.
            if cite in added_this_round:
                earlier = added_this_round.pop(cite)
                verified = [x for x in verified if x is not earlier]
                record["added_sites"] = [x for x in record["added_sites"]
                                         if x is not earlier]
            issue = {"type": "uncertain", "file": site["file"],
                     "line": site["line"],
                     "detail": "conflicting edits for the same citation; "
                               "neither applied, human review required"}
            if issue not in record["uncertain"]:
                record["uncertain"].append(issue)
            noncompliant("added_site", row, "conflicting edit")
            continue
        if patch_count(verified + [site]) > patch_count(verified):
            reject("added_site", row,
                   "site introduces a patch failure (ambiguous, "
                   "duplicate, overlapping, or syntax-breaking edit); "
                   "not merged")
            continue
        verified.append(site)
        record["added_sites"].append(site)
        added_this_round[cite] = site

    parsed, anomalies = search_floor.parse_classifications_detailed(
        delta.get("ledger"), ledger)
    for cid, verdict in parsed.items():
        if cid in decided_ids and cid not in allowed_ids:
            noncompliant("ledger", [cid, verdict.get("verdict")],
                         "decided ledger id without a dispute or "
                         "reasoned refutation; ignored")
            continue
        transition(cid, verdict, "recovery_classification")
    merged_anomalies = dict(state.get("anomalies") or {})
    for k, v in anomalies.items():
        merged_anomalies[k] = merged_anomalies.get(k, 0) + v

    for row in _delta_rows(delta, "excluded", "exclusions"):
        if isinstance(row, dict):
            row = [row.get("file"), row.get("line"),
                   row.get("match") or row.get("term") or "",
                   str(row.get("reason") or "").strip()]
        if (isinstance(row, (list, tuple)) and len(row) >= 4
                and str(row[3] or "").strip()):
            row = list(row[:4])
            if row not in excluded:
                excluded.append(row)
                record["exclusions_added"].append(row)
        else:
            reject("exclusion", row, "exclusion without a reason")
    for row in search_floor.exclusions_from(
            ledger, classifications,
            state.get("docs_history_policy") or "ask"):
        if row not in excluded:
            excluded.append(row)
            record["exclusions_added"].append(row)

    for row in _delta_rows(delta, "uncertain"):
        issue = _issue_row(row, "uncertain") if not isinstance(row, dict) \
            else {"type": "uncertain", "file": row.get("file"),
                  "line": row.get("line"),
                  "detail": str(row.get("detail")
                                or row.get("reason") or "")}
        if issue and issue not in record["uncertain"]:
            record["uncertain"].append(issue)

    if corpus_paths:
        kept, bad = verify_critique_issues(repo, corpus_paths,
                                           record["uncertain"], state,
                                           verified)
        record["uncertain"] = kept
        for issue in bad:
            noncompliant("uncertain", issue,
                         issue.get("anomaly", "unverifiable uncertain"))
    state["classifications"] = classifications
    state["id_history"] = id_history
    state["anomalies"] = merged_anomalies
    if "applied" in state:
        state = _regate_ledger(state, verified)
    record["counts"] = {
        "added": len(record["added_sites"]),
        "removed": len(record["removed_sites"]),
        "corrected": len(record["corrected_edits"]),
        "refutations": len(record["refutations"]),
        "classifications_changed": len(record["classifications_changed"]),
        "exclusions_added": len(record["exclusions_added"]),
        "uncertain": len(record["uncertain"]),
        "delta_rejected": len(record["delta_rejected"]),
            "noncompliance": len(record["noncompliance"]),
            "terminal_uncertain": len(record["terminal_uncertain"])}
    return {"verified": verified, "rejected": rejected,
            "excluded": excluded, "ledger_state": state, "record": record}


def _issue_key(issue):
    return ("issue", issue.get("type"), issue.get("file"),
            issue.get("line"),
            issue.get("ledger_id")
            or (issue.get("detail") if issue.get("file") is None else ""))


def _unresolved_keys(model_issues, ledger_state, residual, rejected,
                     patch_failures):
    """Distinct unresolved items: model issues plus every deterministic
    gap (per ledger occurrence, residual line, rejected citation, patch
    failure). This set is what must shrink for a recovery to count as
    progress."""
    keys = {_issue_key(i) for i in model_issues or []}
    keys |= {("ledger", cid)
             for cid in (ledger_state or {}).get("uncovered") or []}
    keys |= {("residual", i.get("file"), i.get("line"))
             for i in residual or []}
    keys |= {("rejected", x.get("file"), x.get("line"), x.get("old_text"))
             for x in rejected or [] if isinstance(x, dict)}
    keys |= {("patch", x.get("file"), x.get("line"), x.get("old_text"),
              x.get("reason"))
             for x in patch_failures or []
             if isinstance(x, dict) and x.get("type") != "ledger_refused"}
    return keys


def _deterministic_issues(residual, ledger_state, rejected, patch_failures,
                          label=None):
    issues = list(residual or [])
    issues += [{"type": "ledger_refused", "file": label, "line": None,
                "detail": r}
               for r in (ledger_state or {}).get("refused") or []]
    issues += [{"type": "rejected_citation", "file": x.get("file"),
                "line": x.get("line"), "detail": x.get("reason", "")}
               for x in rejected or [] if isinstance(x, dict)]
    issues += [{"type": "patch_failure", "file": x.get("file"),
                "line": x.get("line"), "detail": x.get("reason", "")}
               for x in patch_failures or []
               if isinstance(x, dict) and x.get("type") != "ledger_refused"]
    return issues


def _issue_addressed(issue, record, ledger_state, residual_after):
    """Did the delta actually answer this critique issue? Judged by code
    from what changed, never by the model claiming success."""
    uncovered = set((ledger_state or {}).get("uncovered") or [])
    if issue.get("ledger_id") and issue["ledger_id"] in uncovered:
        return False
    loc = (issue.get("file"), issue.get("line"))
    if (issue.get("type") in ("missed", "scope_violation", "dynamic_risk")
            and loc in {(i.get("file"), i.get("line"))
                        for i in residual_after or []}):
        return False
    for r in record["refutations"]:
        if r.get("type") and r["type"] != issue.get("type"):
            continue
        if issue.get("file") is None:
            if r.get("type") == issue.get("type") and (
                    not r.get("detail")
                    or r["detail"] == issue.get("detail")):
                return True
        elif (r.get("file"), r.get("line")) == loc:
            return True
    if (issue.get("ledger_id") in record["classifications_changed"]
            and issue["ledger_id"] not in uncovered):
        return True
    added = {(s.get("file"), s.get("line")) for s in record["added_sites"]}
    removed = {(s.get("file"), s.get("line"))
               for s in record["removed_sites"]}
    corrected = ({(c["target"].get("file"), c["target"].get("line"))
                  for c in record["corrected_edits"]}
                 | {(c["site"].get("file"), c["site"].get("line"))
                    for c in record["corrected_edits"]})
    excluded_locs = {(row[0], row[1]) for row in record["exclusions_added"]
                     if isinstance(row, (list, tuple)) and len(row) >= 2}
    decided_locs = {(e["file"], e["line"])
                    for e in (ledger_state or {}).get("ledger") or []
                    if e["id"] in record["classifications_changed"]
                    and e["id"] not in uncovered}
    kind = issue.get("type")
    if kind == "missed_pattern":
        return bool(record["added_sites"]
                    or record["classifications_changed"])
    if kind == "false_positive":
        return loc in removed
    if kind == "wrong_edit":
        return loc in corrected | removed
    return loc in added | corrected | excluded_locs | decided_locs


def _convergence(rounds):
    return [{"round": r["round"], "verdict": r["verdict"],
             "unresolved_count": r.get("unresolved_count"),
             "unresolved_after_recovery":
                 r.get("unresolved_after_recovery"),
             "missing": [i for i in r.get("issues") or []
                         if i.get("type") in ("missed", "missed_pattern",
                                              "dynamic_risk")],
             "ledger_uncovered": r.get("ledger_uncovered") or [],
             "missed_patterns": r.get("missed_patterns") or [],
             "delta": (r.get("delta") or {}).get("counts"),
             "delta_added": len((r.get("delta") or {})
                                .get("added_sites") or []),
             "delta_removed": len((r.get("delta") or {})
                                  .get("removed_sites") or []),
             "usage": r.get("usage") or {},
             "critique_anomalies": r.get("critique_anomalies") or [],
             "state_hash_before": r.get("state_hash_before"),
             "state_hash_after": r.get("state_hash_after"),
             "stop_reason": r.get("stop_reason")}
            for r in rounds]


def _state_hash(verified, rejected, excluded, ledger_state,
                blocking_uncertain=(), refutations=()):
    """Full-state hash for no-progress/cycle detection: a round that
    swaps one unresolved id for another changes the hash even when the
    count looks static, and a round that changes nothing does not."""
    def rows(items):
        return sorted(json.dumps(x, sort_keys=True, default=str)
                      for x in items or [])
    state = {"verified": rows(verified), "rejected": rows(rejected),
             "excluded": rows(excluded),
             "classifications": (ledger_state or {}).get("classifications")
             or {},
             "uncertain": rows(blocking_uncertain),
             # A reasoned refutation is state: without it a refutation-
             # only recovery would hash as no progress.
             "refutations": rows(refutations)}
    return hashlib.sha256(json.dumps(
        state, sort_keys=True, default=str).encode()).hexdigest()


def critique_recovery_loop(repo, files, maps, sites, excluded, ledger_state,
                           *, scope, contract, preset=DEFAULT_PRESET,
                           goal="", target="", max_tokens=65536,
                           change_spec=None, context_packet="",
                           corpus_paths=None,
                           max_rounds=DEFAULT_CRITIQUE_ROUNDS,
                           include_identity=False, audit=False,
                           ledger_scope="files you include", label=None,
                           token_budget=0, history_policy="ask"):
    """Critique -> code-assembled delta recovery -> fresh critique.

    ``max_rounds`` bounds critique->recovery cycles (a confirming fresh
    critique always follows the last recovery). Stops clean only when the
    deterministic residual/ledger/rejected/patch set is zero AND the
    fresh critique is clean; stops refusing on no progress (full-state
    hash unchanged/repeated, or the unresolved set did not shrink), on
    the round or token cap, or on an error -- always listing what
    remains. Critique claims are deterministically verified first;
    unverifiable ones are anomalies, not blockers. Used unchanged for
    the single corpus and for each shard.
    """
    max_rounds = max(0, min(MAX_CRITIQUE_ROUNDS, int(max_rounds)))
    verified, rejected = verify_sites(repo, sites, corpus_paths)
    excluded = list(excluded or [])
    first_risks = list((ledger_state or {}).get("first_prompt_risks") or [])
    ledger_state = _ensure_ledger(ledger_state, repo, files, maps, verified,
                                  excluded, scope=ledger_scope,
                                  history_policy=history_policy)
    if corpus_paths is None:
        corpus_paths = {(Path(f).relative_to(repo).as_posix()
                         if Path(f).is_absolute() else posix_rel(f))
                        for f in files}
    usage, rounds, prior_refutations, blocking_uncertain = {}, [], [], []
    prior_patterns, seen_hashes = [], set()
    recoveries, verdict, unresolved, stop_reason = 0, "skipped", [], None

    def patch_raw():
        return [] if audit else preflight_sites(repo, verified)[1]

    while max_rounds:
        rnd = len(rounds) + 1
        residual = residual_term_issues(
            repo, files, maps, verified, excluded,
            include_identity=include_identity)
        failures = patch_raw()
        uncovered_entries = [e for e in ledger_state.get("ledger") or []
                             if e["id"] in set(
                                 ledger_state.get("uncovered") or [])]
        where = f"{label} " if label else ""
        print(f"{where}second pass {rnd}: looking for faults, over the included files "
              "re-read...", flush=True)
        t0 = time.time()
        try:
            c = critique_pass(
                repo, files, maps, verified, excluded, scope=scope,
                contract=contract, preset=preset, goal=goal, target=target,
                max_tokens=max_tokens,
                rejected=rejected + failures
                + _ledger_failures(ledger_state.get("refused")),
                change_spec=change_spec, context_packet=context_packet,
                ledger_uncovered=uncovered_entries,
                prior_refutations=prior_refutations,
                prior_patterns=prior_patterns, round_no=rnd,
                first_risks=first_risks)
        except SubQError as e:
            verdict, stop_reason = "error", "critique_error"
            unresolved = ([{"type": "critique_error", "file": label,
                            "line": None, "detail": str(e)}]
                          + _deterministic_issues(residual, ledger_state,
                                                  rejected, failures, label))
            rounds.append({
                "round": rnd, "verdict": "error", "issues": unresolved,
                "summary": f"critique failed: {e}", "missed_patterns": [],
                "verified_sites": len(verified), "rejected": rejected,
                "patch_failures": failures
                + _ledger_failures(ledger_state.get("refused")),
                "unresolved_count": len(_unresolved_keys(
                    [], ledger_state, residual, rejected, failures)) + 1,
                "ledger_uncovered": list(ledger_state.get("uncovered")
                                         or []),
                "usage": {}, "delta": None,
                "unresolved_after_recovery": None,
                "stop_reason": stop_reason})
            break
        _add_usage(usage, c.get("usage") or {})
        model_issues, critique_anomalies = verify_critique_issues(
            repo, corpus_paths, c.get("issues") or [], ledger_state,
            verified)
        seen = {_issue_key(i) for i in model_issues}
        model_issues += [u for u in blocking_uncertain
                         if _issue_key(u) not in seen]
        patterns = list(dict.fromkeys(
            prior_patterns + list(c.get("missed_patterns") or [])))
        prior_patterns = patterns
        det = _deterministic_issues(residual, ledger_state, rejected,
                                    failures, label)
        before = _unresolved_keys(model_issues, ledger_state, residual,
                                  rejected, failures)
        rec = {"round": rnd, "verdict": "pass" if not before else "fail",
               "issues": model_issues + det,
               "summary": c.get("summary", "")
               + (f" Deterministic residual check: {len(residual)} "
                  "uncovered exact-term lines." if residual else "")
               + (f" Search floor refused: "
                  f"{len(ledger_state.get('uncovered') or [])} undecided "
                  "occurrence(s)." if ledger_state.get("refused") else ""),
               "missed_patterns": patterns,
               "verified_sites": len(verified), "rejected": rejected,
               "patch_failures": failures
               + _ledger_failures(ledger_state.get("refused")),
               "unresolved_count": len(before),
               "ledger_uncovered": list(ledger_state.get("uncovered")
                                        or []),
               "usage": {"critique": c.get("usage") or {}}, "delta": None,
               "unresolved_after_recovery": None, "stop_reason": None,
               "critique_anomalies": critique_anomalies,
               "state_hash_before": _state_hash(
                   verified, rejected, excluded, ledger_state,
                   blocking_uncertain, prior_refutations),
               "state_hash_after": None}
        rounds.append(rec)
        seen_hashes.add(rec["state_hash_before"])
        print(f"{where}second pass {rnd}: {rec['verdict']} "
              f"({len(model_issues)} critique issues, {len(residual)} "
              f"residual, {len(ledger_state.get('uncovered') or [])} "
              f"ledger, {len(rejected)} rejected, {len(failures)} patch; "
              f"{len(before)} unresolved)", flush=True)
        if not before:
            verdict, unresolved, stop_reason = "pass", [], "clean"
            rec["stop_reason"] = stop_reason
            break
        # Oscillation: a fresh critique that grows the unresolved set
        # past what recovery had reached is not converging. Stop and
        # ask the user instead of burning full-context passes
        # (measured: mypy 14 -> 9 -> 14 -> 7 over about an hour).
        prior_after = [r["unresolved_after_recovery"] for r in rounds[:-1]
                       if r.get("unresolved_after_recovery") is not None]
        if prior_after and len(before) > prior_after[-1]:
            verdict, unresolved = "fail", model_issues + det
            stop_reason = rec["stop_reason"] = "oscillation"
            print(f"{where}checking is oscillating "
                  f"({prior_after[-1]} -> {len(before)} unresolved); "
                  "stopping to ask you instead of re-reading "
                  "everything again", flush=True)
            break
        # Only ambiguity remains: every model issue is "uncertain" and
        # nothing deterministic is broken. Another full-context
        # recovery pass cannot answer a policy question; ask the user.
        if (model_issues and not rejected and not failures
                and all(i.get("type") == "uncertain"
                        for i in model_issues)):
            verdict, unresolved = "fail", model_issues + det
            stop_reason = rec["stop_reason"] = "user_decision_needed"
            print(f"{where}only ambiguity remains "
                  f"({len(before)} unresolved); stopping to ask you, "
                  "no recovery pass", flush=True)
            break
        spent = (usage.get("prompt_tokens", 0)
                 + usage.get("completion_tokens", 0))
        if token_budget and spent >= token_budget:
            verdict, unresolved = "fail", model_issues + det
            stop_reason = rec["stop_reason"] = "token_budget"
            print(f"{where}checking token budget ({token_budget:,}; "
                  f"{spent:,} spent) reached with issues unresolved; "
                  "refusing", flush=True)
            break
        if recoveries >= max_rounds:
            verdict, unresolved = "fail", model_issues + det
            stop_reason = rec["stop_reason"] = "safety_cap"
            print(f"{where}checking safety limit ({max_rounds} recovery "
                  "cycle(s)) reached with issues unresolved; refusing",
                  flush=True)
            break
        disputed_ids = set(ledger_state.get("uncovered") or [])
        disputed_ids |= {i["ledger_id"] for i in model_issues
                         if i.get("ledger_id")}
        issue_locs = {(i.get("file"), i.get("line"))
                      for i in model_issues + residual}
        issue_locs |= {(x.get("file"), x.get("line"))
                       for x in rejected + failures
                       if isinstance(x, dict)}
        disputed_ids |= {e["id"] for e in ledger_state.get("ledger") or []
                         if (e["file"], e["line"]) in issue_locs}
        t0 = time.time()
        try:
            answer = recovery_pass(
                repo, files, maps, verified, excluded,
                issues=model_issues + residual, missed_patterns=patterns,
                ledger_uncovered=uncovered_entries, rejected=rejected,
                patch_failures=failures, scope=scope, contract=contract,
                preset=preset, goal=goal, target=target,
                max_tokens=max_tokens, change_spec=change_spec,
                context_packet=context_packet, round_no=recoveries + 1,
                first_risks=first_risks)
        except SubQError as e:
            verdict, stop_reason = "error", "recovery_error"
            rec["stop_reason"] = stop_reason
            unresolved = (model_issues + det
                          + [{"type": "recovery_error", "file": label,
                              "line": None, "detail": str(e)}])
            rec["issues"] = unresolved
            break
        recoveries += 1
        delta = answer.get("delta") if isinstance(answer, dict) else None
        rec["usage"]["recovery"] = (answer or {}).get("usage") or {}
        _add_usage(usage, rec["usage"]["recovery"])
        merged = merge_recovery_delta(
            repo, verified=verified, rejected=rejected, excluded=excluded,
            ledger_state=ledger_state,
            delta=delta if isinstance(delta, dict) else answer,
            corpus_paths=corpus_paths, audit=audit,
            disputed_ids=disputed_ids, removable_locs=issue_locs)
        verified, rejected = merged["verified"], merged["rejected"]
        excluded, ledger_state = merged["excluded"], merged["ledger_state"]
        record = merged["record"]
        rec["delta"] = record
        prior_refutations += record["refutations"]
        residual_after = residual_term_issues(
            repo, files, maps, verified, excluded,
            include_identity=include_identity)
        failures_after = patch_raw()
        remaining = [i for i in model_issues
                     if not _issue_addressed(i, record, ledger_state,
                                             residual_after)]
        seen = {_issue_key(i) for i in remaining}
        remaining += [u for u in record["uncertain"]
                      if _issue_key(u) not in seen]
        blocking_uncertain = [i for i in remaining
                              if i.get("type") == "uncertain"]
        after = _unresolved_keys(remaining, ledger_state, residual_after,
                                 rejected, failures_after)
        rec["unresolved_after_recovery"] = len(after)
        rec["state_hash_after"] = _state_hash(
            verified, rejected, excluded, ledger_state,
            blocking_uncertain, prior_refutations)
        print(f"{where}recovery {recoveries}: delta "
              f"{record['counts']}; unresolved {len(before)} -> "
              f"{len(after)}", flush=True)
        if (rec["state_hash_after"] in seen_hashes
                or len(after) >= len(before)):
            verdict = "fail"
            stop_reason = rec["stop_reason"] = "no_progress"
            unresolved = remaining + _deterministic_issues(
                residual_after, ledger_state, rejected, failures_after,
                label)
            # The round's issues are what remains, so shard aggregation
            # and evidence never report a gap the delta did close.
            rec["issues"] = unresolved
            rec["no_progress_basis"] = (
                "full-state hash unchanged or repeated"
                if rec["state_hash_after"] in seen_hashes else
                "unresolved set did not shrink")
            print(f"{where}recovery made no progress "
                  f"({rec['no_progress_basis']}); refusing with "
                  f"{len(after)} unresolved", flush=True)
            break
    failures = patch_raw()
    return {"sites": verified + rejected, "verified": verified,
            "rejected": rejected,
            "patch_failures": failures
            + _ledger_failures(ledger_state.get("refused")),
            "excluded": excluded, "ledger_state": ledger_state,
            "rounds": rounds, "verdict": verdict,
            "unresolved": unresolved, "stop_reason": stop_reason,
            "convergence": _convergence(rounds), "usage": usage,
            "claims": _critique_claims(ledger_state,
                                       partitioned=bool(label)),
            "critique_passes": len(rounds), "recovery_passes": recoveries}


# ------------------------------------------------------- verify / apply

def verify_sites(repo: Path, sites: list,
                 corpus_paths: set[str] | None = None
                 ) -> tuple[list[dict], list[dict]]:
    """Schema, containment, and exact-citation verification.

    Every cited old_text must be an exact substring of the cited line.
    Invalid records are returned separately and never applied.
    """
    verified, rejected, cache = [], [], {}
    if corpus_paths:
        sites, _repairs = search_floor.repair_citations(
            repo, sites, corpus_paths)
    for raw in sites:
        if not isinstance(raw, dict):
            rejected.append({"site": raw, "reason": "site is not an object"})
            continue
        site = dict(raw)
        reason = None
        required = {"file", "line", "kind", "old_text", "new_text"}
        if not required.issubset(site):
            reason = f"missing fields: {sorted(required - set(site))}"
        elif not isinstance(site["file"], str) or not site["file"]:
            reason = "file must be a non-empty string"
        elif isinstance(site["line"], bool) or not isinstance(site["line"], int) \
                or site["line"] < 1:
            reason = "line must be a positive integer"
        elif site["kind"] not in KNOWN_SITE_KINDS:
            reason = f"unknown kind: {site['kind']!r}"
        elif not isinstance(site["old_text"], str) or not site["old_text"] \
                or "\n" in site["old_text"] or "\r" in site["old_text"]:
            reason = "old_text must be non-empty single-line text"
        elif not isinstance(site["new_text"], str) \
                or "\n" in site["new_text"] or "\r" in site["new_text"]:
            reason = "new_text must be single-line text"
        else:
            normalized = posix_rel(site["file"])
            rel = Path(normalized)
            if (rel.is_absolute() or ".." in normalized.split("/")
                    or normalized.startswith(("./", "/"))
                    or re.match(r"^[A-Za-z]:/", normalized)):
                reason = "file escapes the repository"
            elif corpus_paths is not None and normalized not in corpus_paths:
                reason = "file is not among the files you include"
            else:
                site["file"] = normalized
                if normalized not in cache:
                    path = repo / rel
                    cache[normalized] = (path.read_text(encoding="utf-8").splitlines()
                                         if path.is_file() else [])
                lines = cache[normalized]
                if site["line"] > len(lines):
                    reason = "line is outside the file"
                elif site["old_text"] not in lines[site["line"] - 1]:
                    reason = "old_text not on cited line"
        if reason:
            rejected.append({**site, "reason": reason})
        else:
            verified.append(site)
    return verified, rejected


def preflight_sites(repo: Path, sites: list[dict]) -> tuple[dict[str, str], list[dict]]:
    """Simulate every edit; return no plan if any edit is unsafe."""
    failures, by_file = [], {}
    for site in sites:
        by_file.setdefault(site["file"], []).append(site)
    plan = {}
    for rel, file_sites in by_file.items():
        path = repo / rel
        try:
            original = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            failures += [{**x, "reason": f"cannot read file: {e}"} for x in file_sites]
            continue
        lines = original.splitlines(keepends=True)
        spans = {}
        seen = set()
        for site in file_sites:
            key = (site["line"], site["old_text"], site["new_text"])
            if key in seen:
                failures.append({**site, "reason": "duplicate edit"}); continue
            seen.add(key)
            idx = site["line"] - 1
            if idx >= len(lines):
                failures.append({**site, "reason": "line is outside the file"}); continue
            content = lines[idx].rstrip("\r\n")
            starts, at = [], content.find(site["old_text"])
            while at >= 0:
                starts.append(at)
                at = content.find(site["old_text"], at + 1)
            if len(starts) != 1:
                failures.append({**site, "reason":
                    "ambiguous edit: old_text occurs "
                    f"{len(starts)} times on cited line"}); continue
            span = (starts[0], starts[0] + len(site["old_text"]), site)
            if any(span[0] < old[1] and old[0] < span[1]
                   for old in spans.get(idx, [])):
                failures.append({**site, "reason": "overlapping edit"}); continue
            spans.setdefault(idx, []).append(span)
        for idx, edits in spans.items():
            ending = lines[idx][len(lines[idx].rstrip("\r\n")):]
            content = lines[idx].rstrip("\r\n")
            for start, stop, site in sorted(edits, reverse=True):
                content = content[:start] + site["new_text"] + content[stop:]
            lines[idx] = content + ending
        plan[rel] = "".join(lines)
        if rel.endswith((".py", ".pyi")):
            # Syntax gate before any test or apply: a patch that breaks
            # a file that compiled before is a patch failure recovery
            # must correct. A file already uncompilable under this
            # Python is not blamed on the patch.
            try:
                compile(original, rel, "exec")
            except SyntaxError:
                pass
            else:
                try:
                    compile(plan[rel], rel, "exec")
                except SyntaxError as e:
                    failures.append(
                        {"file": rel, "line": e.lineno,
                         "type": "syntax_error",
                         "reason": f"patched Python does not compile: {e}"})
    return ({} if failures else plan), failures


def apply_sites(repo: Path, sites: list[dict],
                expected_hashes: dict[str, str] | None = None) -> dict:
    if expected_hashes:
        changed = []
        for rel in sorted({x["file"] for x in sites}):
            path = repo / rel
            actual = (hashlib.sha256(path.read_bytes()).hexdigest()
                      if path.is_file() else None)
            if actual != expected_hashes.get(rel):
                changed.append(rel)
        if changed:
            return {"applied": 0, "changed_files": [], "failed": [
                {"file": x, "reason": "corpus hash changed before apply"}
                for x in changed]}
    plan, failures = preflight_sites(repo, sites)
    if failures:
        return {"applied": 0, "failed": failures, "changed_files": []}
    for rel, text in plan.items():
        (repo / rel).write_bytes(text.encode("utf-8"))
    return {"applied": len(sites), "failed": [],
            "changed_files": sorted(plan)}


def evaluate_gates(*, preset_mode="apply", critique=None,
                   critique_requested=0, rejected=(), failed=(),
                   validation=(), test_cmd=None, edits_applied=False,
                   commit_created=False, commit_error=None,
                   allow_unresolved=False, allow_rejected=False,
                   allow_unvalidated=False) -> dict:
    """One acceptance decision shared by CLI evidence and the plugin."""
    reasons, blockers = [], []
    verdict = (critique or {}).get("verdict", "skipped")
    if preset_mode == "audit":
        # An audit is a deliverable only if it survived its checks:
        # critique failure/error, unresolved issues, or rejected
        # citations are blocked, never "ready" (unless the user
        # explicitly allowed that exact override).
        unresolved = (critique or {}).get("unresolved") or []
        if critique_requested and verdict not in ("pass", "user_resolved") and not allow_unresolved:
            blockers.append(f"audit critique verdict is {verdict}, not pass")
        elif unresolved and not allow_unresolved:
            blockers.append(f"{len(unresolved)} unresolved critique issue(s)")
        if rejected and not allow_rejected:
            blockers.append(f"{len(rejected)} rejected finding(s)")
        elif rejected:
            reasons.append(f"{len(rejected)} rejected finding(s) remain visible")
        if failed:
            blockers.append(f"{len(failed)} failed/unsafe finding(s)")
        if not critique_requested:
            reasons.append("critique not requested")
        return {"status": "blocked" if blockers else "ready",
                "reasons": blockers + reasons, "can_apply": False,
                "can_commit": False, "can_pr": False, "audit": True,
                "overrides": {"allow_unresolved": allow_unresolved,
                              "allow_rejected": allow_rejected,
                              "allow_unvalidated": allow_unvalidated}}
    if critique_requested and verdict not in ("pass", "user_resolved") and not allow_unresolved:
        blockers.append(f"critique verdict is {verdict}, not pass")
    elif (critique or {}).get("unresolved") and not allow_unresolved:
        blockers.append(f"{len(critique['unresolved'])} unresolved "
                        "critique issue(s)")
    if rejected and not allow_rejected:
        blockers.append(f"{len(rejected)} rejected citation(s)")
    if failed:
        blockers.append(f"{len(failed)} failed/unsafe edit(s)")
    validation_failures = [x for x in validation if x.get("exit_code") != 0]
    if validation_failures:
        blockers.append("validation failed: " + ", ".join(
            x.get("name", "command") for x in validation_failures))
    if commit_error:
        blockers.append(f"commit failed: {commit_error}")
    reasons += blockers
    # Validation failure leaves a local commit for inspection, but edit
    # failures never commit. Critique/rejection failures never apply.
    pre_apply_blocked = bool(
        (critique_requested and verdict not in ("pass", "user_resolved") and not allow_unresolved)
        or ((critique or {}).get("unresolved") and not allow_unresolved)
        or (rejected and not allow_rejected) or failed)
    tests_passed = any(x.get("name") == "tests" and x.get("exit_code") == 0
                       for x in validation)
    # A plan/verify run with a test command has not run it yet: that
    # is unvalidated, not ready. can_apply still says whether the
    # plan may be applied.
    unvalidated = not tests_passed
    if not test_cmd:
        reasons.append("no test command supplied")
    elif unvalidated and not blockers:
        reasons.append("tests not run yet")
    status = "blocked" if blockers else "unvalidated" if unvalidated else "ready"
    return {
        "status": status, "reasons": reasons,
        "can_apply": not pre_apply_blocked,
        "can_commit": edits_applied and not failed,
        "can_pr": bool(edits_applied and commit_created and not blockers
                       and (tests_passed
                            or (not test_cmd and allow_unvalidated))),
        "audit": False,
        "overrides": {"allow_unresolved": allow_unresolved,
                      "allow_rejected": allow_rejected,
                      "allow_unvalidated": allow_unvalidated}}


def validation_shell(command: str, os_name: str | None = None):
    """Native shell for a user test/static command: (cmd, shell).

    Windows: the command string through cmd.exe via COMSPEC
    (shell=True) — never hardcoded `bash -lc`, which may not exist or
    may be WSL with different paths. POSIX: bash -lc when bash is
    present, else /bin/sh -c."""
    if (os_name or os.name) == "nt":
        return command, True
    bash = shutil.which("bash")
    if bash:
        return [bash, "-lc", command], False
    return [shutil.which("sh") or "/bin/sh", "-c", command], False


def run_validation(root: Path, changed_files: list[str],
                   test_cmd=None, static_cmd=None) -> list[dict]:
    """Compile changed Python in memory, then tests/static; stop early."""
    results = []
    t0 = time.time(); errors = []
    python_files = [x for x in changed_files if x.endswith((".py", ".pyi"))]
    for rel in python_files:
        try:
            compile((root / rel).read_text(encoding="utf-8"), rel, "exec")
        except (OSError, SyntaxError) as e:
            errors.append(f"{rel}: {e}")
    results.append({"name": "compile", "command": "in-memory Python compile",
                    "exit_code": 1 if errors else 0,
                    "tail": errors[-8:], "files": python_files})
    if errors:
        return results
    for name, command in (("tests", test_cmd), ("static", static_cmd)):
        if not command:
            continue
        t0 = time.time()
        shell_cmd, use_shell = validation_shell(command)
        proc = run(shell_cmd, cwd=root, shell=use_shell)
        results.append({"name": name, "command": command,
                        "exit_code": proc.returncode,
                        "tail": (proc.stdout + proc.stderr).strip().splitlines()[-8:]})
        if proc.returncode != 0:
            break
    return results


# ------------------------------------------------------------------- git

def git(repo: Path, *args, check=True):
    return run(["git", "-C", str(repo), *args], check=check)


def is_git_repo(repo: Path) -> bool:
    return bool(shutil.which("git")) and git(
        repo, "rev-parse", "--git-dir", check=False).returncode == 0


def git_head(repo: Path) -> str | None:
    proc = git(repo, "rev-parse", "--verify", "HEAD", check=False)
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def git_current_branch(repo: Path) -> str | None:
    proc = git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    name = proc.stdout.strip()
    return name if proc.returncode == 0 and name and name != "HEAD" else None


def branch_exists(repo: Path, branch: str) -> bool:
    return git(repo, "show-ref", "--verify", "--quiet",
               f"refs/heads/{branch}", check=False).returncode == 0


def _branch_problem(repo: Path, branch: str, *, refuse_existing=True):
    if git(repo, "check-ref-format", "--branch", branch,
           check=False).returncode != 0:
        return f"invalid branch name: {branch!r}"
    if refuse_existing and branch_exists(repo, branch):
        return (f"branch {branch!r} already exists; RepoProof never "
                "silently resets an existing branch — delete/rename it "
                "or pass a different --branch")
    return None


def check_readiness(repo: Path, *, branch=None, worktree=None,
                    output_paths=(), refuse_existing_branch=True) -> dict:
    """Pre-model readiness for apply-capable runs. Local only.

    Returns {ok, problems, warnings, git, head, base_branch, dirty,
    branch, branch_exists, python, shell}. Callers refuse BEFORE any
    model call (Snap intent included) when problems is non-empty, so
    a dirty tree or branch collision never costs a paid pass."""
    problems, warnings = [], []
    info = {"ok": True, "problems": problems, "warnings": warnings,
            "git": False, "head": None, "base_branch": None,
            "dirty": None, "branch": branch, "branch_exists": None,
            "python": sys.executable,
            "shell": ("cmd.exe (COMSPEC)" if os.name == "nt"
                      else (shutil.which("bash") or shutil.which("sh")
                            or "/bin/sh"))}
    if sys.version_info < (3, 9):
        problems.append(f"Python {sys.version.split()[0]} is too old; "
                         "RepoProof needs Python 3.9+")
    if not sys.executable or not Path(sys.executable).exists():
        problems.append("Python executable not found (sys.executable)")
    if os.name == "nt":
        comspec = os.environ.get("COMSPEC", "")
        if not comspec or not Path(comspec).exists():
            problems.append("Windows command shell not found (COMSPEC)")
    elif not (shutil.which("bash") or shutil.which("sh")):
        problems.append("no POSIX shell found (bash or sh) for validation")
    for raw in output_paths:
        if not raw:
            continue
        parent = Path(raw).expanduser().parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            problems.append(f"output directory not creatable: {parent} ({e})")
            continue
        if not os.access(parent, os.W_OK):
            problems.append(f"output directory not writable: {parent}")
    if (repo / ".git").exists() and not shutil.which("git"):
        problems.append("git executable not found on PATH")
    elif is_git_repo(repo):
        info["git"] = True
        info["head"] = git_head(repo)
        info["base_branch"] = git_current_branch(repo)
        status = git(repo, "status", "--porcelain").stdout.strip()
        info["dirty"] = bool(status)
        if not info["head"]:
            problems.append("git HEAD does not resolve (empty repository?); "
                            "make an initial commit first")
        elif not info["base_branch"]:
            problems.append("detached HEAD; check out a branch first so "
                            "the base branch is unambiguous")
        if status:
            problems.append("working tree is dirty; commit/stash first "
                            "(RepoProof never edits over uncommitted work; "
                            f"first entries: {status.splitlines()[:3]})")
        if branch:
            info["branch_exists"] = branch_exists(repo, branch)
            problem = _branch_problem(
                repo, branch, refuse_existing=refuse_existing_branch)
            if problem:
                problems.append(problem)
            elif info["branch_exists"]:
                warnings.append(
                    f"suggested branch {branch!r} already exists; "
                    "apply-plan will refuse it unless --branch names a "
                    "new branch")
        if worktree is not None:
            wt = worktree_path(repo, branch or "repoproof",
                               worktree if worktree != "auto" else None)
            info["worktree"] = str(wt)
            if wt.exists():
                problems.append(f"worktree path already exists: {wt}")
    info["ok"] = not problems
    return info


def ensure_clean_branch(repo: Path, branch: str) -> str:
    status = git(repo, "status", "--porcelain").stdout.strip()
    if status:
        raise RuntimeError("working tree is dirty; commit/stash first "
                           f"(first entries: {status.splitlines()[:3]})")
    problem = _branch_problem(repo, branch)
    if problem:
        raise RuntimeError(problem)
    base = git_current_branch(repo)
    git(repo, "checkout", "-b", branch)  # never -B: no silent reset
    return base


def backup_snapshot(repo: Path, branch: str) -> dict:
    """Pre-run backup: snapshot branch at HEAD + a git bundle under
    .git/repoproof-backups/. Dirty tree is refused before this (see
    ensure_clean_branch / cmd_migrate), so HEAD is the whole state."""
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    stamp = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
             + "-" + uuid.uuid4().hex[:6])
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", branch)
    snap = f"repoproof-backup/{safe}-{stamp}"
    git(repo, "branch", snap, head)  # unique name; never force-reset
    git_dir = Path(git(repo, "rev-parse", "--git-dir").stdout.strip())
    if not git_dir.is_absolute():
        git_dir = repo / git_dir
    bundle_dir = git_dir / "repoproof-backups"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    bundle = bundle_dir / f"{safe}-{stamp}.bundle"
    proc = git(repo, "bundle", "create", str(bundle), snap, check=False)
    return {"branch": snap, "head": head,
            "bundle": str(bundle) if proc.returncode == 0 else None}


def worktree_path(repo: Path, branch: str, dest: str | None) -> Path:
    if dest:
        wt = Path(dest).expanduser()
        return wt if wt.is_absolute() else repo.parent / wt
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", branch)
    return repo.parent / f"{repo.name}-repoproof-{slug}"


def make_worktree(repo: Path, branch: str, dest: str | None) -> Path:
    """Isolated worktree on a FRESH migration branch; original
    checkout is never touched. Default: sibling dir
    <repo>-repoproof-<slug>. An existing branch is refused, never
    silently reset."""
    wt = worktree_path(repo, branch, dest)
    if wt.exists():
        raise RuntimeError(f"worktree path already exists: {wt}")
    problem = _branch_problem(repo, branch)
    if problem:
        raise RuntimeError(problem)
    git(repo, "worktree", "add", "-b", branch, str(wt), "HEAD")
    return wt


def cmd_rollback(args) -> int:
    """Undo a RepoProof run: remove its worktree, delete the migration
    branch, return the main checkout to the base branch. The backup
    snapshot branch/bundle are kept unless --drop-backup."""
    repo = Path(args.repo).expanduser().resolve()
    ev = {}
    if args.evidence:
        try:
            ev = json.loads(Path(args.evidence).read_text())
        except (OSError, ValueError) as e:
            print(f"cannot read --evidence {args.evidence}: {e}",
                  file=sys.stderr)
            return 2
    branch = args.branch or ev.get("branch")
    base = args.base or ev.get("base")
    wt = args.worktree or (ev.get("safety") or {}).get("worktree")
    backup = (ev.get("safety") or {}).get("backup") or {}
    if not branch:
        print("rollback needs --branch or --evidence with a branch",
              file=sys.stderr)
        return 2
    if wt and Path(wt).exists():
        cmd = ["worktree", "remove"] + (["--force"] if args.force else []) + [str(wt)]
        proc = git(repo, *cmd, check=False)
        if proc.returncode != 0:
            print(f"worktree remove failed (dirty?): {proc.stderr.strip()[:300]}"
                  " — re-run with --force to discard", file=sys.stderr)
            return 2
        print(f"removed worktree {wt}")
    cur = git(repo, "rev-parse", "--abbrev-ref", "HEAD",
              check=False).stdout.strip()
    if cur == branch:
        status = git(repo, "status", "--porcelain").stdout.strip()
        if status and not args.force:
            print("migration branch checkout is dirty; commit/stash or "
                  "--force to discard", file=sys.stderr)
            return 2
        git(repo, "checkout", *(["-f"] if args.force else []),
            base or backup.get("branch") or "main")
        print(f"returned checkout to {base or backup.get('branch')}")
    proc = git(repo, "branch", "-D", branch, check=False)
    print(f"deleted branch {branch}" if proc.returncode == 0
          else f"branch {branch} not deleted: {proc.stderr.strip()[:200]}")
    if args.drop_backup and backup.get("branch"):
        git(repo, "branch", "-D", backup["branch"], check=False)
        if backup.get("bundle"):
            Path(backup["bundle"]).unlink(missing_ok=True)
        print("dropped backup snapshot")
    elif backup.get("branch"):
        print(f"backup kept: {backup['branch']} "
              f"(bundle: {backup.get('bundle')})")
    return 0


def github_slug(repo: Path) -> str | None:
    url = git(repo, "remote", "get-url", "origin", check=False).stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+)", url)
    return m.group(1) if m else None


def create_pr(slug: str, branch: str, base: str, title: str, body: str) -> str:
    """Open a PR via the GitHub API. Token from GITHUB_TOKEN env only."""
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise RuntimeError("GITHUB_TOKEN is not set")
    req = urllib.request.Request(
        f"https://api.github.com/repos/{slug}/pulls",
        data=json.dumps({"title": title, "head": branch, "base": base,
                         "body": body}).encode(),
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read())["html_url"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"GitHub API HTTP {e.code}: "
                           f"{e.read().decode(errors='replace')[:400]}") from e


# -------------------------------------------------------------- evidence

def cost_math(usage: dict) -> dict:
    pin = usage.get("prompt_tokens", 0)
    pout = usage.get("completion_tokens", 0)
    return {
        "prompt_tokens": pin,
        "completion_tokens": pout,
        "input_price_per_1m_usd": PRICE_IN_PER_M,
        "output_price_per_1m_usd": PRICE_OUT_PER_M,
        "estimated_cost_usd": round(pin / 1e6 * PRICE_IN_PER_M
                                    + pout / 1e6 * PRICE_OUT_PER_M, 4),
    }


def coverage_description(ev: dict) -> str:
    """Mode-aware coverage language — the only place PR/evidence prose
    describes what the model actually read. Never claims one
    whole-corpus request for closure, partitioned, cached, reused,
    audit, or blocked runs."""
    ex = ev.get("execution") or {}
    mode = ex.get("mode")
    savant_files = ex.get("savant_files") or []
    tripwire = ex.get("tripwire_only_files") or []
    shards = ex.get("shards") or []
    declared = ex.get("declared_files") or ev.get("files_in_corpus") or 0
    critique = ev.get("critique") or {}
    passes = ev.get("model_passes") or {}
    reused = ev.get("analysis_source") == "from-sites"
    parts = []
    if reused:
        src = ev.get("from_sites") or "a previous site list"
        parts.append(
            f"Site list reused from {src}; no new Savant request was "
            "made in this run, so the mode below is the included-files "
            "plan, not a model re-read.")
    if mode == "A":
        parts.append(
            f"Mode A (one pass) plan: the {declared} listed "
            "included files fit in one request."
            if reused else
            f"Mode A (one pass): Savant held the entire "
            f"listed included files ({declared} files) in one "
            "request.")
    elif mode == "B":
        parts.append(
            f"Mode B (affected code + a check of the rest): "
            + ("the affected code is " if reused else "Savant read the affected code (")
            + f"{len(savant_files)} files"
            + ("" if reused else ") in one request")
            + f"; the other {len(tripwire)} included files were "
              "scanned for warning signs, not read for meaning.")
    elif mode == "C":
        parts.append(
            f"Mode C (affected code split into parts): the affected code, "
            f"{len(savant_files)} files, was covered across "
            f"{len(shards)} parts, not in one context; "
            f"{len(tripwire)} other files were scanned for warning "
            "signs, not read for meaning.")
    elif mode == "D":
        parts.append(
            f"Mode D (everything split into parts): "
            f"all {len(savant_files)} included files were covered "
            f"across {len(shards)} parts, not in one context.")
    elif mode == "E":
        parts.append("Mode E (stopped): no model pass ran.")
    else:
        parts.append("How the job was split was not recorded.")
    cache_hits = passes.get("cache_hits") or 0
    if cache_hits:
        parts.append(
            f"{cache_hits} part result(s) were reused from the resume "
            "cache (file hashes matched); those parts were not re-sent "
            "and their earlier usage is excluded from this run's cost.")
    rounds = critique.get("rounds") or []
    if mode != "E" and (not reused or rounds or any(passes.values())):
        if rounds:
            where = {"A": "re-read the same included files",
                     "B": "re-read the affected code"}.get(mode)
            if mode in ("C", "D"):
                parts.append(
                    "Second pass: each part was checked, then the parts "
                    "were compared with each other (that comparison did "
                    f"not re-read the files), result "
                    f"{critique.get('verdict')}, "
                    f"{len(critique.get('unresolved') or [])} unresolved "
                    "issue(s).")
            else:
                parts.append(
                    f"Second pass: {len(rounds)} round(s) looking for faults "
                    f"{where or 'ran'}, result {critique.get('verdict')}, "
                    f"{len(critique.get('unresolved') or [])} unresolved "
                    "issue(s); checking and any recovery are additional "
                    "model passes beyond the first pass.")
        elif not ev.get("critique_requested_rounds"):
            parts.append("No second checking pass ran (disabled or not requested).")
        if passes:
            parts.append(
                f"Model passes this run: {passes.get('enumeration', 0)} "
                f"first, {passes.get('critique', 0)} checking"
                + (f", {passes['recovery']} recovery"
                   if passes.get("recovery") else "")
                + (f", {passes['reconciliation']} comparing the parts" if passes.get("reconciliation") else "")
                + ".")
    if ev.get("preset_mode") == "audit":
        parts.append("Audit mode: findings only; nothing was applied.")
    if ev.get("mode") == "plan-only":
        parts.append("Plan only: no repo code was written, and no "
                     "branch, worktree, or commit was created.")
    if ev.get("approved_site_ids") is not None and ev.get("mode") in (
            "apply-plan", "finalize-plan"):
        approved = len(ev.get("approved_site_ids") or [])
        parts.append(
            f"The user approved {approved} of "
            f"{ev.get('verified_sites', approved)} verified site(s); "
            "rejected or unapproved sites were not applied.")
    gates = ev.get("gates") or {}
    if gates.get("status") == "blocked":
        parts.append(
            "Safety checks stopped this run"
            + ("; edits were not applied." if not ev.get("applied")
               else "; it is not ready to merge."))
    return " ".join(parts)


def pr_description(ev: dict) -> str:
    approved = ev.get("approved_sites")
    kinds = (dict(Counter(x.get("kind", "?") for x in approved))
             if approved else ev.get("site_kinds") or {})
    kind_rows = "\n".join(f"| {k} | {v} |" for k, v in
                          sorted(kinds.items(), key=lambda x: -x[1])) or "| - | 0 |"
    tests = ev.get("tests") or {}
    test_line = ("not run" if not tests else
                 f"`{tests.get('command')}` → exit {tests.get('exit_code')}")
    caveats = "\n".join(f"- {c}" for c in ev.get("caveats", [])) or "- none"
    maps = ev.get("maps") or ({ev["old"]: ev["new"]} if ev.get("old") else {})
    real = {o: n for o, n in maps.items() if o != n}
    identity = [o for o, n in maps.items() if o and o == n]
    map_str = (", ".join(f"`{o}` → `{n}`" for o, n in real.items())
               or (", ".join(f"retire `{o}`" for o in identity)
                   if ev.get("preset") == "config-cleanup" and identity
                   else None)
               or ev.get("goal") or ev.get("preset_title", ""))
    preset_line = ""
    if ev.get("run_id"):
        preset_line += (f"**Run:** `{ev['run_id']}` "
                        f"({ev.get('created_at', 'time not recorded')})\n")
    if ev.get("intent"):
        i = ev["intent"]
        preset_line += (f"**Intent:** {i['method']} classified the "
                        f"free-text goal as {i['preset']} "
                        f"({i['confidence']:.0%}); user confirmed "
                        f"scope/contract before the pass.\n")
    sf = ev.get("safety") or {}
    if ev.get("applied") or sf.get("backup") or sf.get("worktree"):
        bk = (sf.get("backup") or {}).get("branch", "none")
        preset_line += (f"**Safety:** backup snapshot `{bk}` before "
                        f"applying; dirty tree refused; "
                        + (f"applied in isolated worktree "
                           f"`{sf['worktree']}`; " if sf.get("worktree")
                           else "applied on a branch, base untouched; ")
                        + "no auto-merge — rollback: `repoproof "
                          "rollback --evidence repoproof-evidence.json`.\n")
    if ev.get("preset"):
        preset_line += (f"\n**Preset:** {ev['preset']} "
                       f"({ev.get('preset_mode', 'apply')} mode) — "
                       f"{ev.get('preset_title', '')}\n"
                       f"**Goal:** {ev.get('goal', '')}\n")
    baseline = ev.get("baseline") or {}
    cost = ev.get("cost") or {}
    tokens_label = ("Prompt tokens (recorded for reused site list)"
                    if ev.get("analysis_source") == "from-sites"
                    else "Prompt tokens (all model passes this run)")
    noun = "audit" if ev.get("preset_mode") == "audit" else "migration"
    return f"""## RepoProof {noun}: {map_str}
{preset_line}
A {noun} over the files included, with a record you can check (evidence,
not a guarantee). {coverage_description(ev)}
Every edit below was verified against its cited line before applying.
**Safety checks:** {ev.get('gates', {}).get('status', 'not recorded')} — {'; '.join(ev.get('gates', {}).get('reasons', [])) or 'all required checks passed'}.
**Files included:** {(ev.get('corpus') or {}).get('scope', 'not recorded')}; {ev.get('files_in_corpus', 0)} files; sha256 `{(ev.get('corpus') or {}).get('sha256', '')}`.

| | |
|---|---|
| Direct-call grep `\\.{ev.get('old', '')}\\(` | **{baseline.get('naive_call_grep_lines', 0)} lines** |
| Verified sites found | **{ev.get('verified_sites', 0)}** |
| Hidden from call-site grep | **{ev.get('hidden_from_grep', 0)}** |
| Applied / failed | {ev.get('applied', 0)} / {len(ev.get('failed') or [])} |
| Rejected (unverified citation) | {len(ev.get('rejected') or [])} |
| Files changed | {ev.get('files_changed', 0)} |
| {tokens_label} | {cost.get('prompt_tokens', 0):,} |
| Estimated inference cost | ${cost.get('estimated_cost_usd', 0):.2f} (BYOK, ${PRICE_IN_PER_M:.2f}/1M input) |
| Tests | {test_line} |

### Sites by kind
| kind | count |
|---|---|
{kind_rows}

### Caveats
{caveats}

Generated by [RepoProof](https://github.com/nkaravadi/repoproof) —
included-files migrations with auditable evidence. Built with SubQ Savant.
"""


# ------------------------------------------------------- plan / apply
PLAN_SCHEMA = "repoproof.plan/1"


def _suggested_branch(branch_arg, maps, preset_id):
    if branch_arg:
        return branch_arg
    real = {o: n for o, n in maps.items() if o != n}
    if len(real) == 1:
        old, new = next(iter(real.items()))
        return f"repoproof/{old}-to-{new}"
    return f"repoproof/{preset_id if preset_id != 'auto' else 'migration'}"


def _assign_site_ids(verified):
    ordered = sorted(verified, key=lambda x: (
        x.get("file", ""), x.get("line", 0), x.get("old_text", ""),
        x.get("new_text", "")))
    for i, site in enumerate(ordered, 1):
        site["id"] = f"s{i:04d}"
    return ordered


def _uncertain_items(rejected, patch_failures, critique):
    out = []
    for source, items in (
            ("rejected_citation", rejected or []),
            ("patch_failure", patch_failures or []),
            ("critique_unresolved", (critique or {}).get("unresolved") or [])):
        for item in items:
            d = dict(item) if isinstance(item, dict) else {"item": item}
            d.setdefault("reason", d.get("detail") or d.get("type") or source)
            d["uncertain_source"] = source
            out.append(d)
    return out


def _commit_message(preset_id, maps, goal, target, title, count):
    real = {o: n for o, n in (maps or {}).items() if o != n}
    what = (", ".join(f"{o} -> {n}" for o, n in real.items())
            or goal or target or title or preset_id)
    return f"RepoProof [{preset_id}]: {what} ({count} verified sites)"


def _write_text(path, text):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _write_evidence_files(evidence, evidence_path, pr_path=None):
    _attach_failure(evidence)
    evidence["coverage"] = coverage_description(evidence)
    body = pr_description(evidence)
    evidence["pr_body"] = body
    _write_text(evidence_path, json.dumps(evidence, indent=1))
    if pr_path:
        _write_text(pr_path, body)
    return body


# ------------------------------------------------- failure + guided retry
# One plain-language explanation for every terminal stop, stored in the
# run receipt (evidence["failure"]) and shown by CLI and VS Code alike,
# plus the context a user-guided retry carries. A retry is a fresh
# no-write analysis (plan-only, or verify-only for audits), never a
# resume of model state: the deterministic occurrence list, line
# checks, critique, uncertainty refusal and approval all run again, so
# user guidance can clarify intent but can never waive a check.
RECOVERY_RULES = [
    "User guidance clarifies intent only (for example which symbol is "
    "meant, what is in scope, or how old-version documentation should "
    "be treated).",
    "It does not override the deterministic occurrence list, exact "
    "line checks, critique, refusal on anything unresolved, audit-only "
    "limits, or the user's separate approval before any edit is applied.",
    "If guidance conflicts with the code or with these rules, mark the "
    "affected places uncertain instead of guessing.",
]
RETRY_NOTE = (
    "Explicit decisions on the places listed resume the saved run "
    "with no model call, when the files are unchanged and "
    "nothing else is unresolved. Free-text guidance or a changed "
    "scope runs a fresh analysis and uses SubQ credit again. The original receipt is kept, nothing is applied "
    "by the retry itself, and guidance cannot skip an unresolved "
    "place.")


def _scrub_secrets(text) -> str:
    """Keep keys out of receipts, prompts and messages, even if an API
    error body or a pasted guidance note contains one."""
    s = str(text or "")
    for name in ("SUBQ_API_KEY", "GITHUB_TOKEN"):
        value = os.environ.get(name)
        if value and len(value) >= 8:
            s = s.replace(value, "[redacted]")
    s = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [redacted]", s)
    s = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}", "[redacted]", s)
    s = re.sub(r"(?i)\b(api[_-]?key|access[_-]?token|token|secret|"
               r"password)(\s*[:=]\s*)\S+", r"\1\2[redacted]", s)
    return s


def _plain_failure_reason(reason) -> str:
    r = _scrub_secrets(reason).strip()
    low = r.lower()
    n = re.match(r"(\d+)\s", r)
    count = f"{n.group(1)} " if n else ""
    if "critique verdict is error" in low or "critique/recovery loop failed" in low:
        return ("A safety check could not finish, so RepoProof would "
                "not trust the result.")
    if "critique verdict is" in low:
        return ("A second check found problems that automatic recovery "
                "could not settle.")
    if "unresolved critique" in low:
        return (f"{count}question(s) remained unresolved after "
                "automatic recovery.")
    if "rejected citation" in low or "rejected finding" in low:
        return (f"{count}proposed place(s) did not match the real text "
                "on the cited line.")
    if "failed/unsafe" in low:
        # The gate count is failure records, not places (one ledger
        # refusal can name three occurrences), so do not print it as
        # a place count; the unresolved list below is exact.
        return ("Some listed occurrences or edits were undecided, "
                "uncertain, or unsafe to apply. The exact places are "
                "listed below.")
    if "validation failed" in low or "commit blocked: validation" in low:
        return "A check you supplied (tests or static analysis) failed."
    if "working tree is dirty" in low or "became dirty" in low:
        return ("The repository has uncommitted changes. RepoProof "
                "never edits over uncommitted work — commit or stash "
                "them first.")
    if "subq_api_key is not set" in low:
        return "No SubQ API key was available, so no model call was made."
    if "http 401" in low or "http 403" in low:
        return "SubQ rejected the API key or this request's access."
    if "http 429" in low or "rate limit" in low or "concurrent" in low:
        return "SubQ was busy or rate-limited and the pass did not finish."
    if "finish_reason=length" in low or "output limit" in low \
            or "truncated" in low:
        return ("The model's answer was cut off before it finished, so "
                "RepoProof refused to use part of an answer.")
    if "no content" in low:
        return "SubQ returned no answer for one pass."
    if "invalid json" in low or "no sites list" in low \
            or "not an object" in low:
        return "The model's answer could not be read safely."
    if "network error" in low:
        return "RepoProof could not reach SubQ, or the connection dropped."
    if "mode e" in low or "ceiling" in low or "oversized" in low:
        return ("The files included were too large for a safe run as "
                "configured. Nothing was truncated.")
    if "head changed" in low or "hash mismatch" in low \
            or "changed since" in low:
        return "The code changed after the plan was made."
    if "already exists" in low:
        return "A branch or worktree with that name already exists."
    if "no verified sites" in low:
        return "No proposed edit survived the exact line checks."
    if "commit failed" in low:
        return "Git could not create the local commit."
    if "audit" in low and ("cannot" in low or "findings only" in low):
        return "This is an audit: findings only, never applied."
    return r[:500]


def _failure_item(item, source):
    if not isinstance(item, dict):
        return {"where": None, "detail": _scrub_secrets(item)[:500],
                "source": source}
    file, line = item.get("file"), item.get("line")
    where = (f"{file}:{line}" if file and line else
             str(file) if file else None)
    detail = (item.get("detail") or item.get("reason")
              or item.get("type") or source)
    out = {"where": where, "detail": _scrub_secrets(detail)[:500],
           "source": item.get("uncertain_source") or item.get("type")
           or source}
    for key in ("id", "ledger_id", "match", "old_text"):
        if item.get(key):
            out[key] = _scrub_secrets(item[key])[:200]
    return out


def _failure_items(ev):
    items, seen = [], set()

    def add(item, source):
        row = _failure_item(item, source)
        key = (row["where"], row["detail"])
        if key not in seen:
            seen.add(key)
            items.append(row)

    floor = ev.get("search_floor") or {}
    floors = [floor] + [x for x in floor.get("shards") or []
                        if isinstance(x, dict)]
    for one in floors:
        classes = one.get("classifications") or {}
        for entry in one.get("uncovered_entries") or []:
            if isinstance(entry, dict):
                reason = (classes.get(entry.get("id")) or {}).get("reason")
                add({**entry, "reason": reason or
                     "this listed occurrence was not decided"},
                    "undecided occurrence")
    for item in ev.get("uncertain") or []:
        add(item, "uncertain")
    for item in (ev.get("critique") or {}).get("unresolved") or []:
        add(item, "unresolved check")
    for item in ev.get("failed") or []:
        # The ledger's ID-only summary strings add nothing once the
        # exact locations above are listed.
        if isinstance(item, dict) and item.get("type") == "ledger_refused" \
                and any(x["where"] for x in items):
            continue
        add(item, "failed check")
    for check in ev.get("validation") or []:
        if isinstance(check, dict) and check.get("exit_code") != 0:
            tail = "; ".join(str(x) for x in (check.get("tail") or [])[-3:])
            add({"reason": f"{check.get('name', 'check')} exited "
                           f"{check.get('exit_code')}"
                           + (f": {tail}" if tail else "")},
                "your check")
    # One item per place: the ledger, residual scan and critique often
    # name the same line, and ID-only summary strings help nobody once
    # the exact locations are listed.
    if any(x["where"] for x in items):
        items = [x for x in items if x["where"] or not any(
            w in x["detail"].lower() for w in
            ("ledger entries", "ledger entries block", "uncovered ledger"))]
    if ev.get("error"):
        items = [x for x in items
                 if x["where"] or x["detail"] != _scrub_secrets(ev["error"])]
    merged, by_where = [], {}
    for item in items:
        if item["where"] and item["where"] in by_where:
            first = by_where[item["where"]]
            if item["detail"] not in first["detail"]:
                first["detail"] = (first["detail"] + "; also: "
                                   + item["detail"])[:600]
            for key in ("id", "ledger_id", "match"):
                first.setdefault(key, item[key]) if item.get(key) else None
            continue
        if item["where"]:
            by_where[item["where"]] = item
        merged.append(item)
    return merged


def _missed_patterns(ev):
    patterns = []
    for round_ in (ev.get("critique") or {}).get("rounds") or []:
        for pattern in round_.get("missed_patterns") or []:
            text = _scrub_secrets(pattern).strip()
            if text and text not in patterns:
                patterns.append(text[:300])
    return patterns[:20]


def _next_actions(ev, blob, items):
    """Concrete, calm next steps for this failure — with one-tap
    suggested decisions where a decision is actually the user's to
    make. A suggestion only fills in guidance (and, for old-version
    text, the existing explicit docs policy); every check reruns."""
    text = blob + " " + " ".join(
        f"{x.get('where') or ''} {x.get('detail') or ''}"
        for x in items).lower()
    actions = []

    def add(id_, label, detail, decision=None, policy=None):
        if id_ not in {x["id"] for x in actions}:
            actions.append({"id": id_, "label": label, "detail": detail,
                            "decision": decision,
                            "docs_history_policy": policy})

    old_docs = [x for x in items if any(
        w in f"{x.get('detail') or ''}".lower() for w in
        ("docs/history", "old-version", "old version", "compatibility",
         "historical", "changelog"))]
    if old_docs or "docs/history" in text:
        n = len(old_docs) or "Some"
        add("keep-history", "Keep old-version text as history",
            f"{n} line(s) mention an old version. Keeping them means "
            "the old name stays there on purpose, with that reason "
            "recorded.",
            "My decision: keep the old-version / compatibility text "
            "listed above as history. Leave those lines alone and "
            "record that reason for each one.", policy="preserve")
        add("rename-history", "Rename old-version text too",
            "Use the new name everywhere, including those lines.",
            "My decision: rename the old-version / compatibility text "
            "listed above too. Treat those lines as in scope.")
    if "dirty" in text:
        add("clean-tree", "Commit or stash, then retry",
            "Your uncommitted work is safe and untouched. RepoProof "
            "will not edit over it.")
    if any(x in text for x in ("api_key", "http 401", "http 403")):
        add("check-key", "Check the SubQ key, then retry",
            "In VS Code: RepoProof: Set SubQ API Key. The key is never "
            "put in the receipt or the recovery prompt.")
    if any(x in text for x in ("429", "rate", "network error",
                               "no content")):
        add("wait-retry", "Wait a moment, then retry",
            "This looks temporary. Nothing was written.")
    if any(x in text for x in ("truncated", "output limit",
                               "finish_reason=length", "invalid json")):
        add("smaller-scope", "Retry, or narrow the scope first",
            "A smaller included area gives the answer room to finish. "
            "RepoProof refused part of an answer rather than use it.",
            "My decision: keep the same task. Be compact, decide every "
            "listed occurrence, and do not add commentary.")
    if any(x in text for x in ("mode e", "ceiling", "oversized")):
        add("narrow", "Narrow the files included",
            "Point RepoProof at the package that owns the change, or "
            "let it split a large job into parts. Nothing "
            "was cut off.")
    if any(x in text for x in ("dynamic", "getattr", "dispatch",
                               "constructed", "string")):
        add("name-dispatch", "Name the dynamic dispatch",
            "For example: \"names are built in registry.py as "
            "'on_' + event, and handlers live in handlers/\".",
            "My decision: the dynamic dispatch works like this: "
            "[describe where names are built and where handlers live]")
    if "validation failed" in text or "exited" in text:
        add("explain-tests", "Look at the failing check, then say "
            "what should happen",
            "The edits are left for inspection, uncommitted. Tell "
            "RepoProof the expected behavior and it will plan again "
            "from the clean code.",
            "My decision: the failing check should pass because "
            "[expected behavior].")
    if any(x in text for x in ("head changed", "hash mismatch",
                               "changed since")):
        add("fresh-plan", "Plan again against the current code",
            "The old plan no longer matches the files, so it was not "
            "used.")
    if "no verified sites" in text:
        add("check-symbol", "Check the symbol and scope",
            "The name may be spelled differently, or the files "
            "included may not contain it.",
            "My decision: the symbol I mean is [exact name], defined "
            "in [file].")
    if any(x.get("where") for x in items):
        add("decide-places", "Decide the places listed",
            "The recovery prompt below already names each one. Add a "
            "short decision where you know the answer; leave the rest "
            "and RepoProof will check again and stop if still unsure.")
    add("edit-prompt", "Edit the recovery prompt",
        "It is written for you from this run — change anything, add "
        "the rule only you know, then retry.")
    return actions


def generate_recovery_prompt(ev, failure=None):
    """The recovery prompt the tool writes from the receipt: task, why
    it stopped, every unresolved place with its ID, missed patterns,
    and the decisions only the user can make. Never a blank box."""
    failure = failure or ev.get("failure") or failure_explanation(ev) or {}
    request = ev.get("request") or {}
    maps = request.get("maps") or ev.get("maps") or {}
    task = (", ".join(f"{o} -> {n}" for o, n in maps.items() if o != n)
            or request.get("goal") or ev.get("goal")
            or ev.get("preset_title") or ev.get("preset") or "the task")
    lines = [
        f"RepoProof recovery — {task}",
        "",
        "Why the last run stopped:",
    ]
    lines += [f"- {x}" for x in failure.get("why") or []]
    lines += ["", failure.get("writes") or "", "",
              "Places that still need a decision:"]
    items = failure.get("unresolved") or []
    if not items:
        lines.append("- None were named; the stop above is the whole "
                     "problem (for example the key, the tree, or the "
                     "connection).")
    for i, item in enumerate(items[:100], 1):
        ident = item.get("id") or item.get("ledger_id")
        lines.append(
            f"{i}. " + (f"[{ident}] " if ident else "")
            + (f"{item['where']} — " if item.get("where") else "")
            + f"{item.get('detail') or 'unresolved'}")
        lines.append("   My decision: ")
    if len(items) > 100:
        lines.append(f"...and {len(items) - 100} more in the receipt; "
                     "a general rule below can cover them.")
    patterns = failure.get("missed_patterns") or _missed_patterns(ev)
    if patterns:
        lines += ["", "Kinds of places the check thought may be missed:"]
        lines += [f"- {x}" for x in patterns]
    lines += [
        "",
        "Questions only you can answer (delete what does not apply):",
        "- Which symbol or API do you mean, if names look alike?",
        "- What is in and out of scope (packages, tests, generated "
        "files, documentation)?",
        "- Old-version text: keep it as history, or rename it too?",
        "- Any dynamic dispatch (names built as strings)? Where?",
        "",
        "Your rule, in your words:",
        "",
        "RepoProof will decide every listed occurrence again, check "
        "every edit against the real line, and stop again if anything "
        "is still unresolved. Your decisions are recorded as yours, "
        "separate from what the checks verified.",
    ]
    return "\n".join(lines)


def failure_explanation(ev):
    """Plain-language why for a stopped run, or None if it did not stop.

    Stored in the receipt so CLI, VS Code and a later retry all read
    the same explanation instead of re-deriving one from gate codes."""
    ev = ev or {}
    gates = ev.get("gates") or {}
    reasons = [str(x) for x in (ev.get("refusal") or [])]
    reasons += [x for x in gates.get("reasons") or []
                if x not in reasons]
    if ev.get("error"):
        reasons.insert(0, str(ev["error"]))
    if gates.get("status") != "blocked" and not ev.get("refusal") \
            and not ev.get("error"):
        return None
    why = []
    for reason in reasons:
        plain = _plain_failure_reason(reason)
        if plain and plain not in why and "not run yet" not in plain \
                and "no test command" not in plain:
            why.append(plain)
    if not why:
        why = ["RepoProof stopped rather than guess."]
    applied = ev.get("applied") or 0
    if applied:
        writes = (f"{applied} approved edit(s) were applied"
                  + (f" in {ev['apply_root']}" if ev.get("apply_root")
                     else "")
                  + (" and committed locally." if ev.get("commit_created")
                     else "; they were left uncommitted for inspection. "
                          "No commit, push or pull request was made."))
    else:
        writes = ("No repository files were changed. No branch, "
                  "worktree, commit, push or pull request was created "
                  "by this run; only this receipt was written.")
    blob = " ".join(reasons).lower()
    clarify = []
    if any(x in blob for x in ("dirty", "already exists", "head changed",
                               "hash mismatch")):
        clarify.append("Fix the repository state named above first; "
                       "guidance cannot waive it.")
    if any(x in blob for x in ("api_key", "http 401", "http 403")):
        clarify.append("Check the SubQ API key first.")
    if any(x in blob for x in ("mode e", "ceiling", "oversized")):
        clarify.append("Narrow the files included, or allow the "
                       "automatic splitting into parts.")
    clarify += [
        "Say which symbol or API you mean when names look alike.",
        "Say what is in and out of scope (packages, tests, generated "
        "files, documentation).",
        "Decide old-version or compatibility text: update it, or keep "
        "it as history.",
        "Answer any specific places listed below.",
    ]
    items = _failure_items(ev)
    failure = {
        "stopped": True,
        "title": "RepoProof stopped — here is why",
        "why": why,
        "what_it_means": (
            "This is RepoProof refusing to guess, not a broken "
            "repository. " + writes),
        "technical_reasons": [_scrub_secrets(x)[:500] for x in reasons],
        "unresolved": items,
        "missed_patterns": _missed_patterns(ev),
        "writes": writes,
        "you_can_clarify": clarify,
        "next_actions": _next_actions(ev, blob, items),
        "retryable": bool(ev.get("request")),
        "retry": {"mode": "fresh no-write analysis",
                  "note": RETRY_NOTE, "rules": RECOVERY_RULES},
    }
    failure["recovery_prompt"] = generate_recovery_prompt(ev, failure)
    return failure


def _attach_failure(evidence):
    failure = failure_explanation(evidence)
    if failure:
        evidence["failure"] = failure
    else:
        evidence.pop("failure", None)
    closure = _recovery_closure(evidence) \
        if "_recovery_closure" in globals() else None
    if closure:
        evidence["recovery_closure"] = closure
    return evidence


def _print_failure(evidence):
    failure = evidence.get("failure")
    if not failure:
        return
    print(f"\n{failure['title']}:", file=sys.stderr)
    for line in failure["why"]:
        print(f"  - {line}", file=sys.stderr)
    for item in failure["unresolved"][:20]:
        print(f"  - {item['where'] + ' — ' if item['where'] else ''}"
              f"{item['detail']}", file=sys.stderr)
    if len(failure["unresolved"]) > 20:
        print(f"  - and {len(failure['unresolved']) - 20} more in the "
              "receipt", file=sys.stderr)
    print(f"  {failure['writes']}", file=sys.stderr)
    print("  What you can do:", file=sys.stderr)
    for action in failure.get("next_actions") or []:
        print(f"  - {action['label']}: {action['detail']}",
              file=sys.stderr)
    if failure["retryable"]:
        print("  Retry with guidance: repoproof retry "
              "--from-evidence <this receipt> --guidance \"...\" "
              "(explicit decisions resume the saved run; see retry --help)",
              file=sys.stderr)


def _request_snapshot(args, repo, maps, branch):
    """The original task, for a guided retry. No keys, and deliberately
    no allow-*/create-pr/direct-apply flags: a retry re-runs every
    check and never applies by itself."""
    return {
        "repo": str(repo), "preset": args.preset, "maps": dict(maps),
        "goal": getattr(args, "goal", None),
        "target": getattr(args, "target", None),
        "scope": getattr(args, "scope", None),
        "contract": getattr(args, "contract", None),
        "path_prefix": getattr(args, "path_prefix", None),
        "include": list(getattr(args, "include", None) or []),
        "exclude": list(getattr(args, "exclude", None) or []),
        "max_corpus_tokens": getattr(args, "max_corpus_tokens",
                                     DEFAULT_MAX_CORPUS_TOKENS),
        "execution_mode": getattr(args, "execution_mode", "auto"),
        "docs_history_policy": getattr(args, "docs_history_policy",
                                       "ask") or "ask",
        "test_cmd": getattr(args, "test_cmd", None),
        "static_cmd": getattr(args, "static_cmd", None),
        "branch": branch, "base": getattr(args, "base", None),
        "critique_rounds": getattr(args, "critique_rounds",
                                   DEFAULT_CRITIQUE_ROUNDS),
        "critique_token_budget": getattr(args, "critique_token_budget", 0),
        "no_critique": bool(getattr(args, "no_critique", False)),
        "max_tokens": getattr(args, "max_tokens", 65536),
        "cache_dir": getattr(args, "cache_dir", None),
        "intent": getattr(args, "intent", "auto"),
    }


def build_recovery_context(previous, guidance, suggested=None):
    """What a retry adds to the change spec: why the last run stopped,
    the exact unresolved places, and the user's guidance — bounded,
    secret-scrubbed, and explicitly unable to waive any check."""
    failure = previous.get("failure") or failure_explanation(previous) or {}
    unresolved = failure.get("unresolved") or []
    return {
        "previous_run_id": previous.get("run_id"),
        "previous_run_stopped_because": failure.get("why") or [],
        "unresolved_places": unresolved[:100],
        "unresolved_places_omitted": max(0, len(unresolved) - 100),
        "missed_patterns": failure.get("missed_patterns") or [],
        # The user-reviewed recovery prompt, recorded as the user's
        # decisions — distinct from anything the checks verified.
        "user_decisions": {
            "suggested_action": (suggested or {}).get("id"),
            "suggested_label": (suggested or {}).get("label"),
            "recovery_prompt": _scrub_secrets(guidance).strip()[:12000],
            "basis": "user-decided, not model-verified"},
        "user_guidance": _scrub_secrets(guidance).strip()[:12000],
        "rules": RECOVERY_RULES,
        "instruction": (
            "This is a fresh run of the same task after the stop above. "
            "Decide every listed occurrence again, answer the "
            "unresolved places explicitly, and use the user guidance "
            "only to resolve what the task means."),
    }


def _recovery_closure(evidence):
    """N unresolved -> M, after a guided retry. Closed means the fresh
    run's own checks passed; terminal names exactly what remains.
    The critique/delta-recovery loop inside the run is what loops —
    until clean, no progress, a cap, or an API/auth error."""
    recovery = evidence.get("recovery")
    if not recovery:
        return None
    previous = recovery.get("unresolved_places") or []
    previous_n = len(previous) + (
        recovery.get("unresolved_places_omitted") or 0)
    failure = evidence.get("failure")
    remaining = (failure or {}).get("unresolved") or []
    remaining_wheres = {x.get("where") for x in remaining if x.get("where")}
    closed = [x for x in previous
              if not x.get("where") or x["where"] not in remaining_wheres] \
        if failure else list(previous)
    critique = evidence.get("critique") or {}
    return {
        "previous_unresolved": previous_n,
        "current_unresolved": len(remaining),
        "status": "terminal" if failure else "closed",
        "stop_reason": (critique.get("stop_reason")
                        or ("error" if evidence.get("error") else None)
                        or ("blocked" if failure else "clean")),
        "closed_places": closed,
        "remaining_places": remaining,
        "note": ("Every place the last run named was decided again and "
                 "the checks passed." if not failure else
                 "The retry stopped again rather than guess; the "
                 "remaining places are named above and a new recovery "
                 "prompt was written from this run."),
    }


def _resume_with_decisions(previous, failure, decisions, guidance,
                           suggested=None):
    """Close a saved run from explicit per-place user decisions.

    Zero model calls, and only when it is provably the same run: every
    included file still hashes to the receipt, every unresolved place
    has a ledger id and an explicit keep/rename decision, critique
    raised nothing beyond those places, and no citation or edit was
    rejected. Sites are re-verified against the real lines and the
    patch preflight runs again. Returns (evidence, None) or
    (None, why a fresh run is needed). User decisions stay labelled
    user-decided; critique becomes "user_resolved", never "pass".
    """
    import copy as _copy
    ev = _copy.deepcopy(previous)
    repo = Path((ev.get("request") or {}).get("repo") or ev.get("repo") or "")
    floor = ev.get("search_floor") or {}
    ledger = {e["id"]: e for e in floor.get("ledger") or []}
    unresolved = failure.get("unresolved") or []
    ids = [x.get("ledger_id") or x.get("id") for x in unresolved]
    if not repo.is_dir() or not ledger or not ids or not all(ids):
        return None, "the saved run has no complete ledger state"
    if set(ids) != set(decisions) or not set(ids) <= set(ledger):
        return None, "decisions do not cover exactly the unresolved places"
    if ev.get("rejected"):
        return None, "rejected citations need a fresh analysis"
    if any((f or {}).get("type") != "ledger_refused"
           for f in ev.get("failed") or []):
        return None, "failed edits beyond the undecided places"
    places = {(ledger[i]["file"], ledger[i]["line"]) for i in ids}
    for issue in (ev.get("critique") or {}).get("unresolved") or []:
        if issue.get("type") == "ledger_refused":
            continue
        if (issue.get("ledger_id") in decisions
                or (issue.get("file"), issue.get("line")) in places):
            continue
        return None, "critique raised issues beyond the decided places"
    for x in (ev.get("corpus") or {}).get("files") or []:
        path = repo / x["path"]
        if (not path.is_file() or hashlib.sha256(
                path.read_bytes()).hexdigest() != x.get("sha256")):
            return None, f"files changed since the run ({x['path']})"
    sites = list(ev.get("sites") or [])
    excluded = list(ev.get("excluded") or [])
    classifications = dict(floor.get("classifications") or {})
    for lid, choice in sorted(decisions.items()):
        e = ledger[lid]
        if choice == "keep":
            classifications[lid] = {
                "verdict": "out",
                "reason": "user-decided: keep this place as it is"}
            row = [e["file"], e["line"], e.get("match") or e.get("term"),
                   "user-decided: keep this place as it is"]
            if row not in excluded:
                excluded.append(row)
        else:
            classifications[lid] = {"verdict": "in",
                                    "reason": "user-decided: rename"}
            sites.append({
                "file": e["file"], "line": e["line"],
                "kind": "doc" if e["file"].rsplit(".", 1)[-1]
                        in ("rst", "md", "txt") else "call",
                "old_text": e.get("match") or e["term"],
                "new_text": e["new"], "ledger_id": lid,
                "id": f"s{len(sites) + 1:04d}", "user_decided": True})
    verified, rejected = verify_sites(
        repo, sites, {x["path"] for x in
                      (ev.get("corpus") or {}).get("files") or []})
    _plan, patch_failures = preflight_sites(repo, verified)
    if rejected or patch_failures:
        return None, "saved sites no longer pass the line checks"
    floor.update({"classifications": classifications, "uncovered": [],
                  "uncovered_entries": [], "refused": []})
    critique = ev.get("critique") or {}
    critique.update({"verdict": "user_resolved", "unresolved": [],
                     "stop_reason": "user_decisions_resumed"})
    ev.update({
        "run_id": new_run_id(), "created_at": utc_now_iso(),
        "sites": verified, "excluded": excluded, "uncertain": [],
        "failed": [], "rejected": [], "critique": critique,
        "search_floor": floor, "sites_found": len(verified),
        "verified_sites": len(verified),
        "recovery": build_recovery_context(previous, guidance,
                                           suggested=suggested),
        "resume": {"model_calls": 0, "previous_run_id":
                   previous.get("run_id"),
                   "decisions": dict(decisions),
                   "basis": "explicit user decisions on the saved run; "
                            "files hash-identical, line checks and "
                            "patch preflight re-run, critique not "
                            "re-run and not relabelled pass"}})
    ev["gates"] = evaluate_gates(
        preset_mode=ev.get("preset_mode") or "apply", critique=critique,
        critique_requested=ev.get("critique_requested_rounds") or 0,
        rejected=[], failed=[], validation=[],
        test_cmd=ev.get("test_cmd"))
    ev.pop("failure", None)
    _attach_failure(ev)
    ev["pr_body"] = pr_description(ev)
    ev["coverage"] = coverage_description(ev)
    return ev, None


def cmd_retry(args) -> int:
    """Retry a stopped run with the recovery prompt RepoProof wrote.

    Fresh no-write analysis only: plan-only for apply-capable presets,
    verify-only for audits, whatever the original path was. The
    original receipt is never overwritten, no allow-*/direct-apply
    flag is carried, critique/delta recovery always runs, and the
    user's decisions are recorded as theirs, separate from what the
    checks verified."""
    previous, error = _load_json(args.from_evidence, "--from-evidence")
    if error or not isinstance(previous, dict):
        print(error or "that run record could not be read", file=sys.stderr)
        return 2
    failure = previous.get("failure") or failure_explanation(previous)
    if not failure:
        print("that run did not stop; there is nothing to recover",
              file=sys.stderr)
        return 2
    if args.print_prompt:
        print(failure.get("recovery_prompt")
              or generate_recovery_prompt(previous, failure))
        return 0
    request = previous.get("request")
    if not request:
        print("that older run record and does not record "
              "the original task; run the task again, and any stop "
              "will be retryable", file=sys.stderr)
        return 2
    if Path(args.evidence).expanduser().resolve() == \
            Path(args.from_evidence).expanduser().resolve():
        print("a retry never overwrites the original record; give a "
              "different --evidence path", file=sys.stderr)
        return 2
    suggested = None
    if args.suggested:
        suggested = next((x for x in failure.get("next_actions") or []
                          if x["id"] == args.suggested), None)
        if suggested is None:
            print("unknown suggested action; this run offers: "
                  + ", ".join(x["id"] for x in
                              failure.get("next_actions") or []),
                  file=sys.stderr)
            return 2
    guidance = args.guidance or ""
    if args.guidance_file:
        try:
            guidance = Path(args.guidance_file).expanduser().read_text()
        except OSError as e:
            print(f"cannot read --guidance-file: {e}", file=sys.stderr)
            return 2
    if not guidance.strip():
        guidance = failure.get("recovery_prompt") or \
            generate_recovery_prompt(previous, failure)
    if suggested and suggested.get("decision") \
            and suggested["decision"] not in guidance:
        guidance = guidance.rstrip() + "\n\n" + suggested["decision"] + "\n"
    preset = PRESETS.get(request.get("preset"))
    audit = bool(preset and preset["mode"] == "audit")
    if not audit and not args.plan:
        print("retry is a fresh no-write analysis and needs --plan "
              "<path> for an apply-capable preset; nothing was run",
              file=sys.stderr)
        return 2
    policy = (args.docs_history_policy
              or (suggested or {}).get("docs_history_policy")
              or request.get("docs_history_policy") or "ask")
    # Explicit decisions resume the saved run with no model call.
    decisions = {}
    for item in getattr(args, "decision", None) or []:
        lid, _, choice = item.partition("=")
        if choice not in ("keep", "rename"):
            print(f"--decision must be ID=keep or ID=rename, got {item!r}",
                  file=sys.stderr)
            return 2
        decisions[lid.strip()] = choice
    if not decisions and suggested and suggested["id"] in (
            "keep-history", "rename-history"):
        choice = "keep" if suggested["id"] == "keep-history" else "rename"
        # A history suggestion decides ONLY the old-version lines;
        # anything else unresolved still needs a fresh analysis.
        decisions = {(x.get("ledger_id") or x.get("id")): choice
                     for x in failure.get("unresolved") or []
                     if (x.get("ledger_id") or x.get("id")) and any(
                         w in f"{x.get('detail') or ''}".lower() for w in
                         ("docs/history", "old-version", "old version",
                          "compatibility", "historical", "changelog"))}
    if decisions and not audit:
        resumed, why_not = _resume_with_decisions(
            previous, failure, decisions, guidance, suggested=suggested)
        if resumed is not None:
            _write_text(Path(args.evidence), json.dumps(resumed, indent=1))
            _write_text(Path(args.pr_body), resumed["pr_body"])
            plan_doc = {
                "schema": PLAN_SCHEMA, "run_id": resumed["run_id"],
                "created_at": resumed["created_at"],
                "repo": {"path": resumed["repo"],
                         "head": resumed.get("repo_head"),
                         "base_branch": resumed.get("base")},
                "preset": resumed.get("preset"),
                "preset_mode": resumed.get("preset_mode"),
                "branch": resumed.get("branch"),
                "test_cmd": resumed.get("test_cmd"),
                "static_cmd": resumed.get("static_cmd"),
                "execution": resumed.get("execution"),
                "gates": resumed["gates"],
                "corpus_files": [{"path": posix_rel(x["path"]),
                                  "sha256": x["sha256"]}
                                 for x in resumed["corpus"]["files"]],
                "sites": [{**{k: s[k] for k in
                              ("id", "file", "line", "kind", "old_text",
                               "new_text")},
                           **{k: s[k] for k in ("ledger_id", "ledger_ids")
                              if s.get(k)}}
                          for s in resumed["sites"]],
                "excluded": resumed["excluded"], "uncertain": [],
                "failure": None, "evidence": resumed}
            _write_text(Path(args.plan), json.dumps(plan_doc, indent=1))
            print(f"resumed saved run with your decisions: "
                  f"{len(decisions)} unresolved -> 0, no model call, "
                  f"nothing applied. plan: {args.plan}", flush=True)
            return 0
        print(f"cannot resume ({why_not}); running a fresh analysis",
              flush=True)
    recovery = build_recovery_context(previous, guidance,
                                      suggested=suggested)
    rounds = request.get("critique_rounds") or 0
    retry_args = argparse.Namespace(
        repo=request["repo"], old=None, new=None,
        map=[f"{o}={n}" for o, n in (request.get("maps") or {}).items()],
        preset=request.get("preset") or DEFAULT_PRESET,
        goal=request.get("goal"), target=request.get("target"),
        scope=request.get("scope"), contract=request.get("contract"),
        docs_history_policy=policy,
        max_tokens=request.get("max_tokens") or 65536, raw_out=None,
        path_prefix=request.get("path_prefix"),
        test_cmd=request.get("test_cmd"),
        static_cmd=request.get("static_cmd"),
        branch=request.get("branch"), base=request.get("base"),
        include=request.get("include") or None,
        exclude=request.get("exclude") or None,
        max_corpus_tokens=request.get("max_corpus_tokens")
        or DEFAULT_MAX_CORPUS_TOKENS,
        from_sites=None, verify_only=audit, dry_run=False,
        plan_only=not audit, plan=args.plan if not audit else None,
        create_pr=False, github=None, evidence=args.evidence,
        pr_body=args.pr_body, intent=request.get("intent") or "auto",
        yes=True,
        # Recovery must actually loop: a retry of a critique-free run
        # still gets the critique/delta-recovery cycles.
        critique_rounds=rounds if rounds else DEFAULT_CRITIQUE_ROUNDS,
        critique_token_budget=request.get("critique_token_budget") or 0,
        no_critique=False, allow_unresolved=False, allow_rejected=False,
        allow_unvalidated=False, worktree=None, no_backup=False,
        execution_mode=request.get("execution_mode") or "auto",
        cache_dir=request.get("cache_dir"), caveat=None,
        recovery=recovery)
    print(f"RepoProof retry of run {previous.get('run_id')}: "
          f"{len(failure.get('unresolved') or [])} unresolved place(s) "
          "named, your recovery prompt added, every check runs again. "
          + RETRY_NOTE, flush=True)
    return cmd_migrate(retry_args)


def _blocked_evidence(*, run_id, created_at, repo, mode, reasons,
                      preset=None, preset_mode=None, branch=None,
                      readiness=None, extra=None):
    ev = {"tool": "RepoProof", "run_id": run_id, "created_at": created_at,
           "mode": mode, "repo": str(repo), "preset": preset,
           "preset_mode": preset_mode, "branch": branch,
           "readiness": readiness, "applied": 0, "failed": [
               {"reason": r} for r in reasons], "rejected": [],
           "changed_files": [], "files_changed": 0, "validation": [],
           "commit_created": False, "caveats": list(reasons), "sites": [],
           "gates": {"status": "blocked", "reasons": list(reasons),
                     "can_apply": False, "can_commit": False,
                     "can_pr": False, "audit": preset_mode == "audit"}}
    ev.update(extra or {})
    return ev


# ------------------------------------------------------------------ main

def cmd_migrate(args) -> int:
    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        print(f"repo not found: {repo}", file=sys.stderr)
        return 2
    maps: dict[str, str] = {}
    for item in (args.map or []):
        if "=" not in item:
            print(f"--map must be old=new, got {item!r}", file=sys.stderr)
            return 2
        o, n = item.split("=", 1)
        maps[o.strip()] = n.strip()
    run_id, created_at = new_run_id(), utc_now_iso()
    # --dry-run is an exact alias for --plan-only, normalized here
    # before any readiness check or model call, so every later branch
    # (apply, commit, push/PR, evidence mode) sees only plan_only.
    dry_run = bool(getattr(args, "dry_run", False))
    plan_only = bool(getattr(args, "plan_only", False)) or dry_run
    args.plan_only = plan_only
    plan_path = getattr(args, "plan", None)
    if plan_only and not plan_path:
        print("--plan-only/--dry-run requires --plan <path> (the "
              "no-repository-write preview); nothing was run",
              file=sys.stderr)
        return 2
    if plan_path and not plan_only:
        print("--plan is only valid with --plan-only/--dry-run (the "
              "no-repository-write path); direct migrate applies",
              file=sys.stderr)
        return 2
    if plan_only and args.create_pr:
        print("--plan-only/--dry-run never writes the repository or "
              "opens a PR, so it cannot combine with --create-pr; "
              "review the plan, then use apply-plan and "
              "finalize-plan --commit", file=sys.stderr)
        return 2
    if not maps and args.old and args.new:
        maps = {args.old: args.new}
    if not maps and args.old and args.preset == "config-cleanup":
        maps = {args.old: args.old}  # retire the named key
    branch = _suggested_branch(args.branch, maps, args.preset)
    known = PRESETS.get(args.preset)
    # Auto is treated as apply-capable until classified, so readiness
    # refuses before the Snap intent call too, not just before Savant.
    apply_capable = ((known is None or known["mode"] == "apply")
                     and (plan_only or not args.verify_only))
    readiness = None
    if apply_capable:
        readiness = check_readiness(
            repo, branch=branch,
            worktree=None if plan_only else args.worktree,
            output_paths=[args.evidence, args.pr_body, plan_path],
            # A plan may be applied under a different --branch, so an
            # existing suggested branch warns here and refuses at
            # apply-plan; direct migrate refuses it up front.
            refuse_existing_branch=not plan_only)
        for warning in readiness["warnings"]:
            print(f"readiness warning: {warning}", file=sys.stderr)
        if readiness["problems"]:
            reasons = readiness["problems"]
            ev = _blocked_evidence(
                run_id=run_id, created_at=created_at, repo=repo,
                mode="plan-only" if plan_only else "local-only",
                reasons=reasons, preset=args.preset,
                preset_mode=(known or {}).get("mode"), branch=branch,
                readiness=readiness,
                extra={"refusal": reasons, "maps": maps,
                       "request": _request_snapshot(args, repo, maps,
                                                    branch),
                       "base": readiness.get("base_branch"),
                       "repo_head": readiness.get("head")})
            try:
                _write_evidence_files(ev, args.evidence, args.pr_body)
            except OSError:
                pass  # the refusal itself may be an unwritable output
            _attach_failure(ev)
            print("RepoProof stopped before any model call.",
                  file=sys.stderr)
            _print_failure(ev)
            return 2
    else:
        for raw in (args.evidence, args.pr_body, plan_path):
            if raw:
                Path(raw).expanduser().parent.mkdir(
                    parents=True, exist_ok=True)
    intent = None
    if args.preset in ("auto", "free-text") or args.intent in ("snap", "heuristic"):
        if not (args.goal or args.target):
            print("free-text/auto needs --goal \"describe the change\"",
                  file=sys.stderr)
            return 2
        use_snap = args.intent in ("auto", "snap") and bool(
            os.environ.get("SUBQ_API_KEY")
            or os.environ.get("SUBQ_VIA_CONNECTOR") == "1")
        intent = classify_intent(args.goal or "", args.target or "",
                                 use_snap=use_snap)
        print(f"intent ({intent['method']}, "
              f"{intent['confidence']:.0%}): {intent['preset']} — "
              f"{intent['preset_title']} [{intent['mode']}]")
        print(f"  scope: {intent['scope']}")
        print(f"  contract: {intent['contract']}")
        if args.preset == "auto":
            args.preset = intent["preset"]
        if sys.stdin.isatty() and not args.yes:
            ans = input("Proceed with this spec? [y/N] ").strip().lower()
            if ans not in ("y", "yes"):
                print("aborted at intent confirmation; nothing run")
                return 2
    preset = PRESETS[args.preset]
    if not maps and args.old and args.new:
        maps = {args.old: args.new}
    if not maps:
        # Non-rename presets run from --goal/--target alone; the map
        # degenerates to the target token for baseline/evidence only.
        token_src = args.target or args.goal or ""
        toks = re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", token_src)
        # Prefer a code-like token (dotted/underscored), else longest.
        toks.sort(key=lambda t: ("." in t or "_" in t, len(t)),
                  reverse=True)
        m = re.match(r".+", toks[0]) if toks else None
        if not m:
            print("give --old/--new, --map old=new, or --goal/--target "
                  f"for preset {args.preset}", file=sys.stderr)
            return 2
        maps = {m.group(0): m.group(0)}
    # Preset defaults fill scope/contract unless explicitly overridden.
    if args.scope is None:
        args.scope = preset["scope"]
    if args.contract is None:
        args.contract = preset["contract"]
    history_policy = getattr(args, "docs_history_policy", "ask") or "ask"
    if preset["mode"] == "audit" and not args.verify_only:
        args.verify_only = True
        print(f"preset {args.preset} is audit mode: verify-only, "
              "findings enumerated, nothing applied")
    corpus_root = repo / args.path_prefix if args.path_prefix else repo
    try:
        files, corpus = select_corpus(
            repo, corpus_root, include=args.include,
            exclude=getattr(args, "exclude", None),
            max_tokens=getattr(args, "max_corpus_tokens",
                               DEFAULT_MAX_CORPUS_TOKENS),
            refuse_oversized=False)
    except ValueError as e:
        ev = _blocked_evidence(
            run_id=run_id, created_at=created_at, repo=repo,
            mode="plan-only" if plan_only else "blocked",
            reasons=[str(e)], preset=args.preset,
            preset_mode=preset["mode"], branch=branch,
            readiness=readiness,
            extra={"refusal": [str(e)], "maps": maps,
                   "preset_title": preset["title"],
                   "goal": args.goal or preset["goal"],
                   "target": args.target,
                   "request": _request_snapshot(args, repo, maps, branch)})
        _write_evidence_files(ev, args.evidence, args.pr_body)
        _print_failure(ev)
        return 2
    plan = plan_execution(
        repo, corpus, preset_id=args.preset, maps=maps,
        target=args.target or "",
        requested=getattr(args, "execution_mode", "auto"),
        cache_dir=getattr(args, "cache_dir", None))
    print(f"execution mode {plan['mode']} ({plan['mode_name']}): {plan['why']}")
    if plan["mode"] == "E":
        message = oversized_corpus_message(corpus)
        ev = _blocked_evidence(
            run_id=run_id, created_at=created_at, repo=repo,
            mode="plan-only" if plan_only else "blocked",
            reasons=[plan["why"]], preset=args.preset,
            preset_mode=preset["mode"], branch=branch,
            readiness=readiness,
            extra={"refusal": [message], "maps": maps,
                   "old": ", ".join(maps),
                   "new": ", ".join(maps.values()),
                   "preset_title": preset["title"],
                   "goal": args.goal or preset["goal"],
                   "target": args.target, "corpus": corpus,
                   "execution": plan,
                   "files_in_corpus": corpus["file_count"],
                   "baseline": grep_baseline_multi(repo, files, maps),
                   "base": (readiness or {}).get("base_branch")
                   or (git_current_branch(repo) if is_git_repo(repo) else None),
                   "repo_head": (readiness or {}).get("head")
                   or (git_head(repo) if is_git_repo(repo) else None),
                   "request": _request_snapshot(args, repo, maps,
                                                branch),
                   "caveats": [message]})
        _write_evidence_files(ev, args.evidence, args.pr_body)
        print(message, file=sys.stderr)
        _print_failure(ev)
        return 2
    all_files = files
    files = [repo / x for x in plan["savant_files"]]
    corpus_paths = set(plan["savant_files"])
    overrides = {
        "allow_unresolved": bool(args.allow_unresolved),
        "allow_rejected": bool(getattr(args, "allow_rejected", False)),
        "allow_unvalidated": bool(getattr(args, "allow_unvalidated", False)),
        "critique_disabled": bool(args.no_critique or args.critique_rounds == 0)}
    change_spec = build_change_spec(
        preset_id=args.preset, maps=maps, goal=args.goal or "",
        target=args.target or "", scope=args.scope, contract=args.contract,
        corpus=corpus, test_cmd=args.test_cmd,
        static_cmd=getattr(args, "static_cmd", None), overrides=overrides)
    if getattr(args, "recovery", None):
        # Rides the authoritative change spec into enumeration,
        # reconciliation, critique and delta recovery alike (and
        # changes the shard cache key, so no pre-guidance shard is
        # reused). The checks themselves are unchanged.
        change_spec["recovery"] = args.recovery
    baseline = grep_baseline_multi(repo, all_files, maps)
    print(f"included files: {corpus['file_count']} files, "
          f"{corpus['total_lines']:,} lines, ~{corpus['estimated_tokens']:,} "
          f"estimated tokens, sha256 {corpus['sha256'][:12]}")
    print(f"baseline: {baseline}")

    usage: dict = {}
    elapsed = 0.0
    excluded: list = []
    caveats = [plan["claim"]] if plan.get("claim") else []
    precomputed_critique = None
    ledger_state = {}
    # A floor over a closure must never read as a floor over the repo.
    floor_scope = {"A": "files you include",
                   "B": "affected code only; scanned files are not on the ledger",
                   "C": "affected code only; scanned files are not on the ledger",
                   "D": "files you include"}.get(plan["mode"],
                                                "declared primary corpus")
    model_passes = {"enumeration": 0, "critique": 0, "recovery": 0,
                    "reconciliation": 0, "cache_hits": 0, "shards": 0}
    def model_stop(error):
        """A model/API failure is a receipt with a plain why, never a
        stack trace and never a missing plan with no explanation."""
        message = _scrub_secrets(error)
        ev = _blocked_evidence(
            run_id=run_id, created_at=created_at, repo=repo,
            mode="plan-only" if plan_only else
            "verify-only" if args.verify_only else "blocked",
            reasons=[message], preset=args.preset,
            preset_mode=preset["mode"], branch=branch,
            readiness=readiness,
            extra={"error": message, "maps": maps,
                   "old": ", ".join(maps),
                   "new": ", ".join(maps.values()),
                   "preset_title": preset["title"],
                   "goal": args.goal or preset["goal"],
                   "target": args.target, "scope": args.scope,
                   "contract": args.contract, "spec": change_spec,
                   "corpus": corpus, "execution": plan,
                   "files_in_corpus": corpus["file_count"],
                   "baseline": baseline,
                   "request": _request_snapshot(args, repo, maps, branch),
                   "recovery": getattr(args, "recovery", None),
                   "caveats": [message]})
        _write_evidence_files(ev, args.evidence, args.pr_body)
        _print_failure(ev)
        return 2

    if args.from_sites:
        try:
            raw = json.loads(Path(args.from_sites).read_text())
            sites = raw["sites"] if isinstance(raw, dict) else raw
            if not isinstance(sites, list):
                raise ValueError("site list is not a list")
        except (OSError, ValueError, KeyError) as e:
            print(f"cannot read --from-sites {args.from_sites}: {e}",
                  file=sys.stderr)
            return 2
        sites = [_site_from_row(x) for x in sites]
        usage = (raw.get("_usage") or raw.get("corpus", {}).get("usage")
                 or raw.get("cost") or {}) if isinstance(raw, dict) else {}
        if not usage and isinstance(raw, dict) and isinstance(raw.get("corpus"), dict):
            c = raw["corpus"]
            usage = {"prompt_tokens": c.get("savant_prompt_tokens", 0),
                     "completion_tokens": c.get("savant_completion_tokens", 0)}
        if isinstance(raw, dict) and isinstance(raw.get("excluded"), list):
            excluded = raw["excluded"]
        caveats.append("Site list reused from a previous included-files pass "
                       f"({args.from_sites}); no new Savant enumeration "
                       "request.")
        # No model is needed to CHECK a reused list: build the ledger
        # deterministically and gate on it. Undecided occurrences refuse;
        # there is no silent --from-sites bypass and no override flag.
        ledger_state = _from_sites_state(
            repo, files, maps, sites, excluded,
            raw if isinstance(raw, dict) else {}, scope=floor_scope,
            history_policy=history_policy)
        if ledger_state["refused"]:
            caveats.append("Search floor refused the reused site list: "
                           + "; ".join(ledger_state["refused"]))
        print(f"reused {len(sites)} sites from {args.from_sites}")
    else:
        if not (os.environ.get("SUBQ_API_KEY")
                or os.environ.get("SUBQ_VIA_CONNECTOR") == "1"):
            return model_stop(
                "SUBQ_API_KEY is not set (BYOK: export your SubQ key, "
                "or use --from-sites to reuse a previous pass)")
        try:
            rounds_planned = 0 if args.no_critique else max(
                0, min(MAX_CRITIQUE_ROUNDS, args.critique_rounds))
            if plan["mode"] in "CD":
                sites, usage, elapsed, excluded, precomputed_critique = \
                    partitioned_pass(
                        repo, plan, maps, scope=args.scope,
                        contract=args.contract, preset=args.preset,
                        goal=args.goal or "", target=args.target or "",
                        change_spec=change_spec, max_tokens=args.max_tokens,
                        rounds=rounds_planned,
                        cache_dir=getattr(args, "cache_dir", None),
                        token_budget=getattr(args, "critique_token_budget", 0),
                        history_policy=history_policy)
                records = precomputed_critique.get("shards") or []
                model_passes = {
                    "enumeration": sum(r.get("enumeration_passes", 1)
                                       for r in records
                                       if r.get("cache") != "hit"),
                    "critique": sum(r.get("critique_passes",
                                          len(r.get("critiques") or []))
                                    for r in records
                                    if r.get("cache") != "hit"),
                    "recovery": sum(r.get("recovery_passes", 0)
                                    for r in records
                                    if r.get("cache") != "hit"),
                    "reconciliation": 1 if precomputed_critique.get(
                        "global_reconciliation") else 0,
                    "cache_hits": sum(r.get("cache") == "hit" for r in records),
                    "shards": len(records)}
            else:
                packet = ""
                if plan["mode"] == "B":
                    packet = ("MODE B closure+negative-space. Primary files "
                              "below are the whole closure; other declared "
                              "files were tripwire-scanned only.\n"
                              + plan["contract_packet"]["text"])
                sites, usage, elapsed, excluded = savant_pass(
                    repo, files, maps, scope=args.scope, contract=args.contract,
                    max_tokens=args.max_tokens, raw_out=args.raw_out,
                    preset=args.preset, goal=args.goal or "",
                    target=args.target or "", change_spec=change_spec,
                    context_packet=packet, ledger_out=ledger_state,
                    ledger_scope=floor_scope,
                    history_policy=history_policy)
                model_passes["enumeration"] = 1
        except SubQError as e:
            return model_stop(e)

    def check_sites(candidate_sites):
        ok, bad = verify_sites(repo, candidate_sites, corpus_paths)
        patch_bad = ([] if preset["mode"] == "audit"
                     else preflight_sites(repo, ok)[1])
        return ok, bad, patch_bad

    # Order is load-bearing: enumerate -> deterministic citation and
    # patch checks -> critique sees verified AND rejected -> feedback.
    def apply_floor(ok, patch_bad):
        """Ledger refusal as a patch failure, recomputed against the
        verified sites. Called after EVERY check_sites, so a critique
        recovery round can neither drop the old refusal by overwriting
        patch_failures nor hide a new one; partitioned refusals come
        from the shard gates. Independent of critique rounds and of
        --allow-unresolved/--allow-rejected."""
        nonlocal ledger_state
        if precomputed_critique is not None:
            refused = precomputed_critique.get("ledger_refused") or []
        elif ledger_state:
            ledger_state = _ensure_ledger(
                ledger_state, repo, files, maps, ok, excluded,
                scope=floor_scope, history_policy=history_policy)
            refused = ledger_state["refused"]
        else:
            refused = []
        return list(patch_bad) + _ledger_failures(refused)

    verified, rejected, patch_failures = check_sites(sites)
    patch_failures = apply_floor(verified, patch_failures)
    critique = {"rounds": [], "verdict": "skipped", "unresolved": [],
                "convergence": [], "stop_reason": None,
                "claims": _critique_claims(ledger_state)}
    # --critique-rounds N: at most N critique->recovery cycles, with a
    # confirming fresh critique after the last recovery (so the old
    # bench invocation --critique-rounds 2 still works, and a diagnostic
    # may pass more, up to MAX_CRITIQUE_ROUNDS).
    rounds = 0 if args.no_critique else max(
        0, min(MAX_CRITIQUE_ROUNDS, args.critique_rounds))
    has_key = bool(os.environ.get("SUBQ_API_KEY")
                   or os.environ.get("SUBQ_VIA_CONNECTOR") == "1")
    if precomputed_critique is not None:
        critique = precomputed_critique
    elif rounds and has_key:
        result = critique_recovery_loop(
            repo, files, maps, sites, excluded, ledger_state,
            scope=args.scope, contract=args.contract, preset=args.preset,
            goal=args.goal or "", target=args.target or "",
            max_tokens=args.max_tokens, change_spec=change_spec,
            context_packet=(plan.get("contract_packet") or {}).get("text", "")
            if plan["mode"] == "B" else "",
            corpus_paths=corpus_paths, max_rounds=rounds,
            include_identity=args.preset == "config-cleanup",
            audit=preset["mode"] == "audit", ledger_scope=floor_scope,
            token_budget=getattr(args, "critique_token_budget", 0),
            history_policy=history_policy)
        sites, verified = result["sites"], result["verified"]
        rejected, patch_failures = result["rejected"], result["patch_failures"]
        excluded, ledger_state = result["excluded"], result["ledger_state"]
        critique = {"rounds": result["rounds"],
                    "verdict": result["verdict"],
                    "unresolved": result["unresolved"],
                    "convergence": result["convergence"],
                    "stop_reason": result["stop_reason"],
                    "claims": result["claims"]}
        model_passes["critique"] += result["critique_passes"]
        model_passes["recovery"] += result["recovery_passes"]
        _add_usage(usage, result["usage"])
        if result["verdict"] == "error":
            caveats.append("Critique/recovery loop failed: "
                           + "; ".join(str(i.get("detail"))
                                       for i in result["unresolved"]
                                       if i.get("type") in
                                       ("critique_error",
                                        "recovery_error")))
        elif result["stop_reason"] in ("no_progress", "safety_cap",
                                       "token_budget"):
            caveats.append(
                f"Critique/recovery loop stopped ({result['stop_reason']}) "
                f"with {len(result['unresolved'])} unresolved issue(s) "
                "listed in critique.unresolved; the run refuses.")
    elif rounds and not has_key:
        caveats.append("Critique loop skipped unexpectedly: no SUBQ_API_KEY. "
                       "Application is blocked unless critique is explicitly "
                       "disabled or --allow-unresolved is supplied.")
    print(f"verified {len(verified)}/{len(sites)} "
          f"({len(rejected)} rejected, {len(patch_failures)} patch failures)")

    real_maps = {o: n for o, n in maps.items() if o != n}
    verified = _assign_site_ids(verified)
    applied, files_changed, changed_files = 0, 0, []
    failed = list(patch_failures)
    if preset["mode"] != "audit" and not verified and not failed:
        failed = [{"reason": "no verified sites to apply"}]
    git_repo = is_git_repo(repo)
    repo_head = (readiness or {}).get("head") or (
        git_head(repo) if git_repo else None)
    base = args.base or (readiness or {}).get("base_branch") or (
        git_current_branch(repo) if git_repo else None)
    tests, pr_url = None, None
    validation, commit_created, commit_error = [], False, None
    commit_sha = None
    mode = "plan-only" if plan_only else "verify-only" if args.verify_only else (
        "create-pr" if args.create_pr else "local-only")
    safety = {"backup": None, "worktree": None,
              "dirty_tree_refused": True, "local_only_default": True,
              # Direct migrate applies; only --plan-only/--dry-run
              # (and --verify-only/audits) write no repository files.
              "dry_run_default": False, "dry_run": dry_run,
              "plan_only": plan_only, "auto_merge": False}
    gate_args = dict(
        preset_mode=preset["mode"], critique=critique,
        critique_requested=rounds, rejected=rejected, test_cmd=args.test_cmd,
        allow_unresolved=overrides["allow_unresolved"],
        allow_rejected=overrides["allow_rejected"],
        allow_unvalidated=overrides["allow_unvalidated"])
    gates = evaluate_gates(failed=failed, **gate_args)
    apply_root = repo
    if plan_only:
        # No repo code writes, branch, backup, worktree, or commit.
        if preset["mode"] != "audit" and not gates["can_apply"]:
            caveats.append("Acceptance gates block applying this plan: "
                           + "; ".join(gates["reasons"]))
    elif not args.verify_only and gates["can_apply"]:
        setup_error = None
        try:
            if git_repo:
                # Readiness already refused dirty/colliding runs before
                # any model call; recheck in case the tree moved since.
                status = git(repo, "status", "--porcelain").stdout.strip()
                if status:
                    raise RuntimeError(
                        "working tree became dirty after readiness; "
                        "commit/stash first (RepoProof never edits over "
                        "uncommitted work)")
                if repo_head and git_head(repo) != repo_head:
                    raise RuntimeError("HEAD changed after readiness; "
                                       "rerun against the new HEAD")
                if not args.no_backup:
                    safety["backup"] = backup_snapshot(repo, branch)
                    print(f"backup snapshot: {safety['backup']['branch']} "
                          f"(bundle: {safety['backup']['bundle']})")
                if args.worktree is not None:
                    apply_root = make_worktree(
                        repo, branch,
                        args.worktree if args.worktree != "auto" else None)
                    safety["worktree"] = str(apply_root)
                    print(f"worktree isolation: {apply_root} "
                          "(original checkout untouched)")
                else:
                    base = ensure_clean_branch(repo, branch) or base
            else:
                print("warning: not a git repo; applying in place, no branch")
                caveats.append("Target was not a git repo; edits applied in place.")
        except RuntimeError as e:
            setup_error = str(e)
        if setup_error:
            failed = [{"reason": setup_error}]
            caveats.append(f"Apply setup refused: {setup_error}")
            print(f"apply refused: {setup_error}", file=sys.stderr)
            result = {"applied": 0, "failed": failed, "changed_files": []}
        else:
            expected = {x["path"]: x["sha256"] for x in corpus["files"]}
            result = apply_sites(apply_root, verified, expected)
        applied, failed = result["applied"], result["failed"]
        changed_files = [posix_rel(x) for x in result.get("changed_files", [])]
        files_changed = len(changed_files)
        print(f"applied {applied}, failed {len(failed)}, "
              f"files changed {files_changed}")
        if applied and not failed:
            validation = run_validation(
                apply_root, result["changed_files"], args.test_cmd,
                getattr(args, "static_cmd", None))
            tests = next((x for x in validation if x["name"] == "tests"), None)
            for item in validation:
                print(f"validation {item['name']}: exit {item['exit_code']}")
            interim = evaluate_gates(failed=failed, validation=validation,
                                     edits_applied=True, **gate_args)
            if is_git_repo(apply_root) and interim["can_commit"] \
                    and changed_files:
                # Planned changed files only — never `git add -A`, so
                # validation artifacts cannot ride into the commit.
                git(apply_root, "add", "--", *changed_files)
                commit = git(apply_root, "commit", "-m",
                    _commit_message(args.preset, maps, args.goal,
                                    args.target, preset["title"], applied),
                    "--", *changed_files, check=False)
                commit_created = commit.returncode == 0
                if commit_created:
                    commit_sha = git_head(apply_root)
                else:
                    commit_error = commit.stderr.strip()[:200] or "git commit failed"
                    caveats.append("Commit failed; edits left uncommitted. "
                                   + commit_error)
    elif not args.verify_only:
        caveats.append("Acceptance gates blocked application: "
                       + "; ".join(gates["reasons"]))
    gates = evaluate_gates(
        failed=failed, validation=validation, edits_applied=bool(applied),
        commit_created=commit_created, commit_error=commit_error, **gate_args)

    evidence = {
        "tool": "RepoProof", "run_id": run_id, "created_at": created_at,
        "mode": mode, "repo": str(repo), "repo_head": repo_head,
        "readiness": readiness,
        "analysis_source": "from-sites" if args.from_sites else "model",
        "from_sites": args.from_sites, "model_passes": model_passes,
        "test_cmd": args.test_cmd,
        "static_cmd": getattr(args, "static_cmd", None),
        "old": ", ".join(maps), "new": ", ".join(maps.values()),
        "maps": maps, "preset": args.preset,
        "preset_title": preset["title"], "preset_mode": preset["mode"],
        "goal": args.goal or preset["goal"], "target": args.target,
        "scope": args.scope, "contract": args.contract,
        "path_prefix": args.path_prefix, "spec": change_spec,
        "corpus": corpus, "gates": gates, "validation": validation,
        "critique_requested_rounds": rounds, "excluded": excluded,
        "intent": intent, "critique": critique, "safety": safety,
        "branch": branch, "base": base, "execution": plan,
        "files_in_corpus": corpus["file_count"],
        "baseline": baseline, "sites_found": len(sites),
        "verified_sites": len(verified),
        "hidden_from_grep": hidden_from_grep(verified),
        "site_kinds": dict(Counter(x["kind"] for x in verified)),
        "applied": applied, "failed": failed, "rejected": rejected,
        "uncertain": _uncertain_items(rejected, patch_failures, critique),
        "changed_files": changed_files,
        "apply_root": str(apply_root) if applied else None,
        "files_changed": files_changed, "cost": cost_math(usage),
        "usage": usage,
        "tests": tests,
        "commit_created": commit_created, "commit_sha": commit_sha,
        "commit_message": _commit_message(
            args.preset, maps, args.goal, args.target, preset["title"],
            applied or len(verified)),
        "caveats": caveats + (args.caveat or []), "sites": verified,
        "request": _request_snapshot(args, repo, maps, branch),
        "recovery": getattr(args, "recovery", None),
        "search_floor": {
            **((precomputed_critique or {}).get("search_floor")
               if precomputed_critique is not None
               else search_floor.receipt(ledger_state, verified)),
            "passes": dict(model_passes)},
    }
    _attach_failure(evidence)
    body = pr_description(evidence)
    evidence["pr_title"] = (
        f"RepoProof [{args.preset}]: "
        + (", ".join(f"{o} → {n}" for o, n in real_maps.items())
           or (args.goal or args.target or preset["title"]))
        + f" ({len(verified)} verified sites, "
          f"call-grep found {baseline['naive_call_grep_lines']}, "
          f"word-grep over-matches {baseline['word_lines']})")
    evidence["pr_body"] = body
    evidence["coverage"] = coverage_description(evidence)
    out, body_path = Path(args.evidence), Path(args.pr_body)
    def write_evidence():
        _write_text(out, json.dumps(evidence, indent=1))
        _write_text(body_path, body)
    write_evidence()  # before any push/PR attempt
    if plan_only:
        plan_doc = {
            "schema": PLAN_SCHEMA, "run_id": run_id,
            "created_at": created_at,
            "repo": {"path": str(repo), "head": repo_head,
                     "base_branch": base},
            "preset": args.preset, "preset_mode": preset["mode"],
            "branch": branch, "test_cmd": args.test_cmd,
            "static_cmd": getattr(args, "static_cmd", None),
            "execution": plan, "gates": gates,
            "corpus_files": [{"path": posix_rel(x["path"]),
                              "sha256": x["sha256"]}
                             for x in corpus["files"]],
            "sites": [{**{k: site[k] for k in
                          ("id", "file", "line", "kind", "old_text",
                           "new_text")},
                       **{k: site[k] for k in ("ledger_id", "ledger_ids")
                          if site.get(k)}}
                      for site in verified],
            "excluded": excluded,
            "uncertain": evidence["uncertain"],
            "failure": evidence.get("failure"),
            "evidence": evidence}
        _write_text(plan_path, json.dumps(plan_doc, indent=1))
        print(f"plan: {plan_path} (run_id {run_id}, "
              f"{len(verified)} verified site(s), "
              f"{len(plan_doc['uncertain'])} uncertain; no repo writes)")

    pr_requested = bool(args.create_pr and not plan_only
                        and not args.verify_only)
    if pr_requested:
        if not gates["can_pr"]:
            print("PR blocked by the safety checks: "
                  + ("; ".join(gates["reasons"]) or gates["status"]),
                  file=sys.stderr)
            return 3
        slug = args.github or github_slug(repo)
        if not slug or not os.environ.get("GITHUB_TOKEN"):
            evidence["pr_error"] = ("cannot determine GitHub repo" if not slug
                                    else "GITHUB_TOKEN is not set")
            write_evidence()
            print(evidence["pr_error"] + "; evidence written", file=sys.stderr)
            return 2
        try:
            git(apply_root, "push", "-u", "origin", branch)
            pr_url = create_pr(slug, branch, base or "main",
                               evidence["pr_title"], body)
        except Exception as e:
            evidence["pr_error"] = str(e)
            write_evidence()
            print(f"push/PR failed; evidence written: {e}", file=sys.stderr)
            return 2
        evidence["pr_url"] = pr_url
        write_evidence()
        print(f"PR opened: {pr_url}")
    print(f"evidence: {out}\nPR description: {body_path}\nmode: {mode}\n"
          f"safety checks: {gates['status']}")
    if mode == "local-only":
        print("local-only: this direct CLI run may have applied and "
              "committed edits on a local branch; no push or PR "
              "opened. (Use --dry-run/--plan-only for the "
              "no-repository-write preview.)")
    if mode == "plan-only":
        print("plan-only: no repo code written; review the plan, then "
              "apply-plan with approved site ids.")
    closure = evidence.get("recovery_closure")
    if closure:
        print(f"recovery: {closure['previous_unresolved']} "
              f"unresolved -> {closure['current_unresolved']} "
              f"({closure['status']}, {closure['stop_reason']}). "
              f"{closure['note']}", flush=True)
    _print_failure(evidence)
    return 3 if gates["status"] == "blocked" else 0

def _load_json(path, label):
    try:
        return json.loads(Path(path).expanduser().read_text()), None
    except (OSError, ValueError) as e:
        return None, f"cannot read {label} {path}: {e}"


def cmd_apply_plan(args) -> int:
    """Apply ONLY user-approved sites from a repoproof.plan/1 plan.

    No commit, no push. Refusals (exit 2, evidence written when the
    plan could be read): schema/run_id mismatch, audit plan, gates
    that cannot apply, HEAD changed, dirty original tree, hash
    mismatch on any file to be edited, unknown/overlapping site ids,
    empty approval, existing branch/worktree. Validation failure is
    recorded in gates, blocks commit (can_commit=false), leaves the
    edits uncommitted for inspection, and exits 3."""
    plan, error = _load_json(args.plan, "--plan")
    if error or not isinstance(plan, dict):
        print(error or "plan is not a JSON object", file=sys.stderr)
        return 2
    evidence = dict(plan.get("evidence") or {})

    def refuse(reason, code=2):
        evidence.update({
            "run_id": plan.get("run_id") or evidence.get("run_id"),
            "created_at": plan.get("created_at") or evidence.get("created_at"),
            "mode": "apply-plan", "applied": 0, "changed_files": [],
            "files_changed": 0, "commit_created": False,
            "refusal": [reason],
            "failed": [{"reason": reason}],
            "gates": {"status": "blocked", "reasons": [reason],
                      "can_apply": False, "can_commit": False,
                      "can_pr": False,
                      "audit": plan.get("preset_mode") == "audit"}})
        evidence["caveats"] = list(evidence.get("caveats") or []) + [reason]
        try:
            _write_evidence_files(evidence, args.evidence, args.pr_body)
        except OSError:
            pass
        _attach_failure(evidence)
        print(f"apply-plan refused: {reason}", file=sys.stderr)
        _print_failure(evidence)
        return code

    if plan.get("schema") != PLAN_SCHEMA:
        return refuse(f"plan schema is {plan.get('schema')!r}, "
                      f"expected {PLAN_SCHEMA!r}")
    decisions, error = _load_json(args.decisions, "--decisions")
    if error or not isinstance(decisions, dict):
        return refuse(error or "decisions is not a JSON object")
    if decisions.get("run_id") != plan.get("run_id"):
        return refuse("decisions run_id does not match plan run_id "
                      f"({decisions.get('run_id')!r} != {plan.get('run_id')!r})")
    if plan.get("preset_mode") == "audit" or evidence.get("preset_mode") == "audit":
        return refuse("audit plans are findings only and cannot be applied")
    if not (plan.get("gates") or {}).get("can_apply"):
        return refuse("plan gates cannot apply: "
                      + ("; ".join((plan.get("gates") or {}).get("reasons") or [])
                         or "can_apply is false"))
    sites = plan.get("sites") or []
    by_id = {s.get("id"): s for s in sites if isinstance(s, dict)}
    approved_ids = list(dict.fromkeys(decisions.get("approved_site_ids") or []))
    rejected_ids = list(dict.fromkeys(decisions.get("rejected_site_ids") or []))
    unknown = [x for x in approved_ids + rejected_ids if x not in by_id]
    if unknown:
        return refuse(f"unknown site id(s): {unknown}")
    if set(approved_ids) & set(rejected_ids):
        return refuse("site id(s) both approved and rejected: "
                      f"{sorted(set(approved_ids) & set(rejected_ids))}")
    if not approved_ids:
        return refuse("empty approval: no approved_site_ids")
    approved = [dict(by_id[x]) for x in approved_ids]
    repo_info = plan.get("repo") or {}
    repo = Path(repo_info.get("path") or "").expanduser()
    if not repo.is_dir():
        return refuse(f"repo not found: {repo}")
    repo = repo.resolve()
    branch = args.branch or plan.get("branch")
    git_repo = is_git_repo(repo)
    if git_repo:
        if git_head(repo) != repo_info.get("head"):
            return refuse("HEAD changed since the plan was made "
                          f"(plan {repo_info.get('head')}, now "
                          f"{git_head(repo)}); rerun analysis")
        status = git(repo, "status", "--porcelain").stdout.strip()
        if status:
            return refuse("original working tree is dirty; commit/stash "
                          f"first (first entries: {status.splitlines()[:3]})")
        if not branch:
            return refuse("no branch in plan and no --branch given")
        problem = _branch_problem(repo, branch)
        if problem:
            return refuse(problem)
        if args.worktree is not None:
            wt = worktree_path(repo, branch,
                               args.worktree if args.worktree != "auto" else None)
            if wt.exists():
                return refuse(f"worktree path already exists: {wt}")
    elif repo_info.get("head"):
        return refuse("plan was made in a git repo but the repo is no "
                      "longer a git checkout")
    elif args.worktree is not None:
        return refuse("--worktree needs a git repository")
    hashes = {posix_rel(x.get("path")): x.get("sha256")
              for x in plan.get("corpus_files") or [] if isinstance(x, dict)}
    edited = sorted({posix_rel(s.get("file")) for s in approved})
    for rel in edited:
        path = repo / rel
        actual = (hashlib.sha256(path.read_bytes()).hexdigest()
                  if path.is_file() else None)
        if rel not in hashes or actual != hashes[rel]:
            return refuse(f"hash mismatch on file to be edited: {rel} "
                          "(changed since the plan); rerun analysis")
    verified, rejected = verify_sites(repo, approved, set(hashes))
    if rejected or len(verified) != len(approved):
        return refuse("approved site(s) no longer verify against their "
                      f"cited lines: {rejected[:3]}")
    # verify_sites preserves extra fields (id); patch-check the subset.
    patch_failures = preflight_sites(repo, verified)[1]
    if patch_failures:
        return refuse(f"approved subset is not safely patchable: "
                      f"{patch_failures[:3]}")
    apply_root, safety = repo, dict(evidence.get("safety") or {})
    safety.update({"backup": None, "worktree": None,
                   "dirty_tree_refused": True, "auto_merge": False})
    try:
        if git_repo:
            if not getattr(args, "no_backup", False):
                safety["backup"] = backup_snapshot(repo, branch)
            if args.worktree is not None:
                apply_root = make_worktree(
                    repo, branch,
                    args.worktree if args.worktree != "auto" else None)
                safety["worktree"] = str(apply_root)
            else:
                ensure_clean_branch(repo, branch)
    except RuntimeError as e:
        return refuse(str(e))
    result = apply_sites(apply_root, verified,
                         {rel: hashes[rel] for rel in edited})
    applied, failed = result["applied"], result["failed"]
    changed_files = [posix_rel(x) for x in result.get("changed_files", [])]
    validation = (run_validation(apply_root, changed_files,
                                 plan.get("test_cmd"), plan.get("static_cmd"))
                  if applied and not failed else [])
    overrides = (plan.get("gates") or {}).get("overrides") or {}
    gates = evaluate_gates(
        preset_mode=plan.get("preset_mode") or "apply",
        critique=evidence.get("critique"),
        critique_requested=evidence.get("critique_requested_rounds") or 0,
        rejected=evidence.get("rejected") or [], failed=failed,
        validation=validation, test_cmd=plan.get("test_cmd"),
        edits_applied=bool(applied), commit_created=False,
        allow_unresolved=bool(overrides.get("allow_unresolved")),
        allow_rejected=bool(overrides.get("allow_rejected")),
        allow_unvalidated=bool(overrides.get("allow_unvalidated")))
    validation_failed = [x for x in validation if x.get("exit_code") != 0]
    if validation_failed or not applied:
        # Separate commit approval must not commit a failing tree.
        gates["can_commit"] = False
        if validation_failed:
            gates["reasons"] = list(gates["reasons"]) + [
                "commit blocked: validation failed (edits left "
                "uncommitted for inspection)"]
    evidence.update({
        "run_id": plan["run_id"], "created_at": plan["created_at"],
        "applied_at": utc_now_iso(), "mode": "apply-plan",
        "approved_site_ids": approved_ids,
        "rejected_site_ids": rejected_ids,
        "not_approved_site_ids": [x for x in by_id
                                  if x not in approved_ids],
        "approved_sites": verified, "applied": applied,
        "failed": failed, "changed_files": changed_files,
        "files_changed": len(changed_files),
        "apply_root": str(apply_root), "branch": branch,
        "base": repo_info.get("base_branch"),
        "apply_base_head": repo_info.get("head"),
        "test_cmd": plan.get("test_cmd"),
        "static_cmd": plan.get("static_cmd"),
        "validation": validation,
        "tests": next((x for x in validation if x["name"] == "tests"), None),
        "gates": gates, "safety": safety, "commit_created": False,
        "commit_sha": None,
        "commit_message": _commit_message(
            plan.get("preset"), evidence.get("maps"),
            evidence.get("goal"), evidence.get("target"),
            evidence.get("preset_title"), applied)})
    evidence.pop("refusal", None)
    _write_evidence_files(evidence, args.evidence, args.pr_body)
    print(f"apply-plan: applied {applied} approved site(s) in "
          f"{apply_root} on {branch}; changed {changed_files}; "
          f"validation {[(x['name'], x['exit_code']) for x in validation]}; "
          f"gates {gates['status']}; no commit, no push")
    if failed or not applied:
        print("apply-plan failed.", file=sys.stderr)
        _print_failure(evidence)
        return 3
    if validation_failed:
        print("validation failed; edits left uncommitted, commit "
              "blocked in gates", file=sys.stderr)
        _print_failure(evidence)
        return 3
    return 0


def cmd_finalize_plan(args) -> int:
    """Separate commit approval for an applied plan.

    Stages ONLY evidence.changed_files (never `git add -A`), commits
    in apply_root, and updates the evidence file in place. Refuses
    when gates block commit, validation failed, the checkout moved,
    or unrelated changes are already staged."""
    if not args.commit:
        print("finalize-plan needs --commit (the separate explicit "
              "commit approval)", file=sys.stderr)
        return 2
    evidence, error = _load_json(args.evidence, "--evidence")
    if error or not isinstance(evidence, dict):
        print(error or "evidence is not a JSON object", file=sys.stderr)
        return 2

    def refuse(reason):
        print(f"finalize-plan refused: {reason}", file=sys.stderr)
        return 2

    gates = evidence.get("gates") or {}
    if evidence.get("preset_mode") == "audit" or gates.get("audit"):
        return refuse("audit evidence cannot be committed")
    if evidence.get("commit_created"):
        return refuse("this run is already committed "
                      f"({evidence.get('commit_sha')})")
    if not gates.get("can_commit"):
        return refuse("gates block commit: "
                      + ("; ".join(gates.get("reasons") or [])
                         or "can_commit is false"))
    validation_failed = [x for x in evidence.get("validation") or []
                         if x.get("exit_code") != 0]
    if validation_failed:
        return refuse("validation failed: "
                      + ", ".join(x.get("name", "command")
                                  for x in validation_failed))
    if not evidence.get("applied"):
        return refuse("no applied edits in evidence")
    changed = [posix_rel(x) for x in evidence.get("changed_files") or []]
    if not changed:
        return refuse("evidence has no changed_files to stage")
    for rel in changed:
        if (rel.startswith(("/", "./")) or ".." in rel.split("/")
                or re.match(r"^[A-Za-z]:/", rel)):
            return refuse(f"changed file escapes the repository: {rel}")
    apply_root = Path(evidence.get("apply_root") or "").expanduser()
    if not apply_root.is_dir() or not is_git_repo(apply_root):
        return refuse(f"apply_root is not a git checkout: {apply_root}")
    branch = evidence.get("branch")
    if branch and git_current_branch(apply_root) != branch:
        return refuse(f"apply_root is on "
                      f"{git_current_branch(apply_root)!r}, not the "
                      f"applied branch {branch!r}")
    if evidence.get("apply_base_head") and \
            git_head(apply_root) != evidence["apply_base_head"]:
        return refuse("HEAD in apply_root moved since apply-plan; "
                      "inspect before committing")
    staged = [posix_rel(x) for x in git(
        apply_root, "diff", "--cached", "--name-only", "-z").stdout.split("\0")
        if x]
    if not set(staged) <= set(changed):
        return refuse(f"unrelated changes already staged: "
                      f"{sorted(set(staged) - set(changed))}")
    git(apply_root, "add", "--", *changed)
    staged = [posix_rel(x) for x in git(
        apply_root, "diff", "--cached", "--name-only", "-z").stdout.split("\0")
        if x]
    if not staged:
        return refuse("nothing to commit in the planned changed files")
    if not set(staged) <= set(changed):
        return refuse(f"staged files exceed the plan: {staged}")
    message = (getattr(args, "message", None)
               or evidence.get("commit_message")
               or _commit_message(evidence.get("preset"),
                                  evidence.get("maps"),
                                  evidence.get("goal"),
                                  evidence.get("target"),
                                  evidence.get("preset_title"),
                                  evidence.get("applied") or 0))
    commit = git(apply_root, "commit", "-m", message, "--", *changed,
                 check=False)
    if commit.returncode != 0:
        return refuse("git commit failed: "
                      + (commit.stderr.strip()[:300] or "unknown error"))
    sha = git_head(apply_root)
    tests_passed = any(x.get("name") == "tests" and x.get("exit_code") == 0
                       for x in evidence.get("validation") or [])
    overrides = gates.get("overrides") or {}
    gates = dict(gates)
    gates["can_commit"] = False  # already committed
    gates["can_pr"] = bool(
        gates.get("status") != "blocked"
        and (tests_passed or (not evidence.get("test_cmd")
                              and overrides.get("allow_unvalidated"))))
    evidence.update({"mode": "finalize-plan", "commit_created": True,
                     "commit_sha": sha, "commit": sha,
                     "finalized_at": utc_now_iso(), "gates": gates,
                     "committed_files": staged})
    _write_evidence_files(evidence, args.evidence)
    print(f"finalize-plan: committed {staged} as {sha} on {branch}; "
          "no push, no PR")
    return 0


def cmd_intent(args) -> int:
    has_key = bool(os.environ.get("SUBQ_API_KEY")
                   or os.environ.get("SUBQ_VIA_CONNECTOR") == "1")
    result = classify_intent(args.goal, args.target,
                             use_snap=has_key and not args.no_snap)
    print(json.dumps(result, indent=1))
    return 0



def cmd_preflight(args) -> int:
    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        print(f"repo not found: {repo}", file=sys.stderr); return 2
    root = repo / args.path_prefix if args.path_prefix else repo
    try:
        _files, corpus = select_corpus(
            repo, root, include=args.include, exclude=args.exclude,
            max_tokens=args.max_corpus_tokens, refuse_oversized=False)
    except ValueError as e:
        print(str(e), file=sys.stderr); return 2
    report = corpus_preflight(corpus)
    maps = {args.old: args.new} if getattr(args, "old", None) else {}
    plan = plan_execution(repo, corpus, preset_id=args.preset, maps=maps,
                          target=args.target or "",
                          requested=args.execution_mode,
                          cache_dir=args.cache_dir)
    report["execution"] = {k: v for k, v in plan.items()
                           if k not in ("contract_packet", "tripwires",
                                        "closure")}
    if plan.get("contract_packet"):
        report["execution"]["contract_packet"] = {
            k: v for k, v in plan["contract_packet"].items() if k != "text"}
    report["fits_single_pass"] = report["fits"]
    report["executable"] = plan["mode"] != "E"
    report["mode"] = plan["mode"]; report["mode_name"] = plan["mode_name"]
    report["why"] = plan["why"]
    if args.json:
        print(json.dumps(report, indent=1))
    else:
        print(f"MODE {report['mode']} ({report['mode_name']}): {report['why']}")
        print(f"{'FITS SINGLE PASS' if report['fits'] else 'OVERSIZED FOR SINGLE PASS'}: "
              f"{report['file_count']:,} files, {report['total_lines']:,} "
              f"lines, ~{report['estimated_tokens']:,} estimated corpus "
              f"tokens (ceiling {report['max_corpus_tokens']:,}; Savant "
              f"context {report['savant_context_tokens']:,})")
        print(report["message"])
        print(f"excluded: {report['excluded_file_count']:,} files "
              f"{report['exclusion_counts']}")
        if report["largest_top_level"]:
            print("largest top-level areas: " + ", ".join(
                f"{d['path']} ~{d['estimated_tokens']:,}"
                for d in report["largest_top_level"]))
        ex = report["execution"]
        if ex.get("shards"):
            print(f"parts: {len(ex['shards'])}; Savant read "
                  f"{len(ex.get('savant_files', []))} files; only scanned "
                  f"{len(ex.get('tripwire_only_files', []))}; estimate "
                  f"{ex.get('estimate')}")
        if ex.get("claim"):
            print(ex["claim"])
        if not report["executable"]:
            print("how to narrow:\n  " + "\n  ".join(report["how_to_narrow"]))
        print(report["estimate_note"])
    return 0 if report["executable"] else 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="repoproof", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("migrate", help="whole-repo rename with proof")
    m.add_argument("--repo", required=True, help="local git repo path")
    m.add_argument("--old", help="old symbol name (single-symbol form)")
    m.add_argument("--new", help="new symbol name (single-symbol form)")
    m.add_argument("--map", action="append", metavar="OLD=NEW",
                   help="symbol rename, repeatable for multi-symbol "
                        "API-contract migrations")
    m.add_argument("--preset", default=DEFAULT_PRESET,
                   choices=sorted(PRESETS) + ["auto"],
                   help="refactoring preset (default rename-contract); "
                        "audit presets are verify-only")
    m.add_argument("--goal", help="goal in plain words (required for "
                   "goal-driven presets, e.g. deprecation/security)")
    m.add_argument("--target", help="target symbol/module/flag for "
                   "presets that audit or change one thing")
    m.add_argument("--scope", default=None,
                   help="scope rule override (default: preset's scope)")
    m.add_argument("--contract", default=None,
                   help="contract override (default: preset's contract)")
    m.add_argument("--docs-history-policy", choices=["ask", "preserve"],
                   default="ask",
                   help="old-version/compatibility text outside a clear "
                   "history file: ask (default; block as uncertain) or "
                   "preserve (allow a reasoned exclusion)")
    m.add_argument("--max-tokens", type=int, default=65536,
                   help="Savant output budget (default 65536)")
    m.add_argument("--raw-out",
                   help="save raw Savant response here (salvage/debug)")
    m.add_argument("--path-prefix",
                   help="folder under the repo to include (e.g. django); site "
                        "paths stay repo-relative")
    m.add_argument("--test-cmd", help="test command run after applying")
    m.add_argument("--static-cmd", help="optional static-analysis command "
                   "run after tests")
    m.add_argument("--branch", help="branch name (default repoproof/old-to-new)")
    m.add_argument("--base", help="base branch for PR (default: current)")
    m.add_argument("--include", action="append",
                   help="file pattern to include (repeatable; default: tracked "
                        "safe Python-project text files)")
    m.add_argument("--exclude", action="append",
                   help="file pattern to leave out (repeatable)")
    m.add_argument("--max-corpus-tokens", type=int,
                   default=DEFAULT_MAX_CORPUS_TOKENS,
                   help="refuse included files above this estimated "
                        "token limit (default and hard cap 3500000; Savant "
                         "context 4000000, remainder reserved)")
    m.add_argument("--from-sites",
                   help="reuse site list JSON (results.json shape); "
                        "skips the Savant pass")
    m.add_argument("--verify-only", action="store_true",
                   help="verify citations only; do not apply")
    m.add_argument("--dry-run", action="store_true",
                   help="no-repository-write preview, exact alias for "
                        "--plan-only: requires --plan <path>, refuses "
                        "--create-pr; NO repo code writes, branch, "
                        "backup, worktree, commit, or push. Without it, "
                        "direct migrate for an apply-capable preset "
                        "applies and may commit locally")
    m.add_argument("--plan-only", action="store_true",
                   help="no-write analysis: full enumeration/critique/"
                        "verification, writes only --plan plus the "
                        "caller-specified --evidence/--pr-body; NO repo "
                        "code writes, branch, backup, worktree, commit, "
                        "or push. Then apply-plan / finalize-plan")
    m.add_argument("--plan", metavar="PATH",
                   help="plan JSON path (repoproof.plan/1); requires "
                        "--plan-only/--dry-run")
    m.add_argument("--create-pr", action="store_true",
                   help="push branch and open PR (needs GITHUB_TOKEN)")
    m.add_argument("--github", help="owner/repo for PR (default: origin)")
    m.add_argument("--evidence", default="repoproof-evidence.json")
    m.add_argument("--pr-body", default="repoproof-pr-body.md")
    m.add_argument("--intent", choices=["auto", "snap", "heuristic",
                                        "off"], default="auto",
                   help="free-text intent evaluation: Snap choice "
                        "when a key is set, labeled heuristic "
                        "fallback (default auto; runs for "
                        "--preset auto/free-text)")
    m.add_argument("--yes", action="store_true",
                   help="skip intent-spec confirmation prompt "
                        "(extension confirms in its own UI)")
    m.add_argument("--critique-rounds", type=int,
                   default=DEFAULT_CRITIQUE_ROUNDS,
                   help="maximum check-and-recovery rounds "
                        f"(default {DEFAULT_CRITIQUE_ROUNDS}, max "
                        f"{MAX_CRITIQUE_ROUNDS}; a confirming fresh "
                        "critique always follows the last recovery, and "
                        "it stops early when clean or when a "
                        "recovery makes no progress. Each cycle is up "
                        "to two passes over the included files, per part "
                        "when split)")
    m.add_argument("--critique-token-budget", type=int, default=0,
                   help="optional prompt+completion token cap for the "
                        "check-and-recovery rounds (0 = no token cap, "
                        "rounds cap still applies; per part when split). Reaching it with issues "
                        "unresolved refuses and lists what remains")
    m.add_argument("--no-critique", action="store_true",
                   help="skip the second checking pass (not recommended)")
    m.add_argument("--allow-unresolved", action="store_true",
                   help="apply even if critique fails/errors/is skipped")
    m.add_argument("--allow-rejected", action="store_true",
                   help="apply verified sites despite rejected citations")
    m.add_argument("--allow-unvalidated", action="store_true",
                   help="allow PR creation without a test command")
    m.add_argument("--worktree", nargs="?", const="auto", default=None,
                   metavar="PATH",
                   help="apply in an isolated git worktree (optional "
                        "path; default sibling <repo>-repoproof-<branch>); "
                        "original checkout untouched")
    m.add_argument("--no-backup", action="store_true",
                   help="skip the pre-run backup snapshot branch+bundle "
                        "(default: backup taken before applying)")
    m.add_argument("--execution-mode", default="auto",
                   choices=["auto", "single", "closure",
                            "partitioned-closure", "full-partitioned",
                            "refuse"],
                   help="auto reads everything together when it fits, "
                        "otherwise reads the affected code, splits the "
                        "work into parts, or stops; force a stricter "
                        "choice here")
    m.add_argument("--cache-dir", help="resume cache "
                   "(default ~/.cache/repoproof/<repo>)")
    m.add_argument("--caveat", action="append",
                   help="extra caveat line for evidence/PR (repeatable)")
    m.set_defaults(fn=cmd_migrate)
    pf = sub.add_parser("preflight", help="local size check, no key: do the files you "
                        "include fit, and how to narrow them if not")
    pf.add_argument("--repo", required=True, help="local git repo path")
    pf.add_argument("--path-prefix", help="folder under the repo to include")
    pf.add_argument("--include", action="append",
                    help="file pattern to include (repeatable)")
    pf.add_argument("--exclude", action="append",
                    help="file pattern to leave out (repeatable)")
    pf.add_argument("--max-corpus-tokens", type=int,
                    default=DEFAULT_MAX_CORPUS_TOKENS,
                    help="lower the size limit if you wish; values above "
                         "3500000 are capped at 3500000")
    pf.add_argument("--json", action="store_true", help="JSON report")
    pf.add_argument("--preset", default="rename-contract", choices=sorted(PRESETS))
    pf.add_argument("--old", help="symbol, for planning a local change")
    pf.add_argument("--new", default="__repoproof_new__")
    pf.add_argument("--target", default="")
    pf.add_argument("--execution-mode", default="auto",
                    choices=["auto", "single", "closure",
                             "partitioned-closure", "full-partitioned", "refuse"])
    pf.add_argument("--cache-dir")
    pf.set_defaults(fn=cmd_preflight)
    it = sub.add_parser("intent", help="classify a free-text goal "
                        "into a preset + scope/contract spec (JSON)")
    it.add_argument("--goal", required=True)
    it.add_argument("--target", default="")
    it.add_argument("--no-snap", action="store_true",
                    help="heuristic only, no Snap call")
    it.set_defaults(fn=cmd_intent)
    rb = sub.add_parser("rollback", help="undo a run: remove worktree, "
                        "delete migration branch, restore base checkout")
    rb.add_argument("--repo", required=True)
    rb.add_argument("--evidence", default="repoproof-evidence.json",
                    help="evidence JSON from the run (branch/base/"
                         "worktree/backup read from it)")
    rb.add_argument("--branch", help="migration branch (override)")
    rb.add_argument("--base", help="base branch to return to (override)")
    rb.add_argument("--worktree", help="worktree path (override)")
    rb.add_argument("--force", action="store_true",
                    help="discard dirty worktree/checkout changes")
    rb.add_argument("--drop-backup", action="store_true",
                    help="also delete the backup snapshot branch+bundle")
    rb.set_defaults(fn=cmd_rollback)
    apy = sub.add_parser(
        "apply-plan",
        help="apply ONLY approved site ids from a repoproof.plan/1 plan "
             "(branch or worktree; compile/tests/static from the plan; "
             "NO commit, NO push; validation failure exits 3 and blocks "
             "commit in gates; refusals exit 2)")
    apy.add_argument("--plan", required=True, help="plan JSON path")
    apy.add_argument("--decisions", required=True,
                     help="decisions JSON: {run_id, approved_site_ids, "
                          "rejected_site_ids}")
    apy.add_argument("--evidence", default="repoproof-evidence.json")
    apy.add_argument("--pr-body", default="repoproof-pr-body.md")
    apy.add_argument("--worktree", nargs="?", const="auto", default=None,
                     metavar="PATH",
                     help="apply in an isolated git worktree (optional "
                          "path, or bare --worktree for the default "
                          "sibling; --worktree auto is also accepted)")
    apy.add_argument("--branch",
                     help="branch name (default: the plan's suggested "
                          "branch; an existing branch is refused, never "
                          "silently reset)")
    apy.add_argument("--no-backup", action="store_true",
                     help="skip the pre-apply backup snapshot")
    apy.set_defaults(fn=cmd_apply_plan)
    fin = sub.add_parser(
        "finalize-plan",
        help="separate commit approval: stage ONLY "
             "evidence.changed_files and commit in apply_root; refuses "
             "if gates block commit")
    fin.add_argument("--evidence", required=True,
                     help="evidence JSON from apply-plan (updated in place)")
    fin.add_argument("--commit", action="store_true",
                     help="explicit commit approval (required)")
    fin.add_argument("--message", help="commit message override")
    fin.set_defaults(fn=cmd_finalize_plan)
    rt = sub.add_parser(
        "retry", help="retry a stopped run with the recovery prompt "
                      "RepoProof wrote from its receipt: fresh no-write "
                      "analysis (plan-only, or verify-only for audits), "
                      "every check again, original receipt kept. Uses "
                      "SubQ credit again")
    rt.add_argument("--from-evidence", required=True,
                    help="receipt JSON of the stopped run")
    rt.add_argument("--print-prompt", action="store_true",
                    help="print the generated recovery prompt and exit")
    rt.add_argument("--guidance",
                    help="your edited recovery prompt or clarification "
                         "(default: the generated prompt as written)")
    rt.add_argument("--guidance-file",
                    help="file holding your edited recovery prompt")
    rt.add_argument("--suggested", metavar="ACTION",
                    help="one suggested action id from the failure "
                         "(for example keep-history or rename-history)")
    rt.add_argument("--decision", action="append", metavar="ID=keep|rename",
                    help="explicit decision per unresolved ledger id; "
                         "covering every place resumes the saved run "
                         "with no model call when files are unchanged")
    rt.add_argument("--docs-history-policy", choices=["ask", "preserve"],
                    default=None,
                    help="override the original old-version-text policy")
    rt.add_argument("--plan", metavar="PATH",
                    help="new plan JSON path (required unless audit)")
    rt.add_argument("--evidence", default="repoproof-retry-evidence.json")
    rt.add_argument("--pr-body", default="repoproof-retry-pr-body.md")
    rt.set_defaults(fn=cmd_retry)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
