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

// ── Currency / unit safety (owner-reported blocker): a euro marker is never stripped into another unit; foreign currencies never read as euro ──
const one = (cell, over, sep = '\t') => plan(`Wind Turbines${sep}${cell}\n`, over).rows[0];
const NBSP = ' ', NNBSP = ' ';

test('prefix euro under declared kEUR blocks (comma decimal, dot thousands); under EUR it is exactly 1.5 kEUR', () => {
  const k = one('€ 1.500', { unit: 'kEUR', decimalMark: ',' });
  assert.equal(k.status, 'invalid'); assert.match(k.message, /declared unit/);
  const e = one('€ 1.500', { unit: 'EUR', decimalMark: ',' });
  assert.equal(e.status, 'ready'); assert.equal(e.newKeur, '1.5');
});

test('prefix euro, dot decimal and comma thousands: kEUR blocks, EUR is exactly 1.5 kEUR', () => {
  const k = one('€ 1,500.00', { unit: 'kEUR', decimalMark: '.' });
  assert.equal(k.status, 'invalid');
  const e = one('€ 1,500.00', { unit: 'EUR', decimalMark: '.' });
  assert.equal(e.status, 'ready'); assert.equal(e.newKeur, '1.5');
});

test('euro marker placement and spelling: prefix/suffix agree with the declared unit, unmarked obeys it', () => {
  for (const cell of ['€ 1500', '€1500', 'EUR 1500', 'eur1500', '1500 €', '1500€', '1500 EUR', '1500EUR']) {
    assert.equal(one(cell, { unit: 'EUR' }).newKeur, '1.5', cell);
    assert.equal(one(cell, { unit: 'kEUR' }).status, 'invalid', cell);
  }
  for (const cell of ['1500 kEUR', '1500 k€', 'k€ 1500', 'kEUR 1500', 'K€1500']) {
    assert.equal(one(cell, { unit: 'kEUR' }).newKeur, '1500', cell);
    assert.equal(one(cell, { unit: 'EUR' }).status, 'invalid', cell);
  }
  assert.equal(one('1500', { unit: 'kEUR' }).newKeur, '1500');
  assert.equal(one('1500', { unit: 'EUR' }).newKeur, '1.5');
});

test('foreign currency markers are refused, never converted and never read as euro', () => {
  for (const cell of ['$ 1500', '$1500', '1500 $', '£ 1500', '1500 £', '¥1500', '₹ 1500', '1500 USD', 'USD 1500', 'GBP 1500', '1500 gbp', 'CHF 1500', '1500 dollars', '＄1500']) {
    for (const unit of ['kEUR', 'EUR']) {
      const r = one(cell, { unit });
      assert.equal(r.status, 'invalid', `${cell} ${unit}`);
      assert.equal(r.newKeur, undefined, `${cell} ${unit}`);
    }
  }
  assert.match(one('$ 1500', {}).message, /Only euro amounts/);
});

test('mixed or conflicting markers are refused', () => {
  for (const cell of ['€ 1500 €', '€ 1500 EUR', 'k€ 1500 EUR', 'EUR 1500 kEUR', '€ 1500 $', '$ 1500 €', 'USD 1500 EUR', '€ 1500 USD']) {
    assert.equal(one(cell, { unit: 'EUR' }).status, 'invalid', cell);
    assert.equal(one(cell, { unit: 'kEUR' }).status, 'invalid', cell);
  }
});

test('NBSP, narrow NBSP and full-width forms do not bypass the guard', () => {
  assert.equal(one(`€${NBSP}1.500`, { unit: 'kEUR', decimalMark: ',' }).status, 'invalid');
  assert.equal(one(`€${NNBSP}1.500`, { unit: 'kEUR', decimalMark: ',' }).status, 'invalid');
  assert.equal(one(`1.500${NBSP}€`, { unit: 'kEUR', decimalMark: ',' }).status, 'invalid');
  assert.equal(one(`1.500${NNBSP}EUR`, { unit: 'kEUR', decimalMark: ',' }).status, 'invalid');
  assert.equal(one(`€${NBSP}1.500`, { unit: 'EUR', decimalMark: ',' }).newKeur, '1.5');
  assert.equal(one(`1${NNBSP}500${NBSP}€`, { unit: 'EUR', decimalMark: ',' }).newKeur, '1.5');
  assert.equal(one('＄ 1500', { unit: 'EUR' }).status, 'invalid');
  assert.equal(one('€​1500', { unit: 'EUR' }).status, 'invalid');   // zero-width space is not whitespace: refused
});

test('ordinary euro-marked inputs stay usable', () => {
  assert.equal(one('1,234.50 €', { unit: 'EUR' }).newKeur, '1.2345');
  assert.equal(one('€ 2,000,000', { unit: 'EUR' }).newKeur, '2000');
  assert.equal(one('1.234,50 kEUR', { unit: 'kEUR', decimalMark: ',' }).newKeur, '1234.5');
  assert.equal(one('(1,000)', { unit: 'kEUR' }).status, 'invalid');       // negative stays refused
  assert.equal(one('€ 0', { unit: 'EUR' }).newKeur, '0');                 // explicit zero is a value
  assert.equal(one('', { unit: 'EUR' }).status, 'blank');                 // blank is missing
});

test('an amount-column header that names a unit must agree with the declared unit; generic headers never declare one', () => {
  const tsv = (head) => `Description\t${head}\nWind Turbines\t1500\n`;
  for (const [head, unit, ok] of [['kEUR', 'kEUR', true], ['kEUR', 'EUR', false], ['EUR', 'EUR', true], ['EUR', 'kEUR', false], ['k€', 'EUR', false], ['€', 'kEUR', false], ['Amount (kEUR)', 'EUR', false], ['Amount [EUR]', 'EUR', true]]) {
    const p = plan(tsv(head), { unit });
    if (ok) { assert.equal(p.fatal, null, `${head}/${unit}`); assert.equal(p.rows[0].status, 'ready'); }
    else { assert.match(p.fatal ?? '', /header says/, `${head}/${unit}`); assert.equal(p.canStage, false); assert.equal(p.rows.length, 0); }
  }
  for (const head of ['Amount', 'Cost', 'Value']) for (const unit of ['kEUR', 'EUR']) assert.equal(plan(tsv(head), { unit }).fatal, null, head);
  assert.equal(plan(tsv('kEUR'), { unit: null }).fatal, null);             // undeclared unit: still nothing stageable
  assert.equal(plan(tsv('kEUR'), { unit: null }).canStage, false);
});

test('unmatched or glued quotes and extra meaningful columns are refused, never silently dropped', () => {
  for (const text of ['"Wind Turbines\t1500\n', 'Wind Turbines\t"1500\n', '"Wind"Turbines\t1500\n', '"Wind Turbines" x\t1500\n']) {
    const p = plan(text);
    assert.match(p.fatal ?? '', /quoted cell/, JSON.stringify(text)); assert.equal(p.canStage, false); assert.equal(p.rows.length, 0);
  }
  assert.equal(plan('"Wind Turbines"\t"1,200.25"\n').rows[0].newKeur, '1200.25');   // well-formed quotes still read
  // headerless: a fourth filled column is meaningful and blocks the row
  assert.equal(plan('Wind Turbines\t1500\tC.01\tUSD\n').rows[0].status, 'invalid');
  // header with an unrecognised filled column blocks; an empty trailing one does not
  const h = plan('Description\tAmount\tCurrency\nWind Turbines\t1500\tUSD\n');
  assert.equal(h.rows[0].status, 'invalid'); assert.equal(h.canStage, false);
  assert.equal(plan('Description\tAmount\tGroup\tNotes\nWind Turbines\t1500\tC.01\t\n').rows[0].status, 'ready');
});

test('one blocking row in a multi-row paste: nothing is stageable (all-or-nothing)', () => {
  for (const bad of ['$ 5', '€ 1.500', '5 USD']) {
    const p = plan(`Wind Turbines\t10\nSite Civil Works\t${bad}\n`, { unit: 'kEUR', decimalMark: ',' });
    assert.equal(p.blocking >= 1, true, bad); assert.equal(p.canStage, false, bad);
  }
  const fixed = plan('Wind Turbines\t10\nSite Civil Works\t€ 1.500\n', { unit: 'EUR', decimalMark: ',' });
  assert.equal(fixed.canStage, true); assert.deepEqual(fixed.rows.map((r) => r.newKeur), ['0.01', '1.5']);
});

test('footnote / circled / sub- and superscript digits are never folded into the amount (review finding)', () => {
  for (const cell of ['1500²', '1500¹', '1500③', '1500①', '1500₂', '15⁰⁰', '²1500']) {
    for (const unit of ['kEUR', 'EUR']) assert.equal(one(cell, { unit }).status, 'invalid', `${cell} ${unit}`);
  }
  assert.equal(one('１５００', { unit: 'kEUR' }).newKeur, '1500');          // genuine full-width digits are still read exactly
});

test('spaces inside a number may only group thousands (review finding)', () => {
  for (const cell of ['1 5', '12 3456', '1 2.5', '1 23', '12 34 567', '1  50']) assert.equal(one(cell, { unit: 'kEUR' }).status, 'invalid', cell);
  assert.equal(one('1 234', { unit: 'kEUR' }).newKeur, '1234');
  assert.equal(one('1 234 567.5', { unit: 'kEUR' }).newKeur, '1234567.5');
  assert.equal(one(`1${NNBSP}234${NBSP}567`, { unit: 'kEUR' }).newKeur, '1234567');
  assert.equal(one('€ 1 234,5', { unit: 'EUR', decimalMark: ',' }).newKeur, '1.2345');
});
