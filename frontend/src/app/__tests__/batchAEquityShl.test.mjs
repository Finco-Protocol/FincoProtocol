import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtemp, rm, symlink } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

// Batch A / PR B: Equity/SHL editor helpers (real source: financing/EquityShlEditor.tsx).
const output = await mkdtemp(join(tmpdir(), 'finco-batcha-eqshl-'));
await build({ stdin: { contents: `export { draftFromProjection, buildConfigDoc, shlDiscardSummary } from './financing/EquityShlEditor';`,
  resolveDir: new URL('..', import.meta.url).pathname, loader: 'ts' },
  bundle: true, outfile: join(output, 'eq.mjs'), format: 'esm', platform: 'node', packages: 'external', loader: { '.css': 'empty' }, jsx: 'automatic' });
await symlink(new URL('../../../node_modules', import.meta.url).pathname, join(output, 'node_modules'));
const M = await import(pathToFileURL(join(output, 'eq.mjs')));
test.after(() => rm(output, { recursive: true, force: true }));

const shl = { annual_coupon_pct: 7.25, day_count_convention: 'ACT_365_FIXED', construction_pik_enabled: true,
  construction_interest_method: 'COMPOUND_PERIODIC', repayment_method: 'BULLET', priority: 'SUBORDINATED_AFTER_SENIOR',
  timing_basis: 'ABSOLUTE_INDEX', principal_eligibility_start_period: 4, maturity_period_index: 30 };
const config = (mode, s) => ({ schema_version: 'EQUITY_SHL_CONFIG_V1', amount_unit: 'kEUR', rate_unit: 'human_percent_v1',
  sponsor_funding_mode: mode, share_capital_keur: 1200, share_premium_keur: 0, other_equity_before_shl_keur: 0,
  sponsor_funding_timing_policy: 'ALL_AT_FC', shl: s });

test('every saved SHL term round-trips through the editor draft unchanged', () => {
  const built = M.buildConfigDoc(M.draftFromProjection({ config: config('SHARE_CAPITAL_THEN_SHL', shl) }));
  assert.equal(built.ok, true);
  assert.deepEqual(built.doc, config('SHARE_CAPITAL_THEN_SHL', shl));
});

test('switching back from a saved equity-only scope never invents a 0 % coupon', () => {
  const draft = M.draftFromProjection({ config: config('EQUITY_ONLY', null) });
  assert.equal(draft.annualCouponPct, '');
  const back = M.buildConfigDoc({ ...draft, sponsorFundingMode: 'SHARE_CAPITAL_THEN_SHL' });
  assert.equal(back.ok, false);
  assert.match(back.error, /SHL Annual Coupon \(%\) is required/);
  // an explicit 0 remains valid
  assert.equal(M.buildConfigDoc({ ...draft, sponsorFundingMode: 'SHARE_CAPITAL_THEN_SHL', annualCouponPct: '0' }).ok, true);
});

test('the terms an equity-only Save would remove are listed; nothing to confirm when none are saved', () => {
  const summary = M.shlDiscardSummary({ config: config('SHARE_CAPITAL_THEN_SHL', shl) });
  assert.deepEqual(summary, ['annual coupon 7.25 %', 'day count ACT_365_FIXED', 'construction PIK on (COMPOUND_PERIODIC)',
    'repayment BULLET', 'timing ABSOLUTE_INDEX (periods 4–30)']);
  assert.equal(M.shlDiscardSummary({ config: config('EQUITY_ONLY', null) }), null);
  assert.equal(M.shlDiscardSummary(null), null);
});
