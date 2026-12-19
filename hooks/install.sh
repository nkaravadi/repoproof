#!/bin/sh
# Install the RepoProof pre-push hook into a git repo.
#
# Usage:
#   ./hooks/install.sh              # install into the repo containing $PWD
#   ./hooks/install.sh ~/code/app   # install into a specific repo
#
# One-liner from your repo root (after cloning RepoProof anywhere):
#   ~/code/repoproof/hooks/install.sh
#
# The hook only gates repoproof/* branches (or trees carrying
# repoproof-evidence.json): it blocks the push unless every site was
# checked against the real line and your tests passed. Other pushes are
# untouched. Bypass once with REPOPROOF_HOOK=off git push, or warn-only
# with REPOPROOF_HOOK=warn. Uninstall: rm .git/hooks/pre-push
set -eu

target="${1:-$PWD}"
git_dir="$(git -C "$target" rev-parse --absolute-git-dir 2>/dev/null)" || {
  echo "error: $target is not inside a git repository" >&2
  exit 1
}
# Respect a real core.hooksPath, but ignore /dev/null (some CI
# environments set it to disable hooks; installing there would vanish).
hooks_dir="$(git -C "$target" config --get core.hooksPath 2>/dev/null || true)"
if [ -z "$hooks_dir" ] || [ "$hooks_dir" = "/dev/null" ]; then
  hooks_dir="$git_dir/hooks"
  if [ "$(git -C "$target" config --get core.hooksPath 2>/dev/null || true)" = "/dev/null" ]; then
    echo "note: core.hooksPath=/dev/null in this environment; installing to" >&2
    echo "  $hooks_dir anyway — unset hooksPath for git to run it." >&2
  fi
fi
case "$hooks_dir" in
  /*) ;;
  *) hooks_dir="$target/$hooks_dir" ;;
esac
mkdir -p "$hooks_dir"

src_dir="$(cd "$(dirname "$0")" && pwd)"
dest="$hooks_dir/pre-push"

if [ -e "$dest" ] && ! grep -q "RepoProof pre-push hook" "$dest" 2>/dev/null; then
  echo "error: $dest already exists and is not the RepoProof hook." >&2
  echo "Chain it manually, or move it aside and re-run." >&2
  exit 1
fi

cp "$src_dir/pre-push" "$dest"
chmod +x "$dest"
echo "Installed RepoProof pre-push hook -> $dest"
echo "It blocks pushes of repoproof/* branches unless repoproof-evidence.json"
echo "shows all sites verified and tests green. REPOPROOF_HOOK=warn to warn only."
