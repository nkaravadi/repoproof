// Dependency-free acceptance-gate check shared by the panels and the
// PR action. The engine's gates are authoritative; this only refuses
// to offer a step the recorded gates (or audit mode) do not allow.
'use strict';
function gateState(ev) {
  ev = ev || {};
  const gates = ev.gates || {};
  const status = gates.status || 'blocked';
  const reasons = Array.isArray(gates.reasons) ? gates.reasons.slice() : [];
  if (!ev.gates) reasons.push('evidence predates acceptance gates; rerun RepoProof');
  if (ev.preset_mode === 'audit') reasons.push('audit presets never create a PR');
  const audit = ev.preset_mode === 'audit';
  const canApply = Boolean(ev.gates && gates.can_apply && !audit);
  const canCommit = Boolean(ev.gates && gates.can_commit && !audit && ev.applied);
  const canPr = Boolean(ev.gates && gates.can_pr && !audit
    && ev.branch && ev.commit_created);
  return { status, reasons, canApply, canCommit, canPr };
}
module.exports = { gateState };
