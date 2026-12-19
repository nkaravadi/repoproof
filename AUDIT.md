# What the recorded runs show — coverage and scope

RepoProof is the refactor tool that reads the whole repo before touching
a line: the files you include, together when they fit, with larger jobs
split openly or stopped. This page is the longer record behind the
numbers on the site and in the README. Recorded numbers check with
`python3 verify_evidence.py` (no key, no network); the records are in
`evidence/` and `numbers.json`. Local paths in those copies are replaced
with placeholders.

| Run | Result | Scope |
|---|---|---|
| Django `deconstruct()` | 133 verified places changed, 76 not direct calls, 1,844 tests passed | Earlier script run, before the search ledger. One in-scope comment missed. 19 added test cases kept separate |
| Pygments | 183 proposed, 0 applied | A second pass once passed wrongly; plain code and tests stopped it |
| Migration Bench | Refused all three unseen renames: 70/86, 102/116, 40/41, 0 false | Word search passed the chosen tests and was perfect on mypy |
| Sphinx, after the fix | 50/50, 0 false, 83/83 exact occurrences decided | One task, 1,385 included files, not the whole sdist, plan-only, no tests |
| Above 4M tokens | No live refactor | A forced split and a full-Django size check |
| VS Code approval | 15/15 on a small example repo we created, 7 tests passed | 10 files. Django ran from scripts and the command line |

## 1. The 19 added cases were easier than real downstream code

The fixture and the actual prompt (`pipeline.py`, unchanged) show why:

- The prompt lists the kinds to look for, including the exact
  constructed-string example `"decon" + "struct"`, the one place where
  the name never appears whole.
- The added file labels itself: a docstring naming every pattern and
  numbered comments were in the included files.
- All 19 sit in one 150-line file, appended last, and 18 contain the
  whole name. The first reply was cut off inside that section.

So the 19 show the edit model, the line check, the applier, and the
tests handle those shapes. They say little about noticing such places
unprompted in real downstream code.

## 2. Django `deconstruct` was a favourable task

- The name is rare: word search finds 142 lines in 33 of 879 package
  files, so it nearly brackets the 133 changed places in 26 files. The
  other word-search lines include `deconstructible` imports, prose, and
  the one in-scope comment the run missed,
  `django/db/migrations/autodetector.py:1240`. A second comment,
  `django/db/migrations/serializer.py:395`, is an English prose verb the
  prompt said to keep.
- The top 5 files hold 78 of the 133 places. Call-search-only renaming
  breaks Django with an `AttributeError`, but that is the easiest
  comparison. No named IDE tool was run on this task.
## 3. The bench, the fix, and one fresh exam

Three breaking renames, answer keys, and test commands were set before
any model run, on three repos RepoProof had never seen. RepoProof refused
to apply all three (Scrapy 70/86, NetworkX 102/116, mypy 40/41, 0 false
lines each). Plain word search passed the tests chosen in advance on all
three, was perfect on mypy, and scored higher on Scrapy. The BM25
comparison searched once with a query that diluted the rare symbol, so
its gap is not a win over searching. The bench author made the answer
keys; the repos are PyPI source packages, not git clones. Full tables
are in the README and `evidence/bench/`.

The fix in 0.5.0 changes the split of work: plain code lists every exact
occurrence in the files you include, [SubQ Savant](https://subq.ai)
decides each one with the code together in one context, plain code
checks every edit against the real line, and anything unaccounted for
refuses the run.

Then a fresh exam, registered before any model run. aiohttp was screened
first and reported ineligible. On Sphinx 9.2.0, renaming `emit` to
`dispatch_event`: 50/50 with 0 false and 83/83 exact occurrences
decided, on one task, in the 1,385 files included, not the whole sdist
(5 real source files out), plan-only, no tests run, no dynamic sites in
the answer key, recovery steps not needed, and 4,191,146 prompt tokens. Call-only search was strong: 45/50
with 1 wrong line. Word search flagged 33 wrong lines. Two AI reviewers
built the answer key, not human reviewers, so shared blind spots are
possible. The result came from the engine version recorded with that
run; the 0.5.0 engine adds checks covered by automated tests with
example data, and the Sphinx task was not run again. Retries of the known
bench tasks after the fix are in the Sphinx record, labelled as known
tasks, not bench results.

## 4. Seams and open items

- Cut-off replies: the first Django reply stopped at 133 places and a
  shorter second pass is reported.
- Pygments: a checking round passed wrongly, 53 tests failed in a test
  copy, later lists kept dropping lines, and plain code blocked
  applying. 183 proposed, 0 applied.
- The VS Code run is 10 files and 133 lines we wrote, rename only, under
  Linux Xvfb, and it signed in a different way, so it does not show
  entering a key into VS Code key storage.
- No live refactor above 4M tokens. A forced 300,000-token split found
  131 of 131 previously recorded locations, checked only, with the
  missed comment not in that list and 722 files scanned rather than
  read. Full Django, about 5.21M estimated tokens, has only had a size
  check.
- The second-pass test caught 20 of 20 faults we added, in one round, on
  one repo, with the same model and a fresh prompt. Pygments shows a
  checking round can also pass wrongly.
- Python first, single-line edits. Rename is the best-tested job.
  Security, license, dead code, types, and sync to async are audit only;
  the rest of the catalog carries its evidence badge in the README.
- Long context does not always beat searching. For many questions,
  search is the right tool, and a model pass costs money.

## 5. Models

[SubQ Savant](https://subq.ai) reads the included files, decides each
listed occurrence, and checks the result again with a fresh prompt: a
separate pass, not a separate model. [SubQ Snap](https://subq.ai) drafts
what you asked for and which files to include; you confirm both, and its
accuracy is unmeasured. In the first Django run Snap classified files
after the fact from kinds it was given, and nothing used that output.

## 6. What would change the design

If a fair same-model comparison given only search or retrieval results
matched the included-files run on recall and scope precision on new
repos at lower cost, RepoProof should start from retrieval and keep the
ledger, line checks, approval, and tests. If the ledger, second pass,
and tests ever passed a change that broke behaviour the tests cover,
the refusal checks would need to be rebuilt. Bench rows are published
either way.
