# Security

## Data flow

RepoProof is bring-your-own-key (BYOK). The local size check sends no source
and needs no key. A live run sends the files you include (line-numbered,
listed in the run record) to [SubQ](https://subq.ai)'s API under your key for analysis and
checking passes. Line checks, edits, Git operations, and
tests run locally. GitHub is contacted only for actions you enable,
such as pushing a branch or creating a PR with your token.

Check [Subquadratic](https://subq.ai)'s current retention and privacy terms before sending
proprietary code. Review the list of included and left-out files first:
leaving out secret-looking filenames is a guardrail, not a guarantee
that the included files contain nothing sensitive.

## Credentials

- VS Code: the SubQ key belongs in SecretStorage / the OS keychain via
  **RepoProof: Set SubQ API Key**, never in `settings.json`.
- CLI/CI: use the `SUBQ_API_KEY` environment variable.
- Never put keys or tokens in command arguments, issues, evidence
  files, screenshots, or commits. Rotate a key if it is exposed.

## Safety boundaries

- Edits that fail the line check are not applied; a run can be refused.
- Audit jobs (security, license, dead code, types, sync to async) never
  apply edits. No auto-merge.
- In VS Code and the plan flow, nothing changes until you approve.
  `--dry-run` is a preview that writes no repository code, the same as
  `--plan-only`. Direct CLI `migrate` without either flag is the applying
  path: it can apply and commit on a local branch.
- The records show what was included, decided, and checked. They are not
  a guarantee that nothing was missed, or a security assurance. Review
  diffs and run your own tests.

## Reporting

Report suspected vulnerabilities privately to the repository owner
through GitHub's private vulnerability reporting if enabled for
https://github.com/nkaravadi/repoproof; otherwise open a minimal issue
that contains no secret, private source, or exploit detail and ask for
a private channel. Please include the version, platform, and a
redacted reproduction.
