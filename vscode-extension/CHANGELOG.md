# Changelog

## 0.5.6 — 2026-12-19

- Listing text corrected to the current record throughout: the
  changelog's earlier entry no longer carries the superseded Django
  counts, the README states the applied count the way the evidence
  supports it (155 verified and applied of 156 rename sites decided),
  the Sphinx row carries the 83/83 decided count, and the
  small-example caption carries the exclusions. One engine docstring
  example corrected to the current Django figures. Documentation
  only: no behavior changes.

## 0.5.5 — 2026-12-18

- Marketplace README carries the current verified evidence: Django
  135 verified places changed plus 20 added test cases, and Scrapy as
  the completed end-to-end run (83 edits applied in 21 files, 70 tests
  passed). Documentation only: no engine or extension code changes;
  the code payload is byte-identical to 0.5.4.

## 0.5.4 — 2026-12-18

- Marketplace README rewritten brief: what RepoProof is, how to run it,
  the verified evidence as one compact table, and links to the full
  records on the site and in the repository — the bench narration and
  version chronology moved out of the listing. Documentation only: no
  engine or extension code changes; the code payload is byte-identical
  to 0.5.3.

## 0.5.3 — 2026-12-18

- Marketplace README refreshed to the final story: the problem first
  (deciding, not finding — the Django `@deconstructible` example), then
  the four kinds of evidence, labelled — Django, an applied migration;
  Sphinx, a fresh exam; the Migration Bench scorecards; and the VS Code
  approval workflow — with the bench told the way the site tells it.
  Documentation only: no engine or extension code changes; the code
  payload is byte-identical to 0.5.2.

## 0.5.2 — 2026-12-18

- Marketplace README closing section corrected: the examples record is
  told the way the evidence supports it — NetworkX and Scrapy decided on
  the rebuilt engine, plan-only, and Sphinx 50/50 credited to the engine
  version recorded with that run.
- Check-and-recovery rounds now default to 5 everywhere: the VS Code
  setting and the bundled command-line engine share the same default
  (0–10, early stop when clean). No other behavior changes.
- Wording cleanup across the README and site copy.

## 0.5.1 — 2026-12-17

- Marketplace README: every image is now hosted on
  [getrepoproof.dev](https://getrepoproof.dev) (the site), never on the
  code repository, and the bench story is told the way the site tells
  it — the gate held, the conversation decided the rest. No engine
  changes; the 0.5.0 engine below is the engine in this release.

## 0.5.0 — 2026-12-16

- Search finds, [SubQ Savant](https://subq.ai) judges, code verifies: every
  exact occurrence in the files you include is listed first, each one is
  decided in context, and any one unaccounted for stops the run and asks. Check-and-recovery rounds default to 5 (0-10, early stop when clean).
- Why: the Migration Bench, with rules set in advance, is where the search-first
  design comes from: on all three unseen renames the safety gate held
  (70/86, 102/116, 40/41, 0 false) while word search was tests-green, and the
  adversarial notes from those runs shaped the ledger workflow below. Those
  numbers stand unchanged in the bench record.
- Fresh exam, rules set in advance, after the fix (aiohttp screened first and
  reported ineligible): 50/50 with 0 false, 83/83 exact occurrences decided,
  on one task — 1,385 included Sphinx 9.2.0 files, not the whole sdist
  (5 real source files out), plan-only, no tests run, no non-literal sites in
  the answer key, recovery steps were not needed. Call-only search was strong: 45/50 with 1 wrong.
  Word search flagged 33 wrong lines; whole-file BM25 retrieval got 22/50.
  The result covers one task on the files included in it; dynamic sites
  and recovery are scoped in the bench record.
<!-- repoproof:changelog050 -->
- The Sphinx 50/50 result came from the engine version recorded with that run (repoproof.py 723e20ce…, search_floor.py 29bff743…, subq_client.py 0d2563a7…). The 0.5.0 engine also stops if a Savant reply is cut off, asks before leaving old-version text alone, and stops a recovery pass from removing a checked place that was not in dispute; --dry-run is a preview that writes no repository code, the same as --plan-only. Automated tests with example data cover those changes. The Sphinx task was not run again with the 0.5.0 engine, so 50/50 describes the recorded version.
- In a follow-up check on Scrapy, RepoProof found every occurrence, and three old-version references in current docs raised a question the run should surface rather than settle on its own. Now ambiguity becomes a workflow with you, not a dead end: when the repo is ambiguous, RepoProof stops, shows you exactly why and what you can do, and writes a recovery prompt naming each place. You edit it or pick a suggested answer, and the retry checks everything again until every place is decided — or stops again naming what remains. Technical stops, such as a missing key, an API error, or uncommitted changes, are named plainly instead. We ran this live on Scrapy on 2026-12-16: it stopped on the three old-version lines, the operator chose to keep them as history, and the retry closed 3 unresolved to 0, with all 98 listed occurrences decided (plan-only; no tests in that run, and the frozen bench score is unchanged).
- `--docs-history-policy ask|preserve` (default `ask`; VS Code setting `repoproof.docsHistoryPolicy`).
- `--dry-run` is a no-repository-write preview, the same as `--plan-only`: it requires `--plan <path>` and refuses `--create-pr`. In 0.5.0, `--dry-run` never applies anything. Plan and evidence files can land where you point them; no repository code is written. In VS Code and the plan flow, nothing changes until you approve. Direct CLI migrate without --dry-run/--plan-only is the applying path: it can apply and commit on a local branch.
- 116 Python tests (1 skipped), 18/18 Node. Shipped engine SHA-256: repoproof.py 5982d05f10ad95cb62c291c917db2bfff414b44acbc86e1e167d81e23c3fdfaa, search_floor.py 41138feee57f7bf1ba8c02890b592a9d2e4abd88bbeb8bc9245f596ca0fe8e36, subq_client.py 042a4fae8be3ae411199edaa73df2e2e9ca8569645d92dbe9a1133cdd9c6d337.
<!-- /repoproof:changelog050 -->

## 0.4.0 — 2026-12-14

- Official [SubQ](https://subq.ai) and [Contextmaxxing](https://subq.ai/contextmax)
  links throughout the webpage, READMEs, extension settings, and panels.

- Recorded results with cost and plain limits.
- Rename identified as the best-tested preset (called "proven" at the
  time; the 2026-12-16 correction scopes the label — applied on Django,
  and on the three bench repos the safety gate held); deprecation, config, and
  security relabeled as worked examples with limits; the rest of the
  catalog remains experimental.
- Cost corrected: ~18¢ is one Django-scale enumeration pass;
  a first pass plus one checking round is ~37¢, further rounds more.
- Marketplace README requirements, absolute links, command names, and
  settings corrected. At the time, `--dry-run` meant a local-only
  applying run; that meaning is gone in 0.5.0.
- Plan-only analysis (`--plan-only`, no repository writes), review panel
  with per-file native diffs and per-site approve/reject, approved-only
  worktree apply (`apply-plan`), separate commit approval
  (`finalize-plan`) and separate PR approval. Trust fixes: run IDs,
  checks before any model call, plain records, audit limits,
  no silent branch reset, no `git add -A`, Windows Python discovery and
  native validation shell, POSIX paths.
- Covered by `tests/test_plan_apply.py` and 14 Node extension tests
  (stubbed VS Code API); full suite 42 Python tests, 1 skip.
- One live VS Code run on a small example repo (10 files,
  133 lines, rename only): 15/15 places checked, 3 left alone, 0 uncertain,
  nothing written before approval, approved edits only in a separate
  worktree, 7 tests passed. That run signed in a different way, so it does
  not show entering a key into VS Code key storage. The Django job ran from
  scripts and the command line.

## 0.3.3 — 2026-12-13

- Public on the VS Code Marketplace as `nagakaravadi.repoproof`
  (extension "RepoProof — Migrate with proof", publisher RepoProof Tools).
- Bundled Python engine, a local size check, an open plan for large jobs, and VS Code SecretStorage credentials with Preferences
  Set/Clear/Check links.
- Marketplace install and activation in VS Code verified; 20 commands.
- A forced split, checked only, and the Pygments safety check, in the repository.

## Earlier

- Earlier: the first Django record, superseded by the current-engine
  rerun — the current evidence is in the README. A second-pass test
  with added faults, safety checks, backup/worktree/rollback, and
  worked examples are documented in the README and
  https://github.com/nkaravadi/repoproof/blob/main/docs/claim-evidence-matrix.md.
