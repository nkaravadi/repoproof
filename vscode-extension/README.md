# RepoProof

![RepoProof logo](https://getrepoproof.dev/img/icon-256.png)

## The refactor tool that reads the whole repo before touching a line.

**Every occurrence decided. Every edit checked. Nothing changes until you approve.**

Finding every occurrence of a name is easy. Deciding which ones should change is the hard part — a method can be defined in one place, handed to other classes by a decorator, and looked up by string somewhere else. RepoProof is built for that decision:

1. **Code enumerates** every exact occurrence in the files you include — the ledger.
2. **[SubQ Savant](https://subq.ai) decides** each listed place — change · leave · unsure — reading the included files together in one context.
3. **Code verifies** every proposed edit against the real source line. Any place unaccounted for holds the gate.
4. **You approve** the native diff. Approved edits are applied in a separate worktree, and your tests have the final say.

Unsure places stop the job and are named, with a recovery prompt — a safe stop beats a confident mistake.

**[Install for VS Code](https://marketplace.visualstudio.com/items?itemName=nagakaravadi.repoproof)** · **[getrepoproof.dev](https://getrepoproof.dev)** · **[Watch the video](https://getrepoproof.dev/#watch)** · **[Bench results](https://getrepoproof.dev/bench)** · **[Evidence](https://getrepoproof.dev/evidence.html)**

![VS Code diff prepared by RepoProof](https://getrepoproof.dev/img/native-diff-hero.png)

*Reviewing a RepoProof plan in VS Code's native diff: 15 verified · 5 excluded · 15 applied · 7 tests passed.*

## Run it

1. Right-click a method → **Migrate this…** (or run **RepoProof: Migrate** from the Command Palette). [SubQ Snap](https://subq.ai) drafts the request and the file list; you confirm both.
2. Review the plan: every listed occurrence, decided and checked, in a native diff.
3. Approve, and the edits land in a separate worktree. Run your tests; keep or discard.

**Needs:** VS Code ≥ 1.85 · Git · your own [SubQ](https://subq.ai) API key for live runs (stored in VS Code SecretStorage — **Preferences: Settings → RepoProof → Set SubQ API Key**). The local size check and plan preview need no key. A command-line engine with the same rules is in the [repository](https://github.com/nkaravadi/repoproof).

## Verified evidence

| Run | Result |
|---|---|
| **Django** — `deconstruct` rename, applied | **135 verified places changed** (a direct-call search found 62 lines); 1,844 Django tests ran — OK (18 skipped, 1 expected failure). Plus 20 test cases we added in a separate file, disclosed as added — never counted in the 135. |
| **Sphinx** — fresh, unseen, pre-registered, plan-only | **50/50 right lines, 0 wrong**, 83/83 exact occurrences decided. |
| **NetworkX** — live run, plan-only | **187 listed occurrences decided** (118 in / 69 out), 0 uncertain. |
| **Scrapy** — end-to-end run | **98 listed occurrences decided** (86 renamed, 12 left, each with its reason); **83 edits applied in 21 files; 70 tests passed**. The old-version doc lines stopped the job until the operator settled each one. |

135 is verified places changed, not a completeness total. 155 verified and applied of 156 rename sites decided — 1 withheld by recorded operator decision. Full records, methods, and limits: [case studies and bench](https://github.com/nkaravadi/repoproof/tree/main/docs) · [claim-by-claim evidence](https://getrepoproof.dev/evidence.html).

## Safety

- A dirty tree stops the job · a backup is made first · work happens in a separate worktree
- Secrets, binaries, and lockfiles stay out; every excluded file is listed
- An edit that fails the line check is never applied · if any place stays undecided, nothing is applied
- Audit jobs (license, security, dead code) are read-only reports — never assurance, never legal advice

## Scope

Rename is the best-tested job. Deprecation and config removal are worked examples; signature changes, library swaps, and module moves are experimental — review their diffs like a draft. Python-first. Jobs larger than one context are split by fixed rules or stopped — never silently trimmed; no live refactor above 4M tokens has been run.

Your included files are sent to [SubQ](https://subq.ai) under your key; line checks, edits, and tests stay local. Check Subquadratic's retention policy before sending private code. Settings reference: [INSTALL.md](https://github.com/nkaravadi/repoproof/blob/main/vscode-extension/INSTALL.md).

---

**The model proposes. Code checks. You approve. Tests decide.**

MIT. An independent project built with [SubQ Savant + Snap](https://subq.ai) for [Contextmaxxing](https://subq.ai/contextmax); references to SubQ do not imply endorsement. Repository: https://github.com/nkaravadi/repoproof
