# A forced split at 300,000 tokens

Dec 18, 2026. When a job does not fit one [SubQ Savant](https://subq.ai)
context, RepoProof splits it openly or stops
([how large jobs are handled](../docs/execution-strategy.md)). This run
forced a low ceiling on a job with a recorded answer and compared the
locations. No live refactor above 4M tokens has been run.

## Setup

- Included: the pristine Django 5.1.4 package only, 879 Python files,
  155,128 lines, about 1,667,986 estimated tokens. No added test file,
  so the comparison list is the **135 verified Django places changed**
  in the recorded run (`../results.json`, Django files only) — 132
  distinct file-and-line locations, because three lines carry two
  places each. This is a comparison with a recorded answer, not a
  completeness total.
- Change: `deconstruct()` → `serialize_for_migration()`, no alias.
- Forced `--max-corpus-tokens 300000` (users may lower the 3.5M ceiling,
  never raise it). Checked only: nothing was applied and no tests ran.

## What the size check chose

Mode **C, split affected code**. A local map of the Python code plus a
warning-sign scan of all 879 files produced 157 affected files
(~561,089 estimated tokens), split into two parts with a shared
summary of the change: part 1 = 44 primary files (about 285,698
tokens), part 2 = 113 (about 275,391). The other **722 files were
scanned for warning signs, not read for meaning**.

## Result

- 135 places checked against the real lines, 0 rejected, 0 patch failures.
- **Every one of the 132 recorded file-and-line locations found,
  0 missed, 0 extra.** The 135 vs 132 count is three lines
  (`django/utils/deconstruct.py:55`, `django/db/models/indexes.py:211`,
  `django/db/migrations/state.py:980`) expressed as two places each,
  with the same resulting text.
- The gate stayed blocked. Part 2's checking pass passed clean. Part
  1's checking pass flagged a question it could not settle from its
  own files: the `@deconstructible` decorator injects a method named
  `deconstruct` onto classes in part 1, and the decorator's source
  sits in part 2 — so whether that injection is renamed with the API
  could not be confirmed from inside the part. Recovery could not
  settle it either, and the run stopped with 2 places undecided
  rather than guess. (In the one-context run the injection site is
  itself a listed place: `django/utils/deconstruct.py:55`.)
- For comparison: 56 call-search lines, 142 word-search lines.

## Tokens

All model passes in this run: 1,454,172 prompt / 161,435 completion
tokens, $0.2261 at published pricing (the receipt's own accounting).
First passes, from the run log: part 1, 287,241 prompt / 25,699
completion tokens; part 2, 287,514 / 28,856.

## Full Django: a size check only

The full Django sdist including its test suite is 2,788 Python files,
about 5,209,885 estimated tokens, above the 3.5M ceiling and Savant's
4M context. The local size check (`full-django-preflight.json`) selects
mode C: 1,792 affected files in 2 parts, 996 files scanned only. The
affected set is over-inclusive (name-based inheritance). No live run
followed.

## Scope

The affected code was covered across two parts, not read in one context.
The other files were scanned for warning signs, not read for meaning.
One repo, one forced ceiling, a recorded answer, nothing applied — and
this time the split run's own checking pass stopped the gate on a
cross-part question, which is recorded in the receipt, not smoothed over.
