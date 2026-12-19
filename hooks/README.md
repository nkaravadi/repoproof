# RepoProof git hook

Block a push when the run record does not check out.

`pre-push` gates only RepoProof migrations — `repoproof/*` branches, or any
tree carrying `repoproof-evidence.json`. The push is **blocked** unless the
evidence shows:

- `verified_sites == sites_found` — every place checked against the real line
- `rejected` empty — nothing unchecked slipped through
- `failed` empty — every checked edit applied
- `tests.exit_code == 0` — your test command passed
- `gates.can_pr == true` — the checking, patch, test, and commit checks passed

Every other push passes untouched.

## Install

```bash
# from your repo root, after cloning RepoProof anywhere:
~/code/repoproof/hooks/install.sh
# or target a specific repo:
~/code/repoproof/hooks/install.sh ~/code/your-repo
```

The installer refuses to overwrite an existing non-RepoProof `pre-push` hook.

## Modes

```bash
git push                          # block unverified migrations (default)
REPOPROOF_HOOK=warn git push      # print findings, allow the push
REPOPROOF_HOOK=off  git push      # bypass once (same as --no-verify)
```

Uninstall: `rm .git/hooks/pre-push`
