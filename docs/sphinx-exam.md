# The fresh exam — Sphinx, full record

The headline result is in the [README](../README.md#results); this page is the full record behind it.

Pre-registered before any model run: the repos in order, the eligibility rules, and what would count as passing.

- aiohttp 3.14.5 was screened first and reported ineligible before any model call — only 11 of 358 exact lines were lookalikes (3.07%, below the 15% the rules required).
- Sphinx 9.2.0 was next: rename the event method `emit` to `dispatch_event`. Two AI reviewers working separately — not human reviewers and not Savant — agreed on every line; the answer key was locked before any model call. Shared blind spots are possible.
- **Scope:** one task, 50 lines that belonged, on the 1,385 files included — not the whole sdist or repository. A pre-set rule left out 49 history files and 5 real source files, plus binary and unsupported files. Plan-only: no tests run, nothing applied. The answer key held no non-literal (dynamic or string-built) sites, and recovery was never needed, so this task does not show them working.

| Method | Right lines | Wrong | Missed | Recall | Precision | Exact occurrences decided |
|---|---:|---:|---:|---:|---:|---:|
| RepoProof (search finds, Savant judges, code verifies) | 50/50 | 0 | 0 | 1.0000 | 1.0000 | 83/83 |
| Call-only search (.emit() calls) | 45/50 | 1 | 5 | 0.9000 | 0.9783 | — |
| Word search (every exact emit) | 50/50 | 33 | 0 | 1.0000 | 0.6024 | — |
| BM25 retrieval, top files | 22/50 | 0 | 28 | 0.4400 | 1.0000 | — |

- Call-only search was strong here: 45 of 50, 1 wrong. What it missed were the 2 definitions and 3 documentation references, and it gives no decided list of the lookalikes it skipped.
- Word search found every literal name and also flagged 33 wrong lines.
- RepoProof's edge on this one task: precision, the definitions and docs, a reason for every exclusion, and a checked diff you can approve.
- The BM25 comparison took whole ranked files: 24 files, an estimated 128k tokens by our rough count but 138,957 tokens as the API reported them; it got every line its files contained (22 of 50) and nothing wrong. A chunked, embedding, or iterative retriever would likely do better and was not tested.
- Cost: 4,191,660 prompt tokens (list-price estimate $0.4399) for one rename — one task, a small list of 83 exact occurrences, no dynamic sites to find, no tests run, no recovery step needed. The second pass is the same [SubQ Savant](https://subq.ai) model with a fresh prompt.
- Engine: RepoProof tree `4df40c6` — repoproof.py `c2cb8f40…`, search_floor.py `41138fee…`, subq_client.py `042a4fae…`; model [SubQ Savant](https://subq.ai) 1.4, critique rounds at the shipped default, no override flags. Enumeration read 2,097,686 prompt tokens; the critique pass, clean in round 1, read 2,093,974.
