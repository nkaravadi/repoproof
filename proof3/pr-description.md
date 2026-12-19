## RepoProof migration: `get_tokens_unprocessed` → `tokenize_unprocessed`
**Second pass:** 3 checking round(s), verdict fail, 4 unresolved issue(s). Edits applied only after a pass unless explicitly allowed.
**Safety:** backup snapshot `none` before applying; dirty tree refused; applied on a branch, base untouched; no auto-merge — rollback: `repoproof rollback --evidence repoproof-evidence.json`.

**Preset:** rename-contract (apply mode) — Rename / API contract migration
**Goal:** Rename the symbol(s) everywhere in scope, no alias left.

Every edit below was checked against its real line. The record lists
the included files; it is not a guarantee that nothing was missed.
**Checks:** blocked — the checking verdict was fail.
**Included:** 382 files; sha256 `0a95df27b3a974aa88fc8d5764210466c4ea56e4ecbfa7a02a71ecda6840df18`.

| | |
|---|---|
| Call search `\.get_tokens_unprocessed\(` | **115 lines** |
| Checked places | **183** |
| Not direct calls | **70** |
| Applied / failed | 0 / 0 |
| Rejected by the line check | 0 |
| Files changed | 0 |
| Prompt tokens (one Savant pass) | 15,644,663 |
| Estimated inference cost | $1.70 (BYOK, $0.10/1M input) |
| Tests | not run |

### Sites by kind
| kind | count |
|---|---|
| call | 108 |
| override | 37 |
| definition | 29 |
| super_call | 5 |
| doc | 4 |

### Scope
- The list comes from the recorded attempt in proof3/evidence-attempt2-tests-failed.json.
- Acceptance gates blocked application: the checking verdict was fail
- Attempt 2 critique passed but tests failed (53) because re-enumeration dropped six lines; a plain-code exact-name check was added and this attempt ran under it.
- Pygments 2.21.0 official PyPI sdist; no added test file. The name is distinctive, so word search can locate its lines.

[RepoProof](https://github.com/nkaravadi/repoproof), built around [SubQ Savant](https://subq.ai) from [Subquadratic](https://subq.ai).
