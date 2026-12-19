# RepoProof 0.4.0 on Windows, 2026-12-14

A local VSIX in an isolated profile. No rename was run.

- VSIX SHA-256: `55a07bfeb49cb3e4f81e5ed5fd5671fc25c0b71bf5895854855b691ab8965bd3`
- Fresh isolated VS Code profile on Windows (VS Code 1.123.0 x64);
  normal profile untouched. `nagakaravadi.repoproof@0.4.0` installed
  from the local VSIX and listed successfully.
- A clean example repository, copied without its held-out expected
  list; baseline 7 tests OK, tree clean before and after.
- Real VS Code extension-host harness: extension inactive before,
  `activate()` succeeded, active after, all 20 `repoproof.*` commands
  registered; extension host exited 0.
- Windows Python discovery found `py -3` (Python 3.14.5 on that
  machine). Bundled-engine local size check on the example: mode A, 10
  files, 133 lines, ~1,421 estimated tokens.
- Keyless checks: no API key resolved; stale-evidence and PR commands
  returned through their no-session-run guards. In-memory proposed-text
  and decisions helpers behaved as expected. No key was entered and no
  model call was made on Windows.

This check did not cover Windows input boxes, checkbox review, the
VS Code diff, entering a key into key storage, Windows screenshots, or
a rename on Windows. The separate VS Code run on a small example repo
under Linux Xvfb is in
[`gui-migration-2026-12-14.md`](gui-migration-2026-12-14.md).
