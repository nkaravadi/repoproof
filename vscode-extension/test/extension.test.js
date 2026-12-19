// Node unit tests: stubbed `vscode`, fake CLI (test/fake-cli.js).
// Run: node --test test/extension.test.js   (no VS Code, no network, no real key)
'use strict';
const { test, beforeEach } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const os = require('os');
const path = require('path');
const Module = require('module');

const state = {};
function resetState() {
  Object.assign(state, { config: {}, panels: [], errors: [], warnings: [],
    infos: [], infoQueue: [], inputQueue: [], commands: {}, executed: [],
    codeLensSelectors: null, output: [], root: null, editor: null,
    provider: null, inputBoxes: [], openedExternal: [], infoActions: [] });
}
resetState();
const vscodeStub = {
  ViewColumn: { Beside: 2 },
  ProgressLocation: { Notification: 15 },
  window: {
    createOutputChannel: () => ({ show() {},
      appendLine: s => state.output.push(String(s)),
      append: s => state.output.push(String(s)) }),
    showErrorMessage: async m => { state.errors.push(m); },
    showWarningMessage: async m => { state.warnings.push(m); },
    showInformationMessage: async (m, ...actions) => { state.infos.push(m);
      state.infoActions.push(actions);
      return state.infoQueue.length ? state.infoQueue.shift() : undefined; },
    showInputBox: async o => state.inputQueue.length
      ? state.inputQueue.shift() : (o.value || ''),
    createInputBox: () => {
      const box = { value: '', buttons: [], disposed: false, shown: false,
        handlers: {},
        onDidTriggerButton(h) { this.handlers.button = h; },
        onDidChangeValue(h) { this.handlers.change = h; },
        onDidAccept(h) { this.handlers.accept = h; },
        onDidHide(h) { this.handlers.hide = h; },
        show() { this.shown = true; },
        dispose() { this.disposed = true; } };
      state.inputBoxes.push(box);
      return box;
    },
    showQuickPick: async () => undefined,
    withProgress: (o, fn) => fn({ report() {} },
      { onCancellationRequested() {} }),
    createWebviewPanel: (id, title) => {
      const panel = { id, title, disposed: false,
        dispose() { this.disposed = true; },
        webview: { html: '', handler: null,
          onDidReceiveMessage(h) { this.handler = h; } } };
      state.panels.push(panel);
      return panel;
    },
    showTextDocument: async () => {},
    get activeTextEditor() { return state.editor; },
  },
  workspace: {
    getConfiguration: () => ({ get: k => state.config[k] }),
    get workspaceFolders() {
      return state.root ? [{ uri: { fsPath: state.root } }] : [];
    },
    registerTextDocumentContentProvider: (scheme, p) => {
      state.provider = { scheme, p }; return {};
    },
    openTextDocument: async () => ({}),
  },
  commands: {
    registerCommand: (id, fn) => { state.commands[id] = fn; return {}; },
    executeCommand: async (...a) => { state.executed.push(a); },
  },
  languages: { registerCodeLensProvider: s => {
    state.codeLensSelectors = s; return {};
  } },
  Uri: {
    file: p => ({ scheme: 'file', fsPath: p, path: p }),
    parse: s => ({ scheme: 'https', path: s }),
    from: parts => ({ ...parts }),
  },
  env: { openExternal: async uri => { state.openedExternal.push(uri); } },
  ThemeIcon: class { constructor(id) { this.id = id; } },
  CodeLens: class { constructor(r, c) { this.range = r; this.command = c; } },
  Range: class { constructor(a, b, c, d) { Object.assign(this, { a, b, c, d }); } },
};
const realLoad = Module._load;
Module._load = function (request, ...rest) {
  if (request === 'vscode') return vscodeStub;
  return realLoad.call(this, request, ...rest);
};
const ext = require('../extension');

let tmp, repo, storage, logFile;
function snapshot(dir) {
  const out = {};
  const walk = d => {
    for (const e of fs.readdirSync(d, { withFileTypes: true }).sort(
        (a, b) => a.name.localeCompare(b.name))) {
      const p = path.join(d, e.name);
      if (e.isDirectory()) walk(p);
      else out[path.relative(dir, p)] = fs.readFileSync(p, 'utf8');
    }
  };
  walk(dir);
  return out;
}
const cliLog = () => fs.existsSync(logFile)
  ? fs.readFileSync(logFile, 'utf8').trim().split('\n').filter(Boolean)
      .map(l => JSON.parse(l)) : [];
const preset = id => ext.PRESETS.find(p => p.id === id);

beforeEach(() => {
  resetState();
  ext._test.reset();
  for (const k of Object.keys(process.env))
    if (k.startsWith('REPOPROOF_FAKE')) delete process.env[k];
  delete process.env.SUBQ_API_KEY;
  tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'repoproof-ext-test-'));
  repo = path.join(tmp, 'repo');
  storage = path.join(tmp, 'storage');
  logFile = path.join(tmp, 'cli.jsonl');
  fs.mkdirSync(repo, { recursive: true });
  fs.writeFileSync(path.join(repo, 'a.py'),
    'def old_name():\n    return 1\n\ndef use():\n    return old_name()\n');
  fs.writeFileSync(path.join(repo, 'b.py'),
    'from a import old_name\nprint(old_name)\n');
  const fake = path.join(tmp, 'fake-cli');
  fs.copyFileSync(path.join(__dirname, 'fake-cli.js'), fake);
  fs.chmodSync(fake, 0o755);
  process.env.REPOPROOF_FAKE_LOG = logFile;
  state.root = repo;
  state.config = { cliPath: fake, critiqueRounds: 2, codeLens: true,
    testCommand: 'python -m pytest -q', include: [], exclude: [] };
  ext.activate({ subscriptions: [],
    secrets: { get: async () => 'fake-test-key', store: async () => {},
      delete: async () => {} },
    globalStorageUri: { fsPath: storage } });
});

async function analyzeRename() {
  state.inputQueue = ['old_name', 'new_name', '', '', 'python -m pytest -q'];
  await ext._test.runPreset(preset('rename-contract'), {});
  return state.panels[state.panels.length - 1];
}

test('analysis is plan-only in global storage and writes nothing to the repo', async () => {
  const before = snapshot(repo);
  const panel = await analyzeRename();
  assert.deepEqual(snapshot(repo), before);
  const migrate = cliLog().find(x => x.args[0] === 'migrate');
  assert.ok(migrate.args.includes('--plan-only'));
  assert.ok(!migrate.args.includes('--dry-run'));
  assert.ok(!migrate.args.includes('--create-pr'));
  for (const flag of ['--plan', '--evidence', '--pr-body']) {
    const p = migrate.args[migrate.args.indexOf(flag) + 1];
    assert.ok(p.startsWith(storage), `${flag} in global storage: ${p}`);
  }
  assert.equal(cliLog().filter(x => x.args[0] === 'apply-plan').length, 0);
  // Target-aware preflight ran before the model call, without a key.
  const pre = cliLog().find(x => x.args[0] === 'preflight');
  assert.ok(pre.args.includes('--preset') && pre.args.includes('--old'));
  assert.equal(pre.hasKey, false);
  // Review panel: run, coverage, gates, cost, checkboxes, excluded/uncertain.
  assert.equal(panel.id, 'repoproofReview');
  for (const text of ['fake-run-1', 'No repository files have been written',
      'mode A', 'Savant read 2', 'READY', '$0.01', 's0001', 's0003',
      'unrelated local', 'old_text not on cited line', 'not approvable',
      'Open diff', 'Approve selected', 'Cancel (write nothing)'])
    assert.ok(panel.webview.html.includes(text), `panel shows ${text}`);
  assert.equal((panel.webview.html.match(/class="site"/g) || []).length, 3);
  assert.equal((panel.webview.html.match(/class="file-toggle"/g) || []).length, 2);
  assert.ok(!panel.webview.html.includes('fake-test-key'));
});

test('cancel writes nothing and never calls apply-plan', async () => {
  const before = snapshot(repo);
  const panel = await analyzeRename();
  await panel.webview.handler({ type: 'cancel' });
  assert.deepEqual(snapshot(repo), before);
  assert.equal(panel.disposed, true);
  assert.equal(cliLog().filter(x => x.args[0] === 'apply-plan').length, 0);
  assert.ok(state.infos.some(m => /cancelled/.test(m)));
});

test('open diff is native vscode.diff of exactly the selected sites', async () => {
  const panel = await analyzeRename();
  await panel.webview.handler({ type: 'diff', file: 'a.py',
    approvedSiteIds: ['s0001'] });
  const [cmd, left, right, title] = state.executed[0];
  assert.equal(cmd, 'vscode.diff');
  assert.equal(left.fsPath, path.join(repo, 'a.py'));
  assert.equal(right.scheme, 'repoproof-proposed');
  assert.match(title, /1 selected of 2 planned/);
  const proposed = state.provider.p.provideTextDocumentContent(right);
  assert.match(proposed, /def new_name\(\):/);
  assert.match(proposed, /return old_name\(\)/); // unselected site untouched
  assert.match(fs.readFileSync(path.join(repo, 'a.py'), 'utf8'),
    /def old_name/); // diff wrote nothing
});

test('approve applies only checked ids, after approval; declining commit leaves the worktree', async () => {
  const before = snapshot(repo);
  const panel = await analyzeRename();
  assert.equal(cliLog().filter(x => x.args[0] === 'apply-plan').length, 0);
  state.infoQueue = ['Keep uncommitted'];
  await panel.webview.handler({ type: 'approve',
    approvedSiteIds: ['s0001', 's0003', 's9999-unknown'] });
  const run = ext._test.getCurrentRun();
  const decisions = JSON.parse(fs.readFileSync(run.decisionsPath, 'utf8'));
  assert.deepEqual(decisions, { run_id: 'fake-run-1',
    approved_site_ids: ['s0001', 's0003'], rejected_site_ids: ['s0002'] });
  const apply = cliLog().find(x => x.args[0] === 'apply-plan');
  assert.deepEqual(apply.args.slice(-2), ['--worktree', 'auto']);
  assert.equal(apply.hasKey, false); // local step gets no key
  assert.deepEqual(snapshot(repo), before); // worktree, original untouched
  const ev = JSON.parse(fs.readFileSync(run.evidencePath, 'utf8'));
  assert.equal(ev.applied, 2);
  assert.equal(ev.commit_created, false);
  assert.match(fs.readFileSync(path.join(ev.apply_root, 'a.py'), 'utf8'),
    /def new_name/);
  assert.match(fs.readFileSync(path.join(ev.apply_root, 'a.py'), 'utf8'),
    /return old_name\(\)/);
  assert.equal(cliLog().filter(x => x.args[0] === 'finalize-plan').length, 0);
  assert.ok(state.infos.some(m =>
    m.includes('uncommitted') && m.includes(ev.apply_root)));
});

test('commit and PR are separate approvals after apply', async () => {
  const panel = await analyzeRename();
  state.infoQueue = ['Commit', 'Not now'];
  await panel.webview.handler({ type: 'approve',
    approvedSiteIds: ['s0001', 's0002', 's0003'] });
  const order = cliLog().map(x => x.args[0]);
  assert.ok(order.indexOf('apply-plan') < order.indexOf('finalize-plan'));
  const fin = cliLog().find(x => x.args[0] === 'finalize-plan');
  assert.ok(fin.args.includes('--commit'));
  assert.equal(fin.hasKey, false);
  const ev = JSON.parse(fs.readFileSync(
    ext._test.getCurrentRun().evidencePath, 'utf8'));
  assert.equal(ev.commit_created, true);
  assert.ok(state.infos.some(m => /Push it and open the PR/.test(m)));
  assert.ok(state.infos.some(m => /stays local/.test(m)));
});

test('empty selection and blocked gates never apply', async () => {
  let panel = await analyzeRename();
  await panel.webview.handler({ type: 'approve', approvedSiteIds: [] });
  assert.equal(cliLog().filter(x => x.args[0] === 'apply-plan').length, 0);
  assert.ok(state.errors.some(m => /no sites selected/.test(m)));

  process.env.REPOPROOF_FAKE_BLOCKED = '1';
  panel = await analyzeRename();
  assert.match(panel.webview.html, /Safety checks block applying/);
  assert.match(panel.webview.html, /id="approve" disabled/);
  await panel.webview.handler({ type: 'approve', approvedSiteIds: ['s0001'] });
  assert.equal(cliLog().filter(x => x.args[0] === 'apply-plan').length, 0);
});

test('failed analysis opens no panel and never shows stale evidence', async () => {
  fs.writeFileSync(path.join(repo, 'repoproof-evidence.json'),
    JSON.stringify({ run_id: 'old-run', applied: 99,
      gates: { status: 'ready' } }));
  process.env.REPOPROOF_FAKE_FAIL = '1';
  state.inputQueue = ['old_name', 'new_name', '', '', 'pytest'];
  await ext._test.runPreset(preset('rename-contract'), {});
  assert.equal(state.panels.length, 0);
  assert.equal(ext._test.getCurrentRun(), null);
  assert.ok(state.errors.some(m => /earlier evidence is not shown/.test(m)));
  // Show-evidence / PR commands also refuse repository evidence.
  await state.commands['repoproof.showEvidence']();
  await state.commands['repoproof.createPr']();
  assert.equal(state.panels.length, 0);
});

test('a failed new run does not resurface the previous session run', async () => {
  await analyzeRename();
  assert.ok(ext._test.getCurrentRun());
  const panelsBefore = state.panels.length;
  process.env.REPOPROOF_FAKE_FAIL = '1';
  state.inputQueue = ['old_name', 'new_name', '', '', 'pytest'];
  await ext._test.runPreset(preset('rename-contract'), {});
  assert.equal(state.panels.length, panelsBefore);
  assert.equal(ext._test.getCurrentRun(), null);
});

test('config retirement forwards old == new', async () => {
  state.inputQueue = ['LEGACY_FLAG', 'LEGACY_FLAG',
    'retire it, surviving behavior is on', 'pytest'];
  await ext._test.runPreset(preset('config-cleanup'), {});
  const migrate = cliLog().find(x => x.args[0] === 'migrate');
  const i = migrate.args.indexOf('--old');
  assert.deepEqual(migrate.args.slice(i, i + 4),
    ['--old', 'LEGACY_FLAG', '--new', 'LEGACY_FLAG']);
});

test('audit presets are verify-only and offer no apply', async () => {
  const before = snapshot(repo);
  state.inputQueue = ['every raw-SQL sink', ''];
  await ext._test.runPreset(preset('security-sweep'), {});
  const migrate = cliLog().find(x => x.args[0] === 'migrate');
  assert.ok(migrate.args.includes('--verify-only'));
  assert.ok(!migrate.args.includes('--plan-only'));
  assert.deepEqual(snapshot(repo), before);
  assert.equal(state.panels[0].id, 'repoproofEvidence');
  assert.ok(!state.panels[0].webview.html.includes('Approve selected'));
});

test('Windows Python discovery probes py -3, python, python3 in order', () => {
  assert.deepEqual(ext._test.pythonCandidates('win32').map(
    c => [c.cmd, ...c.args].join(' ')), ['py -3', 'python', 'python3']);
  assert.deepEqual(ext._test.pythonCandidates('linux').map(c => c.cmd),
    ['python3', 'python']);
  const probed = [];
  const found = ext._test.discoverPython('win32', c => {
    probed.push(c.cmd); return c.cmd === 'python';
  });
  assert.deepEqual(probed, ['py', 'python']);
  assert.equal(found.cmd, 'python');
  assert.equal(ext._test.discoverPython('win32', () => true).cmd, 'py');
  assert.equal(ext._test.discoverPython('win32', () => false).found, false);
});

test('CodeLens is Python-only (no JS/TS dead end)', () => {
  assert.deepEqual(state.codeLensSelectors,
    [{ scheme: 'file', language: 'python' }]);
});

test('proposed text refuses ambiguous or missing edits', () => {
  assert.throws(() => ext._test.buildProposedText('x = old + old\n',
    [{ id: 's1', line: 1, old_text: 'old', new_text: 'new' }]),
    /occurs 2 times/);
  assert.throws(() => ext._test.buildProposedText('x = 1\n',
    [{ id: 's1', line: 1, old_text: 'old', new_text: 'new' }]),
    /occurs 0 times/);
  assert.equal(ext._test.buildProposedText('a = old\r\nb = 2\r\n',
    [{ id: 's1', line: 1, old_text: 'old', new_text: 'new' }]),
    'a = new\r\nb = 2\r\n');
});

test('gates: audit can never apply, commit, or PR', () => {
  const g = ext.gateState({ preset_mode: 'audit', applied: 1,
    branch: 'b', commit_created: true,
    gates: { status: 'ready', reasons: [], can_apply: true,
      can_commit: true, can_pr: true } });
  assert.deepEqual([g.canApply, g.canCommit, g.canPr], [false, false, false]);
});

test('ambiguity workflow: why, suggested choices, editable prompt, retry to closure', async () => {
  process.env.REPOPROOF_FAKE_BLOCKED = '1';
  const panel = await analyzeRename();
  for (const text of ['RepoProof stopped — here is why',
      'refusing to guess', 'No repository files were changed',
      'What you can do', 'Keep old-version text as history',
      'Recovery prompt', 'd.py:9', 'Retry with this prompt',
      'use SubQ credit again', 'id="approve" disabled'])
    assert.ok(panel.webview.html.includes(text), `panel shows ${text}`);
  delete process.env.REPOPROOF_FAKE_BLOCKED;
  state.infoQueue = ['Retry analysis'];
  await panel.webview.handler({ type: 'retry', actionId: 'keep-history',
    guidance: 'Why the last run stopped:\n- d.py:9 old-version text\n' +
      'My decision: keep the old-version text as history.\n' });
  const retry = cliLog().find(x => x.args[0] === 'retry');
  assert.ok(retry, 'retry CLI called');
  assert.equal(retry.hasKey, true);
  assert.ok(retry.args.includes('--guidance-file'));
  assert.deepEqual(retry.args.slice(-2), ['--suggested', 'keep-history']);
  // Guidance travels in a storage file, never in logged arguments.
  assert.ok(!retry.args.join(' ').includes('My decision'));
  const next = state.panels[state.panels.length - 1];
  assert.match(next.webview.html, /1 unresolved → 0 \(closed\)/);
  assert.ok(state.infos.some(m => /1 unresolved → 0/.test(m)));
  const ev = JSON.parse(fs.readFileSync(
    ext._test.getCurrentRun().evidencePath, 'utf8'));
  assert.equal(ev.recovery.user_decisions.basis,
    'user-decided, not model-verified');
});

const GET_KEY = 'No API key? Go to subq.ai to get yours.';
function activateWithSecrets(secrets) {
  ext.activate({ subscriptions: [], secrets,
    globalStorageUri: { fsPath: storage } });
}

test('key entry: clickable subq.ai button, masked, validated, SecretStorage only', async () => {
  const stored = [];
  activateWithSecrets({ get: async () => null,
    store: async (k, v) => stored.push([k, v]), delete: async () => {} });
  const pending = state.commands['repoproof.setApiKey']();
  const box = state.inputBoxes[0];
  assert.equal(box.title, 'RepoProof: Set SubQ API Key');
  assert.equal(box.password, true);
  assert.equal(box.ignoreFocusOut, true);
  assert.equal(box.shown, true);
  assert.ok(box.prompt.includes(GET_KEY));
  assert.match(box.prompt, /link button at the top of this box to open subq\.ai/);
  assert.equal(box.buttons.length, 1);
  assert.equal(box.buttons[0].tooltip, GET_KEY);
  assert.equal(box.buttons[0].iconPath.id, 'link-external');
  // The link really opens subq.ai, and the box stays open for the key.
  box.handlers.button(box.buttons[0]);
  await new Promise(r => setImmediate(r));
  assert.deepEqual(state.openedExternal.map(u => u.path), ['https://subq.ai']);
  assert.equal(box.disposed, false);
  // Empty input is refused in place, not accepted or stored.
  box.handlers.accept();
  assert.equal(box.validationMessage, 'Required');
  assert.equal(box.disposed, false);
  assert.deepEqual(stored, []);
  box.value = '  dummy-key-not-real  ';
  box.handlers.change(box.value);
  assert.equal(box.validationMessage, '');
  box.handlers.accept();
  const auth = await pending;
  assert.equal(auth.source, 'VS Code SecretStorage (OS keychain)');
  assert.deepEqual(stored, [['repoproof.subqApiKey', 'dummy-key-not-real']]);
  assert.equal(box.disposed, true);
  assert.ok(![...state.output, ...state.infos, ...state.errors]
    .join('\n').includes('dummy-key-not-real'), 'key value never logged/shown');
});

test('key entry: cancelling stores nothing', async () => {
  const stored = [];
  activateWithSecrets({ get: async () => null,
    store: async (k, v) => stored.push([k, v]), delete: async () => {} });
  const pending = state.commands['repoproof.setApiKey']();
  state.inputBoxes[0].handlers.hide();
  assert.equal(await pending, null);
  assert.deepEqual(stored, []);
  assert.equal(state.inputBoxes[0].disposed, true);
});

test('no-key check and settings offer the same real subq.ai link', async () => {
  activateWithSecrets({ get: async () => null, store: async () => {},
    delete: async () => {} });
  state.infoQueue = [GET_KEY];
  await state.commands['repoproof.checkConfiguration']();
  assert.ok(state.infos.some(m => /no API key set/.test(m)));
  assert.ok(state.infoActions.some(a => a.includes(GET_KEY)));
  assert.deepEqual(state.openedExternal.map(u => u.path), ['https://subq.ai']);
  const pkg = JSON.parse(fs.readFileSync(
    path.join(__dirname, '..', 'package.json'), 'utf8'));
  const md = pkg.contributes.configuration.properties[
    'repoproof.credentialSource'].markdownDescription;
  assert.ok(md.includes(`[${GET_KEY}](https://subq.ai)`),
    'settings sentence is a markdown link');
});
