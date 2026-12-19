# Recorded results and limits

Each row covers the files included in that run, the plan used, the line
checks, the second pass where there was one, and the tests. A line check
proves an edit points at real code; your review and tests decide whether
it is right. Longer record: [`../AUDIT.md`](../AUDIT.md). Numbers check
with `python3 verify_evidence.py`.

Costs use the rates in the code ($0.10 per 1M input tokens, $0.50 per 1M
output) unless a run records otherwise, with your own
[SubQ](https://subq.ai) key and no markup from RepoProof. About 18 cents
was one Django-scale first pass; a first pass plus one checking round at
that scale was about 37 cents. More rounds and split parts cost more.

| Run | Record | Result | Cost | Scope |
|---|---|---|---|---|
| Django `deconstruct()` rename | [`django-case-study.md`](django-case-study.md) | 62 call-search lines; 135 verified Django places changed (78 not direct calls) and 20 added test cases; 1,844 Django tests ran — OK (18 skipped, 1 expected failure) | Enumeration pass 1,629,353 prompt tokens, about $0.18 for that pass; 9,760,674 prompt tokens across all passes | Run through the engine's command line. The tests are a chosen set that judged the result; they were not among the files read. 135 is verified places changed, not a completeness total. One verified fixture line withheld by a recorded operator decision (keep) |
| Call-search-only rename | README | Django breaks with `AttributeError` | Local | The easiest comparison. Word search does well on this rare name, and no named IDE tool was run |
| Second pass with 20 added faults | [`../critique-seeded-eval.json`](../critique-seeded-eval.json), `scripts/verify_critique.sh` | 20/20 caught, 0 other issues, verdict fail | 1,622,559 prompt + 46,335 completion tokens, about $0.19 | One round, one repo, faults chosen by us, same model with a fresh prompt. A live rerun can vary |
| Migration Bench | [`../evidence/bench/`](../evidence/bench/), README tables | Refused all three unseen renames: Scrapy 70/86, NetworkX 102/116, mypy 40/41, 0 false | Recorded per row | Word search passed the chosen tests and found every right line on Scrapy and mypy — and changed 9 wrong lines on Scrapy. One diluted BM25 search. Answer keys by the bench author |
| Sphinx fresh exam | [`../evidence/sphinx-proof.json`](../evidence/sphinx-proof.json) | 50/50, 0 false, 83/83 exact occurrences decided. Call search 45/50 with 1 wrong; word search 33 wrong; BM25 22/50 | 4,191,660 prompt tokens, $0.4399 list-price estimate | One task, 1,385 included files, not the whole sdist (5 source files out), plan-only, no tests, no dynamic sites in the answer key, recovery not needed |
| Scrapy `process_spider_output` rename, end to end | [`live-runs-2026-12-18.md`](live-runs-2026-12-18.md) | 98 listed occurrences decided: 86 renamed / 12 left, each with its reason; 83 verified edits applied in 21 files, 0 failed; 70 tests passed (the pre-chosen spider-middleware set) | 5,278,552 prompt tokens across all passes | Scrapy 2.20.0 PyPI sdist, 636 included files. The gate closed on a recorded decision record: same-line edit pairs at `scrapy/core/spidermw.py:67` and `tests/test_spidermiddleware.py:346` and `:376` were composed mechanically from the plan's own text and recorded as decisions. Old-version doc lines decided by the operator: three kept as history, one renamed as current guidance. Applied in an isolated worktree; no commit |
| Large jobs, modes A-E | [`execution-strategy.md`](execution-strategy.md) | Plain code chooses the mode before any model call | Size check is local | Files scanned for warning signs are not read for meaning. A split is not one-context reasoning |
| Forced split, 300,000-token ceiling | [`../proof-partitioned/`](../proof-partitioned/) | 157 affected files in 2 parts, 722 scanned only, 132 of 132 recorded locations found, 0 missed, 0 extra | Per-part tokens in that folder; no total | Checked only, nothing applied; the checking pass held the gate on a cross-part question, 2 places undecided. No live refactor above 4M tokens; full Django has only had a size check |
| Pygments | [`../proof3/`](../proof3/) | 183 proposed, 0 applied. A test copy failed 53 tests on attempt 2 | 15,644,663 prompt tokens across attempts | A refusal, not a second applied codebase |
| Deprecation example | [`../examples/`](../examples/) | Last internal `QuerySet.extra()` moved, 34 of 35 places checked; 118 + 49 tests passed | 879 files, about 1.61M prompt tokens | Task-specific script. One failed line check would refuse today's run |
| Config example | [`../examples/`](../examples/) | Transitional setting removed, 23 places, -42/+1 lines; 192 tests passed | 879 files, about 1.61M prompt tokens | Docs were outside the included package. Dead code today is audit only |
| Security example | [`../examples/`](../examples/) | 28 places checked + 12 left alone, none shown exploitable in the included files; 31 tests: 29 pass, 1 skip, 1 pre-existing root-only failure | 879 files, about 1.61M prompt tokens | That run applied 4 hardening edits. Security today is audit only, not CVE assurance |
| Marketplace installs | [`marketplace-install-proof.md`](marketplace-install-proof.md) | 0.3.3 installed by ID and activated in VS Code 1.123.0, 20 commands; 0.3.2 before it | Local | Install and activation of earlier versions. No rename |
| Command-line run, 2026-12-14 | [`live-cli-check-2026-12-14.md`](live-cli-check-2026-12-14.md) | Small example repo, plan-only 15/15 with no repository writes, approved apply, 7 tests passed | 10,856 prompt + 13,710 completion tokens, about $0.0079 | Example repo we created, command line only |
| Windows check, 0.4.0 | [`vscode-0.4.0-windows-qa-2026-12-14.md`](vscode-0.4.0-windows-qa-2026-12-14.md) | Isolated install, activation, 20 commands, `py -3` found, local size check | Local, no model call | A local VSIX, not a Marketplace download. No rename or screenshots |
| VS Code run, 2026-12-14 | [`gui-migration-2026-12-14.md`](gui-migration-2026-12-14.md) | 10 files, 133 lines, rename only; 15/15 checked, 3 left alone, 0 uncertain, nothing written before approval, 7 tests passed | About $0.0129 | Example repo we created, Linux Xvfb, sign-in differed from the release. Django ran from scripts and the command line |
| 0.5.0 tests | `tests/`, `vscode-extension/test/` | 113 Python tests, 1 skipped; 15/15 Node | Local, example data | Automated tests cover the 0.5.0 engine checks. They are not a live model run |

## Jobs

Rename is the best-tested job. Deprecation, config and flags, and
security have the worked examples above. Security, license, dead code,
types, and sync to async are audit only and never apply anything. API
signature, library swap, and module move are experimental, with no
end-to-end record yet. Python first, single-line edits.

## Approval and `--dry-run`

In VS Code and the plan flow, nothing changes until you approve:
plan-only analysis, a diff for each file, a decision for each place,
approved edits only in a separate worktree, and separate approvals for
commit and PR. `--dry-run` is a preview that writes no repository code,
the same as `--plan-only`; it requires `--plan <path>` and refuses
`--create-pr`. Direct CLI `migrate` without either flag is the applying
path and can apply and commit on a local branch.
