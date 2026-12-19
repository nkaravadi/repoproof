# RepoProof

![RepoProof logo](brand/icon-256.png)

## The refactor tool that reads the whole repo before touching a line.

**Every listed occurrence gets a decision you can inspect. Every proposed edit is checked against the real line. Nothing is applied until you approve.**

- **Repository-scale context** = the files you include, read together in one [SubQ Savant](https://subq.ai) context when they fit; larger jobs are split by fixed rules or stopped — never silently trimmed.
- **Every occurrence** = every exact occurrence on the ledger built from those included files. Sites in excluded files, and names built dynamically at run time, sit outside that ledger.
- A decision is a proposal until it is verified against the source line, approved by you, and only then applied. Your review and your tests decide whether the change is right.

**[Install for VS Code](https://marketplace.visualstudio.com/items?itemName=nagakaravadi.repoproof)** · **[getrepoproof.dev](https://getrepoproof.dev)** · **[Watch the video](https://getrepoproof.dev/#watch)** · **[Verify the Django run yourself](#verify-the-recorded-django-run-yourself--no-api-key-needed)** · [SubQ](https://subq.ai) · [Contextmaxxing](https://subq.ai/contextmax)

## The problem: deciding, not finding

Finding every occurrence of a name is easy. **Deciding which ones should change is the hard part.** A method can be defined in one place, supplied by a decorator in another, checked for by string, dispatched by string, and share its name with something unrelated.

Consider renaming `deconstruct()` in Django — a method its migration system depends on, with no compatibility alias left behind:

- A direct-call search found **62 lines**. The verified change touched **135 places — 78 of them not direct calls**.
- Django checks for the method by string: `hasattr(value, "deconstruct")`. Its `@deconstructible` decorator gives the method to classes that never define it — the line that does it is `klass.deconstruct = deconstruct`, an assignment, not a call.
- The grep-only version of this rename broke Django with an `AttributeError`. (A plain word search also does well here — `deconstruct` is a rare name.)

That gap, between finding a name and deciding its occurrences, is the job RepoProof is built for.

## See it in action

![VS Code diff prepared by RepoProof](docs/gui-migration-evidence/06-native-diff-hero.png)

*Reviewing a RepoProof plan in VS Code's native diff. The current recorded run listed 20 sites: 15 verified and applied, 5 excluded with reasons — and 7 tests passed.*

## Why Savant

The usual approach retrieves a few files, asks a model to reason over the fragments, and generates edits. RepoProof is built the other way, around [SubQ Savant](https://subq.ai)'s long context:

**Repository-scale context + exhaustive literal enumeration + semantic classification + deterministic verification + explicit abstention.**

1. Plain code enumerates every exact occurrence in the files you include — the ledger.
2. Savant reads those files together and decides each listed place, using the surrounding code and relationships.
3. Plain code verifies every proposed edit against the actual source line.
4. A second, critique pass checks the plan for omissions and inconsistencies.
5. Anything still ambiguous stops the job and is put to you — a safe stop beats a confident mistake.
6. Only a fully decided, verified plan reaches the approval diff.

Four states, kept distinct throughout this README: an edit is **proposed** by the model, **verified** when code checks it against the real line, **approved** when you accept the diff, and **applied** only after that.

## How it works

Search finds the word. It can't tell which places belong. So: **code finds, the model judges, code verifies.**

```mermaid
flowchart TD
    A["Pick the job in VS Code<br/>(right-click a method)"] --> B["SubQ Snap drafts the request +<br/>files to include — you confirm"]
    B --> C{"Size check, local<br/>nothing sent yet"}
    C -- "too big" --> M["Split by fixed rules, or stop"]
    C -- "fits" --> D["Ledger: every exact occurrence<br/>listed — ID, file, line"]
    D --> E["SubQ Savant reads the files together,<br/>decides every listed place:<br/>change · leave · unsure"]
    E --> F{"Verification: every edit checked<br/>against the real line"}
    F -- "a place unaccounted for" --> G["Gate holds — nothing written;<br/>each undecided place named"]
    G --> H["Recovery: retry decides only the<br/>unresolved IDs; your answer settles<br/>what the repo leaves ambiguous"]
    H --> F
    F -- "every place decided" --> I["Native diff — you approve"]
    I --> J["Separate Git worktree"]
    J --> K["Your tests decide"]
    K --> L["Receipt: decided · written · tested"]
```

- Savant sees definitions, overrides, strings, and names built while the program runs — because the included files are read together, not retrieved in pieces.
- RepoProof shows what was included, what was left out, and where it is unsure, and saves a record of the whole job.
- [SubQ Snap](https://subq.ai)'s drafting accuracy is unmeasured; you confirm its draft before anything runs.

## What a decision looks like

Four occurrences from the recorded Django run (`deconstruct` → `serialize_for_migration`; the full site list is in [evidence-django-verify.json](evidence-django-verify.json)), plus one from the Scrapy end-to-end run:

| Occurrence | Decision | Why |
|---|---|---|
| `django/utils/deconstruct.py:21` — `def deconstruct` | **Change** | The method definition itself. |
| `django/utils/deconstruct.py:55` — `klass.deconstruct = deconstruct` | **Change** | The `@deconstructible` decorator attaching the method to classes that never define it. Not a call, not a definition — an assignment. |
| `django/db/migrations/serializer.py:396` — the string `"deconstruct"` | **Change** | String dispatch: the name looked up as text at run time. |
| `django/db/migrations/serializer.py:395` — "Anything that knows how to deconstruct itself" | **Leave** | The same word as an English prose verb in a comment. The decorator and module names were likewise kept — only the method and its dispatches changed. |
| Scrapy — old-version references in current docs | **Asked, then decided** | RepoProof stopped on the doc lines that might be history; the operator settled each one — three kept as history, one renamed as current guidance. All **98 listed occurrences decided** (86 renamed, 12 left, each with its reason); **83 edits applied in 21 files; 70 tests passed**. |

## Evidence

Four different kinds of evidence, labelled for what each one is. Detailed records are linked, not duplicated.

### Django — an applied migration

| Result | Number |
|---|---:|
| Files in the included corpus | 880 (879 Django + 1 we added) |
| Direct-call grep lines | 62 |
| **Verified places changed** | **135** (78 of them not direct calls) |
| Read in one [SubQ Savant](https://subq.ai) context | 1,629,353 tokens |
| **Django tests ran** | **1,844 — OK** (18 skipped, 1 expected failure) |
| Added test cases (separate, in a file we added) | 20 |
| Applied sites span | 27 files |

- 135 is the count of verified places changed in the Django package. The 20 added test cases are separate and disclosed; nothing here claims 155 natural changes.
- The run used the full workflow: the ledger enumerated every exact occurrence, Savant decided each one, critique rounds checked the plan, and the gate held until every place was decided. 156 rename sites were decided; 155 were verified and applied — one fixture line withheld by a recorded operator decision (keep).
- **135 is verified places changed, not a completeness total.** The tests are a chosen set; they judged the result and were not among the files read.
- Full record: [docs/django-case-study.md](docs/django-case-study.md). The Pygments run — where the gate held and nothing was applied — is recorded separately, in [proof3/](proof3/README.md).

### Sphinx — a fresh exam (plan-only)

Pre-registered before any model run: the repos in order, the eligibility rules, and what would count as passing. Rename the event method `emit` to `dispatch_event`, on the **1,385 files included** — not the whole source package or repository. Plan-only: no tests run, nothing applied.

| Method | Right lines | Wrong | Missed | Exact occurrences decided |
|---|---:|---:|---:|---:|
| RepoProof | **50/50** | **0** | **0** | **83/83** |
| Call-only search (.emit() calls) | 45/50 | 1 | 5 | — |
| Word search (every exact emit) | 50/50 | 33 | 0 | — |
| BM25 retrieval, top files | 22/50 | 0 | 28 | — |

Critique clean in round 1; recovery was never needed, and the answer key held no dynamic or string-built sites, so this task does not show them working. The two passes read 4,191,660 prompt tokens in total. Full record: [docs/sphinx-exam.md](docs/sphinx-exam.md)

### Migration Bench — precision and safety on three unseen repos

Three breaking renames, answer keys and test commands set before any model run, on repos RepoProof had never seen. The current engine's recorded runs on those same repos:

- **NetworkX, clean first try:** **187 listed occurrences decided** (118 in / 69 out; 118 sites on 116 lines), critique pass, 0 uncertain, plan-only, no tests in that run. Run record: [docs/live-runs-2026-12-16.md](docs/live-runs-2026-12-16.md)
- **Scrapy, end to end:** the ambiguity workflow, run to completion — 98 listed occurrences decided (86 renamed, 12 left, each with its reason), 83 edits applied in 21 files, 70 tests passed. Run record: [docs/live-runs-2026-12-18.md](docs/live-runs-2026-12-18.md)
- **mypy, completed in 2 passes:** pass 2 decided all 41 places, and the completed plan was applied to an isolated test copy, where the pre-chosen test set ran green: **204 passed, 2 skipped**. Pass 2 ran on a known task, so it completes the mypy story rather than adding unseen evidence — the fresh unseen exam is Sphinx, above.

**The bench record (the first engine, pre-registered).** Before those runs, the same three repos were run as a pre-registered bench of the first engine. On each repo the undecided places held the safety gate and **nothing was applied — and 0 wrong lines were changed on all three**. The comparison that matters is RepoProof against word search (replace every exact word):

| Repo | RepoProof | Word search | Outcome |
|---|---|---|---|
| NetworkX 3.7 (lookalikes) | 102/116 right, **0 wrong** | 116/116 right, 65 wrong | Gate held — applied nothing |
| Scrapy 2.20.0 (mixed) | 70/86 right, **0 wrong** | 86/86 right, 9 wrong | Gate held — applied nothing |
| mypy 2.4.1 (unique name) | 40/41 right, **0 wrong** | 41/41 right, 0 wrong | Gate held — applied nothing |

Two Scrapy rows appear on this page, and they are different runs: the bench record here is plan-only — the gate held at 70 of 86 right lines, 0 wrong — while the end-to-end run above decided all 98 listed occurrences and applied 83 edits.

**Read the wrong lines.** A single blended score hides the split that matters: on Scrapy, word search found all 86 right lines — and changed 9 wrong ones; RepoProof found 70 and changed none. On NetworkX word search changed 65 wrong lines while the tests chosen in advance stayed green. RepoProof earns its place when lookalikes exist.

One note on mypy's bench row: pass 1 decided 40 of 41; the one undecided place was the central dispatch, `mypy/types.py:2379`, flagged by the checking pass itself, so the gate held. The row's 36 failed tests measure that refused incomplete rename on a throwaway test copy; nothing was applied to any real repo. Pass 2, in the current runs above, completed it.

The full record — all four methods, recall, precision, every test count, and the bench's own limits: [docs/migration-bench.md](docs/migration-bench.md)

### VS Code — the approval workflow end to end

The approval workflow — pick the job, confirm the draft, review the native diff, approve, tests run — recorded end to end on one small example repo. The current recorded run listed 20 sites: **15 verified and applied, 5 excluded with reasons, 0 uncertain — and 7 tests passed**.

## Safety and ambiguity

### Ambiguity is a workflow, not a dead end

- Ambiguity stops the job with a recovery prompt naming each place (see the workflow diagram). You settle each one; the retry rechecks everything — or stops again naming what remains.
- Old-version references in current docs are the everyday case: a line can be history worth keeping or a leftover worth changing, and only you know which. On the Scrapy end-to-end run, RepoProof stopped on those lines; the operator kept three as history and renamed one as current guidance, and all 98 listed occurrences closed with a reason.
- Technical stops — missing key, API error, uncommitted changes — are named plainly instead.

**Safety:** a dirty tree stops the job · a backup is made first · work happens in a separate worktree · every excluded file is listed; secrets, binaries, and lockfiles stay out · edits that fail the line check are never applied · if questions remain unresolved, nothing is applied.

## Try it

### Verify the recorded Django run yourself — no API key needed

```bash
git clone https://github.com/nkaravadi/repoproof && cd repoproof
scripts/verify_critique.sh
# Fetches the Django 5.1.4 source package if needed, then checks the
# recorded run's 155 applied sites against it, line by line:
# 135 verified places changed in the Django package, plus the
# 20 added test cases in the file we added — counted separately.
# (156 rename sites were decided; one was withheld by a recorded
# operator decision.) Asserts the counts and prints PASS.
# Stdlib-only Python >= 3.10; no key, no model call, nothing applied.
```

- The check is deterministic: it replays the recorded site list against the pristine source package. It does not re-run the migration or any model pass — the recorded run's numbers are what is being verified. (A separate recorded test, in [evidence/critique-seeded-eval.json](evidence/critique-seeded-eval.json), seeded 20 plan defects — 10 missed places, 5 false positives, 5 wrong edits — and one checking round caught all 20; those 20 seeded plan defects are a critique test, not the 20 added test cases above.)

### Install and use

- **VS Code:** [Marketplace](https://marketplace.visualstudio.com/items?itemName=nagakaravadi.repoproof) or `code --install-extension nagakaravadi.repoproof`. Requires VS Code ≥1.85, Python 3.10+, Git.
- **Command line:** for a terminal or an automated job. The size check runs locally and needs no key; a live refactor uses your own [SubQ](https://subq.ai) key.
- Your key lives in VS Code SecretStorage / OS keychain (env fallback for CLI/CI) — never in settings, logs, or evidence. Settings, presets, credentials: [extension README](vscode-extension/README.md) · [INSTALL](vscode-extension/INSTALL.md)
- **Rename is the best-tested job** (Django applied; the bench that rebuilt the engine and one scoped fresh exam above). Audit jobs never apply.

```bash
python3 repoproof.py preflight --repo . --old old_name          # local, no key
python3 repoproof.py migrate --repo . --old old_name --new new_name \
  --plan-only --test-cmd "python -m pytest -q"                  # no-write plan
```

- In VS Code and the plan flow, nothing changes until you approve. Direct CLI `migrate` without `--dry-run`/`--plan-only` is the applying path: it can apply and commit on a local branch.
- `--dry-run` is a no-repository-write preview, the same as `--plan-only`: it requires `--plan <path>` and refuses `--create-pr`. `--dry-run` never applies anything. Plan and evidence files can land where you point them; no repository code is written.

## Jobs

**Change**

| Job | What it does |
|---|---|
| Rename / contract | Rename a method or contract across the files you include. |
| Deprecation | Move callers off a deprecated name. |
| API signature | Change a signature and review every proposed caller edit. |
| Library swap | Draft the edits for replacing one library with another. |
| Module move | Draft import and reference edits for a moved module. |

**Clean**

| Job | What it does |
|---|---|
| Config / flags | Remove stale configuration and flags. |
| Dead code / flags | A read-only report of candidates; it never deletes code. |

**Check**

| Job | What it does |
|---|---|
| Security | A read-only report to review, not CVE assurance. |
| License | A read-only report to review, not legal advice or assurance. |
| Types | A read-only look at type gaps; no end-to-end proof yet. |
| Sync to async | A read-only map of what would have to change; no end-to-end proof yet. |

- Some jobs have no end-to-end proof yet — review their diffs like a draft.
- Audit jobs never apply anything.
- Describing a change in your own words is a way to start a job, not a proven job of its own.

## Larger than one context

- [Savant](https://subq.ai)'s window is 4M tokens; a single pass runs up to about 3.5M. The size check runs on your computer first — no key needed, nothing sent — and plain rules choose the plan — split by fixed rules, or stop; the model never picks its own files. Details: [docs/execution-strategy.md](docs/execution-strategy.md)
- A forced split found **132 of 132** recorded locations, checked only, nothing applied; its checking pass held the gate on a question that crossed the split.
- Full Django has only had a size check. **No live refactor above 4M tokens has been run.**

## Scope and limits

- **Evidence you can check.** Each claim covers only the files included, the plan used, the line checks, the second pass, and the tests. A line check proves an edit points at real code; your review and tests decide whether it is right.
- Django's tests judged the Django job and were not part of the files read. Python-first, single-line edit model. The second pass uses Savant again — a separate pass, not a separate model.
- Long context does not always beat searching; for many questions, search is the right tool. RepoProof is for one job: a refactor across the files you include, ending in a diff you approve and tests you trust.
- Your included files are sent to [SubQ](https://subq.ai) under your key. Check [Subquadratic](https://subq.ai)'s retention policy before sending private code. [SECURITY.md](SECURITY.md)

## Models and license

- **[SubQ Savant](https://subq.ai) 1.4** reads the included files and proposes edits. **[SubQ Snap](https://subq.ai) 1.3** drafts what you asked for; you confirm it, and its accuracy is unmeasured.
- Plain code checks the lines, applies only approved edits, and runs the tests. **The model proposes. Code checks. You approve. Tests decide.**
- MIT ([LICENSE](LICENSE)) · [SUPPORT](SUPPORT.md) · [CHANGELOG](CHANGELOG.md) · An independent [Contextmaxxing](https://subq.ai/contextmax) project built around [Subquadratic](https://subq.ai); references to SubQ do not imply endorsement. Django is BSD-3-Clause; the migrated tree is not redistributed here.

---

**See it:** [Watch the video](https://getrepoproof.dev/#watch) · [getrepoproof.dev](https://getrepoproof.dev)
**Install it:** [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=nagakaravadi.repoproof) · [extension README](vscode-extension/README.md) · [INSTALL](vscode-extension/INSTALL.md)
**Reproduce it:** [Verify the Django run yourself](#verify-the-recorded-django-run-yourself--no-api-key-needed) · [Django case study](docs/django-case-study.md) · [Sphinx exam](docs/sphinx-exam.md) · [Migration Bench](docs/migration-bench.md) · [Claim–evidence matrix](docs/claim-evidence-matrix.md)
