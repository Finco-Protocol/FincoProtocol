import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtemp, rm, symlink } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

// B1: the Financing page stages every editor into the ONE pending-change store and the ONE Save All request.
// Real sources: financing/equityShlDoc.ts, editing/pendingEdits.ts, editing/saveAll.ts.
const output = await mkdtemp(join(tmpdir(), 'finco-b1-onesave-'));
await build({ stdin: { contents: `export * as D from './financing/equityShlDoc'; export * as S from './editing/pendingEdits'; export { buildSaveAllRequest } from './editing/saveAll';`,
  resolveDir: new URL('..', import.meta.url).pathname, loader: 'ts' },
  bundle: true, outfile: join(output, 'b1.mjs'), format: 'esm', platform: 'node', packages: 'external', loader: { '.css': 'empty' }, jsx: 'automatic' });
await symlink(new URL('../../../node_modules', import.meta.url).pathname, join(output, 'node_modules'));
const { D, S, buildSaveAllRequest } = await import(pathToFileURL(join(output, 'b1.mjs')));
test.after(() => rm(output, { recursive: true, force: true }));

const identity = { projectId: 'p1', workbookVersion: 'v2', contentHash: 'h1', activeScenario: null, lastRunSnapshotId: null };
const source = { projectId: 'p1', activeScenario: null, contentHash: 'h1', baseToken: 'tok-1' };
const shl = { annual_coupon_pct: 7.25, day_count_convention: 'ACT_365_FIXED', construction_pik_enabled: true,
  construction_interest_method: 'COMPOUND_PERIODIC', repayment_method: 'BULLET', priority: 'SUBORDINATED_AFTER_SENIOR',
  timing_basis: 'ABSOLUTE_INDEX', principal_eligibility_start_period: 4, maturity_period_index: 30 };
const projection = (mode, s) => ({ config: { schema_version: 'EQUITY_SHL_CONFIG_V1', amount_unit: 'kEUR', rate_unit: 'human_percent_v1',
  sponsor_funding_mode: mode, share_capital_keur: 1200, share_premium_keur: 0, other_equity_before_shl_keur: 0,
  sponsor_funding_timing_policy: 'ALL_AT_FC', shl: s } });

/** What EquityShlEditor does on every keystroke: replace the section's edit set and publish the staged document. */
function stageEquity(state, proj, draft, ctx) {
  const baseline = D.draftFromProjection(proj);
  const discard = D.shlDiscardSummary(proj);
  let s = S.pendingReducer(state, { type: 'replaceSection', section: 'equity_shl', edits: D.equityStageInputs(baseline, draft, { discard, ...ctx }) });
  s = S.pendingReducer(s, { type: 'document', section: 'equity_shl', json: D.stagedDocument(baseline, discard), source });
  return s;
}

test('#518: equity only over saved SHL terms cannot be committed by the global Save until the discard is confirmed', () => {
  const proj = projection('SHARE_CAPITAL_THEN_SHL', shl);
  const draft = { ...D.draftFromProjection(proj), sponsorFundingMode: 'EQUITY_ONLY' };
  let s = stageEquity(S.initialState(identity), proj, draft, { confirmed: false, action: 'save' });
  const confirm = Object.values(s.edits).find((e) => e.key === D.CONFIRM_KEY);
  assert.ok(confirm && confirm.error, 'the unconfirmed discard is a staged, visible problem');
  const refused = buildSaveAllRequest(s, identity, 'csrf', 'rq-b1-000001');
  assert.equal(refused.ok, false);
  // Even an edit set whose error marker was stripped (tampered / stale UI) is refused by the section builder itself.
  const stripped = Object.values(s.edits).map((e) => ({ ...e, error: undefined }));
  const section = D.buildEquityShlSection(s.documents.equity_shl, stripped);
  assert.equal(section.ok, false);
  assert.match(section.reason, /confirmation/);
  // Explicitly confirmed: one equity-only document, SHL removed, nothing defaulted.
  s = stageEquity(S.initialState(identity), proj, draft, { confirmed: true, action: 'save' });
  const ok = buildSaveAllRequest(s, identity, 'csrf', 'rq-b1-000002');
  assert.equal(ok.ok, true, ok.reason);
  assert.equal(ok.request.equity_shl.action, 'save');
  assert.equal(ok.request.equity_shl.base_token, 'tok-1');
  const doc = JSON.parse(ok.request.equity_shl.config_json);
  assert.equal(doc.sponsor_funding_mode, 'EQUITY_ONLY');
  assert.equal(doc.shl, null);
  assert.deepEqual(ok.request.cells, []);
});

test('reactivating SHL keeps the coupon blank and blocks the global Save: never a silent 0 %', () => {
  const proj = projection('EQUITY_ONLY', null);
  const draft = { ...D.draftFromProjection(proj), sponsorFundingMode: 'SHARE_CAPITAL_THEN_SHL' };
  assert.equal(draft.annualCouponPct, '');
  const s = stageEquity(S.initialState(identity), proj, draft, { confirmed: false, action: 'save' });
  const coupon = Object.values(s.edits).find((e) => e.key === 'annualCouponPct');
  assert.ok(coupon, 'a blank required coupon is staged WITH its error (missing is not zero)');
  assert.equal(coupon.canonical ?? coupon.value, '');
  assert.ok(coupon.error);
  const r = buildSaveAllRequest(s, identity, 'csrf', 'rq-b1-000003');
  assert.equal(r.ok, false);
  assert.equal(JSON.stringify(r).includes('"annual_coupon_pct":0'), false);
  // An explicit 0 is a real value and is accepted.
  const zero = stageEquity(S.initialState(identity), proj, { ...draft, annualCouponPct: '0' }, { confirmed: false, action: 'save' });
  const z = buildSaveAllRequest(zero, identity, 'csrf', 'rq-b1-000004');
  assert.equal(z.ok, true, z.reason);
  assert.equal(JSON.parse(z.request.equity_shl.config_json).shl.annual_coupon_pct, 0);
});

test('an Equity & SHL document staged against an older saved version is never sent under the new one', () => {
  const proj = projection('SHARE_CAPITAL_THEN_SHL', shl);
  const draft = { ...D.draftFromProjection(proj), shareCapitalKeur: '1500' };
  const s = stageEquity(S.initialState(identity), proj, draft, { confirmed: false, action: 'save' });
  const moved = { ...identity, contentHash: 'h2' };
  const rebased = S.pendingReducer(s, { type: 'rebase', identity: moved, baselines: {} });
  assert.equal(buildSaveAllRequest(rebased, moved, 'csrf', 'rq-b1-000005').ok, false);
});

test('Financing documents travel as document_cells with the stored text they were edited against, never as plain cells', () => {
  let s = S.initialState(identity);
  const savedBank = '{"version":1,"sizing_mode":"gearing_cap"}';
  s = S.pendingReducer(s, { type: 'stage', edit: { section: 'financing', key: 'debt.bankability.configuration', label: 'Bankability', unit: '',
    baseline: savedBank, value: '{"version":1,"sizing_mode":"flat_dscr_sculpted"}' } });
  s = S.pendingReducer(s, { type: 'stage', edit: { section: 'financing', key: 'debt.valuation.configuration', label: 'Policy', unit: '',
    baseline: '', value: '{"schema_version":"FIN_V2_3_POLICY_V1"}' } });
  s = S.pendingReducer(s, { type: 'stage', edit: { section: 'financing', key: 'debt.senior.gearing_pct', label: 'Gearing', unit: '%', baseline: '70', value: '72.5' } });
  const r = buildSaveAllRequest(s, identity, 'csrf', 'rq-b1-000006');
  assert.equal(r.ok, true, r.reason);
  assert.deepEqual(r.request.cells, [{ field_id: 'debt.senior.gearing_pct', value: '72.5' }]);
  const docs = Object.fromEntries(r.request.document_cells.map((d) => [d.field_id, d]));
  assert.equal(docs['debt.bankability.configuration'].base, savedBank);
  assert.equal(docs['debt.valuation.configuration'].base, '');
  assert.equal(r.request.equity_shl, undefined);
});

test('a policy saved elsewhere flags the staged document as a conflict and blocks the Save (never rebased silently)', () => {
  let s = S.initialState(identity);
  s = S.pendingReducer(s, { type: 'stage', edit: { section: 'financing', key: 'debt.valuation.configuration', label: 'Policy', unit: '',
    baseline: '{"a":1}', value: '{"a":2}' } });
  s = S.pendingReducer(s, { type: 'rebase', identity, baselines: { 'financing:debt.valuation.configuration': { value: '{"a":9}' } } });
  const edit = s.edits['financing:debt.valuation.configuration'];
  assert.equal(edit.conflict?.code, 'CHANGED_ELSEWHERE');
  assert.equal(edit.baseline, '{"a":1}');
  assert.equal(buildSaveAllRequest(s, identity, 'csrf', 'rq-b1-000007').ok, false);
});
