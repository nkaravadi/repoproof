# Three worked examples on Django

Three earlier passes over the included Django 5.1.4 `django/` package
(879 files, about 1.61M prompt tokens each, one
[SubQ Savant](https://subq.ai) request per example, run with the
task-specific script `run_pass.py` before today's search ledger). Each
is a branch on our Django fork against `repoproof/baseline-5.1.4`.
Every listed place was checked against its real line; places that
failed were dropped, never applied. These are worked examples, not
proof of the current job paths end to end.

| Example | Search | Checked | Applied then | Tests |
|---|---|---|---|---|
| Security sweep | 46 pattern lines | 28/28 sites + 12 excluded | 4 hardening edits, 3 files | 31 tests: 29 pass, 1 skip, 1 pre-existing root-only failure |
| Deprecation: `QuerySet.extra()` | 1 internal call | 34/35 (1 machinery citation rejected) | 1 call → `annotate(RawSQL)` | prefetch_related 118 OK; many_to_many 49 OK |
| Dead code: transitional setting | 9 package lines | 23/23 sites | 23 removed/replaced, −42/+1 lines | URLField + model_forms 192 OK |

## 1. Security sweep
Branch `repoproof/security-sweep`. All pickle loads (9), builtin
eval/exec (4), yaml.load (1, SafeLoader), shell=True (1) and md5/sha1
calls (13) classified: 13 trusted-input-by-design, 10 safe-usage,
5 harden, and none shown exploitable in the included files. That run
applied the 4
behavior-preserving fixes (shell=True → argv list;
`usedforsecurity=False` on SQLite MD5/SHA1 + template-cache SHA1).
The 5th harden verdict, the legacy MD5 password hasher, was flagged,
not applied: removing it breaks verification of existing hashes. The
security job in the product today is audit only and never applies
anything; this is not CVE assurance.

## 2. Deprecation sweep — `QuerySet.extra()`
Branch `repoproof/deprecation-extra`. Upstream deprecated
`extra(select/where/order_by)` in favor of expressions. Exactly one
internal call remained (M2M prefetch); migrated to
`annotate(RawSQL(...))`. The other 33 checked places are the public
API definition and its Query/compiler machinery, which stayed. One
machinery place failed the line check and was dropped; under today's
checks that would refuse the run.

## 3. Config cleanup: a transitional setting
Branch `repoproof/dead-code-setting`. `FORMS_URLFIELD_ASSUME_HTTPS`
(scheduled removal in Django 6.0) removed everywhere: setting,
deprecation constant, both warning blocks, dead imports, and the
URLField branch now defaults `assume_scheme or "https"` — the
scheduled behavior change. Zero references remain in the package.
Test-suite deprecation tests were updated in a separate disclosed
commit. Docs were outside the included package and not edited. The
dead-code job in the product today is audit only.

Raw model output and checked lists: each example's
`savant-raw.txt` / `savant-sites.json` / `evidence.json`.
