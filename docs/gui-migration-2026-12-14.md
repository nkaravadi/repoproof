# A VS Code run, 2026-12-14

One live RepoProof 0.4.0 rename in VS Code, from selection and the local
size check through plan-only analysis, review, the VS Code diff,
approval, apply in a separate worktree, tests, and the commit prompt.
The screenshots are from that 0.4.0 run, so some wording in them is
older than the current product. Run `rp-20261214T182547Z-277ec3ba4c6e`.

## Scope

- **A small example repo we created** — 10 files, 133 lines, mode A
  (one pass), with no expected list in the included files. It shows the
  VS Code flow end to end on that repo. It says nothing about large or
  unfamiliar repositories; the Django jobs ran from scripts and the
  command line.
- **Rename only**: `render_invoice` → `render_billing_document`,
  `InvoiceDocument` and its subclasses only; same-name methods on unrelated
  classes must not change.
- **Sign-in differed from the release.** The extension copy used for
  this run recognised `SUBQ_VIA_CONNECTOR=1` and passed no raw key; the
  release extension was not changed. So this run does not show entering
  a key into VS Code key storage. See
  [dev-connector-patch.txt](gui-migration-evidence/dev-connector-patch.txt).
- **Environment**: official VS Code 1.150.0 (x64) under Linux Xvfb, isolated
  profile and extensions. Input was scripted (CDP mouse/keyboard, XTest
  for the commit dialog), not a person at the mouse.
- Recall and precision below are measured against a held-out expected
  list for this one example repo.
- Local paths and window title bars were cropped or covered in the
  screenshots, and PNG metadata was stripped. Counts, code, diffs, test
  results, and UI state were not altered. Record files replace absolute
  local paths with placeholders; numbers and the run id are intact.

## What happened

1. **Size check (local, nothing sent):** mode A (single-pass), 10 files,
   133 lines.
2. **Analysis, plan-only:** the first checking round found 2 issues;
   the run listed the places again, and the second round passed.
   Result: **15/15 places checked against the real lines, 3 left alone, 0 uncertain**.
3. **No writes before approval:** the original tree was byte-identical
   before and after analysis
   ([before.json](gui-migration-evidence/before.json) =
   [after-analysis.json](gui-migration-evidence/after-analysis.json)).
4. **Native diff:** `vscode.diff` opened for `billing/service.py`
   (4 selected of 4 planned sites; nothing written).
5. **Approval and apply:** all 15 sites approved in the review panel
   ([decisions.json](gui-migration-evidence/decisions.json)); applied in an
   isolated worktree, 5 files changed. Compile exit 0; **7 tests OK**
   (`python3 -m unittest discover -s tests -v`, exit 0); the checks were **ready**.
6. **Commit prompt:** chose **"Keep uncommitted"**. No commit, no PR, no push.
   The original tree was still clean and byte-identical after apply
   ([after-apply-original.json](gui-migration-evidence/after-apply-original.json)).

Cost: **10,855 prompt + 23,606 completion tokens, est. $0.0129**.

## Checked afterwards

From [qa-verify.log](gui-migration-evidence/qa-verify.log), against an
expected list that was not in the included files:

- **Recall 15/15, precision 15/15.**
- No-write check: PASS (original tree byte-identical).
- Only-approved check: PASS (15 approved sites, applied root byte-exact).
- The plan listed 3 left-alone entries, but a counter for the 3
  same-name traps read **0/3**. What the record shows is narrower:
  unrelated same-name places were not planned and not edited.

## Screenshots

| Step | Frame |
|---|---|
| Selection / CodeLens | [01-selection.png](gui-migration-evidence/01-selection.png) |
| Right-click context menu (no API call, no command invoked) | [01b-context-menu.png](gui-migration-evidence/01b-context-menu.png) |
| Local size check | [02-preflight.png](gui-migration-evidence/02-preflight.png) |
| Spec: scope | [03-spec-scope.png](gui-migration-evidence/03-spec-scope.png) |
| Spec: test command | [03-spec-test-command.png](gui-migration-evidence/03-spec-test-command.png) |
| Analysis progress | [04-progress.png](gui-migration-evidence/04-progress.png) |
| Review — nothing written yet | [05-review.png](gui-migration-evidence/05-review.png) |
| Native `vscode.diff` | [06-native-diff.png](gui-migration-evidence/06-native-diff.png) |
| Applied; native commit prompt | [07-applied-commit-prompt.png](gui-migration-evidence/07-applied-commit-prompt.png) |
| Evidence and tests | [08-evidence-tests.png](gui-migration-evidence/08-evidence-tests.png) |

![Review panel: no repository files have been written](gui-migration-evidence/05-review.png)

![Native VS Code diff, original to proposed](gui-migration-evidence/06-native-diff.png)

![Record panel: checks ready, compile and tests exit 0](gui-migration-evidence/08-evidence-tests.png)

## Evidence files

- [plan.json](gui-migration-evidence/plan.json) — plan-only analysis result
- [evidence.json](gui-migration-evidence/evidence.json) — full run record
- [decisions.json](gui-migration-evidence/decisions.json) — approved/rejected
  site ids
- [qa-verify.log](gui-migration-evidence/qa-verify.log) — held-out check
- [before.json](gui-migration-evidence/before.json),
  [after-analysis.json](gui-migration-evidence/after-analysis.json),
  [after-apply-original.json](gui-migration-evidence/after-apply-original.json)
  — original-tree hashes
- [dev-connector-patch.txt](gui-migration-evidence/dev-connector-patch.txt) —
  how sign-in differed in this run

Powered by [SubQ Savant](https://subq.ai) from [Subquadratic](https://subq.ai).
