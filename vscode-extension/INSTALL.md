# Install RepoProof for VS Code

RepoProof is an independent project built around [Subquadratic](https://subq.ai)'s
SubQ Savant and Snap for [Contextmaxxing](https://subq.ai/contextmax);
references to SubQ do not imply endorsement.

Project site (proof, architecture, evidence): https://getrepoproof.dev/

**The refactor tool that reads the whole repo before touching a line. Every occurrence decided. Every edit checked. Nothing changes until you approve.** Whole repo means the files you include, together when they fit; larger jobs are split or stopped. Every occurrence means every listed exact occurrence on the ledger; every edit is checked against the real line. That is not a promise that no dynamic or excluded-file site exists — your review and tests decide whether the change is right.

## Marketplace

Extension "RepoProof — Migrate with proof", publisher RepoProof Tools.

[marketplace.visualstudio.com/items?itemName=nagakaravadi.repoproof](https://marketplace.visualstudio.com/items?itemName=nagakaravadi.repoproof)

```bash
code --install-extension nagakaravadi.repoproof
```

This guide describes 0.5.0.

## 0.5.0 — code lists, Savant decides, code checks

<!-- repoproof:install050 -->
0.5.0 lists every exact occurrence in the files you include before [SubQ Savant](https://subq.ai) decides each one; any one unaccounted for refuses. Fresh exam: 50/50 with 0 false on one task — 1,385 included Sphinx files, not the whole sdist (5 source files out), plan-only, no tests, no dynamic sites in the answer key, recovery steps not needed. The bench still refused all three unseen renames (70/86, 102/116, 40/41). The Sphinx result came from the engine version recorded with that run. Final 0.5.0 adds checks for cut-off replies, old-version text, and recovery passes, covered by automated tests with example data; the Sphinx task was not run again. 116 Python tests (1 skipped), 18/18 Node. The VS Code example below is from 0.4.0.

In a follow-up check on Scrapy, RepoProof found every occurrence but left out three old-version references in current docs without asking, and a second pass by the same model agreed. Now ambiguity becomes a workflow with you, not a dead end: when the repo is ambiguous, RepoProof stops, shows you exactly why and what you can do, and writes a recovery prompt naming each place. You edit it or pick a suggested answer, and the retry checks everything again until every place is decided — or stops again naming what remains. Technical stops, such as a missing key, an API error, or uncommitted changes, are named plainly instead. We ran this live on Scrapy on 2026-12-16: it stopped on the three old-version lines, the operator chose to keep them as history, and the retry closed 3 unresolved to 0, with all 98 listed occurrences decided (plan-only; no tests in that run, and the frozen bench score is unchanged).

In VS Code and the plan flow, nothing changes until you approve. Direct CLI migrate without --dry-run/--plan-only is the applying path: it can apply and commit on a local branch.

`--dry-run` is a no-repository-write preview, the same as `--plan-only`: it requires `--plan <path>` and refuses `--create-pr`. In 0.5.0, `--dry-run` never applies anything. Plan and evidence files can land where you point them; no repository code is written.
<!-- /repoproof:install050 -->

### The recorded VS Code example

0.4.0 added the review screen: a plan that writes no repository code,
VS Code diffs for each file, a decision for each place, approved edits
only in a separate worktree, and separate approvals for commit and PR.
In one live run on a small example repo (10 files, 133 lines,
rename only), all 15 places were checked against the real lines, 3 were
left alone, none was uncertain, nothing was written before approval, and
7 tests passed after the approved edits were applied. That run signed in
a different way, so it does not show entering a key into VS Code key
storage. The Django job ran earlier from scripts and the command line.
Record: `../docs/gui-migration-2026-12-14.md`.

- VSIX: `repoproof-0.5.0.vsix`

```bash
shasum -a 256 repoproof-0.5.0.vsix
code --install-extension repoproof-0.5.0.vsix
```

Requires VS Code >= 1.85, Python 3.10+, and Git. Python-first;
rename is the best-tested job; its scope is the files you include and the places listed for them (Django applied;
three bench repos refused; one scoped plan-only Sphinx exam). Workspace scripts are never
auto-executed; `repoproof.cliPath` only overrides the bundled engine if
you set it yourself.


## Credentials: Preferences, not settings.json secrets

Keys come from your own [SubQ](https://subq.ai) account. Open **Preferences: Settings -> RepoProof**. Under **Credential Source**
are links to **Set SubQ API Key**, **Clear SubQ API Key**, and **Check
Configuration**. Set uses a password-masked box and VS Code SecretStorage
(the OS keychain); the key itself is never written to `settings.json`,
arguments, logs, evidence or commits. The first live action prompts if no
key is set. Precedence in `auto`: SecretStorage, then `SUBQ_API_KEY`
environment for CI/headless CLI. The size check is local and receives no key.
Other preferences include how large jobs are split, the size limit,
files to include or leave out, checking rounds, test commands, and the
Python path.

## Use

Run **RepoProof: Check included-file size**, then select a symbol and
right-click **RepoProof: Migrate this...**. Analysis writes no repository
code; review the diff for each file and the checkbox for each place before
approving anything. Large jobs are split, with the plan shown first, or stopped, within
[Savant](https://subq.ai)'s 4M-token context.

## Build / uninstall

```bash
cd repoproof/vscode-extension
npx @vscode/vsce package
code --uninstall-extension nagakaravadi.repoproof
```

