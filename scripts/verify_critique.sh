#!/usr/bin/env bash
# RepoProof — verify the recorded Django run yourself. No key, no cost,
# no model call, nothing applied.
#
#   scripts/verify_critique.sh
#
# Downloads the Django 5.1.4 source package from PyPI if needed, then
# checks the recorded run's 155 applied sites against the pristine
# source, line by line (scripts/verify_django_run.py):
#   * 135 verified places changed in the Django package;
#   * 20 added test cases in the file we added — counted separately,
#     never folded into the 135;
#   * 156 rename sites were decided in that run; 155 are in the list
#     this script checks, and one was withheld by a recorded operator
#     decision (keep).
# Asserts the counts and prints PASS. This verifies the recorded run;
# it does not re-run the migration or any model pass.
set -euo pipefail
cd "$(dirname "$0")/.."

case "${1:-}" in
  ""|--dry-run) ;;
  -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
  *) echo "usage: $0  (no-key verification of the recorded Django run; there is no live mode)" >&2; exit 2 ;;
esac

PY="${PYTHON:-python3}"
command -v "$PY" >/dev/null || { echo "need python3 (>=3.10) on PATH" >&2; exit 1; }

# --- 1. Pristine Django 5.1.4 (work/ is gitignored) ------------------------
pristine() {  # $1 = django package dir
  [ -f "$1/utils/deconstruct.py" ] && grep -q "def deconstruct(obj)" "$1/utils/deconstruct.py"
}
if pristine work/django-pristine || pristine work/Django-5.1.4/django; then
  echo "== pristine Django 5.1.4 already under work/ =="
else
  echo "== fetching Django 5.1.4 source package from PyPI (one download) =="
  mkdir -p work
  "$PY" -m pip download --no-deps --no-binary :all: "Django==5.1.4" -d work/
  # Re-unpack from scratch so the check starts from unmigrated sources.
  rm -rf work/Django-5.1.4
  tar --no-same-owner -xzf work/Django-5.1.4.tar.gz -C work/
  pristine work/Django-5.1.4/django || { echo "unpacked Django is not pristine" >&2; exit 1; }
fi

# --- 2. Check the recorded sites against the pristine source -------------
echo "== checking the recorded Django run: 155 applied sites, line by line =="
OUT="$("$PY" scripts/verify_django_run.py --sdist-root work/Django-5.1.4)"
echo "$OUT"
grep -q "recorded sites checked: 155 (135 in the Django package, 20 in the added test file)" <<<"$OUT" \
  || { echo "FAIL: counts differ from the recorded run" >&2; exit 1; }
grep -q "^PASS:" <<<"$OUT" || { echo "FAIL: the recorded sites did not all check out" >&2; exit 1; }
echo
echo "No key, no cost, no model call, nothing applied."
