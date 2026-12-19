#!/usr/bin/env node
// Fake RepoProof CLI implementing the 2026-12-14 plan/apply contract
// just enough to test the extension: preflight, migrate --plan-only /
// --verify-only, apply-plan, finalize-plan. Logs every invocation
// (args + whether a key was in the environment, never its value).
'use strict';
const fs = require('fs');
const path = require('path');
const args = process.argv.slice(2);
if (process.env.REPOPROOF_FAKE_LOG)
  fs.appendFileSync(process.env.REPOPROOF_FAKE_LOG,
    JSON.stringify({ args, hasKey: Boolean(process.env.SUBQ_API_KEY) }) + '\n');
const flag = name => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : undefined; };
const runId = process.env.REPOPROOF_FAKE_RUN_ID || 'fake-run-1';
const write = (file, value) => fs.writeFileSync(file,
  typeof value === 'string' ? value : JSON.stringify(value, null, 1));

if (args[0] === 'preflight') {
  console.log(JSON.stringify({
    file_count: 3, total_lines: 9, estimated_tokens: 100,
    max_corpus_tokens: 3500000, savant_context_tokens: 4000000,
    message: 'fits', excluded_file_count: 0, exclusion_counts: {},
    largest_top_level: [], executable: true, mode: 'A',
    mode_name: 'single-pass', why: 'the files you include fit',
    execution: { mode: 'A', shards: [], savant_files: ['a.py', 'b.py'],
      tripwire_only_files: [] } }));
  process.exit(0);
}
if (args[0] === 'migrate') {
  if (process.env.REPOPROOF_FAKE_FAIL) {
    console.error('fake analysis failure');
    process.exit(2);
  }
  const repo = flag('--repo');
  const preset = flag('--preset');
  if (args.includes('--verify-only')) {
    write(flag('--evidence'), { run_id: runId, preset, preset_mode: 'audit',
      goal: flag('--goal') || '', applied: 0, sites: [], excluded: [],
      validation: [], gates: { status: 'ready', reasons: [],
        can_apply: false, can_commit: false, can_pr: false } });
    write(flag('--pr-body'), 'audit findings\n');
    process.exit(0);
  }
  const sites = [
    { id: 's0001', file: 'a.py', line: 1, kind: 'definition',
      old_text: 'def old_name():', new_text: 'def new_name():' },
    { id: 's0002', file: 'a.py', line: 5, kind: 'call',
      old_text: 'old_name()', new_text: 'new_name()' },
    { id: 's0003', file: 'b.py', line: 1, kind: 'call',
      old_text: 'old_name', new_text: 'new_name' }];
  const blocked = Boolean(process.env.REPOPROOF_FAKE_BLOCKED);
  const gates = { status: blocked ? 'blocked' : 'ready',
    reasons: blocked ? ['critique verdict is fail, not pass'] : [],
    can_apply: !blocked, can_commit: false, can_pr: false };
  const failure = blocked ? {
    title: 'RepoProof stopped — here is why',
    why: ['A second check found problems that automatic recovery could not settle.'],
    what_it_means: 'This is RepoProof refusing to guess. No repository files were changed.',
    writes: 'No repository files were changed.',
    unresolved: [{ where: 'd.py:9', detail: 'old-version compatibility text; human decision required' }],
    missed_patterns: ['direct calls'],
    next_actions: [
      { id: 'keep-history', label: 'Keep old-version text as history',
        detail: 'The old name stays there on purpose.',
        decision: 'My decision: keep the old-version text as history.',
        docs_history_policy: 'preserve' },
      { id: 'edit-prompt', label: 'Edit the recovery prompt',
        detail: 'Written for you from this run.', decision: null }],
    recovery_prompt: 'Why the last run stopped:\n- d.py:9 old-version text\nMy decision: ',
    retryable: true,
    retry: { note: 'Retry runs the analysis again. It will use SubQ credit again.' } } : undefined;
  const evidence = { run_id: runId, created_at: '2026-12-14T00:00:00Z',
    preset, preset_mode: 'apply', goal: 'rename old_name', applied: 0, repo,
    verified_sites: 3, sites_found: 4, hidden_from_grep: 1, sites,
    excluded: [], validation: [], gates,
    cost: { estimated_cost_usd: 0.01 }, failure,
    request: { preset, maps: { old_name: 'new_name' } } };
  write(flag('--plan'), {
    schema: 'repoproof.plan/1', run_id: runId,
    created_at: '2026-12-14T00:00:00Z',
    repo: { path: repo, head: 'abc123', base_branch: 'main' },
    preset, preset_mode: 'apply', branch: 'repoproof/old-to-new',
    test_cmd: flag('--test-cmd') || null, static_cmd: null,
    execution: { mode: 'A', mode_name: 'single-pass',
      why: 'the files you include fit', savant_files: ['a.py', 'b.py'],
      tripwire_only_files: [], shards: [] },
    gates, corpus_files: [{ path: 'a.py', sha256: 'x' }], sites,
    excluded: [{ file: 'c.py', line: 1, text: 'old_name = 3',
      reason: 'unrelated local' }],
    uncertain: [{ file: 'd.py', line: 9,
      reason: 'old_text not on cited line' }], failure,
    evidence });
  write(flag('--evidence'), evidence);
  write(flag('--pr-body'), 'planned\n');
  process.exit(blocked ? 3 : 0);
}

if (args[0] === 'retry') {
  const previous = JSON.parse(fs.readFileSync(flag('--from-evidence'), 'utf8'));
  const guidance = fs.readFileSync(flag('--guidance-file'), 'utf8');
  if (!guidance.includes('d.py:9')) process.exit(2);
  const sites = [{ id: 's0001', file: 'a.py', line: 1, kind: 'definition',
    old_text: 'def old_name():', new_text: 'def new_name():' }];
  const evidence = { ...previous, run_id: 'fake-run-2', failure: undefined,
    gates: { status: 'ready', reasons: [], can_apply: true,
      can_commit: false, can_pr: false }, sites,
    recovery_closure: { previous_unresolved: 1, current_unresolved: 0,
      status: 'closed', stop_reason: 'clean',
      note: 'Every place was decided again and the checks passed.' },
    recovery: { user_decisions: { suggested_action: flag('--suggested') || null,
      basis: 'user-decided, not model-verified' } } };
  write(flag('--plan'), { schema: 'repoproof.plan/1', run_id: 'fake-run-2',
    repo: { path: previous.repo || process.cwd(), head: 'abc123', base_branch: 'main' },
    preset: previous.preset, preset_mode: 'apply', branch: 'repoproof/old-to-new',
    execution: { mode: 'A', mode_name: 'single-pass', why: 'fits',
      savant_files: ['a.py'], tripwire_only_files: [], shards: [] },
    gates: evidence.gates, corpus_files: [], sites, excluded: [],
    uncertain: [], evidence });
  write(flag('--evidence'), evidence);
  write(flag('--pr-body'), 'retried\n');
  process.exit(0);
}
if (args[0] === 'apply-plan') {
  const plan = JSON.parse(fs.readFileSync(flag('--plan'), 'utf8'));
  const decisions = JSON.parse(fs.readFileSync(flag('--decisions'), 'utf8'));
  if (decisions.run_id !== plan.run_id) process.exit(2);
  const approved = plan.sites.filter(s =>
    decisions.approved_site_ids.includes(s.id));
  const root = `${plan.repo.path}-fake-worktree`;
  fs.rmSync(root, { recursive: true, force: true });
  fs.cpSync(plan.repo.path, root, { recursive: true });
  for (const s of approved) {
    const file = path.join(root, s.file);
    const lines = fs.readFileSync(file, 'utf8').split('\n');
    lines[s.line - 1] = lines[s.line - 1].replace(s.old_text, s.new_text);
    fs.writeFileSync(file, lines.join('\n'));
  }
  const testFail = Boolean(process.env.REPOPROOF_FAKE_TEST_FAIL);
  write(flag('--evidence'), { ...plan.evidence,
    approved_site_ids: decisions.approved_site_ids,
    rejected_site_ids: decisions.rejected_site_ids,
    applied: approved.length,
    changed_files: [...new Set(approved.map(s => s.file))],
    apply_root: root, branch: plan.branch, base: 'main', sites: approved,
    validation: [{ name: 'tests', exit_code: testFail ? 1 : 0 }],
    tests: { command: plan.test_cmd, exit_code: testFail ? 1 : 0 },
    gates: { status: testFail ? 'blocked' : 'ready',
      reasons: testFail ? ['validation failed: tests'] : [],
      can_apply: true, can_commit: true, can_pr: false },
    commit_created: false });
  write(flag('--pr-body'), 'applied\n');
  process.exit(testFail ? 3 : 0);
}
if (args[0] === 'finalize-plan') {
  const file = flag('--evidence');
  const ev = JSON.parse(fs.readFileSync(file, 'utf8'));
  ev.commit_created = true;
  ev.commit = 'def456';
  ev.gates = { ...ev.gates, can_pr: true };
  write(file, ev);
  process.exit(0);
}
console.error(`fake CLI: unknown command ${args[0]}`);
process.exit(2);
