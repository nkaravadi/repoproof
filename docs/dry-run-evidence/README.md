# The Django list, checked again with no key

Regenerated 2026-12-18 with the command line in verify-only mode. No
model request, no push, no PR:

```bash
# root: django/ = pristine Django 5.1.4 package, fixture/ = the added test file
python3 repoproof.py migrate --repo /tmp/djroot \
    --old deconstruct --new serialize_for_migration \
    --from-sites results.json --verify-only --no-critique --include "*.py" \
    --evidence docs/dry-run-evidence/evidence-django-verify.json \
    --pr-body docs/dry-run-evidence/pr-description-django.md
```

Files here:

- `run.log`: terminal output of that run, as recorded.
- `evidence-django-verify.json`: 880 included files, 62 call-search
  lines, 155 verified sites (135 Django places changed and 20 added
  test cases), every listed place checked against its real line,
  0 rejected, $0.1737 at published pricing for the pass that produced
  the list (1,629,353 prompt tokens). 135 is not a completeness total:
  it counts the places the migration changed. The occurrences kept
  out — module-name references, English-prose uses, and one recorded
  keep decision on a fixture line that states the rename mapping
  itself — are listed in the evidence as exclusions.
- `pr-description-django.md`: the PR text for this record.

## The arithmetic

Call search for `\.deconstruct\(` reports **62 lines**, but lines are
not places: those lines contain **63 true call/`super()` places** (two
lines carry two calls each, `django/db/models/indexes.py:211` and
`django/db/migrations/state.py:980`). Across all 155 listed places,
92 were not direct calls; in Django alone, 78 of the 135 were not
direct calls.

Check it from `results.json`: kinds `call` (24) + `super_call` (39) = 63;
all other kinds sum to 92.
