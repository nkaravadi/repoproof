# Migration Bench — full record

Three breaking renames, answer keys and test commands set before any model run, on repos RepoProof had never seen. The scorecards in the [README](../README.md#results) carry the headline; this page is the full record behind them.

Recall is right lines ÷ the answer-key total; precision follows from the right and wrong counts.

| Repo | Method | Right lines | Wrong | Recall | Precision | Tests chosen in advance | Outcome |
|---|---|---:|---:|---:|---:|---|---|
| Scrapy 2.20.0 (PyPI sdist) | RepoProof | 70/86 | 0 | 0.8140 | 1.0000 | 61 passed, 9 failed | safety gate held — applied nothing |
| Scrapy 2.20.0 (PyPI sdist) | Word search (replace every exact word) | 86/86 | 9 | 1.0000 | 0.9053 | 70 passed, 0 failed | tests green |
| Scrapy 2.20.0 (PyPI sdist) | Call-only search | 14/86 | 0 | 0.1628 | 1.0000 | 59 passed, 11 failed | tests red |
| Scrapy 2.20.0 (PyPI sdist) | BM25 keyword retrieval, one search | 53/86 | 0 | 0.6163 | 1.0000 | 57 passed, 13 failed | test copy only |
| NetworkX 3.7 (PyPI sdist) | RepoProof | 102/116 | 0 | 0.8793 | 1.0000 | 1420 passed, 13 failed | safety gate held — applied nothing |
| NetworkX 3.7 (PyPI sdist) | Word search (replace every exact word) | 116/116 | 65 | 1.0000 | 0.6409 | 1433 passed, 0 failed | tests green |
| NetworkX 3.7 (PyPI sdist) | Call-only search | 112/116 | 47 | 0.9655 | 0.7044 | 1306 passed, 51 failed, 76 errors | tests red |
| NetworkX 3.7 (PyPI sdist) | BM25 keyword retrieval, one search | 13/116 | 0 | 0.1121 | 1.0000 | 1338 passed, 19 failed, 76 errors | test copy only |
| mypy 2.4.1 (PyPI sdist) | RepoProof | 40/41 | 0 | 0.9756 | 1.0000 | 168 passed, 36 failed | safety gate held — applied nothing |
| mypy 2.4.1 (PyPI sdist) | Word search (replace every exact word) | 41/41 | 0 | 1.0000 | 1.0000 | 204 passed, 0 failed | tests green |
| mypy 2.4.1 (PyPI sdist) | Call-only search | 9/41 | 0 | 0.2195 | 1.0000 | 168 passed, 36 failed | tests red |
| mypy 2.4.1 (PyPI sdist) | BM25 keyword retrieval, one search | 4/41 | 0 | 0.0976 | 1.0000 | 204 passed, 0 failed | test copy only |

- Every model method had **zero false lines**; the checking pass surfaced more decided places each round.
- mypy: one place stayed undecided — the central dispatch, `mypy/types.py:2379`, which the checking pass itself flagged as undecided, so the gate held. The 36 failed tests measure the cost of the incomplete rename the gate refused to ship: renaming everywhere except that dispatch is what breaks them. Those failures were measured on a throwaway test copy; nothing was applied to any real repo.
- **mypy, completed — done in 2 passes.** Pass 1 is the bench panel above: 40 of 41 decided, the dispatch flagged, the gate held. Pass 2 ran on the rebuilt engine: search listed every occurrence — the dispatch among them, ledger item like every other — all 41 decided, the checking pass clean, and the completed plan applied to an isolated test copy, where the test set chosen in advance ran green: **204 passed, 2 skipped**. Pass 2 ran on a known task, the fix designed from this bench, so it completes the mypy story rather than adding unseen evidence — the fresh unseen exam is Sphinx, next.
- **Bench limits:** the pre-set BM25 query mixed the old name with the full scope text and diluted the rare symbol — only 55/13/4 answer-key lines were in the files it retrieved (Scrapy/NetworkX/mypy, checked afterwards); one search, no follow-up. Answer keys were made by the bench author, not an independent reviewer. Repos are official PyPI sdists, not git clones. Approval was never reached; passing a chosen test set does not prove completeness.
- **Scrapy, end to end.** The same rename, run to completion on the current engine: 98 listed occurrences decided — 86 renamed, 12 left, each with its reason. The old-version doc lines were settled by the operator: three kept as history, one renamed as current guidance. **83 edits applied in 21 files; the pre-chosen test set passed — 70 tests.** Run record: [live-runs-2026-12-18.md](live-runs-2026-12-18.md).
- The pass/fail rule set in advance was not triggered: on right lines found, RepoProof beat BM25 on all three repos, and changed no wrong lines.
