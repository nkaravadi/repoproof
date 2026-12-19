# Marketplace install records

Extension: `nagakaravadi.repoproof` ("RepoProof - Migrate with proof",
publisher RepoProof Tools)
Listing: https://marketplace.visualstudio.com/items?itemName=nagakaravadi.repoproof

These records cover installing and activating earlier versions. No
rename was run in either check, and no key was used. The VS Code run on
a small example repo is in
[`gui-migration-2026-12-14.md`](gui-migration-2026-12-14.md).

## 0.3.3, 2026-12-13

In a fresh isolated VS Code profile on Windows (VS Code 1.123.0 x64,
normal profile untouched, no sign-in and no model calls), installing by
Marketplace ID succeeded and the list showed
`nagakaravadi.repoproof@0.3.3`. The installed package declared 20
commands, engines `^1.85.0`, and the bundled `engine/repoproof.py`.

The VS Code extension-test harness then loaded RepoProof from the
installed directory: version 0.3.3, inactive before, `activate()`
succeeded, active after, and all 20 `repoproof.*` commands registered.
No RepoProof command was executed.

Records: `marketplace-install-evidence/activation-result-033.json` and
`activation-033.log`. Local paths in the copies here are replaced with
placeholders.

## 0.3.2, 2026-12-13

The same isolated-profile check for 0.3.2: installed from the
Marketplace by ID (not a local VSIX), listed as
`nagakaravadi.repoproof@0.3.2`, activated on startup in the extension
host, and all 16 commands of that version registered. A safeStorage
decrypt error in the first launch log is VS Code profile noise; the
harness run used in-memory secret storage.

Records: `marketplace-install-evidence/evidence.log`, `cli.log`,
`exthost.log`, `activation-result.json`.

The gallery API at the time returned one public, validated version,
0.3.2, free, engine `^1.85.0`, with no install-count statistics. The
listing was not yet in web-search results that day.
