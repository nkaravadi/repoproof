// RepoProof VS Code extension — dependency-free.
// IntelliJ-style flow: select a symbol (right-click / CodeLens /
// Ctrl+Alt+M) -> "RepoProof: Migrate this…" -> describe the change in
// natural language -> pick a refactoring preset -> confirm scope ->
// analysis of the files you include via the CLI in --plan-only mode (plan and
// evidence in extension global storage, NO repository writes) ->
// review panel with per-site checkboxes and native per-file diffs ->
// only on explicit approval are selected sites applied (isolated
// worktree by default); committing and pushing/opening a PR are each
// separate explicit approvals. Audit presets are verify-only.
// One command per preset too; "Migrate with proof" is a preset picker.
// BYOK: VS Code SecretStorage (OS keychain) first, SUBQ_API_KEY env
// fallback for CI/headless. Never settings.json, args, logs or evidence.
'use strict';
const vscode = require('vscode');
const { spawn, spawnSync, execFile } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const { gateState } = require('./gates');
// Mirrors PRESETS in repoproof.py. apply = verified edits on a branch,
// tests as oracle. audit = verify-only findings, nothing auto-applied.
// Rename is best-tested; deprecation, config and security have
// task-specific worked examples with stated limits; rest experimental.
const PROVEN_PRESETS = new Set(['rename-contract']);
const WORKED_EXAMPLE_PRESETS = new Set(['deprecation-sweep', 'config-cleanup', 'security-sweep']);
const presetStatus = p => PROVEN_PRESETS.has(p.id) ? 'best-tested'
  : WORKED_EXAMPLE_PRESETS.has(p.id) ? 'worked example'
  : p.id === 'free-text' ? 'input method' : 'experimental';
const PRESETS = [
  {
    "id": "free-text",
    "title": "Describe the change (free text)…",
    "mode": "apply",
    "detail": "Say it in plain words — SubQ Snap drafts the request, you confirm it, and a second pass checks before anything is applied",
    "fields": [
      { "key": "goal", "prompt": "The change, in plain words (e.g. make fetch() take a keyword-only timeout everywhere)" },
      { "key": "target", "prompt": "Target symbol / selection (optional)", "optional": true }
    ]
  },
  {
    "id": "rename-contract",
    "title": "Rename / API contract migration",
    "mode": "apply",
    "detail": "Rename a symbol across the files you include, no alias left (best-tested; see the recorded results and limits)",
    "fields": [
      {
        "key": "old",
        "prompt": "Old symbol (e.g. deconstruct)"
      },
      {
        "key": "new",
        "prompt": "New symbol (e.g. serialize_for_migration)"
      },
      {
        "key": "scope",
        "prompt": "Scope \u2014 which hierarchy is in, which same-name APIs must NOT change (optional)",
        "optional": true
      },
      {
        "key": "contract",
        "prompt": "Contract changes beyond the name, e.g. keyword-only args (optional)",
        "optional": true
      }
    ]
  },
  {
    "id": "api-signature",
    "title": "API signature change",
    "mode": "apply",
    "detail": "Add/remove/rename parameters or change return shape; review every proposed caller edit",
    "fields": [
      {
        "key": "target",
        "prompt": "Target API / symbol"
      },
      {
        "key": "goal",
        "prompt": "New signature, in plain words (e.g. add timeout= keyword-only)"
      }
    ]
  },
  {
    "id": "deprecation-sweep",
    "title": "Deprecation / version-upgrade sweep",
    "mode": "apply",
    "detail": "Draft edits for uses of a removed/deprecated API, including branches tests do not run (worked example)",
    "fields": [
      {
        "key": "goal",
        "prompt": "Upgrade, e.g. Django 4.2 to 5.1: QuerySet.extra() removed, use RawSQL"
      },
      {
        "key": "target",
        "prompt": "Deprecated API name (optional, sharpens baseline)",
        "optional": true
      }
    ]
  },
  {
    "id": "security-sweep",
    "title": "Security sweep (audit)",
    "mode": "audit",
    "detail": "Read-only report on a dangerous pattern and its wrappers \u2014 findings only (worked example)",
    "fields": [
      {
        "key": "goal",
        "prompt": "Dangerous pattern, e.g. every raw-SQL sink / pickle.loads / shell=True"
      },
      {
        "key": "target",
        "prompt": "Sink name (optional)",
        "optional": true
      }
    ]
  },
  {
    "id": "library-swap",
    "title": "Library swap",
    "mode": "apply",
    "detail": "Replace one library with another: imports, calls, config, mocks",
    "fields": [
      {
        "key": "old",
        "prompt": "Old library / module (e.g. requests)"
      },
      {
        "key": "new",
        "prompt": "New library / module (e.g. httpx)"
      },
      {
        "key": "goal",
        "prompt": "API mapping notes (optional)",
        "optional": true
      }
    ]
  },
  {
    "id": "dead-code-flag-cleanup",
    "title": "Dead-code / feature-flag cleanup (audit)",
    "mode": "audit",
    "detail": "Read-only report of possible dead code and references that may keep it alive",
    "fields": [
      {
        "key": "target",
        "prompt": "Symbol or flag to certify dead"
      },
      {
        "key": "goal",
        "prompt": "Context (optional)",
        "optional": true
      }
    ]
  },
  {
    "id": "config-cleanup",
    "title": "Config / feature-flag cleanup",
    "mode": "apply",
    "detail": "Retire or rename a config key across the files you include: branches, defaults, string lookups (worked example)",
    "fields": [
      {
        "key": "old",
        "prompt": "Old config key / flag"
      },
      {
        "key": "new",
        "prompt": "New key \u2014 or repeat the old key and describe retirement in the goal"
      },
      {
        "key": "goal",
        "prompt": "Surviving behavior (optional)",
        "optional": true
      }
    ]
  },
  {
    "id": "sync-async-audit",
    "title": "Sync to async audit",
    "mode": "audit",
    "detail": "Read-only map of blocking calls and the callers that would have to change",
    "fields": [
      {
        "key": "target",
        "prompt": "Function/module to make async (optional)",
        "optional": true
      },
      {
        "key": "goal",
        "prompt": "What should become async, in plain words"
      }
    ]
  },
  {
    "id": "type-strictness-audit",
    "title": "Type-strictness audit",
    "mode": "audit",
    "detail": "Read-only report of untyped definitions and Any/ignore escapes in the files you include",
    "fields": [
      {
        "key": "goal",
        "prompt": "Strictness goal, e.g. eliminate Any in the billing module"
      },
      {
        "key": "target",
        "prompt": "Target module/API (optional)",
        "optional": true
      }
    ]
  },
  {
    "id": "license-sweep",
    "title": "License / compliance sweep (audit)",
    "mode": "audit",
    "detail": "Vendored snippets, attribution headers, license references \u2014 cited inventory",
    "fields": [
      {
        "key": "goal",
        "prompt": "License/header/dependency to find"
      },
      {
        "key": "target",
        "prompt": "Target name (optional)",
        "optional": true
      }
    ]
  },
  {
    "id": "module-move",
    "title": "Module move / package restructure",
    "mode": "apply",
    "detail": "Draft import, dotted-string, and mock patch edits for the new path",
    "fields": [
      {
        "key": "old",
        "prompt": "Old module path (e.g. app.utils.helpers)"
      },
      {
        "key": "new",
        "prompt": "New module path (e.g. app.core.helpers)"
      }
    ]
  }
];
const presetById = id => PRESETS.find(p => p.id === id);
let channel = null;
function out() {
  if (!channel) channel = vscode.window.createOutputChannel('RepoProof');
  return channel;
}
function workspaceRoot() {
  const folders = vscode.workspace.workspaceFolders;
  return folders && folders.length ? folders[0].uri.fsPath : null;
}
// --- Python discovery -------------------------------------------------
// A configured repoproof.pythonPath is always honored as-is. Otherwise
// probe, in order: on Windows the py launcher (-3), then python, then
// python3 (python3 is often only a Microsoft Store stub there); on
// POSIX python3, then python. A candidate counts only if `--version`
// exits 0 and reports Python 3.
function pythonCandidates(platform) {
  return platform === 'win32'
    ? [{ cmd: 'py', args: ['-3'] }, { cmd: 'python', args: [] },
       { cmd: 'python3', args: [] }]
    : [{ cmd: 'python3', args: [] }, { cmd: 'python', args: [] }];
}
function probePython(candidate) {
  try {
    const r = spawnSync(candidate.cmd, candidate.args.concat(['--version']),
      { encoding: 'utf8', timeout: 5000, windowsHide: true });
    return r.status === 0 && /Python 3\./.test(`${r.stdout || ''}${r.stderr || ''}`);
  } catch (e) { return false; }
}
function discoverPython(platform, probe) {
  const candidates = pythonCandidates(platform || process.platform);
  const check = probe || probePython;
  for (const c of candidates) if (check(c)) return { ...c, found: true };
  // Nothing probed clean: return the first candidate so the launch
  // error names a real command, and say so in Check Configuration.
  return { ...candidates[0], found: false };
}
let pythonCache = null;
function resolvePython(cfg) {
  const configured = (cfg.get('pythonPath') || '').trim();
  if (configured) return { cmd: configured, args: [], found: true, configured: true };
  if (!pythonCache) pythonCache = discoverPython();
  return pythonCache;
}
function cliInvocation(root) {
  const cfg = vscode.workspace.getConfiguration('repoproof');
  const configured = (cfg.get('cliPath') || '').trim();
  if (configured && !configured.endsWith('.py'))
    return { cmd: configured, prefix: [] };
  const python = resolvePython(cfg);
  if (configured) return { cmd: python.cmd, prefix: python.args.concat([configured]), python };
  // Default to the engine bundled in this extension. Deliberately do
  // NOT auto-execute a repoproof.py found in the opened workspace:
  // opening a repo must never choose which code RepoProof runs.
  const bundled = path.join(__dirname, 'engine', 'repoproof.py');
  if (fs.existsSync(bundled))
    return { cmd: python.cmd, prefix: python.args.concat([bundled]), python };
  return { cmd: 'repoproof', prefix: [] };
}

// --- Run storage ------------------------------------------------------
// Every run gets a fresh directory under extension global storage —
// never the repository. Only the current session's run is ever shown,
// so a failed run cannot surface stale evidence from an earlier one.
let globalStoragePath = null;
let currentRun = null; // {dir, root, planPath, evidencePath, prBodyPath, runId}
function newRunDir(root) {
  if (!globalStoragePath) return null;
  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  const dir = path.join(globalStoragePath, 'runs',
    `${stamp}-${crypto.randomBytes(4).toString('hex')}`);
  fs.mkdirSync(dir, { recursive: true });
  return { dir, root, runId: null,
    planPath: path.join(dir, 'plan.json'),
    decisionsPath: path.join(dir, 'decisions.json'),
    evidencePath: path.join(dir, 'evidence.json'),
    prBodyPath: path.join(dir, 'pr-body.md') };
}
function readJson(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); }
  catch (e) { return null; }
}

function corpusArgs(cfg) {
  const args = [];
  for (const pattern of cfg.get('include') || []) args.push('--include', pattern);
  for (const pattern of cfg.get('exclude') || []) args.push('--exclude', pattern);
  if (cfg.get('maxCorpusTokens')) args.push('--max-corpus-tokens', String(cfg.get('maxCorpusTokens')));
  if (cfg.get('executionMode')) args.push('--execution-mode', cfg.get('executionMode'));
  return args;
}
function runPreflight(root, target) {
  // Local only: no key, no network, no source leaves the machine.
  // `target` ({preset, old, target}) makes the A-E plan target-aware;
  // without it this is a corpus-size check only and is labeled as such.
  return new Promise(resolve => {
    const cfg = vscode.workspace.getConfiguration('repoproof');
    const { cmd, prefix } = cliInvocation(root);
    const args = prefix.concat(['preflight', '--repo', root, '--json'], corpusArgs(cfg));
    if (target && target.preset) args.push('--preset', target.preset);
    if (target && target.old) args.push('--old', target.old);
    if (target && target.target) args.push('--target', target.target);
    execFile(cmd, args, { cwd: root, env: { ...process.env, SUBQ_API_KEY: '' }, timeout: 120000, maxBuffer: 4 * 1024 * 1024 },
      (err, stdout, stderr) => {
        try { resolve(JSON.parse(stdout.slice(stdout.indexOf('{')))); }
        catch (e) { resolve({ error: (stderr || (err && err.message) || 'preflight failed').trim() }); }
      });
  });
}
async function showPreflight(root, report, target) {
  const log = out(); log.show(true);
  if (!report || report.error) {
    log.appendLine(`RepoProof preflight could not run: ${report && report.error}`);
    vscode.window.showErrorMessage('RepoProof: the local size check could not run. Check Python 3 (repoproof.pythonPath) and the RepoProof output channel.');
    return false;
  }
  const n = x => Number(x).toLocaleString('en-US');
  log.appendLine(`Size check (local, no key, nothing sent): ${n(report.file_count)} files, ${n(report.total_lines)} lines, ~${n(report.estimated_tokens)} estimated tokens; size limit ${n(report.max_corpus_tokens)} of Savant's ${n(report.savant_context_tokens)}-token context.`);
  log.appendLine(report.message);
  log.appendLine(`Excluded ${n(report.excluded_file_count)} files: ${JSON.stringify(report.exclusion_counts)}`);
  if ((report.largest_top_level || []).length)
    log.appendLine('Largest top-level areas: ' + report.largest_top_level.map(d => `${d.path} ~${n(d.estimated_tokens)}`).join(', '));
  const ex = report.execution || {};
  log.appendLine(`Execution mode ${report.mode} (${report.mode_name}): ${report.why}`);
  if ((ex.shards || []).length) log.appendLine(`Parts ${ex.shards.length}; Savant read ${(ex.savant_files || []).length} files; only scanned ${(ex.tripwire_only_files || []).length}; estimate ${JSON.stringify(ex.estimate || {})}`);
  if (ex.claim) log.appendLine(ex.claim);
  // Honesty about what this preflight is and is not.
  log.appendLine(target && target.preset
    ? `Size check for job ${target.preset}${target.old || target.target ? ` (${target.old || target.target})` : ''}: the mode above is planned for this change, and the plan records what actually ran.`
    : 'General size check only — no job or target yet, so the plan above may change. A check for your exact change runs before any analysis.');
  log.appendLine('Token and cost figures here are local estimates. Checking and recovery rounds can increase the actual cost; the record shows what ran.');
  if (!report.executable) {
    log.appendLine('How to narrow:\n  ' + (report.how_to_narrow || []).join('\n  '));
    vscode.window.showErrorMessage(`RepoProof stopped: ${report.why}. Nothing was truncated and no model call was made. See the RepoProof output channel.`);
    return false;
  }
  return true;
}
async function preflightCommand() {
  const root = workspaceRoot();
  if (!root) { vscode.window.showErrorMessage('RepoProof: open a folder (your git repo) first.'); return; }
  const report = await runPreflight(root);
  if (await showPreflight(root, report))
    vscode.window.showInformationMessage(
      `RepoProof size check: mode ${report.mode} (${report.mode_name}) — ${Number(report.file_count).toLocaleString('en-US')} files, ~${Number(report.estimated_tokens).toLocaleString('en-US')} estimated tokens, ${((report.execution || {}).shards || []).length} part(s). The record shows which files Savant read, which were only scanned, and which were excluded.`);
}

const SECRET_KEY = 'repoproof.subqApiKey';
let secretStorage = null;
async function resolveApiKey() {
  // Precedence: SecretStorage, then environment. Source may be shown;
  // the value must not be logged, displayed, or put in arguments.
  const pref = vscode.workspace.getConfiguration('repoproof')
    .get('credentialSource') || 'auto';
  if (pref !== 'environment' && secretStorage) {
    const key = await secretStorage.get(SECRET_KEY);
    if (key) return { key, source: 'VS Code SecretStorage (OS keychain)' };
  }
  if (pref !== 'secretStorage' && process.env.SUBQ_API_KEY)
    return { key: process.env.SUBQ_API_KEY, source: 'SUBQ_API_KEY environment' };
  return null;
}
const GET_API_KEY_LABEL = 'No API key? Go to subq.ai to get yours.';
function openSubq() {
  return vscode.env.openExternal(vscode.Uri.parse('https://subq.ai'));
}
function promptForApiKey() {
  // An InputBox prompt is plain text, so the link is a real title-bar
  // button. Opening it leaves this box open (ignoreFocusOut), ready for
  // the key once the user comes back.
  return new Promise(resolve => {
    const box = vscode.window.createInputBox();
    const getKeyButton = {
      iconPath: new vscode.ThemeIcon('link-external'),
      tooltip: GET_API_KEY_LABEL };
    let settled = false;
    const finish = value => {
      if (settled) return;
      settled = true;
      box.dispose();
      resolve(value);
    };
    box.title = 'RepoProof: Set SubQ API Key';
    box.password = true;
    box.ignoreFocusOut = true;
    box.prompt = 'Your own SubQ key — stored in VS Code SecretStorage ' +
      `(OS keychain), never settings.json. ${GET_API_KEY_LABEL} ` +
      'Click the link button at the top of this box to open subq.ai.';
    box.buttons = [getKeyButton];
    box.onDidTriggerButton(button => {
      if (button === getKeyButton) void openSubq();
    });
    box.onDidChangeValue(value => {
      box.validationMessage = value && value.trim() ? '' : 'Required';
    });
    box.onDidAccept(() => {
      if (!box.value || !box.value.trim()) {
        box.validationMessage = 'Required';
        return;
      }
      finish(box.value);
    });
    box.onDidHide(() => finish(null));
    box.show();
  });
}
async function setApiKeyCommand() {
  if (!secretStorage) { vscode.window.showErrorMessage('RepoProof: VS Code key storage is unavailable.'); return null; }
  const key = await promptForApiKey();
  if (!key) return null;
  await secretStorage.store(SECRET_KEY, key.trim());
  vscode.window.showInformationMessage('RepoProof: SubQ API key saved in SecretStorage.');
  return { key: key.trim(), source: 'VS Code SecretStorage (OS keychain)' };
}
async function clearApiKeyCommand() {
  if (secretStorage) await secretStorage.delete(SECRET_KEY);
  vscode.window.showInformationMessage('RepoProof: SecretStorage API key cleared. SUBQ_API_KEY environment fallback, if any, is unchanged.');
}
async function ensureApiKey() {
  return (await resolveApiKey()) || setApiKeyCommand();  // first-run prompt
}
async function checkConfigurationCommand() {
  const auth = await resolveApiKey();
  const cfg = vscode.workspace.getConfiguration('repoproof');
  const root = workspaceRoot();
  const cli = cliInvocation(root);
  const log = out(); log.show(true);
  log.appendLine(`RepoProof configuration: API key ${auth ? `present (${auth.source})` : 'not set'}; ` +
    `engine ${cli.cmd} ${(cli.prefix || []).join(' ')}${cli.python && !cli.python.found ? ' (WARNING: no Python 3 probed clean; set repoproof.pythonPath)' : ''}; executionMode=${cfg.get('executionMode') || 'auto'}; ` +
    `maxCorpusTokens=${cfg.get('maxCorpusTokens')}; critiqueRounds=${cfg.get('critiqueRounds')}. ` +
    'Precedence: SecretStorage, then SUBQ_API_KEY environment. Key value is never shown.');
  if (auth) {
    vscode.window.showInformationMessage(
      `RepoProof: API key present (${auth.source}).`);
    return;
  }
  const action = await vscode.window.showInformationMessage(
    'RepoProof: no API key set.', GET_API_KEY_LABEL, 'Set SubQ API Key');
  if (action === GET_API_KEY_LABEL) await openSubq();
  else if (action === 'Set SubQ API Key') await setApiKeyCommand();
}
function childEnv(auth) {
  // Only a live model-calling child receives the key, only in its
  // environment. Local steps (preflight, apply-plan, finalize-plan)
  // get no key at all, including one inherited from this process.
  const env = { ...process.env };
  delete env.SUBQ_API_KEY;
  if (auth) env.SUBQ_API_KEY = auth.key;
  return env;
}
async function ask(title, prompt, value, optional) {
  const v = await vscode.window.showInputBox({
    title, prompt, value: value || '', ignoreFocusOut: true,
    validateInput: x => (optional || (x && x.trim()) ? null : 'Required') });
  return v === undefined ? undefined : v.trim();
}
function summarize(ev) {
  const parts = [];
  if (ev.verified_sites != null)
    parts.push(`${ev.verified_sites}/${ev.sites_found == null ? '?' : ev.sites_found} sites verified`);
  if (ev.baseline) parts.push(`grep baseline ${ev.baseline.naive_call_grep_lines}`);
  if (ev.hidden_from_grep != null) parts.push(`${ev.hidden_from_grep} hidden from grep`);
  parts.push(`${ev.applied || 0} applied`);
  if (ev.excluded && ev.excluded.length)
    parts.push(`${ev.excluded.length} excluded (seen, left alone)`);
  if (ev.rejected && ev.rejected.length)
    parts.push(`${ev.rejected.length} rejected (unverified, not applied)`);
  if (ev.tests) parts.push(ev.tests.exit_code === 0
    ? 'tests green ✓' : 'tests failed');
  if (ev.cost && ev.cost.estimated_cost_usd != null)
    parts.push(`~$${Number(ev.cost.estimated_cost_usd).toFixed(2)} BYOK`);
  return parts.join(' · ');
}
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function gitText(root, args) {
  return new Promise(resolve => {
    execFile('git', ['-C', root].concat(args), { maxBuffer: 4 * 1024 * 1024 },
      (err, stdout) => resolve(err ? '' : stdout));
  });
}
async function pushAndOpenPr(root, ev) {
  const gates = gateState(ev);
  if (!gates.canPr) {
    vscode.window.showErrorMessage(
      `RepoProof: PR blocked (${gates.status}) — ${gates.reasons.join('; ') || 'the safety checks did not pass'}`);
    return;
  }
  if (!ev.branch) { vscode.window.showErrorMessage('RepoProof: this run has no branch to push.'); return; }
  const log = out(); log.show(true);
  log.appendLine(`$ git push -u origin ${ev.branch}`);
  const res = await new Promise(resolve => {
    execFile('git', ['-C', root, 'push', '-u', 'origin', ev.branch],
      (err, stdout, stderr) => resolve({ err, text: stdout + stderr }));
  });
  log.append(res.text);
  if (res.err) { vscode.window.showErrorMessage('RepoProof: git push failed — see output channel.'); return; }
  const remote = (await gitText(root, ['remote', 'get-url', 'origin'])).trim();
  const m = remote.match(/github\.com[:/]([^/]+\/[^/.]+)/);
  if (!m) {
    vscode.window.showInformationMessage(
      `RepoProof: branch ${ev.branch} pushed. Open a PR against ${ev.base || 'main'} on your host.`);
    return;
  }
  const url = `https://github.com/${m[1]}/compare/${encodeURIComponent(ev.base || 'main')}...${encodeURIComponent(ev.branch)}?expand=1`;
  await vscode.env.openExternal(vscode.Uri.parse(url));
}
// --- Ambiguity as a workflow -------------------------------------------
// A stopped run is not a dead end and not a stack trace: the receipt
// carries a plain why, what it means, concrete next actions with
// suggested decisions, and a recovery prompt RepoProof wrote from the
// exact unresolved places. The user edits it here; retry is a fresh
// no-write analysis with every check again.
function failureHtml(f) {
  if (!f) return '';
  const actions = (f.next_actions || []).map(a =>
    `<li><button class="rp-action" data-id="${esc(a.id)}">${esc(a.label)}</button> ${esc(a.detail)}</li>`).join('');
  const places = (f.unresolved || []).map(x =>
    `<li>${x.where ? `<code>${esc(x.where)}</code> — ` : ''}${esc(x.detail)}</li>`).join('');
  return `<section style="border:1px solid var(--vscode-panel-border);padding:12px 16px;margin:12px 0">
<h3>${esc(f.title || 'RepoProof stopped — here is why')}</h3>
<ul>${(f.why || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul>
<p>${esc(f.what_it_means || f.writes || '')}</p>
${places ? `<p><b>Places that still need a decision:</b></p><ul>${places}</ul>` : ''}
${(f.missed_patterns || []).length ? `<p><b>Kinds of places that may be missed:</b> ${f.missed_patterns.map(esc).join('; ')}</p>` : ''}
<p><b>What you can do:</b></p><ul>${actions}</ul>
<p><b>Recovery prompt</b> — written for you from this run. Edit anything, add the rule only you know:</p>
<textarea id="rp-guidance" rows="16" style="width:100%;box-sizing:border-box;font-family:var(--vscode-editor-font-family)">${esc(f.recovery_prompt || '')}</textarea>
<p>${esc((f.retry || {}).note || '')}</p>
<p><button id="rp-retry" ${f.retryable ? '' : 'disabled'}>Retry with this prompt</button></p>
</section>`;
}
function failureScript(f) {
  if (!f) return '';
  const actions = JSON.stringify(f.next_actions || []).replace(/</g, '\\u003c');
  return `
const rpActions = ${actions};
let rpAction = null;
document.querySelectorAll('button.rp-action').forEach(b => b.addEventListener('click', () => {
  rpAction = b.dataset.id;
  const a = rpActions.find(x => x.id === rpAction) || {};
  const box = document.getElementById('rp-guidance');
  if (a.decision && box && !box.value.includes(a.decision))
    box.value = box.value.replace(/\\s+$/, '') + '\\n\\n' + a.decision + '\\n';
  if (box) box.focus();
}));
const rpRetry = document.getElementById('rp-retry');
if (rpRetry) rpRetry.addEventListener('click', () =>
  api.postMessage({ type: 'retry',
    guidance: document.getElementById('rp-guidance').value,
    actionId: rpAction }));`;
}
function closureHtml(ev) {
  const c = (ev || {}).recovery_closure;
  if (!c) return '';
  return `<p><b>Recovery:</b> ${esc(c.previous_unresolved)} unresolved → ${esc(c.current_unresolved)} (${esc(c.status)}). ${esc(c.note || '')}</p>`;
}
async function retryRun(root, run, ev, msg) {
  const f = (ev || {}).failure;
  if (!f || !f.retryable) {
    vscode.window.showErrorMessage('RepoProof: this run cannot be retried from its record.');
    return null;
  }
  const choice = await vscode.window.showInformationMessage(
    'RepoProof: explicit decisions on the listed places resume the saved run with no model call when files are unchanged; free-text guidance runs a fresh analysis. Nothing is applied by the retry itself.',
    'Retry analysis', 'Cancel');
  if (choice !== 'Retry analysis') return null;
  const auth = await ensureApiKey();
  if (!auth) return null;
  const next = newRunDir(root);
  if (!next) {
    vscode.window.showErrorMessage('RepoProof: VS Code storage for RepoProof is unavailable.');
    return null;
  }
  // Guidance travels in a file in extension storage, never in logged
  // arguments; the original run directory and receipt stay untouched.
  const guidancePath = path.join(next.dir, 'recovery-prompt.md');
  fs.writeFileSync(guidancePath, String(msg.guidance || f.recovery_prompt || ''));
  const audit = ev.preset_mode === 'audit';
  const args = ['retry', '--from-evidence', run.evidencePath,
    '--guidance-file', guidancePath,
    '--evidence', next.evidencePath, '--pr-body', next.prBodyPath];
  if (!audit) args.push('--plan', next.planPath);
  if (msg.actionId) args.push('--suggested', String(msg.actionId));
  const code = await runCli(root, args, { auth, title: 'RepoProof: retry with recovery prompt' });
  const ev2 = readJson(next.evidencePath);
  if (!ev2) {
    vscode.window.showErrorMessage(
      'RepoProof: the retry did not finish and produced no record. The original run is kept — see the output channel.');
    return null;
  }
  next.runId = ev2.run_id || null;
  currentRun = next;
  const plan = audit ? null : readJson(next.planPath);
  if (plan && plan.schema === 'repoproof.plan/1' && plan.run_id) {
    showReviewPanel(root, next, plan);
  } else {
    await showEvidencePanel(root, next);
  }
  const c = ev2.recovery_closure;
  if (c) vscode.window.showInformationMessage(
    `RepoProof recovery: ${c.previous_unresolved} unresolved → ${c.current_unresolved} (${c.status}).`);
  return next;
}
async function showEvidencePanel(root, run) {
  // Only the current session's run, from extension storage. Evidence
  // found in the repository is never shown: it may be stale.
  run = run || currentRun;
  if (!run || !fs.existsSync(run.evidencePath)) {
    vscode.window.showWarningMessage(
      'RepoProof: no run in this session yet. Run a RepoProof job first.');
    return null;
  }
  const ev = readJson(run.evidencePath);
  if (!ev) { vscode.window.showErrorMessage('RepoProof: the record of this run could not be read.'); return null; }
  if (run.runId && ev.run_id && ev.run_id !== run.runId) {
    vscode.window.showErrorMessage(
      `RepoProof: that record belongs to a different run, so it will not be shown.`);
    return null;
  }
  const gates = gateState(ev);
  // Uncommitted apply: diff the worktree itself. Committed: base...branch.
  let diff = '', patch = '';
  if (ev.applied && ev.apply_root && !ev.commit_created) {
    diff = await gitText(ev.apply_root, ['diff', '--stat']);
    patch = (await gitText(ev.apply_root, ['diff'])).slice(0, 60000);
  } else if (ev.base && ev.branch && ev.applied) {
    diff = await gitText(root, ['diff', `${ev.base}...${ev.branch}`, '--stat']);
    patch = (await gitText(root, ['diff', `${ev.base}...${ev.branch}`])).slice(0, 60000);
  }
  const panel = vscode.window.createWebviewPanel(
    'repoproofEvidence', 'RepoProof evidence', vscode.ViewColumn.Beside,
    { enableScripts: true });
  const rows = (ev.sites || []).slice(0, 300).map(s =>
    `<tr><td>${esc(s.file)}:${esc(s.line)}</td><td>${esc(s.kind)}</td>` +
    `<td><code>${esc(s.old_text)}</code> → <code>${esc(s.new_text)}</code></td></tr>`).join('');
  const excluded = (ev.excluded || []).map(x =>
    `<li><code>${esc(Array.isArray(x) ? x.join(' · ') : JSON.stringify(x))}</code></li>`).join('');
  panel.webview.html = `<!DOCTYPE html><html><body style="font-family:var(--vscode-font-family);padding:16px">
<h2>RepoProof evidence${ev.preset ? ` — ${esc(ev.preset)} (${esc(ev.preset_mode || 'apply')})` : ''}</h2>
${ev.run_id ? `<p><b>Run:</b> <code>${esc(ev.run_id)}</code>${ev.created_at ? ` · ${esc(ev.created_at)}` : ''}</p>` : ''}
${ev.apply_root ? `<p><b>Applied in:</b> <code>${esc(ev.apply_root)}</code> · ${ev.commit_created ? `committed${ev.commit || ev.commit_sha ? ` <code>${esc(ev.commit || ev.commit_sha)}</code>` : ''}` : 'not committed'}</p>` : ''}
<p><b>Goal:</b> ${esc(ev.goal || '')}</p><p>${esc(summarize(ev))}</p>
<p><b>Safety checks: ${esc(gates.status.toUpperCase())}</b>${gates.reasons.length ? ` — ${esc(gates.reasons.join('; '))}` : ' — all required checks passed'}</p>
${closureHtml(ev)}${failureHtml(ev.failure)}
${ev.corpus ? `<p><b>Files included:</b> ${esc(ev.corpus.scope)} · ${esc(ev.corpus.file_count)} files · ${esc(ev.corpus.total_lines)} lines · ~${esc(ev.corpus.estimated_tokens)} estimated tokens · sha256 <code>${esc(ev.corpus.sha256)}</code></p>` : ''}
${(ev.validation || []).length ? `<p><b>Validation:</b> ${ev.validation.map(x => `${esc(x.name)} ${x.exit_code === 0 ? 'passed' : 'failed'}`).join(' · ')}</p>` : '<p><b>Validation:</b> not run</p>'}
${ev.intent ? `<p><b>Intent:</b> ${esc(ev.intent.method)} → ${esc(ev.intent.preset)} (${esc(Math.round((ev.intent.confidence||0)*100))}%), scope confirmed before the pass</p>` : ''}
${ev.critique && ev.critique.rounds && ev.critique.rounds.length ? `<p><b>Second pass:</b> ${ev.critique.rounds.length} round(s) by the same model, result <b>${esc(ev.critique.verdict)}</b>, ${(ev.critique.unresolved||[]).length} unresolved</p><ul>${ev.critique.rounds.map(r=>`<li>Round ${r.round}: ${esc(r.verdict)} — ${r.issues.length} issue(s) ${esc(r.summary||'')}</li>`).join('')}</ul>` : ''}
<p>Branch <code>${esc(ev.branch || '')}</code>${ev.base ? ` vs <code>${esc(ev.base)}</code>` : ''}
 · Tests: ${ev.tests ? `<code>${esc(ev.tests.command)}</code> → ${ev.tests.exit_code === 0 ? 'passed' : 'failed'}` : 'not run'}</p>
<p><button ${gates.canPr ? '' : 'disabled'} onclick="send('pr')">Push branch &amp; open PR page</button>
<button onclick="send('body')">Open PR description</button>
<button onclick="send('json')">Open evidence JSON</button></p>
${diff ? `<h3>Diff stat</h3><pre>${esc(diff)}</pre>` : ''}
${patch ? `<details><summary>Diff preview (truncated)</summary><pre>${esc(patch)}</pre></details>` : ''}
<h3>Verified sites (${(ev.sites || []).length}${(ev.sites || []).length > 300 ? ', first 300 shown' : ''})</h3>
<table border="1" cellspacing="0" cellpadding="4"><tr><th>Site</th><th>Kind</th><th>Edit</th></tr>${rows}</table>
${excluded ? `<h3>Excluded — left unchanged</h3><ul>${excluded}</ul>` : ''}
${(ev.rejected || []).length ? `<h3>Rejected (unverified citation, never applied): ${ev.rejected.length}</h3>` : ''}
${(ev.caveats || []).length ? `<h3>Notes</h3><ul>${ev.caveats.map(c => `<li>${esc(c)}</li>`).join('')}</ul>` : ''}
<hr><p>Built with <a href="https://subq.ai">SubQ Savant + Snap</a> for <a href="https://subq.ai/contextmax">Contextmaxxing</a>. Independent project; no endorsement implied.</p>
<script>const api=acquireVsCodeApi();function send(m){api.postMessage(m)}${failureScript(ev.failure)}</script>
</body></html>`;
  panel.webview.onDidReceiveMessage(async msg => {
    if (msg === 'body' || msg === 'json') {
      const target = msg === 'body' ? run.prBodyPath : run.evidencePath;
      if (fs.existsSync(target)) {
        const doc = await vscode.workspace.openTextDocument(target);
        await vscode.window.showTextDocument(doc, { preview: false });
      }
    } else if (msg === 'pr') await pushAndOpenPr(root, ev);
    else if (msg && msg.type === 'retry') await retryRun(root, run, ev, msg);
  });
  return panel;
}
// --- CLI runner ---------------------------------------------------------
function runCli(root, argv, options) {
  options = options || {};
  const { cmd, prefix } = cliInvocation(root);
  const args = prefix.concat(argv);
  const log = out(); log.show(true);
  log.appendLine(`$ ${cmd} ${args.join(' ')}`); // args never contain the key
  return vscode.window.withProgress(
    { location: vscode.ProgressLocation.Notification,
      title: options.title || 'RepoProof', cancellable: true },
    (progress, token) => new Promise(resolve => {
      const child = spawn(cmd, args, { cwd: root, env: childEnv(options.auth || null) });
      let tail = '', settled = false;
      const done = code => { if (!settled) { settled = true; resolve(code); } };
      const onData = d => {
        const text = d.toString(); log.append(text);
        tail = (tail + text).split('\n').slice(-3).join('\n');
        progress.report({ message: tail.trim().split('\n').pop() || '' });
      };
      child.stdout.on('data', onData); child.stderr.on('data', onData);
      token.onCancellationRequested(() => { child.kill('SIGTERM'); });
      child.on('error', err => {
        log.appendLine(`\nFailed to launch CLI: ${err.message}`);
        vscode.window.showErrorMessage(
          `RepoProof: could not launch "${cmd}". Check that Python 3 is available (repoproof.pythonPath; on Windows RepoProof probes py -3, python, python3), or set repoproof.cliPath to a CLI you installed yourself.`);
        done(-1);
      });
      child.on('close', code => {
        log.appendLine(`\nRepoProof CLI exited with code ${code}.`);
        done(code == null ? -1 : code);
      });
    }));
}

// --- Review before apply ------------------------------------------------
// Plan JSON is `repoproof.plan/1` (shared 2026-12-14 contract): sites
// are verified single-line edits {id, file, line, kind, old_text,
// new_text}; excluded/uncertain are shown but never approvable.
function repoFilePath(root, rel) {
  const parts = String(rel || '').split('/');
  if (!rel || path.isAbsolute(rel) || parts.includes('..') || parts.includes(''))
    throw new Error(`plan file escapes the repository: ${rel}`);
  return path.join(root, ...parts);
}
function buildProposedText(original, sites) {
  // Mirrors the engine's edit simulation: old_text must occur exactly
  // once on the cited line, edits on a line must not overlap. Throws
  // instead of rendering a misleading diff.
  const lines = original.match(/[^\n]*\n|[^\n]+$/g) || [];
  const spans = new Map();
  for (const site of sites) {
    const idx = site.line - 1;
    if (idx < 0 || idx >= lines.length)
      throw new Error(`site ${site.id}: line ${site.line} is outside the file`);
    const content = lines[idx].replace(/\r?\n$/, '');
    const starts = [];
    for (let at = content.indexOf(site.old_text); at >= 0;
         at = content.indexOf(site.old_text, at + 1)) starts.push(at);
    if (starts.length !== 1)
      throw new Error(`site ${site.id}: old_text occurs ${starts.length} times on cited line ${site.line}`);
    const span = { start: starts[0], stop: starts[0] + site.old_text.length, site };
    const lineSpans = spans.get(idx) || [];
    if (lineSpans.some(o => span.start < o.stop && o.start < span.stop))
      throw new Error(`site ${site.id}: overlapping edit on line ${site.line}`);
    lineSpans.push(span); spans.set(idx, lineSpans);
  }
  for (const [idx, edits] of spans) {
    const ending = (lines[idx].match(/\r?\n$/) || [''])[0];
    let content = lines[idx].replace(/\r?\n$/, '');
    for (const e of edits.slice().sort((a, b) => b.start - a.start))
      content = content.slice(0, e.start) + e.site.new_text + content.slice(e.stop);
    lines[idx] = content + ending;
  }
  return lines.join('');
}
function decisionsFor(plan, approvedSiteIds) {
  const wanted = new Set(approvedSiteIds || []);
  const sites = plan.sites || [];
  return { run_id: plan.run_id,
    approved_site_ids: sites.filter(s => wanted.has(s.id)).map(s => s.id),
    rejected_site_ids: sites.filter(s => !wanted.has(s.id)).map(s => s.id) };
}
const diffSnapshots = new Map();
const proposedProvider = {
  provideTextDocumentContent(uri) {
    const token = new URLSearchParams(uri.query || '').get('t');
    return diffSnapshots.get(token) || '';
  },
};
async function openSiteDiff(root, plan, file, approvedSiteIds) {
  const fileSites = (plan.sites || []).filter(s => s.file === file);
  const wanted = new Set(approvedSiteIds || []);
  const selected = fileSites.filter(s => wanted.has(s.id));
  const abs = repoFilePath(root, file);
  let proposed;
  try { proposed = buildProposedText(fs.readFileSync(abs, 'utf8'), selected); }
  catch (e) {
    vscode.window.showErrorMessage(
      `RepoProof: cannot show the diff for ${file} — ${e.message}. The file may have changed since analysis; re-run.`);
    return null;
  }
  const token = crypto.randomBytes(8).toString('hex');
  diffSnapshots.set(token, proposed);
  const uri = vscode.Uri.from({ scheme: 'repoproof-proposed',
    path: '/' + file.split('/').map(encodeURIComponent).join('/'),
    query: `t=${token}` });
  // Label exactly what the right side contains: the currently checked
  // sites for this file, applied in memory only.
  const title = `${file} — original ↔ proposed (${selected.length} selected of ${fileSites.length} planned site(s); nothing written)`;
  await vscode.commands.executeCommand('vscode.diff', vscode.Uri.file(abs), uri, title);
  return { uri, title, proposed };
}
function planItemText(x) {
  if (x == null) return '';
  if (typeof x !== 'object') return String(x);
  if (Array.isArray(x)) return x.join(' · ');
  const head = [x.file && `${x.file}${x.line ? `:${x.line}` : ''}`, x.kind,
    x.text || x.old_text].filter(Boolean).join(' · ');
  return [head, x.reason].filter(Boolean).join(' — ') || JSON.stringify(x);
}
function executionText(ex) {
  if (!ex) return 'not recorded';
  const bits = [`mode ${ex.mode || '?'}${ex.mode_name ? ` (${ex.mode_name})` : ''}`];
  if (ex.why) bits.push(ex.why);
  if (Array.isArray(ex.savant_files)) bits.push(`Savant read ${ex.savant_files.length} file(s)`);
  if (Array.isArray(ex.tripwire_only_files) && ex.tripwire_only_files.length)
    bits.push(`only scanned ${ex.tripwire_only_files.length} file(s) (not read for meaning)`);
  if (Array.isArray(ex.shards) && ex.shards.length) bits.push(`${ex.shards.length} part(s)`);
  if (ex.claim) bits.push(ex.claim);
  return bits.join(' · ');
}
function validationText(ev) {
  const rows = (ev.validation || []).map(x =>
    `${x.name} ${x.exit_code === 0 ? 'passed ✓' : 'failed'}`);
  return rows.length ? rows.join(' · ') : 'validation not run';
}
async function applyApproved(root, run, plan, decisions) {
  fs.writeFileSync(run.decisionsPath, JSON.stringify(decisions, null, 1));
  const code = await runCli(root, ['apply-plan',
    '--plan', run.planPath, '--decisions', run.decisionsPath,
    '--evidence', run.evidencePath, '--pr-body', run.prBodyPath,
    '--worktree', 'auto'],
    { title: 'RepoProof: applying approved sites (worktree)' });
  const ev = readJson(run.evidencePath);
  if (!ev || ev.run_id !== plan.run_id) {
    vscode.window.showErrorMessage(
      `RepoProof: applying the approved edits did not produce a record for this run. Nothing further was done — see the RepoProof output channel.`);
    return null;
  }
  const gates = ev.gates || {};
  out().appendLine(`Apply: ${ev.applied || 0} site(s) in ${ev.apply_root || '?'}; ` +
    `${validationText(ev)}; safety checks: ${gates.status || 'unknown'}${(gates.reasons || []).length ? ` — ${gates.reasons.join('; ')}` : ''}`);
  await showEvidencePanel(root, run);
  if (code !== 0)
    vscode.window.showErrorMessage(
      `RepoProof: applying the approved edits hit a problem — ${validationText(ev)}; safety checks: ${gates.status || 'unknown'}. See the record and output channel.`);
  if (!ev.applied) {
    vscode.window.showErrorMessage('RepoProof: no sites were applied. No commit will be offered.');
    return ev;
  }
  const where = ev.apply_root || root;
  // Only an explicit false blocks the prompt; finalize-plan itself is
  // the authority and refuses if its gates block committing.
  if (gates.can_commit === false) {
    vscode.window.showInformationMessage(
      `RepoProof: safety checks block committing (${(gates.reasons || []).join('; ') || gates.status}). Changes are left uncommitted in ${where}.`);
    return ev;
  }
  // Separate explicit commit approval — applying never implies it.
  const commitChoice = await vscode.window.showInformationMessage(
    `RepoProof applied ${ev.applied} approved site(s) in ${where}${ev.branch ? ` (branch ${ev.branch})` : ''}. ${validationText(ev)}. Safety checks: ${gates.status || 'unknown'}. Commit only the changed files there?`,
    { modal: true }, 'Commit', 'Keep uncommitted');
  if (commitChoice !== 'Commit') {
    vscode.window.showInformationMessage(
      `RepoProof: changes left uncommitted in ${where}${where !== root ? ' — your original checkout was not touched' : ''}.`);
    return ev;
  }
  const finCode = await runCli(root,
    ['finalize-plan', '--evidence', run.evidencePath, '--commit'],
    { title: 'RepoProof: committing approved changes' });
  const fin = readJson(run.evidencePath);
  if (finCode !== 0 || !fin || fin.run_id !== plan.run_id || !fin.commit_created) {
    vscode.window.showErrorMessage(
      `RepoProof: no commit was recorded. Changes remain in ${where} — see the output channel.`);
    return fin || ev;
  }
  await showEvidencePanel(root, run);
  // Separate explicit PR approval, through the existing gated flow.
  const finGates = gateState(fin);
  if (!finGates.canPr) {
    vscode.window.showInformationMessage(
      `RepoProof: committed in ${where}. A PR is blocked by the safety checks (${finGates.status}) — ${finGates.reasons.join('; ') || 'the safety checks did not pass'}.`);
    return fin;
  }
  const prChoice = await vscode.window.showInformationMessage(
    `RepoProof: committed branch ${fin.branch} in ${where}. Push it and open the PR page? Nothing has been pushed yet.`,
    { modal: true }, 'Push & open PR page', 'Not now');
  if (prChoice === 'Push & open PR page') await pushAndOpenPr(root, fin);
  else vscode.window.showInformationMessage(
    `RepoProof: branch ${fin.branch} stays local in ${where}; nothing pushed.`);
  return fin;
}
function showReviewPanel(root, run, plan) {
  const sites = plan.sites || [];
  const files = [...new Set(sites.map(s => s.file))];
  const gates = plan.gates || {};
  const canApply = gates.can_apply !== false && sites.length > 0;
  const cost = ((plan.evidence || {}).cost || {}).estimated_cost_usd;
  const panel = vscode.window.createWebviewPanel(
    'repoproofReview', 'RepoProof review — nothing written yet',
    vscode.ViewColumn.Beside, { enableScripts: true });
  const groups = files.map((file, gi) => {
    const rows = sites.filter(s => s.file === file).map(s =>
      `<tr><td><input type="checkbox" class="site" data-group="${gi}" data-id="${esc(s.id)}" checked></td>` +
      `<td>${esc(s.id)}</td><td>${esc(s.line)}</td><td>${esc(s.kind)}</td>` +
      `<td><code>${esc(s.old_text)}</code> → <code>${esc(s.new_text)}</code></td></tr>`).join('');
    return `<h3><label><input type="checkbox" class="file-toggle" data-group="${gi}" checked> ${esc(file)}</label> ` +
      `<button data-diff="${gi}">Open diff</button></h3>` +
      `<table border="1" cellspacing="0" cellpadding="4"><tr><th>Apply</th><th>Site</th><th>Line</th><th>Kind</th><th>Edit</th></tr>${rows}</table>`;
  }).join('');
  const list = items => (items || []).length
    ? `<ul>${items.map(x => `<li>${esc(planItemText(x))}</li>`).join('')}</ul>`
    : '<p>None.</p>';
  panel.webview.html = `<!DOCTYPE html><html><head>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
</head><body style="font-family:var(--vscode-font-family);padding:16px">
<h2>RepoProof review — ${esc(plan.preset || '')} (${esc(plan.preset_mode || 'apply')})</h2>
<p><b>No repository files have been written.</b> Analysis ran plan-only; the plan and evidence live in extension storage. Uncheck any site you do not want, open a per-file diff (right side = currently checked sites for that file, in memory), then approve — or cancel for zero writes.</p>
<p><b>Run:</b> <code>${esc(plan.run_id)}</code>${plan.created_at ? ` · ${esc(plan.created_at)}` : ''}
 · <b>Repo:</b> <code>${esc((plan.repo || {}).path || root)}</code>${(plan.repo || {}).head ? ` @ <code>${esc(plan.repo.head)}</code>` : ''}${(plan.repo || {}).base_branch ? ` (${esc(plan.repo.base_branch)})` : ''}
${plan.branch ? ` · <b>Suggested branch:</b> <code>${esc(plan.branch)}</code>` : ''}</p>
<p><b>Execution / coverage:</b> ${esc(executionText(plan.execution))}</p>
<p><b>Safety checks: ${esc(String(gates.status || 'unknown').toUpperCase())}</b>${(gates.reasons || []).length ? ` — ${esc(gates.reasons.join('; '))}` : ''} · can apply: ${gates.can_apply === false ? 'no' : 'yes'}
${cost != null ? ` · <b>Analysis cost:</b> ~$${esc(Number(cost).toFixed(2))} BYOK (already spent; apply/commit are local)` : ''}
${plan.test_cmd ? ` · <b>Tests after apply:</b> <code>${esc(plan.test_cmd)}</code>` : ' · <b>No test command</b>'}</p>
<p>${sites.length} verified site(s) in ${files.length} file(s) · ${(plan.excluded || []).length} excluded · ${(plan.uncertain || []).length} uncertain</p>
${closureHtml(plan.evidence || {})}${failureHtml(plan.failure || (plan.evidence || {}).failure)}
<p><button id="approve" ${canApply ? '' : 'disabled'}>Approve selected &amp; apply in worktree</button>
<button id="cancel">Cancel (write nothing)</button></p>
${gates.can_apply === false ? '<p><b>Safety checks block applying this plan.</b> It is shown so you can inspect it.</p>' : ''}
${groups || '<p>No verified sites to apply.</p>'}
<h3>Excluded — left unchanged (not approvable)</h3>${list(plan.excluded)}
<h3>Uncertain — edits that failed the line check or still have open questions (cannot be approved)</h3>${list(plan.uncertain)}
<p><button id="approve2" ${canApply ? '' : 'disabled'}>Approve selected &amp; apply in worktree</button>
<button id="cancel2">Cancel (write nothing)</button></p>
<hr><p>Built with <a href="https://subq.ai">SubQ Savant + Snap</a> for <a href="https://subq.ai/contextmax">Contextmaxxing</a>. Independent project; no endorsement implied.</p>
<script>
const api = acquireVsCodeApi();
const files = ${JSON.stringify(files).replace(/</g, '\\u003c')};
const selected = () => [...document.querySelectorAll('input.site:checked')].map(x => x.dataset.id);
document.querySelectorAll('input.file-toggle').forEach(t => t.addEventListener('change', () =>
  document.querySelectorAll('input.site[data-group="' + t.dataset.group + '"]')
    .forEach(x => { x.checked = t.checked; })));
document.querySelectorAll('button[data-diff]').forEach(b => b.addEventListener('click', () =>
  api.postMessage({ type: 'diff', file: files[Number(b.dataset.diff)], approvedSiteIds: selected() })));
const approve = () => api.postMessage({ type: 'approve', approvedSiteIds: selected() });
const cancel = () => api.postMessage({ type: 'cancel' });
document.getElementById('approve').addEventListener('click', approve);
document.getElementById('approve2').addEventListener('click', approve);
document.getElementById('cancel').addEventListener('click', cancel);
document.getElementById('cancel2').addEventListener('click', cancel);
${failureScript(plan.failure || (plan.evidence || {}).failure)}
</script>
</body></html>`;
  let busy = false;
  panel.webview.onDidReceiveMessage(async msg => {
    if (!msg || busy) return;
    if (msg.type === 'cancel') {
      panel.dispose();
      vscode.window.showInformationMessage(
        'RepoProof: cancelled — no repository files were written.');
    } else if (msg.type === 'retry') {
      busy = true;
      try { await retryRun(root, run, plan.evidence || {}, msg); }
      finally { busy = false; }
    } else if (msg.type === 'diff') {
      await openSiteDiff(root, plan, msg.file, msg.approvedSiteIds);
    } else if (msg.type === 'approve') {
      if ((plan.gates || {}).can_apply === false) {
        vscode.window.showErrorMessage('RepoProof: safety checks block applying this plan.');
        return;
      }
      const decisions = decisionsFor(plan, msg.approvedSiteIds);
      if (!decisions.approved_site_ids.length) {
        vscode.window.showErrorMessage(
          'RepoProof: no sites selected — check at least one site, or cancel.');
        return;
      }
      busy = true;
      try {
        const ev = await applyApproved(root, run, plan, decisions);
        if (ev && ev.applied) panel.dispose();
      } finally { busy = false; }
    }
  });
  return panel;
}

async function runPreset(preset, prefill) {
  prefill = prefill || {};
  const root = workspaceRoot();
  if (!root) { vscode.window.showErrorMessage('RepoProof: open a folder (your git repo) first.'); return; }
  // Collect preset/target first (local prompts only), so the preflight
  // that gates any model call plans the actual A-E mode for this change.
  const values = {};
  const total = preset.fields.length + (preset.mode === 'apply' ? 1 : 0);
  let step = 0;
  for (const f of preset.fields) {
    step += 1;
    const v = await ask(`RepoProof: ${preset.title} (${step}/${total})`,
      f.prompt, prefill[f.key], f.optional);
    if (v === undefined) return;
    values[f.key] = v;
  }
  if (prefill.scope && !values.scope) values.scope = prefill.scope;
  if (prefill.contract && !values.contract) values.contract = prefill.contract;
  const cfg = vscode.workspace.getConfiguration('repoproof');
  let testCmd = '';
  if (preset.mode === 'apply') {
    testCmd = await ask(`RepoProof: ${preset.title} (${total}/${total})`,
      'Test command — required for a PR unless allowUnvalidated is enabled',
      cfg.get('testCommand') || '', true);
    if (testCmd === undefined) return;
  }
  const target = { preset: preset.id, old: values.old || '',
    target: values.target || '' };
  if (!(await showPreflight(root, await runPreflight(root, target), target))) return;
  const auth = await ensureApiKey();
  if (!auth) return;
  out().appendLine(`API key source: ${auth.source} (value never logged)`);
  const run = newRunDir(root);
  currentRun = null; // a failed new run must never resurface the old one
  if (!run) {
    vscode.window.showErrorMessage(
      'RepoProof: VS Code storage for RepoProof is unavailable; refusing to write run files into your repository.');
    return;
  }
  // Apply-capable presets analyze plan-only; audits are verify-only.
  // Either way every output path is in this run's storage directory,
  // and no repository file, branch, worktree or commit is created.
  const args = ['migrate', '--repo', root, '--preset', preset.id,
    '--evidence', run.evidencePath, '--pr-body', run.prBodyPath];
  if (preset.mode === 'audit') args.push('--verify-only');
  else args.push('--plan-only', '--plan', run.planPath);
  // Forward old/new even when equal: config retirement repeats the old
  // key and describes retirement in the goal.
  if (values.old && values.new) args.push('--old', values.old, '--new', values.new);
  if (values.goal) args.push('--goal', values.goal);
  if (values.target) args.push('--target', values.target);
  if (values.scope) args.push('--scope', values.scope);
  if (values.contract) args.push('--contract', values.contract);
  args.push('--docs-history-policy', cfg.get('docsHistoryPolicy') || 'ask');
  if (testCmd) args.push('--test-cmd', testCmd);
  const staticCmd = (cfg.get('staticCommand') || '').trim();
  if (staticCmd) args.push('--static-cmd', staticCmd);
  args.push(...corpusArgs(cfg));
  if (cfg.get('allowUnvalidated')) args.push('--allow-unvalidated');
  args.push('--yes', '--critique-rounds', String(cfg.get('critiqueRounds') == null ? 5 : cfg.get('critiqueRounds')));
  // Deliberately no --create-pr and never the direct applying CLI
  // path: analysis is --plan-only (CLI --dry-run is the same alias)
  // or --verify-only for audits; approval happens in the review panel.
  out().appendLine(preset.mode === 'audit'
    ? 'Audit preset: verify-only, findings citation-verified, nothing applied, ever.'
    : 'Plan-only analysis: every edit checked against the real line, plus same-model critique; no repository writes until you approve selected sites in the review panel.');
  const code = await runCli(root, args,
    { auth, title: `RepoProof: ${preset.title}` });
  if (preset.mode === 'audit') {
    const ev = readJson(run.evidencePath);
    if (!ev) {
      vscode.window.showErrorMessage(
        `RepoProof: the audit did not finish and produced no record for this run. Earlier evidence is not shown — see the output channel.`);
      return;
    }
    run.runId = ev.run_id || null;
    currentRun = run;
    await showEvidencePanel(root, run);
    if (code !== 0) vscode.window.showErrorMessage(
      'RepoProof: the audit stopped early; this run\'s record is shown. See the output channel.');
    return;
  }
  const plan = readJson(run.planPath);
  if (!plan || plan.schema !== 'repoproof.plan/1' || !plan.run_id) {
    // This run's own receipt, when it has one, explains the stop and
    // carries the recovery prompt. Earlier runs are never substituted.
    const ev = readJson(run.evidencePath);
    if (ev && ev.failure) {
      run.runId = ev.run_id || null;
      currentRun = run;
      await showEvidencePanel(root, run);
      return;
    }
    vscode.window.showErrorMessage(
      `RepoProof: the analysis did not finish and produced no valid plan for this run. No repository files were written and earlier evidence is not shown — see the RepoProof output channel (common causes: invalid API key, dirty git tree refused before any model call, a job too large for the chosen plan).`);
    return;
  }
  if (plan.preset_mode === 'audit') {
    vscode.window.showErrorMessage(
      'RepoProof: this plan is read-only, so no edits will be offered.');
    return;
  }
  run.runId = plan.run_id;
  currentRun = run;
  showReviewPanel(root, run, plan);
  if (code !== 0) vscode.window.showErrorMessage(
    'RepoProof: the analysis stopped early; this run\'s plan is shown for review, and the safety checks decide whether applying is offered.');
}

async function classifyIntent(root, goal, target) {
  const auth = await resolveApiKey();
  return new Promise(resolve => {
    const { cmd, prefix } = cliInvocation(root);
    const args = prefix.concat(['intent', '--goal', goal, '--target', target || '']);
    execFile(cmd, args, { cwd: root, env: childEnv(auth), timeout: 60000 },
      (err, stdout) => {
        if (err) return resolve(null);
        try { resolve(JSON.parse(stdout.slice(stdout.indexOf('{')))); }
        catch (e) { resolve(null); }
      });
  });
}
async function migrateSelection(symbolArg) {
  const editor = vscode.window.activeTextEditor;
  // Python-first, honestly: the default corpus excludes JS/TS, so a
  // selection there would be a dead end. Say so before any prompt.
  if (editor && ['javascript', 'typescript', 'javascriptreact',
      'typescriptreact'].includes(editor.document.languageId)) {
    vscode.window.showErrorMessage(
      'RepoProof is Python-first: the files included by default leave out JavaScript/TypeScript, so it cannot migrate this file yet. Open a Python file, or run a job on a Python repository.');
    return;
  }
  let selected = (typeof symbolArg === 'string' ? symbolArg : '').trim();
  if (!selected && editor && !editor.selection.isEmpty)
    selected = editor.document.getText(editor.selection).trim();
  if (!selected && editor) {
    const range = editor.document.getWordRangeAtPosition(editor.selection.active);
    if (range) selected = editor.document.getText(range).trim();
  }
  const isIdent = /^[A-Za-z_][A-Za-z0-9_.]*$/.test(selected);
  const change = await ask('RepoProof: Migrate this… (1/3)',
    selected
      ? `What change for "${selected.slice(0, 60)}"? Plain words, e.g. rename to serialize_for_migration / add timeout= / certify dead`
      : 'What change? Describe it in plain words', '', false);
  if (change === undefined) return;
  const root = workspaceRoot();
  // Local corpus preflight before ANY model call, intent included.
  // It is generic (no preset yet) and labeled that way; runPreset
  // re-plans target-aware before analysis.
  if (root && !(await showPreflight(root, await runPreflight(root)))) return;
  const intent = root ? await classifyIntent(root, change, selected) : null;
  let preset = intent ? presetById(intent.preset) : null;
  if (preset) {
    const confirm = await vscode.window.showQuickPick([
      { label: `✓ ${preset.title} [${preset.mode}] — ${intent.method} intent, ${Math.round(intent.confidence * 100)}%`,
        detail: `Scope: ${intent.scope} · Contract: ${intent.contract}`, action: 'go' },
      { label: 'Pick a different refactoring type…', action: 'pick' },
      { label: 'Cancel', action: 'cancel' }],
      { title: 'RepoProof: Migrate this… (2/3) — confirm intent + spec',
        ignoreFocusOut: true });
    if (!confirm || confirm.action === 'cancel') return;
    if (confirm.action === 'pick') preset = null;
  }
  if (!preset) {
    const pick = await vscode.window.showQuickPick(
      PRESETS.map(p => ({ label: p.title, description: `${p.mode} · ${presetStatus(p)}`, detail: p.detail, preset: p })),
      { title: 'RepoProof: Migrate this… (2/3) — pick the refactoring type',
        placeHolder: 'Free text is first — or pick a preset',
        ignoreFocusOut: true });
    if (!pick) return;
    preset = pick.preset;
  }
  const scope = await ask('RepoProof: Migrate this… (3/3) — confirm scope',
    'Scope rule sent to the engine (edit or accept)',
    (intent && intent.preset === preset.id && intent.scope) ||
    `everywhere "${selected || 'the target'}" is the migrated API; same-name symbols on unrelated hierarchies must NOT change`,
    true);
  if (scope === undefined) return;
  const prefill = { goal: change, scope };
  if (intent && intent.contract) prefill.contract = intent.contract;
  if (isIdent) { prefill.old = selected; prefill.target = selected; }
  else if (selected) prefill.target = selected.slice(0, 200);
  const m = change.match(/rename(?:\s+\S+)?\s+to\s+([A-Za-z_][A-Za-z0-9_]*)/i);
  if (m) prefill.new = m[1];
  await runPreset(preset, prefill);
}
async function migratePicker() {
  const pick = await vscode.window.showQuickPick(
    PRESETS.map(p => ({ label: p.title, description: `${p.mode} · ${presetStatus(p)}`, detail: p.detail, preset: p })),
    { title: 'RepoProof: Migrate with proof — pick a refactoring preset', ignoreFocusOut: true });
  if (pick) await runPreset(pick.preset, {});
}
// Python only: the default corpus excludes JS/TS (no dead-end lens).
const DEF_RE = /^\s*(?:async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)/;
class MigrateLensProvider {
  provideCodeLenses(document) {
    if (!vscode.workspace.getConfiguration('repoproof').get('codeLens')) return [];
    const lenses = [];
    const max = Math.min(document.lineCount, 5000);
    for (let i = 0; i < max; i++) {
      const text = document.lineAt(i).text;
      const m = text.match(DEF_RE);
      if (m) lenses.push(new vscode.CodeLens(
        new vscode.Range(i, 0, i, text.length),
        { title: 'RepoProof: migrate this…',
          command: 'repoproof.migrateSelection', arguments: [m[1]] }));
    }
    return lenses;
  }
}
function activate(context) {
  secretStorage = context.secrets || null;
  globalStoragePath = context.globalStorageUri
    ? context.globalStorageUri.fsPath : null;
  context.subscriptions.push(
    vscode.workspace.registerTextDocumentContentProvider(
      'repoproof-proposed', proposedProvider),
    vscode.commands.registerCommand('repoproof.migrate', migratePicker),
    vscode.commands.registerCommand('repoproof.migrateSelection', migrateSelection),
    vscode.commands.registerCommand('repoproof.preflight', preflightCommand),
    vscode.commands.registerCommand('repoproof.setApiKey', setApiKeyCommand),
    vscode.commands.registerCommand('repoproof.clearApiKey', clearApiKeyCommand),
    vscode.commands.registerCommand('repoproof.checkConfiguration', checkConfigurationCommand),
    vscode.commands.registerCommand('repoproof.showEvidence', () => {
      const root = workspaceRoot();
      if (root) showEvidencePanel(root);
      else vscode.window.showErrorMessage('RepoProof: open a folder first.');
    }),
    vscode.commands.registerCommand('repoproof.createPr', async () => {
      const root = workspaceRoot();
      if (!root) { vscode.window.showErrorMessage('RepoProof: open a folder first.'); return; }
      // Current session run only — repository evidence may be stale.
      const ev = currentRun ? readJson(currentRun.evidencePath) : null;
      if (!ev || (currentRun.runId && ev.run_id !== currentRun.runId)) {
        vscode.window.showWarningMessage(
          'RepoProof: no committed run in this session. Run a job, review and approve first.');
        return;
      }
      await pushAndOpenPr(root, ev);
    }),
    vscode.languages.registerCodeLensProvider(
      [{ scheme: 'file', language: 'python' }],
      new MigrateLensProvider()));
  for (const preset of PRESETS) {
    context.subscriptions.push(vscode.commands.registerCommand(
      `repoproof.preset.${preset.id}`, () => runPreset(preset, {})));
  }
}
function deactivate() {}
module.exports = { activate, deactivate, PRESETS, gateState, cliInvocation, runPreflight, resolveApiKey, childEnv,
  // Test seam only; not part of the extension's public surface.
  _test: { runPreset, buildProposedText, decisionsFor, pythonCandidates,
    discoverPython, proposedProvider, showReviewPanel,
    getCurrentRun: () => currentRun,
    reset: () => { currentRun = null; pythonCache = null; diffSnapshots.clear(); } } };
