# A command-line run, 2026-12-14

A live engine run from the command line, on a small example repository
we created for this check (10 included files, 133 lines, mode A). The
expected edit list was held outside the repository and used only to
score the finished plan. One attempt, with no tuning for this repo.

- Change: rename `render_invoice` to `render_billing_document`,
  `InvoiceDocument` and its subclasses only; same-name methods on
  unrelated classes must not change.
- Run ID: `rp-20261214T163716Z-8ddf2dacc510`
- Plan-only: 15/15 places checked against the real lines, 0 rejected,
  0 patch failures, 0 uncertain, 3 left-alone entries. The first
  checking round found 2 issues; the engine listed the places again,
  and the second round passed with 0 issues. The original tree hashed byte-identical before and
  after analysis (no repository writes, branch, worktree, or commit).
- Against the held-out expected list: recall 15/15, precision 15/15.
  Two kind labels differed from the expected labels (not misses). A
  counter for the 3 same-name traps read 0/3 despite the plan's 3
  left-alone entries; the unrelated same-name places were not in the
  plan and were not edited.
- Approved-only apply: all 15 checked places were approved and applied
  in an isolated worktree (5 files), compile exit 0,
  `python -m unittest discover -s tests -v` ran 7 tests, OK. The
  original tree was byte-identical and the applied root byte-exact for
  the approved places. No commit or push was created.
- Usage/cost recorded by the engine: 10,856 prompt + 13,710 completion
  tokens, estimated $0.0079 at the documented rates.

Scope: one small example repository we created, rename only, command
line only. The separate VS Code run on a small example repo is in
[`gui-migration-2026-12-14.md`](gui-migration-2026-12-14.md).

Powered by [SubQ Savant](https://subq.ai) from [Subquadratic](https://subq.ai).
