# How RepoProof handles large jobs

Modes A-E shipped in 0.3.3; the search ledger below was added in 0.5.0.
Rows marked roadmap are not in the product. Plain code decides the mode
before any model call. A model never chooses the mode, and no mode
silently truncates, samples, or takes only the top search hits.

Terms used in this page and in run records: the **included files** are
the files you include (records and flags may call them the corpus); the
**closure** is the affected code; **tripwires** are plain-code warning
signs scanned for in the other files; a **shard** is one part of a split
job; the **atlas** is a local map of classes, functions, and imports;
**critique** is a second checking pass by the same model with a fresh
prompt. No live refactor above 4M tokens has been run: the split below
was tested at a forced low ceiling, and full Django has only had a size
check.

## 1. Inputs, all measured locally before any model call

| Input | Source |
|---|---|
| Included files | Tracked safe Python-project text by default, or explicit `--path-prefix/--include/--exclude`; every included path, bytes, lines, SHA-256 and every exclusion reason |
| Estimated tokens | `(bytes + 7×lines + 48×files + 3) // 4` (line numbers/headers included). Not a tokenizer count; the record also carries API-reported prompt/completion tokens |
| Context budget | [SubQ Savant](https://subq.ai) 4,000,000 tokens; corpus ceiling 3,500,000 estimated tokens, hard cap. Users may lower it (including forced-ceiling tests), never raise it |
| Change class | Preset + symbol map/target. Localized: rename, API signature, config, dead-code target, module move, sync/async target, or another preset with an explicit map/target. Global: security, license, type-strictness, and unlocalized changes |
| Atlas confidence | High iff ≥90% of included files are Python/stubs and ≥98% of those parse. Otherwise low |
| Closure / tripwires | §4–5; sizes in estimated tokens |
| Overrides | `--execution-mode auto|single|closure|partitioned-closure|full-partitioned|refuse`; VS Code `repoproof.executionMode`. Overrides can force stricter/full work or block; they cannot make an oversized corpus single-pass |
| Cost | Estimated prompt tokens for the first pass, x2 with one checking pass, at list input price. Parts run one at a time; time is a rough estimate |

## 2. Decision procedure and exact mode entry

```text
if refuse and corpus > ceiling                         -> E
elif corpus <= ceiling and requested in {auto,single}  -> A
elif requested == single                               -> E
else:
  build/load atlas; tripwire-scan every included file; build closure
  if not localized or confidence != high or closure empty
     or requested == full-partitioned                  -> D
  elif closure <= ceiling and not partitioned forced  -> B
  else                                                 -> C
  if one primary file alone > ceiling                  -> E
```

- **A — single-pass.** Savant reads all included files in one
  context. This is the default whenever it fits.
- **B — affected code + a check of the rest.** Savant reads the whole impact closure
  unfiltered (whole files, not grep snippets). Every other included file
  was deterministically tripwire-scanned; any hit is in the closure.
  Tripwire scanning is **not** reading for meaning.
- **C — partitioned closure.** The closure is partitioned; the other files
  are tripwire-scanned as in B.
- **D — full-corpus partitioned.** Every included file is a primary file
  in exactly one shard. Used for global audits/changes, low atlas
  confidence, empty closure, or when forced.
- **E — blocked / needs decision.** No model call and no truncation. The report says why and how to narrow or re-run auto.

## 3. Token budgeting and shards

The 500,000 tokens between the 3.5M corpus ceiling and Savant's 4M
context reserve instructions, change spec, contract packet growth and
output. Line numbers and file headers are already in the estimate.
Shard budget is `max(10,000, ceiling − packet_estimate − 4,000)`.
Directories (first three path components) stay together when they fit;
oversized directories split in path order; units are first-fit packed
largest-first, deterministically. Critique re-sends the same primary
shard plus packet and findings, so critique is budgeted as another pass.

Invariants, tested: primary files appear **exactly once**; shard records
carry file hashes; the shared packet is context-only and never primary
coverage; edits may point at primary files only; exact duplicates merge;
the same line with different edits is a blocking conflict.
Completed shards are cached under `~/.cache/repoproof/<repo>/<spec-hash>/`
keyed by file hashes, so cancel/resume reuses them. Boundary overlap
today is the contract packet plus package interfaces in the closure;
duplicating whole boundary files as context-only is roadmap.

## 4. Atlas

Schema 1, cached by corpus SHA-256 (any included file change invalidates
it): per file, parse status, imports, classes with bases and method
signatures, functions/signatures, `__all__` exports. Python AST only.
Parse failures and non-Python files are named/counted and lower
confidence. Binaries, secrets, lockfiles, minified, >512KB, build/vendor
files are excluded in the manifest with reasons — never listed as read.
Generated text that is tracked and safe is included like other text.
Unknown languages get text tripwires and, above the confidence threshold,
force D rather than a closure. JS/TS and other ASTs are roadmap.

## 5. Tripwires and closure fixpoint

Every included file is scanned for: exact identifier/string;
case-insensitive term; rare symbol components (≤15% of files);
quoted fragments / generated-name pieces (e.g. `'old_' + 'name'`);
reflection or serialization co-occurrence (`getattr/hasattr/setattr`,
`__getattr__`, importlib, eval/exec, pickle, entry points); and
config/non-Python hits. Any hit expands the closure.

Closure starts at all hits, then iterates to a bounded fixpoint:
classes defining a target term, their bases and subclasses (name-based
AST edges, over-inclusive when a name is ambiguous), and package
`__init__.py` interfaces. Imports/exports are in the atlas and packet;
full import-graph closure is roadmap, and it is not part of the product today.
Known residual risk in B/C: a name generated by transformation with no
exact term, rare component or quoted fragment, or supplied only by
external runtime config, can evade tripwires. That is why the record for B/C
distinguishes reading for meaning from tripwire scanning, and why
`full-partitioned` can always be forced.

## 6. Shared contract packet

Every B/C/D pass receives the authoritative change spec plus: target and
same-name definitions with signatures and bases, closure inheritance and
exports, and the tripwire summary. Capped at 48,000 characters;
truncation and limits are recorded. Dynamic registration, generated code
and non-Python semantics may be absent from the packet.

## 7. Ledger, line checks, second pass, and refusal

For a rename with a name map, plain code first lists every exact
occurrence in the files a pass will read. That list is the ledger.
[SubQ Savant](https://subq.ai) decides each listed place: change it,
leave it, or say unsure. Anything unaccounted for refuses the run. In a
split job each part has its own ledger; in modes B and C, files that
were only tripwire-scanned are not on a ledger, and the record says so.

All modes then converge on the same pipeline:

1. Every proposed edit is checked against the real line; edits that
   fail are rejected, never applied.
2. Critique: A/B re-read their primary corpus/closure; C/D critique each
   shard serially, with repair re-enumeration when rounds allow, then a
   cross-shard reconciliation critique over findings, packet and manifest
   (explicitly **not** a corpus re-read). Deterministic reconciliation
   merges duplicates and blocks conflicts.
3. One merged patch preflight/simulation, then acceptance checks.
4. Apply only if checks pass; compile changed Python, run the user's tests
   and optional static command; PR only after validation.

Escalation today: low confidence/global/empty closure escalates to D
before any model call; unresolved critique, edits that failed the line check, conflicts
or failed tests block apply/PR. Automatic
B/C→D rerun after a failed critique is roadmap; forcing D is available now.

## 8. What the record says

The run record lists every included file and, under `execution`: mode and why,
ceiling/context, atlas summary, tripwires, closure reasons, packet limits,
shards with hashes, Savant-read files, tripwire-only files, estimate and
result. In plain terms:

- A: all included files in one context.
- B: Savant read the whole closure; every other included file was
  deterministically tripwire-scanned, which is not reading for meaning.
- C: the whole affected code covered across shards, not one-context
  reasoning; the other files tripwire-scanned.
- D: every included file covered across shards, not one-context
  reasoning.
- E: stopped; nothing was read by a model.

None of these is a guarantee that nothing was missed. The model proposes; plain code
checks edits against the real lines; the user's tests decide.

## 9. In the plugin

The size check is local, no key, nothing sent: mode and why, files/lines/tokens,
shards, Savant-read vs tripwire-only counts, cost/time estimate, largest
areas and exclusions. It runs before preset prompts and any model call;
the actual symbol can only refine a generic oversized plan at run time.
Progress streams per shard; cancel kills the child; completed shards
resume from cache. `repoproof.executionMode` forces stricter modes.

## 10. Test matrix

| Case | Status |
|---|---|
| A/B/C/D/E selection, primary-exactly-once, hashes | Unit tested |
| Dynamic quoted-string trap, same-name trap in closure | Unit tested |
| Cross-shard inheritance/config/test files | Inheritance/package unit tested; live forced-ceiling Django run in `proof-partitioned/` |
| Parse failure → low confidence → D | Unit tested |
| Global audit → D, all files primary | Unit tested |
| Forced-low-ceiling Django split vs the earlier run | Live run: 132 of 132 recorded locations found, 0 missed, 0 extra, checked only, nothing applied; the checking pass held the gate on a cross-part question, 2 places undecided. `proof-partitioned/README.md` |
| Real job above 3.5M estimated tokens | No live refactor above 4M tokens has been run. Full Django (about 5.21M estimated tokens) has only had a local size check |
| Resume/cache, conflict blocking | Implemented; cache keyed by spec+hashes |

## 11. Implemented today vs roadmap

| Implemented | Roadmap |
|---|---|
| Modes A–E, Python atlas/cache, tripwires, target-class closure, packet, directory-aware shards, serial enumeration/critique, resume cache, reconciliation, refusal checks, records, plugin size check | JS/TS/other ASTs, full import-graph closure, whole boundary-file overlap, automatic B/C→D rerun after failed critique, parallel shards, signed evidence |
