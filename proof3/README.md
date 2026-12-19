# Pygments: the safety check held

Dec 13, 2026. Pygments 2.21.0, official PyPI sdist (SHA-256
`610ca751c9bc2492b38eb9a38a7fbc93edbbb2d7182edaf34e66ae493dee5c8c`), with no
added test file. Change: `Lexer.get_tokens_unprocessed` →
`tokenize_unprocessed`, hierarchy + callers + tests + API docs; similar
names (`get_tokens`, `get_tokens_with_index`) must not change. Included:
382 files, 134,044 lines, ~1,429,591 estimated tokens; test data
under `tests/examplefiles/` and `tests/snippets/` excluded and recorded.
Baseline: 115 call-grep lines, 187 word-grep lines. The name is
distinctive, so word grep can locate its lines — this tests
scope, the second pass, the refusal checks, and tests. Word search
could locate these lines.
Baseline selected tests before any change: 3,343 passed, 15 skipped.

## What happened

1. **Attempt 1:** one [SubQ Savant](https://subq.ai) pass, 1,735,350
   prompt tokens, 184 places checked against the real lines. The
   checking pass returned no content, so nothing was applied
   (`evidence-first-attempt.json`).
2. **Attempt 2:** the second pass correctly found 3 missed lines
   (maple.py:259, pawn.py:117/119). Listing again fixed those but
   dropped six others, and the next checking round wrongly passed. The
   project's own tests caught it: 53 failed, 3,290 passed. No commit or
   PR followed (`evidence-attempt2-tests-failed.json`). The work copy
   was reverted.
3. **What changed afterwards:** a plain-code check now runs after every
   checking round. Every exact old-name line in the files Savant read
   must be a planned place or a listed exclusion. The search ledger in
   0.5.0 starts from that list instead of checking it at the end.
4. **Attempt 3:** three rounds under the new check. Each new list still
   dropped a few lines (12, then 17, then 4 issues; the final round
   passed the model check, but plain code caught lisp.py:2200/2202 and
   pawn.py:117/119). **183 places proposed, 0 applied.**

Cumulative usage recorded in the final evidence (it carries prior
attempts forward): 15,644,663 prompt / 276,841 completion tokens.

## What this shows

A 1.7M-token pass plus a second pass by the same model can still drop
lines, and a checking round can pass wrongly. Plain-code accounting for
every exact occurrence, line checks, your approval, and the project's
tests are what stand between a proposal and your code. When they
disagree, RepoProof applies nothing.
