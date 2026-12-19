"""Deterministic candidate ledger ("search floor") for RepoProof.

Lesson from the Migration Bench Scrapy task: asking a model to enumerate
sites from a giant context and only *checking* afterwards with exact-term
search gets the order backwards. Exact search is free and exhaustive for
literal names, so it goes FIRST: every literal occurrence becomes a
numbered ledger entry and the model's real job is adjudication (which
same-name occurrences belong to the change) plus finding non-literal
sites search cannot see.

Guarantee, per occurrence (not per line): every exact / constructed
entry must carry an explicit classification -- "in" answered by a site
that names its ledger id (or whose unique old_text span covers the
occurrence), or "out" with a non-empty reason. Silence, a neighbouring
site on the same line, an empty reason, and "uncertain" all block.
Substring identifiers (``_old_helper``) are deterministically excluded
by a disclosed rule and grouped in the receipt, because the spec already
says they are not renamed; the model may promote one to "in" only with a
reason and an answering site, and an explicit "uncertain" still blocks.
Uncovered entries are fed back explicitly in bounded reconciliation
rounds; a run that still has any is refused, never applied.

No model calls live here. Everything is deterministic and unit-testable;
the engine supplies an ``ask_fn`` for reconciliation rounds.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

VALID_VERDICTS = {"in", "out", "uncertain"}
MANDATORY_KINDS = {"exact", "constructed"}
SUBSTRING_RULE = (
    "substring identifiers deterministically excluded by rule (the spec "
    "does not rename identifiers that merely contain the term), grouped "
    "by identifier in the receipt; a model promotion to 'in' needs a "
    "reason plus an answering site, and 'uncertain' still blocks")

# Shared by enumeration, reconciliation, critique, and recovery prompts.
# Deliberately narrow (Migration Bench lesson: old-version compatibility
# text was quietly judged "out" by one pass and blessed by the same model
# critiquing it). The prompt explains the policy; the deterministic
# docs/history guard below is what enforces it when a model does not.
DOCS_POLICY = (
    "DOCS AND COMPATIBILITY TEXT: current docs, docstrings, comments, "
    "and examples naming the migrated API are in scope, including "
    "\"added/changed in version X\" notes that describe the current API "
    "(for example, current \"call API_NAME()\" changes). Narrow "
    "exception: text that explicitly tells users of an older or other "
    "version what name to use (\"on 1.x, call API_NAME()\"), a "
    "compatibility example for that version, or a changelog / "
    "release-history entry recording the name as it was in a past "
    "release. Unless the spec or scope rule explicitly says whether "
    "to update or leave such text, do not guess in or out: classify "
    "its ledger id \"uncertain\" (or report the location uncertain) "
    "with that reason; uncertain blocks for a human policy call. A "
    "version number or a date alone does not trigger this.")

DOCS_HISTORY_POLICIES = {"ask", "preserve"}
# A clear history container may be left alone without a policy question.
# Current documentation is different: an old-version paragraph inside a
# current guide may need preserving, rewriting, or deleting, and that is
# a human product decision rather than a silent model exclusion.
_HISTORY_PARTS = {"changelog", "changes", "history", "news",
                  "release-notes", "release_notes", "releasenotes",
                  "whatsnew", "whats-new", "whats_new"}
_DOC_SUFFIXES = {".rst", ".md", ".markdown", ".txt", ".adoc", ".asciidoc"}
_DOC_PARTS = {"doc", "docs", "documentation"}
# The model's own reason is evidence: if it says an occurrence is out
# *because* it is old/compatibility/migration text, code need not guess
# whether preserving it was intended. Word boundaries keep identifiers
# such as ``old_name`` from triggering the guard by themselves.
_TEMPORAL_REASON = re.compile(
    r"\b(?:old(?:er)?|earlier|previous(?:ly)?|prior|legacy|former(?:ly)?|"
    r"histor(?:y|ical)|compatib\w*|changelog|migration|migrating|"
    r"deprecated|deprecation|superseded|backwards?|backward|"
    r"release[- ]history|old[- ]version|version[- ]specific)\b|"
    r"\b(?:before|until|up to|lower than|and lower|and earlier|"
    r"and older)\b.{0,32}\b(?:version|release|\d+(?:\.\d+)+)\b|"
    r"\b\d+(?:\.\d+)+\s+and\s+(?:lower|earlier|older)\b",
    re.IGNORECASE)
# Strong context signals only. A bare version, date, or
# versionadded/versionchanged note deliberately does not trigger this.
_TEMPORAL_CONTEXT = re.compile(
    r"\b\d+(?:\.\d+)+\s+and\s+(?:lower|earlier|older)\b|"
    r"\b(?:older|earlier|previous|legacy|prior)\s+"
    r"(?:version|versions|release|releases)\b|"
    r"\b(?:backwards?|backward)[- ]compatib\w*\b|"
    r"\bcompatibility\s+(?:with|for|example|method|name|shim|alias)\b|"
    r"\b(?:prior to|before version|until version|up to version)\b|"
    r"\b(?:migration guide|migrating from|upgrade guide)\b",
    re.IGNORECASE)


def _history_policy(value) -> str:
    return value if value in DOCS_HISTORY_POLICIES else "ask"


def _is_history_container(path: str) -> bool:
    parts = [p.lower() for p in str(path).replace("\\", "/").split("/")
             if p]
    if not parts:
        return False
    stem = parts[-1].rsplit(".", 1)[0]
    return stem in _HISTORY_PARTS or any(p in _HISTORY_PARTS
                                        for p in parts[:-1])


def _is_documentation(path: str) -> bool:
    p = Path(str(path).replace("\\", "/"))
    return (p.suffix.lower() in _DOC_SUFFIXES
            or any(part.lower() in _DOC_PARTS for part in p.parts))


def docs_history_guard_reason(entry, classification,
                              history_policy="ask") -> str | None:
    """Why a mandatory ``out`` needs a human policy call, or ``None``.

    This is a stop, not a semantic verdict. It never decides that the
    occurrence belongs in the diff. Under the default ``ask`` policy, a
    temporal/compatibility exclusion outside a clear history container
    is uncovered and is recorded as uncertain in ledger state. A user
    who has already decided to preserve such text can choose
    ``preserve`` before the run. Same-name/unrelated exclusions with no
    temporal signal are untouched.
    """
    if (_history_policy(history_policy) == "preserve"
            or not entry or entry.get("kind") not in MANDATORY_KINDS
            or not classification
            or classification.get("verdict") != "out"
            or _is_history_container(entry.get("file", ""))):
        return None
    reason = str(classification.get("reason") or "")
    if _TEMPORAL_REASON.search(reason):
        return "model exclusion cites old-version/history/compatibility text"
    if _is_documentation(entry.get("file", "")):
        context = str(entry.get("context_text")
                      or entry.get("line_text") or entry.get("text") or "")
        if _TEMPORAL_CONTEXT.search(context):
            return ("current documentation has old-version/compatibility "
                    "context")
    return None


def _apply_docs_history_guard(ledger, classifications,
                              history_policy="ask", prior=()):
    """(classifications, guard records), with guarded outs uncertain."""
    policy = _history_policy(history_policy)
    out = {k: dict(v) for k, v in (classifications or {}).items()
           if isinstance(v, dict)}
    records = [dict(x) for x in prior or () if isinstance(x, dict)]
    known = {(x.get("id"), x.get("model_reason")) for x in records}
    for e in ledger or []:
        c = out.get(e["id"])
        why = docs_history_guard_reason(e, c, policy)
        if not why:
            continue
        record = {"id": e["id"], "file": e["file"], "line": e["line"],
                  "col": e["col"], "match": e["match"],
                  "policy": policy, "basis": why,
                  "model_verdict": "out",
                  "model_reason": c.get("reason", ""),
                  "result": "uncertain"}
        if (record["id"], record["model_reason"]) not in known:
            records.append(record)
            known.add((record["id"], record["model_reason"]))
        out[e["id"]] = {
            "verdict": "uncertain",
            "reason": ("docs/history policy (ask): " + why
                       + "; human decision required (model said out: "
                       + (c.get("reason") or "no reason") + ")")}
    return out, records


# "pro" + "cess_x" / 'pro''cess_x' style concatenations of string literals.
_CONCAT = re.compile(
    r"""(?:'[^'\n]*'|"[^"\n]*")(?:\s*\+?\s*(?:'[^'\n]*'|"[^"\n]*"))+""")
_LITERAL = re.compile(r"""'([^'\n]*)'|"([^"\n]*)" """.strip())
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _rel(repo: Path, f) -> str:
    p = Path(f)
    return p.relative_to(repo).as_posix() if p.is_absolute() else p.as_posix()


def build_ledger(repo: Path, files, maps: dict) -> list[dict]:
    """Every deterministic candidate occurrence, one entry per occurrence.

    Kinds: ``exact`` (word-boundary literal), ``substring`` (identifier
    that merely contains the term, e.g. ``_old_helper`` / ``old_async``),
    and ``constructed`` (same-line adjacent string literals whose
    concatenation equals the term -- only that narrow shape; f-strings,
    format/join/variables stay model-dependent). Identity maps
    (old == new) and empty terms are skipped.
    """
    entries = []
    terms = [(o, n) for o, n in (maps or {}).items() if o and o != n]
    if not terms:
        return entries
    for f in files:
        rel = _rel(repo, f)
        try:
            lines = (repo / rel).read_text(errors="replace").splitlines()
        except OSError:
            continue
        for lineno, line in enumerate(lines, 1):
            # Engine-internal context for the docs/history guard. The
            # example that needs a policy call is often several lines
            # below the old-version sentence that explains it.
            context = "\n".join(lines[max(0, lineno - 21):lineno + 20])
            for old, new in terms:
                exact_spans = []
                for m in re.finditer(r"\b" + re.escape(old) + r"\b", line):
                    exact_spans.append(m.span())
                    entries.append(_entry(rel, lineno, m.start(), old, new,
                                          "exact", m.group(0), line,
                                          context))
                for m in _IDENT.finditer(line):
                    if old in m.group(0) and m.group(0) != old:
                        entries.append(_entry(rel, lineno, m.start(), old,
                                              new, "substring", m.group(0),
                                              line, context))
                for m in _CONCAT.finditer(line):
                    joined = "".join(a or b for a, b in
                                     _LITERAL.findall(m.group(0)))
                    if joined == old and not any(
                            s <= m.start() < e for s, e in exact_spans):
                        entries.append(_entry(rel, lineno, m.start(), old,
                                              new, "constructed",
                                              m.group(0), line, context))
    entries.sort(key=lambda e: (e["file"], e["line"], e["col"], e["kind"],
                                e["term"]))
    for i, e in enumerate(entries, 1):
        e["id"] = f"C{i:04d}"
    return entries


def _entry(rel, line, col, old, new, kind, match, text, context=""):
    # Snippet centred on the match, never truncated from line start, so
    # two occurrences on one long line stay distinguishable (with col).
    start = max(0, col - 80)
    end = min(len(text), col + len(match) + 80)
    snippet = (("..." if start else "") + text[start:end]
               + ("..." if end < len(text) else ""))
    return {"id": None, "file": rel, "line": line, "col": col, "term": old,
            "new": new, "kind": kind, "match": match, "text": snippet,
            # Full line/context are engine-internal (span fallback and
            # docs/history guard); receipts and hashes strip them.
            "line_text": text, "context_text": context}


def _row(e):
    return json.dumps([e["id"], e["file"], e["line"], e["col"], e["kind"],
                       e["match"], e["text"]])


def ledger_prompt(ledger: list[dict], *, required: bool = False) -> str:
    """Prompt block: classify every mandatory ID, then add the rest.

    ``required=True`` (reconciliation rounds) means every entry passed in
    -- including a substring the model left uncertain or promoted without
    a site -- must be decided this round.
    """
    mandatory = [e for e in ledger
                 if required or e["kind"] in MANDATORY_KINDS]
    substrings = [] if required else [e for e in ledger
                                      if e["kind"] == "substring"]
    rows = "\n".join(_row(e) for e in mandatory)
    groups = {}
    for e in substrings:
        groups.setdefault(e["match"], []).append(e)
    group_rows = "\n".join(json.dumps(
        [name, len(es), [[e["id"], e["file"], e["line"], e["col"]]
                         for e in es]])
        for name, es in sorted(groups.items()))
    return f"""
CANDIDATE LEDGER — deterministic search floor ({len(ledger)} entries, {len(mandatory)} mandatory).
Exact search already found every literal occurrence below; do NOT
re-enumerate from memory. Your job is adjudication, PER OCCURRENCE:
1. Classify EVERY mandatory ledger id exactly once: "in" (belongs to
   this change), "out" (same name, different thing / unrelated), or
   "uncertain" only if the corpus genuinely cannot decide.
   {DOCS_POLICY}
   Every "out" and "uncertain" needs a short non-empty reason.
   Two occurrences on one line are two ids and need two decisions;
   silence is not an exclusion, and a site elsewhere on the line does
   not decide an id.
2. Emit a site for every "in" entry, with the ledger id it answers as
   the site array's 6th element: [file,line,kind,old_text,new_text,
   "C0001"] (a list of ids only when one old_text span truly covers
   several occurrences). An "in" with no answering site is undecided.
3. Substring identifiers are excluded by rule and need NO classification
   (grouped below for audit). Promote one only if it genuinely must
   change: classify it "in" WITH a reason and emit its site with its id.
4. Then ADD non-ledger sites search cannot see: constructed names not in
   the ledger, aliases, dispatch tables, docs naming the API without the
   literal term. Their 6th element is "".
Add this key to the JSON object:
 "ledger":[["C0001","in",""],["C0002","out","private helper"]]
A response that leaves any mandatory id unclassified, reasonless, or
"in" without a site will be sent back with exactly those ids; a run
that still has any is refused and applies nothing.
===== LEDGER [id,file,line,col,kind,match,line_text] =====
{rows}
===== SUBSTRING GROUPS [identifier,count,[[id,file,line,col],...]] =====
{group_rows}
===== END LEDGER =====
"""


def parse_classifications_detailed(raw, ledger=None) -> tuple[dict, dict]:
    """(classifications, anomalies) from model JSON rows.

    Unknown ids are dropped and counted; a duplicate id with a
    conflicting verdict decides nothing (dropped, so it is fed back /
    refused) rather than silently last-wins; empty "out" reasons are
    counted here and treated as undecided by :func:`uncovered`.
    """
    known = {e["id"] for e in ledger} if ledger is not None else None
    out, conflicted = {}, set()
    anomalies = {"duplicate_ids": 0, "duplicate_conflicts": 0,
                 "unknown_ids": 0, "empty_out_reasons": 0,
                 "invalid_rows": 0}
    for row in raw or []:
        if isinstance(row, dict):
            cid, verdict = row.get("id"), row.get("verdict")
            reason = row.get("reason", "")
        elif isinstance(row, (list, tuple)) and len(row) >= 2:
            cid, verdict = row[0], row[1]
            reason = row[2] if len(row) > 2 else ""
        else:
            anomalies["invalid_rows"] += 1
            continue
        if not isinstance(cid, str) or verdict not in VALID_VERDICTS:
            anomalies["invalid_rows"] += 1
            continue
        if known is not None and cid not in known:
            anomalies["unknown_ids"] += 1
            continue
        reason = str(reason or "").strip()
        if verdict == "out" and not reason:
            anomalies["empty_out_reasons"] += 1
        if cid in conflicted:
            anomalies["duplicate_ids"] += 1
            continue
        if cid in out:
            anomalies["duplicate_ids"] += 1
            if out[cid]["verdict"] != verdict:
                anomalies["duplicate_conflicts"] += 1
                conflicted.add(cid)
                del out[cid]
            elif reason and not out[cid]["reason"]:
                out[cid]["reason"] = reason
            continue
        out[cid] = {"verdict": verdict, "reason": reason}
    return out, anomalies


def parse_classifications(raw, ledger=None) -> dict:
    """{{id: {{verdict, reason}}}}; see parse_classifications_detailed."""
    return parse_classifications_detailed(raw, ledger)[0]


def _site_ledger_ids(site) -> list:
    ids = []
    for value in (site.get("ledger_id"), site.get("ledger_ids")):
        if isinstance(value, str) and value:
            ids += [x.strip() for x in value.split(",") if x.strip()]
        elif isinstance(value, (list, tuple)):
            ids += [x for x in value if isinstance(x, str) and x]
    return list(dict.fromkeys(ids))


def _occurrences(line: str, needle: str) -> list:
    starts, at = [], line.find(needle) if needle else -1
    while at >= 0:
        starts.append(at)
        at = line.find(needle, at + 1)
    return starts


def answered_by_sites(ledger, sites) -> dict:
    """{{ledger_id: [site indexes]}} a site genuinely answers.

    Explicit: the site names the id, cites the entry's file+line, and its
    old_text occurs on that line overlapping the occurrence span.
    Fallback (no id): old_text occurs exactly once on the cited line and
    that span overlaps the occurrence. An ambiguous old_text (the same
    text twice on a line) answers nothing by fallback -- preflight would
    refuse the edit anyway -- so one site can never silently cover two
    occurrences it does not span.
    """
    by_id = {e["id"]: e for e in ledger}
    by_line = {}
    for e in ledger:
        by_line.setdefault((e["file"], e["line"]), []).append(e)
    answered = {}
    for idx, site in enumerate(sites or []):
        if not isinstance(site, dict):
            continue
        cited = (str(site.get("file", "")).replace("\\", "/"),
                 site.get("line"))
        old = site.get("old_text")
        if not isinstance(old, str) or not old:
            continue
        ids = _site_ledger_ids(site)
        candidates = ([by_id[i] for i in ids if i in by_id] if ids
                      else by_line.get(cited, []))
        for e in candidates:
            if (e["file"], e["line"]) != cited:
                continue
            line = e.get("line_text")
            if line is None:      # foreign/legacy entry: explicit id only
                if ids:
                    answered.setdefault(e["id"], []).append(idx)
                continue
            starts = _occurrences(line, old)
            if not ids and len(starts) != 1:
                continue
            if any(s < e["col"] + len(e["match"]) and e["col"] < s + len(old)
                   for s in starts):
                answered.setdefault(e["id"], []).append(idx)
    return answered


def uncovered(ledger, sites, excluded, classifications,
              history_policy="ask") -> list[dict]:
    """Entries not explicitly decided, per occurrence.

    ``excluded`` (the legacy line list) deliberately decides nothing
    here: only a classification does. Undecided = no classification,
    "uncertain", "out" without a reason, a docs/history-guarded "out",
    "in" without an answering site, or a substring promotion without a
    reason. An unmentioned substring is excluded by the disclosed rule.
    """
    answered = answered_by_sites(ledger, sites)
    missing = []
    for e in ledger:
        c = (classifications or {}).get(e["id"])
        if e["kind"] == "substring" and (not c or c["verdict"] == "out"):
            continue
        if c and c["verdict"] == "out" and c.get("reason") \
                and not docs_history_guard_reason(e, c, history_policy):
            continue
        if (c and c["verdict"] == "in" and e["id"] in answered
                and (e["kind"] in MANDATORY_KINDS or c.get("reason"))):
            continue
        missing.append(e)
    return missing


def refusal_reasons(missing, classifications, *, context="") -> list:
    if not missing:
        return []
    where = f"{context}: " if context else ""
    reasons = [
        f"{where}{len(missing)} ledger "
        f"entr{'y' if len(missing) == 1 else 'ies'} not explicitly "
        "decided (unclassified, uncertain, reasonless or "
        "docs/history-guarded 'out', or 'in' without an answering site): "
        + ", ".join(f"{e['id']} {e['file']}:{e['line']}:{e['col']}"
                    for e in missing[:20])
        + (" ..." if len(missing) > 20 else "")]
    uncertain = [e["id"] for e in missing
                 if ((classifications or {}).get(e["id"]) or {})
                 .get("verdict") == "uncertain"]
    if uncertain:
        reasons.append(f"{where}uncertain ledger entries block apply: "
                       + ", ".join(uncertain[:20]))
    return reasons


def exclusions_from(ledger, classifications,
                    history_policy="ask") -> list[list]:
    """Shown exclusions [file, line, match, reason], occurrence-level.

    Mandatory "out" rows only; substring rule exclusions live grouped in
    the receipt instead of flooding the review list.
    """
    by_id = {e["id"]: e for e in ledger}
    rows = []
    for cid, c in sorted((classifications or {}).items()):
        e = by_id.get(cid)
        if e and e["kind"] in MANDATORY_KINDS and c["verdict"] == "out" \
                and c.get("reason") \
                and not docs_history_guard_reason(e, c, history_policy):
            rows.append([e["file"], e["line"], e["match"], c["reason"]])
    return rows


def classifications_from_sites(ledger, sites, excluded) -> dict:
    """Deterministic decisions a reused (--from-sites) list actually makes.

    "In" only for occurrences a site answers (id or unique span); "out"
    only for an exclusion with a reason that names the id, names the
    column, or unambiguously names the single mandatory occurrence on
    its line. Everything else stays undecided and refuses -- a reused
    list gets checked, never trusted.
    """
    out = {cid: {"verdict": "in",
                 "reason": "answered by a site in the reused list"}
           for cid in answered_by_sites(ledger, sites)}
    by_id = {e["id"]: e for e in ledger}
    for x in excluded or []:
        if isinstance(x, dict):
            file = str(x.get("file", "")).replace("\\", "/")
            line, col = x.get("line"), x.get("col")
            match = x.get("match") or x.get("term") or x.get("text")
            reason = str(x.get("reason") or "").strip()
            cid = x.get("ledger_id") or x.get("id")
        elif isinstance(x, (list, tuple)) and len(x) >= 4:
            file, line, col = str(x[0]).replace("\\", "/"), x[1], None
            match, reason, cid = x[2], str(x[3] or "").strip(), None
        else:
            continue
        if not reason:
            continue
        if cid in by_id:
            candidates = [by_id[cid]]
        else:
            candidates = [e for e in ledger
                          if e["kind"] in MANDATORY_KINDS
                          and (e["file"], e["line"]) == (file, line)
                          and (col is None or e["col"] == col)
                          and (col is not None or not match
                               or match in (e["match"], e["term"]))]
            if len(candidates) != 1:
                continue       # ambiguous line: decides nothing
        for e in candidates:
            out.setdefault(e["id"], {"verdict": "out", "reason": reason})
    return out


def reconcile(ledger, sites, excluded, classifications, ask_fn,
              max_rounds: int = 2, anomalies=None,
              history_policy="ask") -> dict:
    """Bounded loop feeding back exactly the uncovered ledger entries.

    ``ask_fn(entries, round)`` returns a dict with any of ``sites``,
    ``excluded``, ``ledger`` (raw classification rows). Merging is
    additive: earlier sites are never dropped because a later round
    forgot them (the Scrapy failure was whole-list re-enumeration).
    ``max_rounds=0`` asks nothing and still refuses on anything
    undecided. Returns merged state plus ``refused`` reasons.
    """
    sites, excluded = list(sites or []), list(excluded or [])
    classifications = dict(classifications or {})
    anomalies = dict(anomalies or {})
    rounds = []
    for rnd in range(1, max(0, max_rounds) + 1):
        missing = uncovered(ledger, sites, excluded, classifications,
                            history_policy)
        # Entries the model explicitly called uncertain, or that the
        # docs/history guard holds for a human, are policy questions.
        # Re-asking them at full-context cost cannot answer them;
        # they stay undecided and the user is asked instead.
        missing = [e for e in missing
                   if ((classifications.get(e["id"]) or {})
                       .get("verdict") != "uncertain"
                       and not docs_history_guard_reason(
                           e, classifications.get(e["id"]) or {},
                           history_policy))]
        if not missing:
            break
        answer = ask_fn(missing, rnd) or {}
        seen = {(s.get("file"), s.get("line"), s.get("old_text"),
                 tuple(_site_ledger_ids(s)))
                for s in sites if isinstance(s, dict)}
        added = 0
        for s in answer.get("sites") or []:
            if not isinstance(s, dict):
                continue
            key = (s.get("file"), s.get("line"), s.get("old_text"),
                   tuple(_site_ledger_ids(s)))
            if key not in seen:
                sites.append(s); seen.add(key); added += 1
        excluded += [x for x in (answer.get("excluded") or [])
                     if x not in excluded]
        parsed, found = parse_classifications_detailed(
            answer.get("ledger"), ledger)
        classifications.update(parsed)
        for k, v in found.items():
            anomalies[k] = anomalies.get(k, 0) + v
        rounds.append({"round": rnd, "asked": [e["id"] for e in missing],
                       "sites_added": added,
                       **({"usage": answer["_usage"]}
                          if answer.get("_usage") else {})})
        # No-progress stop: asking the same undecided places again
        # only burns another full-context pass. They stay undecided
        # and the ledger refuses with the exact places named.
        still = {e["id"] for e in uncovered(ledger, sites, excluded,
                                            classifications,
                                            history_policy)}
        if all(e["id"] in still for e in missing):
            break
    missing = uncovered(ledger, sites, excluded, classifications,
                        history_policy)
    return {"sites": sites, "excluded": excluded,
            "classifications": classifications, "rounds": rounds,
            "uncovered": missing, "anomalies": anomalies,
            "refused": refusal_reasons(missing, classifications)}


def ledger_state(ledger, sites, classifications, *, scope="files you include",
                 source="model", applied=True, rounds=(), anomalies=None,
                 path_repairs=(), not_applied_reason=None,
                 id_history=None, history_policy="ask",
                 docs_history_guard=()) -> dict:
    """One floor state, refusal recomputed against the sites given.

    Callers re-run this after citation verification, so an "in" whose
    site was rejected refuses again instead of riding the raw pass.
    """
    policy = _history_policy(history_policy)
    classifications, guard = _apply_docs_history_guard(
        ledger, classifications, policy, docs_history_guard)
    missing = (uncovered(ledger, sites, [], classifications, policy)
               if applied else [])
    return {"ledger": list(ledger or []),
            "classifications": classifications,
            "docs_history_policy": policy,
            "docs_history_guard": guard,
            "rounds": list(rounds or []),
            "uncovered": [e["id"] for e in missing],
            "refused": refusal_reasons(missing, classifications),
            "anomalies": dict(anomalies or {}), "scope": scope,
            "source": source, "applied": bool(applied),
            "not_applied_reason": not_applied_reason,
            # Per-ID state machine history (critique-delta recovery):
            # transitions, tombstones, and terminal second flips.
            "id_history": {k: list(v) for k, v in (id_history or {}).items()},
            "path_repairs": list(path_repairs or [])}


def receipt(state, sites=()) -> dict:
    """Evidence-JSON search_floor object for one ledger (see prereg \u00a74)."""
    state = state or {}
    ledger = state.get("ledger") or []
    classifications = state.get("classifications") or {}
    if not state.get("applied"):
        return {"applied": False, "scope": state.get("scope"),
                "source": state.get("source"),
                "not_applied_reason": state.get("not_applied_reason")
                or "no rename terms, so no ledger was built",
                "refused": list(state.get("refused") or [])}
    counts = Counter(e["kind"] for e in ledger)
    answered = answered_by_sites(ledger, sites)
    missing_ids = list(state.get("uncovered") or [])
    mandatory = [e for e in ledger if e["kind"] in MANDATORY_KINDS]
    decided = {"in": 0, "out": 0, "uncertain": 0, "unclassified": 0}
    for e in mandatory:
        c = classifications.get(e["id"])
        if e["id"] in missing_ids and (not c or c["verdict"] != "uncertain"):
            decided["unclassified"] += 1
        elif c:
            decided[c["verdict"]] += 1
        else:
            decided["unclassified"] += 1
    groups = {}
    promotions = []
    for e in ledger:
        if e["kind"] != "substring":
            continue
        c = classifications.get(e["id"]) or {}
        if c.get("verdict") == "in":
            promotions.append({"id": e["id"], "file": e["file"],
                               "line": e["line"], "col": e["col"],
                               "match": e["match"],
                               "reason": c.get("reason", "")})
        else:
            groups[e["match"]] = groups.get(e["match"], 0) + 1
    canonical = [[e["id"], e["file"], e["line"], e["col"], e["term"],
                  e["kind"], e["match"]] for e in ledger]
    answering = {i for idxs in answered.values() for i in idxs}
    return {
        "applied": True, "scope": state.get("scope"),
        "source": state.get("source"),
        "search_floor_sha256": hashlib.sha256(
            Path(__file__).read_bytes()).hexdigest(),
        "ledger_sha256": hashlib.sha256(json.dumps(
            canonical, separators=(",", ":")).encode()).hexdigest(),
        "counts": {"exact": counts["exact"],
                   "constructed": counts["constructed"],
                   "substring": counts["substring"],
                   "substring_identifiers": len(
                       {e["match"] for e in ledger
                        if e["kind"] == "substring"}),
                   "mandatory": len(mandatory)},
        "decided": decided,
        "rounds": list(state.get("rounds") or []),
        "uncovered": missing_ids,
        "uncovered_entries": [
            {k: e[k] for k in ("id", "file", "line", "col", "kind",
                               "match")}
            for e in ledger if e["id"] in set(missing_ids)],
        "refused": list(state.get("refused") or []),
        "docs_history_policy": _history_policy(
            state.get("docs_history_policy")),
        "docs_history_guard": list(state.get("docs_history_guard") or []),
        "classifications": classifications,
        "id_history": state.get("id_history") or {},
        "tombstones": [{"id": cid, **t}
                       for cid, rows in (state.get("id_history") or {}).items()
                       for t in rows if t.get("tombstone")],
        "exclusions": [
            [e["file"], e["line"], e["col"], e["match"],
             classifications[e["id"]]["reason"], e["id"]]
            for e in mandatory
            if (classifications.get(e["id"]) or {}).get("verdict") == "out"
            and classifications[e["id"]].get("reason")],
        "substring_rule": SUBSTRING_RULE,
        "substring_groups": dict(sorted(groups.items())),
        "substring_promotions": promotions,
        "path_repairs": list(state.get("path_repairs") or []),
        "classification_anomalies": {
            k: (state.get("anomalies") or {}).get(k, 0)
            for k in ("duplicate_ids", "duplicate_conflicts",
                      "unknown_ids", "empty_out_reasons", "invalid_rows")},
        "non_ledger_sites": sum(1 for i, s in enumerate(sites or [])
                                if isinstance(s, dict)
                                and i not in answering),
        "ledger": [{k: v for k, v in e.items()
                    if k not in ("line_text", "context_text")}
                   for e in ledger],
    }


def repair_citations(repo: Path, sites, corpus_paths) -> tuple[list, list]:
    """Deterministic path repair, disclosed, unique matches only.

    A site whose file is outside the corpus is repaired only when exactly
    one corpus path shares its basename (or is a suffix/superstring of the
    cited path), the cited line exists there, and ``old_text`` is an exact
    substring of that line. Ambiguous or unverifiable citations are left
    untouched for the verifier to reject. Returns (sites, repairs).
    """
    if not corpus_paths:
        return list(sites or []), []
    corpus = sorted(corpus_paths)
    cache, repairs, out = {}, [], []
    for raw in sites or []:
        site = dict(raw) if isinstance(raw, dict) else raw
        if not isinstance(site, dict):
            out.append(site)
            continue
        cited = str(site.get("file", "")).replace("\\", "/")
        line, old_text = site.get("line"), site.get("old_text")
        unsafe = (cited.startswith(("/", "./")) or ".." in cited.split("/")
                  or re.match(r"^[A-Za-z]:/", cited))
        if (not unsafe and cited not in corpus_paths and isinstance(line, int)
                and isinstance(old_text, str) and old_text):
            base = cited.rsplit("/", 1)[-1]
            candidates = [p for p in corpus
                          if p.rsplit("/", 1)[-1] == base
                          or cited.endswith("/" + p) or p.endswith("/" + cited)]
            verified = []
            for p in candidates:
                if p not in cache:
                    try:
                        cache[p] = (repo / p).read_text(
                            errors="replace").splitlines()
                    except OSError:
                        cache[p] = []
                if 1 <= line <= len(cache[p]) and old_text in cache[p][line - 1]:
                    verified.append(p)
            if len(verified) == 1:
                site["path_repair"] = {"cited": cited, "repaired": verified[0],
                                       "basis": "unique basename/suffix + "
                                                "line + exact old_text"}
                site["file"] = verified[0]
                repairs.append(site["path_repair"] | {"line": line})
        out.append(site)
    return out, repairs


def ledger_gate(ledger, sites, excluded, classifications, *,
                test_cmd=None, validation=(),
                history_policy="ask") -> dict:
    """Hard gate: ledger complete, and supplied tests actually green.

    A supplied test command that failed, or was never run, blocks
    ready/PR status — it is not a warning.
    """
    missing = uncovered(ledger, sites, excluded, classifications,
                        history_policy)
    blockers = []
    if missing:
        blockers.append(f"{len(missing)} unclassified/uncertain ledger "
                        "entries: " + ", ".join(e["id"] for e in missing[:20]))
    tests = [x for x in validation or [] if x.get("name") == "tests"]
    if test_cmd and not tests:
        blockers.append("test command supplied but tests not run")
    elif test_cmd and any(x.get("exit_code") != 0 for x in tests):
        blockers.append("supplied tests failed")
    return {"status": "blocked" if blockers else "ready",
            "blockers": blockers, "ledger_entries": len(ledger),
            "uncovered": [e["id"] for e in missing],
            "exclusions": exclusions_from(ledger, classifications,
                                          history_policy)}
