import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtemp, rm, symlink } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

// Batch A / PR A: allow-listed reason codes classify the Run refusal; the locator shape is validated before rendering.
const output = await mkdtemp(join(tmpdir(), 'finco-batcha-test-'));
await build({ stdin: { contents: `export { classifyRunFailure } from './RunFailureNotice'; export { asRunFailureLocator } from './api';`,
  resolveDir: new URL('..', import.meta.url).pathname, loader: 'ts' },
  bundle: true, outfile: join(output, 'batcha.mjs'), format: 'esm', platform: 'node', packages: 'external', loader: { '.css': 'empty' }, jsx: 'automatic' });
await symlink(new URL('../../../node_modules', import.meta.url).pathname, join(output, 'node_modules'));
const M = await import(pathToFileURL(join(output, 'batcha.mjs')));
test.after(() => rm(output, { recursive: true, force: true }));

const REAL = new Set(['#inputs', '#inputs/project', '#inputs/capex/monthly', '#inputs/technical', '#inputs/tax', '#financing', '#diagnostics', '#new-project']);

test('allow-listed reason codes classify before text matching and are never retryable', () => {
  for (const code of ['CAPEX_LINE_TIMING_REQUIRED', 'ZERO_SENIOR_GEARING_NOT_SUPPORTED', 'BESS_MINIMUM_SOH_BREACHED',
    'BESS_USEFUL_LIFE_EXCEEDED', 'BESS_DISPATCH_SOC_INFEASIBLE', 'BESS_TERMINAL_SOC_NOT_MET', 'CAPEX_PROFILE_NOT_BINDABLE']) {
    const view = M.classifyRunFailure('ENGINE_FAILED', 'any reviewed text', code);
    assert.equal(view.retryable, false, code);
    assert.notEqual(view.kind, 'EXECUTION', code);
    assert.doesNotMatch(view.guidance, /contact support/i, code);
    for (const link of view.links) assert.ok(REAL.has(link.href), `${code} ${link.href}`);
  }
  assert.equal(M.classifyRunFailure('ENGINE_FAILED', 'x', 'CAPEX_LINE_TIMING_REQUIRED').links[0].href, '#inputs/capex/monthly');
  // an unknown or inherited-property code falls back to the existing text classification
  assert.equal(M.classifyRunFailure('ENGINE_TIMEOUT', 'x', 'NOT_A_CODE').kind, 'TRANSIENT');
  assert.equal(M.classifyRunFailure('ENGINE_TIMEOUT', 'x', 'constructor').kind, 'TRANSIENT');
  assert.equal(M.classifyRunFailure('ENGINE_TIMEOUT', 'x').kind, 'TRANSIENT');
});

test('the locator is accepted only in its documented shape and with a known in-app destination', () => {
  const capex = M.asRunFailureLocator({ kind: 'CAPEX_LINES', editor: { href: '#inputs/capex/monthly', label: 'CAPEX · Monthly schedule' },
    categories: [{ category: 'Other costs', timing_total_pct: 0, lines: [{ line_id: 'abc', label: 'Site readiness' }] }] });
  assert.deepEqual(capex.categories[0].lines, [{ line_id: 'abc', label: 'Site readiness' }]);
  assert.equal(capex.editor.href, '#inputs/capex/monthly');
  for (const href of ['javascript:alert(1)', 'https://example.org/x', '#unknown', '//evil']) {
    assert.equal(M.asRunFailureLocator({ kind: 'FIELD', editor: { href, label: 'x' } }), undefined, href);
  }
  assert.equal(M.asRunFailureLocator({ kind: 'OTHER', editor: { href: '#financing', label: 'x' } }), undefined);
  assert.equal(M.asRunFailureLocator(null), undefined);
  assert.equal(M.asRunFailureLocator('x'), undefined);
  const long = M.asRunFailureLocator({ kind: 'CAPEX_LINES', editor: { href: '#inputs/capex/monthly', label: 'L' },
    categories: Array.from({ length: 50 }, () => ({ category: 'c'.repeat(500), timing_total_pct: 'NaN', lines: Array.from({ length: 50 }, () => ({ line_id: 1, label: 'y'.repeat(500) })) })) });
  assert.equal(long.categories.length, 20);
  assert.equal(long.categories[0].lines.length, 20);
  assert.equal(long.categories[0].category.length, 80);
  assert.ok(Number.isNaN(long.categories[0].timing_total_pct));
  assert.equal(long.categories[0].lines[0].line_id, '');
});

test('Batch E1: an unbindable saved monthly CAPEX profile points at the existing profile editor and nothing else', () => {
  const view = M.classifyRunFailure('REFUSED', 'The saved monthly CAPEX profile cannot be applied', 'CAPEX_PROFILE_NOT_BINDABLE');
  assert.equal(view.kind, 'INPUTS'); assert.equal(view.retryable, false);
  assert.equal(view.links[0].href, '#inputs/capex/monthly');
  assert.match(view.guidance, /correct or remove the profile/i); assert.match(view.guidance, /Nothing was calculated, re-timed or rescaled/);
  const locator = M.asRunFailureLocator({ kind: 'CAPEX_PROFILE', editor: { href: '#inputs/capex/monthly', label: 'CAPEX · Monthly schedule' }, label: 'an explicit monthly percentage list no longer has one entry per construction month', detail_code: 'X' });
  assert.equal(locator.kind, 'CAPEX_PROFILE'); assert.equal(locator.editor.href, '#inputs/capex/monthly'); assert.ok(locator.label.length > 0);
  // an unknown destination or kind is still dropped
  assert.equal(M.asRunFailureLocator({ kind: 'CAPEX_PROFILE', editor: { href: '#elsewhere', label: 'x' } }), undefined);
  assert.equal(M.asRunFailureLocator({ kind: 'SOMETHING_ELSE', editor: { href: '#inputs/capex/monthly', label: 'x' } }), undefined);
});
