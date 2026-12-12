import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

// Batch C2: the pure "Paste rows" planner. It must never guess a unit / decimal mark, never turn a blank into 0,
// never address a line it cannot name unambiguously, and never stage anything while a row is blocking.
const output = await mkdtemp(join(tmpdir(), 'finco-cost-paste-test-'));
await build({
  stdin: { contents: `export * from './costPaste';`, resolveDir: new URL('..', import.meta.url).pathname, loader: 'ts' },
  bundle: true, outfile: join(output, 'costPaste.mjs'), format: 'esm', platform: 'node',
});
const C = await import(pathToFileURL(join(output, 'costPaste.mjs')));
test.after(() => rm(output, { recursive: true, force: true }));

const T = (id, label, group, amount, editable = true) => ({ id, label, group, amount, editable });
const TARGETS = [
  T('a', 'Wind Turbines', 'C.01', '1000'),
  T('b', 'Site Civil Works', 'C.02', '250.5'),
  T('c', 'Security Monitoring', 'B.05', '12'),
  T('d', 'Security Monitoring', 'B.06', '7'),          // same description in a second group
  T('e', 'Retired line', 'C.03', '5', false),          // deactivated
];
const GROUPS = ['C.01', 'C.02', 'C.03', 'B.05', 'B.06'];
const opts = (over = {}) => ({ unit: 'kEUR', decimalMark: '.', knownGroups: GROUPS, ...over });
const plan = (text, over) => C.planCostPaste(text, TARGETS, opts(over));
const status = (p) => p.rows.map((r) => r.status);

test('a mapped TSV block is ready, exact, and totals are decimal-exact', () => {
  const p = plan('Wind Turbines\t1,200.25\nSite Civil Works\t300\n', { decimalMark: '.' });
  assert.equal(p.fatal, null);
  assert.deepEqual(status(p), ['ready', 'ready']);
  assert.equal(p.rows[0].newKeur, '1200.25');
  assert.equal(p.totals.before, '1250.5');
  assert.equal(p.totals.after, '1500.25');
  assert.equal(p.totals.delta, '249.75');
  assert.equal(p.canStage, true);
});

test('unit and decimal mark must be declared: nothing is stageable and the amount is not read', () => {
  for (const o of [{ unit: null }, { decimalMark: null }, { unit: null, decimalMark: null }]) {
    const p = plan('Wind Turbines\t5\n', o);
    assert.equal(p.canStage, false);
    assert.match(p.stageBlockedReason, /unit and the number format/);
  }
});

test('EUR is shifted exactly to kEUR (no binary floating point), kEUR stays as typed', () => {
  assert.equal(C.toKeur('1234567.89', 'EUR'), '1234.56789');
  assert.equal(C.toKeur('5', 'EUR'), '0.005');
  assert.equal(C.toKeur('0', 'EUR'), '0');
  assert.equal(plan('Wind Turbines\t2000000\n', { unit: 'EUR' }).rows[0].newKeur, '2000');
});

test('comma decimal mark with dot grouping; dot mark with comma grouping; no auto-guessing of 1,234', () => {
  assert.equal(plan('Wind Turbines\t1.234,5\n', { decimalMark: ',' }).rows[0].newKeur, '1234.5');
  assert.equal(plan('Wind Turbines\t1,234\n', { decimalMark: '.' }).rows[0].newKeur, '1234');
  assert.equal(plan('Wind Turbines\t1,234\n', { decimalMark: ',' }).rows[0].newKeur, '1.234');
});

test('explicit 0 is a value; a blank amount is missing, skipped and never 0', () => {
  const p = plan('Wind Turbines\t0\nSite Civil Works\t\n');
  assert.deepEqual(status(p), ['ready', 'blank']);
  assert.equal(p.rows[0].newKeur, '0');
  assert.equal(p.rows[1].newKeur, undefined);
  assert.equal(p.rows[1].targetId, undefined);
  assert.equal(p.canStage, true);                // a blank row is skipped, it does not block
});

test('invalid values block everything (all-or-nothing): text, negative, ambiguous junk', () => {
  for (const bad of ['abc', '-5', '1e999999', '12 apples']) {
    const p = plan(`Wind Turbines\t${bad}\nSite Civil Works\t300\n`);
    assert.equal(p.rows[0].status, 'invalid', bad);
    assert.equal(p.canStage, false, bad);
  }
});

test('unknown group blocks; a group code narrows an ambiguous description', () => {
  assert.equal(plan('Wind Turbines\t5\tC.99\n').rows[0].status, 'unknown_group');
  assert.equal(plan('Wind Turbines\t5\tC.99\n').canStage, false);
  const amb = plan('Security Monitoring\t20\n');
  assert.equal(amb.rows[0].status, 'ambiguous');
  assert.equal(amb.canStage, false);
  const ok = plan('Security Monitoring\t20\tb.05\n');   // group code is normalised, not guessed
  assert.equal(ok.rows[0].status, 'ready');
  assert.equal(ok.rows[0].targetId, 'c');
});

test('unmatched rows are listed as needing explicit creation and are never staged or blocking', () => {
  const p = plan('Wind Turbines\t1100\nBrand New Line\t40\n');
  assert.deepEqual(status(p), ['ready', 'no_match']);
  assert.equal(p.rows[1].targetId, undefined);
  assert.match(p.rows[1].message, /add the line explicitly/i);
  assert.equal(p.canStage, true);
  assert.equal(p.ready, 1);
});

test('duplicates (same line twice, or same proposed new line twice) block both rows', () => {
  const a = plan('Wind Turbines\t1\nwind   turbines\t2\n');
  assert.deepEqual(status(a), ['duplicate', 'duplicate']);
  assert.equal(a.canStage, false);
  const b = plan('New X\t1\nNew X\t2\n');
  assert.deepEqual(status(b), ['duplicate', 'duplicate']);
});

test('a deactivated line is not editable and blocks; an unchanged amount is not staged', () => {
  assert.equal(plan('Retired line\t9\n').rows[0].status, 'not_editable');
  assert.equal(plan('Retired line\t9\n').canStage, false);
  const same = plan('Wind Turbines\t1000.00\n');
  assert.equal(same.rows[0].status, 'unchanged');
  assert.equal(same.canStage, false);
  assert.match(same.stageBlockedReason, /No row would change/);
});

test('header row is honoured only by explicit names; columns can be reordered by header', () => {
  const p = plan('Amount\tDescription\tGroup\n7\tSecurity Monitoring\tB.06\n');
  assert.equal(p.headerRow, true);
  assert.equal(p.rows[0].targetId, 'd');
  assert.equal(p.rows[0].oldKeur, '7');
  assert.equal(p.rows[0].newKeur, '7');
  assert.equal(p.rows[0].status, 'unchanged');
  const moved = plan('Amount\tDescription\tGroup\n8\tSecurity Monitoring\tB.06\n');
  assert.equal(moved.rows[0].newKeur, '8');
  const noHeader = plan('Wind Turbines\t1\n');
  assert.equal(noHeader.headerRow, false);
});

test('semicolon and quoted comma CSV are read deterministically; same input => same preview', () => {
  const semi = plan('Wind Turbines;1.234,5\n', { decimalMark: ',' });
  assert.equal(semi.delimiter, ';');
  assert.equal(semi.rows[0].newKeur, '1234.5');
  const csv = plan('"Wind Turbines","1,200.5"\n');
  assert.equal(csv.delimiter, ',');
  assert.equal(csv.rows[0].newKeur, '1200.5');
  assert.deepEqual(plan('Wind Turbines\t5\n'), plan('Wind Turbines\t5\n'));
});

test('bounds: empty, oversize text, too many rows, too many columns, long cells all refuse without reading', () => {
  assert.notEqual(plan('   \n').fatal, null);
  assert.match(plan('x'.repeat(C.PASTE_MAX_CHARS + 1)).fatal, /too large/);
  assert.match(plan('Wind Turbines\t1\n'.repeat(C.PASTE_MAX_ROWS + 1)).fatal, /Too many rows/);
  assert.match(plan(Array(13).fill('a').join('\t')).fatal, /Too many columns/);
  assert.match(plan(`${'y'.repeat(C.PASTE_MAX_CELL_CHARS + 1)}\t1\n`).fatal, /longer than/);
  assert.equal(plan('Wind Turbines\t1\n'.repeat(C.PASTE_MAX_ROWS).replace(/\n$/, '')).fatal, null);
});

test('overflow-sized numbers never become Infinity or a silent value', () => {
  const p = plan(`Wind Turbines\t${'9'.repeat(150)}\n`);
  assert.equal(p.rows[0].status, 'invalid');
  assert.equal(p.canStage, false);
  assert.match(plan(`Wind Turbines\t${'9'.repeat(400)}\n`).fatal, /longer than/);
  assert.equal(plan('Wind Turbines\t1000000000000\n').rows[0].status, 'ready');   // exactly the bound is accepted
  assert.equal(plan('Wind Turbines\t1000000000001\n').rows[0].status, 'invalid');
});

test('mixed block: ready + unchanged + blank + no_match stage only the ready rows', () => {
  const p = plan('Wind Turbines\t1100\nSite Civil Works\t250.50\nSecurity Monitoring\t\tB.05\nNew Thing\t3\n');
  assert.deepEqual(status(p), ['ready', 'unchanged', 'blank', 'no_match']);
  assert.equal(p.ready, 1);
  assert.equal(p.canStage, true);
});

test('a wrong declared number format is refused, never silently scaled (review finding 1)', () => {
  const bad = [['12,5', '.'], ['1,5', '.'], ['1.5', ','], ['1.234,5', '.'], ['1,234.5', ','], ['1,23', '.'], ['5.', '.'], ['1.5e3', '.']];
  for (const [text, mark] of bad) {
    const p = plan(`Wind Turbines\t${text}\n`, { decimalMark: mark });
    assert.equal(p.rows[0].status, 'invalid', `${text} with ${mark}`);
    assert.match(p.rows[0].message, /declared number format/);
    assert.equal(p.canStage, false);
  }
  const good = [['1,234.5', '.', '1234.5'], ['1.234,5', ',', '1234.5'], ['12.5', '.', '12.5'], ['12,5', ',', '12.5'], ['1 234,5', ',', '1234.5'], ['1,234,567', '.', '1234567']];
  for (const [text, mark, keur] of good) assert.equal(plan(`Wind Turbines\t${text}\n`, { decimalMark: mark }).rows[0].newKeur, keur, `${text} with ${mark}`);
});

test('a unit written inside the cell must agree with the declared unit (review finding 2)', () => {
  assert.equal(plan('Wind Turbines\t100 EUR\n', { unit: 'kEUR' }).rows[0].status, 'invalid');
  assert.equal(plan('Wind Turbines\t100 k€\n', { unit: 'EUR' }).rows[0].status, 'invalid');
  assert.equal(plan('Wind Turbines\t100 €\n', { unit: 'kEUR' }).rows[0].status, 'invalid');
  assert.equal(plan('Wind Turbines\t100 k€\n', { unit: 'kEUR' }).rows[0].newKeur, '100');
  assert.equal(plan('Wind Turbines\t100000 €\n', { unit: 'EUR' }).rows[0].newKeur, '100');
  assert.match(plan('Wind Turbines\t100 EUR\n', { unit: 'kEUR' }).rows[0].message, /declared unit/);
});

test('an unsaved edit is neither silently kept nor silently dropped (review finding 4)', () => {
  const staged = [{ ...TARGETS[0], staged: '1500' }, ...TARGETS.slice(1)];
  const run = (text) => C.planCostPaste(text, staged, opts());
  const same = run('Wind Turbines\t1000\n');                     // 1000 is the SAVED amount, 1500 is pending
  assert.equal(same.rows[0].status, 'ready');
  assert.match(same.rows[0].message, /Reverts your unsaved edit \(1500\)/);
  assert.equal(run('Wind Turbines\t1500\n').rows[0].status, 'unchanged');
  assert.match(run('Wind Turbines\t1500\n').rows[0].message, /Already staged/);
  assert.match(run('Wind Turbines\t2000\n').rows[0].message, /Replaces your unsaved edit \(1500\)/);
});

test('undeclared rows are not reported as ready or totalled (review finding 5)', () => {
  const p = plan('Wind Turbines\t5\n', { unit: null, decimalMark: null });
  assert.equal(p.rows[0].status, 'undeclared');
  assert.equal(p.ready, 0);
  assert.equal(p.totals, null);
  assert.equal(p.canStage, false);
});

test('delimiter and blank rows (review finding 6): title line, blank separator rows, and ; only without a tab', () => {
  const titled = plan('Costs\nWind Turbines\t1100\n');
  assert.equal(titled.delimiter, 'tab');
  assert.deepEqual(status(titled), ['blank', 'ready']);
  const gaps = plan('Wind Turbines\t1100\n\n\t\nSite Civil Works\t300\n');
  assert.deepEqual(status(gaps), ['ready', 'ready']);
  assert.equal(plan('Wind Turbines;5\n').delimiter, ';');
});

test('a retired line and a re-added line with the same name: the single active one is the target (review finding 7)', () => {
  const both = [T('old', 'Study', 'C.01', '3', false), T('new', 'Study', 'C.01', '4', true)];
  const p = C.planCostPaste('Study\t9\tC.01\n', both, opts());
  assert.equal(p.rows[0].status, 'ready');
  assert.equal(p.rows[0].targetId, 'new');
  const twoActive = [T('a1', 'Study', 'C.01', '3'), T('a2', 'Study', 'C.01', '4')];
  assert.equal(C.planCostPaste('Study\t9\tC.01\n', twoActive, opts()).rows[0].status, 'ambiguous');
});
