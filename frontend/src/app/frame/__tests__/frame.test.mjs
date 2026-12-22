import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtemp, rm, symlink } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

// B1a: the pure parts of the new workspace. Real sources, no copies.
const output = await mkdtemp(join(tmpdir(), 'finco-frame-'));
await build({ stdin: { contents: `export * as Save from './saveInOrder'; export * as Count from './count'; export * as Pages from './pages'; export * as Paste from './paste';
  export * as Table from './contractTable'; export * as Search from './search'; export * as Keep from './keepTyped'; export * as Prices from './priceTable'; export * as Years from './costYears'; export * as S from '../editing/pendingEdits'; export { buildSaveAllRequest } from '../editing/saveAll';`,
  resolveDir: new URL('..', import.meta.url).pathname, loader: 'ts' },
  bundle: true, outfile: join(output, 'frame.mjs'), format: 'esm', platform: 'node', packages: 'external', loader: { '.css': 'empty' }, jsx: 'automatic' });
await symlink(new URL('../../../../node_modules', import.meta.url).pathname, join(output, 'node_modules'));
const { Save, Count, Pages, Paste, Table, Search, Keep, Prices, Years, S, buildSaveAllRequest } = await import(pathToFileURL(join(output, 'frame.mjs')));
test.after(() => rm(output, { recursive: true, force: true }));

const step = (key, label, result, log) => ({ key, labels: [label], ready: async (hash) => { log.push(`${key}<${hash}`); return null; }, save: async () => { log.push(key); return result; } });

test('writers go in order, each after the version the one before produced', async () => {
  const log = [];
  const report = await Save.saveInOrder([step('changes', 'Costs', { kind: 'saved', hash: 'h1' }, log), step('tax', 'Tax', { kind: 'saved', hash: 'h2' }, log)]);
  assert.deepEqual(log, ['changes', 'tax<h1', 'tax']);
  assert.deepEqual(report, { kind: 'saved', hash: 'h2', saved: ['Costs', 'Tax'] });
});

test('the first refusal or missing answer stops the list and names both sides', async () => {
  for (const kind of ['refused', 'unknown']) {
    const log = [];
    const report = await Save.saveInOrder([step('changes', 'Costs', { kind: 'saved', hash: 'h1' }, log), step('tax', 'Tax', { kind, message: 'No.' }, log), step('inv', 'Funding', { kind: 'saved' }, log)]);
    assert.deepEqual([report.kind, report.stoppedAt, report.saved, report.notSaved], [kind, 'tax', ['Costs'], ['Tax', 'Funding']]);
    assert.ok(!log.includes('inv'));
    assert.match(Save.reportText(report), /^Partly saved\. Saved: Costs\. Not (saved|confirmed): Tax, Funding\./);
  }
  const thrown = await Save.saveInOrder([{ ...step('changes', 'Costs', null, []), save: async () => { throw new Error('network'); } }]);
  assert.equal(thrown.kind, 'unknown', 'a request that broke is never reported as refused');
});

test('every change is counted once', () => {
  const staged = { profile: true, contracts: true };
  const breakdown = { 'input-grid': 2, 'capex-profile': 1, 'revenue-ppa': 3, 'sheet-debt-investors': 1, 'bess-contract': 1, 'workspace-drafts': 6, run: 1 };
  assert.equal(Count.changeCount(6, breakdown, staged), 8);
  assert.equal(Count.changeCount(0, { 'revenue-ppa': 1 }, { profile: false, contracts: false }), 1, 'a first contract table is not in the shared list');
  assert.equal(Count.missingFromSections(5, { 'input-grid': 2, 'sheet-debt-investors': 1 }), 3);
});

test('every address belongs to one page of its technology', () => {
  for (const technology of ['solar', 'wind', 'storage', 'data_center', 'ev_charging']) {
    const shown = new Set(Pages.pagesFor(technology).map((p) => p.id));
    for (const at of ['overview', 'inputs', 'inputs/project', 'inputs/technical', 'inputs/revenue', 'inputs/capex', 'inputs/capex/monthly', 'inputs/opex', 'inputs/opex/years', 'inputs/tax',
      'financing', 'results', 'statements', 'debt-metrics', 'scenarios', 'analysis', 'history', 'diagnostics', 'trust']) assert.ok(shown.has(Pages.pageOf(at, technology)), `${technology} ${at}`);
  }
});

const col = (id) => Table.contractColumns.find((c) => c.id === id);
const read = (id, text, mark = null) => { const r = Paste.readCell(col(id), text, mark); return r.ok ? r.value : r.twoMeanings ? 'TWO' : 'NO'; };

test('cells: numbers, dates and empty cells are read exactly', () => {
  assert.deepEqual(['1.234,5', '1,234.5', '55,25', '€ 61.5', '0,125', '1 250', '1.234.567', '', '12,5 €/MWh'].map((t) => read('price', t)), ['1234.5', '1234.5', '55.25', '61.5', '0.125', '1250', '1234567', '', '12.5']);
  assert.deepEqual([read('price', '1.234'), read('price', '1.234', ','), read('price', '1.234', '.'), read('price', '1.234', 'typed'), read('price', '1,234', 'typed')], ['TWO', '1234', '1.234', '1.234', 'TWO']);
  assert.deepEqual([read('price', '12.5', ','), read('price', '-3'), read('price', 'abc'), read('rise', '101'), read('rise', '2 %')], ['NO', 'NO', 'NO', 'NO', '2']);
  assert.deepEqual(['31.12.2045', '1. 2. 2030.', '2045-12-31', '31.02.2045', '12/31/2045', '45'].map((t) => read('starts', t)), ['2045-12-31', '2030-02-01', '2045-12-31', 'NO', 'NO', 'NO']);
  assert.deepEqual([read('type', 'Merchant'), read('type', 'swap')], ['merchant', 'NO']);
});

test('paste: one wrong cell is counted, unknown or repeated columns stop it', () => {
  const ok = Paste.checkPaste('Contract\tPrice\nA\t50\nB\t60,5\n', Table.contractColumns, null);
  assert.deepEqual([ok.fatal, ok.errors, ok.columns, ok.rows.map((r) => r.cells.price.value)], [null, 0, ['name', 'price'], ['50', '60.5']]);
  assert.equal(Paste.checkPaste('Contract\tPrice\nA\t50\nB\tx', Table.contractColumns, null).errors, 1);
  assert.match(Paste.checkPaste('Contract\tPrice\tColour\nA\t50\tred', Table.contractColumns, null).fatal, /Unknown column: Colour/);
  assert.match(Paste.checkPaste('Price\tPrice\n1\t2', Table.contractColumns, null).fatal, /twice/);
  assert.equal(Paste.checkPaste('1.234', Table.contractColumns, null, 6).needsMark, true);
  assert.equal(Paste.checkPaste('50\t2\t9', Table.contractColumns, null, 6).errors, 1, 'a value past the last column');
});

const stream = (over) => ({ id: 'A', type: 'ppa', start_date: '2031-01-01', end_date: '2041-01-01', volume_share: '0.7', annual_amount: '', annual_unit: '', price_eur_mwh: '50',
  indexation_rate: '0.02', source_ref: 's', capture_rate: '', curve: null, ...over });
const book = (...streams) => ({ version: 2, technology: 'solar', streams, preservedKeys: streams.map(() => []) });

test('contracts: share and rise are shown in percent and stored as before', () => {
  const cells = Table.contractCells(book(stream()), 0, () => ({}));
  assert.deepEqual([cells.amount.value, cells.rise.value, cells.type.fixed], ['70', '2', true]);
  assert.deepEqual(Table.contractChange(stream(), 'amount', '12.5').patch, { volume_share: '0.125' });
  assert.deepEqual(Table.contractChange(stream(), 'rise', '0.1').patch, { indexation_rate: '0.001' });
  assert.ok(Table.contractChange(stream(), 'amount', '101').error);
  assert.deepEqual(Table.contractChange(stream(), 'quantity', 'gwh').patch, { volume_share: '', annual_amount: '', annual_unit: 'GWh' }, 'a share is never read as an amount');
  assert.deepEqual(Table.contractChange(stream(), 'price', '').patch, { price_eur_mwh: '' }, 'empty is missing, not zero');
});

test('contracts: a paste changes by name, adds new names, or changes nothing', () => {
  const m = book(stream(), stream({ id: 'M', type: 'merchant', volume_share: '', merchantVolume: 'residual' }), stream({ id: 'C', type: 'cfd', reference_stream_id: 'M', indexation_rate: '0' }));
  const paste = (text, from = null) => Table.contractsFromPaste(m, [0, 1, 2], Paste.checkPaste(text, Table.contractColumns, null, 0), from, { start: '2031-01-01', end: '2061-01-01' });
  const added = paste('Contract\tShare\tPrice\nA\t60\t51\nNew\t10\t49');
  assert.deepEqual(added.model.streams.map((s) => [s.id, s.volume_share, s.price_eur_mwh]), [['A', '0.6', '51'], ['M', '', '50'], ['C', '0.7', '50'], ['New', '0.1', '49']]);
  assert.equal(m.streams[0].price_eur_mwh, '50', 'the book it started from is untouched');
  assert.match(paste('Contract\tType\nA\tCfD').problem, /cannot be changed/);
  assert.match(paste('Contract\tPrice\nA\t1\nA\t2').problem, /twice/);
  assert.match(paste('Contract\tPrice\n\t1').problem, /no contract name/);
  assert.match(paste('A\nB\nC\nD', 0).problem, /past the end/);
  assert.equal(Table.renameContract(m, 1, 'Market', new Map()).streams[2].reference_stream_id, 'Market', 'a hedge follows the new name');
});

test('search: every word must match, other names work, locked fields are not its business', () => {
  const entry = (label, where, id) => ({ id, label, where, target: { destination: 'overview', by: { kind: 'field', id } } });
  const all = [entry('CIT Rate', 'Tax', 'tax.assumptions.cit_rate_pct'), entry('P50 Operating Hours', 'Production', 'p50'), entry('Site Lease', 'Running costs', 'lease'), entry('P50 Operating Hours', 'Production', 'p50')];
  const names = (q) => Search.findEntries(Search.uniqueEntries(all), q).map((e) => e.label);
  assert.deepEqual([names('cit'), names('profit tax'), names('opex lease'), names('hours p50'), names('cit lease'), names('  ')], [['CIT Rate'], ['CIT Rate'], ['Site Lease'], ['P50 Operating Hours'], [], []]);
});

test('undo is one step per cell, and brings the contracts document back', () => {
  const identity = { projectId: 'p', workbookVersion: 'v', contentHash: 'h', activeScenario: null, lastRunSnapshotId: null };
  const stage = (s, value) => S.pendingReducer(s, { type: 'stage', coalesce: true, edit: { section: 'inputs', key: 'a', label: 'A', unit: '', baseline: '1', value } });
  let s = stage(stage(S.initialState(identity), '2'), '23');
  s = stage(S.pendingReducer(s, { type: 'checkpoint' }), '4');
  s = S.pendingReducer(s, { type: 'undo' });
  assert.equal(Object.values(s.edits)[0].value, '23');
  assert.equal(Object.keys(S.pendingReducer(s, { type: 'undo' }).edits).length, 0);
});

test('a changed cost note is sent as a note, never as an amount', () => {
  const identity = { projectId: 'p1', workbookVersion: 'v2', contentHash: 'h1', activeScenario: null, lastRunSnapshotId: null };
  const s = S.pendingReducer(S.initialState(identity), { type: 'stage', edit: { section: 'capex', key: 'l1#notes', label: 'Cables', unit: '', baseline: '', value: 'Quote 7', rowVersion: 'r1', meta: { label: 'Cables', amount_keur: '120' } } });
  const built = buildSaveAllRequest(s, identity, 'csrf', 'rq-1');
  assert.equal(built.ok, true, built.reason);
  const [line] = built.request.cost_lines;
  assert.deepEqual([line.label, line.amount_keur, line.notes], ['Cables', '120', 'Quote 7']);
});

test('undo brings back the contract document of that step, also after a change on another page', () => {
  const identity = { projectId: 'p', workbookVersion: 'v', contentHash: 'h', activeScenario: null, lastRunSnapshotId: null };
  const run = (initial) => {
    let s = initial;
    const price = (v) => { s = S.pendingReducer(s, { type: 'replaceSection', section: 'ppa', edits: [{ section: 'ppa', key: 'a:price', label: 'P', unit: '', baseline: '55', value: v }] });
      s = S.pendingReducer(s, { type: 'document', section: 'ppa', json: v }); };
    price('60');
    s = S.pendingReducer(s, { type: 'stage', edit: { section: 'inputs', key: 'h', label: 'H', unit: '', baseline: '1', value: '2' } });
    price('70');
    return S.pendingReducer(s, { type: 'undo' });
  };
  assert.equal(run(S.initialStateWithDocuments(identity)).documents.ppa, '60');
  assert.equal(run(S.initialState(identity)).documents.ppa, '70', 'today\'s layout keeps its behaviour');
});

test('a rename follows its own row through a taken and an empty name', () => {
  const row = (uiKey, id, type, ref) => ({ uiKey, id, type, reference_stream_id: ref });
  let m = { streams: [row('a', 'merchant', 'merchant'), row('b', 'merchant-2', 'merchant'), row('c', 'cfd', 'cfd', 'merchant-2'), row('d', 'cfd-1', 'cfd', 'merchant')] };
  const memory = new Map();
  for (const name of ['', 'm', 'merchant', 'merchant n', 'merchant north']) m = Table.renameContract(m, 1, name, memory);
  assert.deepEqual(m.streams.map((s) => s.reference_stream_id), [undefined, undefined, 'merchant north', 'merchant']);
});

test('a unit after a number must be the unit of that cell', () => {
  assert.deepEqual([read('price', '5%'), read('price', '61 €/MWh'), read('price', '61 MWh'), read('rise', '2 %'), read('rise', '2 MWh')], ['NO', '61', 'NO', '2', 'NO']);
  const yearly = { type: 'ppa', annual_amount: '1', annual_unit: 'MWh', volume_share: '' }, share = { type: 'ppa', annual_amount: '', annual_unit: '', volume_share: '0.5' };
  assert.ok(Table.contractChange(yearly, 'amount', '50', '50 GWh').error && Table.contractChange(share, 'amount', '70', '70 MWh').error);
  assert.ok(!Table.contractChange(yearly, 'amount', '50', '50 MWh').error && !Table.contractChange(share, 'amount', '70', '70 %').error);
});

test('typed values stay when the saved ones move, and only real clashes are named', () => {
  assert.deepEqual(Keep.keepTyped({ a: '1', b: '1', c: '1', d: '1' }, { a: '7', b: '1', c: '3', d: '9' }, { a: '5', b: '2', c: '3', d: '1' }),
    { values: { a: '7', b: '2', c: '3', d: '9' }, clashes: ['a'] });
});

const YEARS = { merchant: [2042, 2043, 2044], co2: [2041, 2042, 2043, 2044] };
const EACH = { kind: 'each_year', year: '', rise: '' };
const used = (check, target = 'merchant') => check.rows.map((r) => [r.year, r.cells[target].value]);

test('pasted prices keep their exact value and name their year', () => {
  const two = Prices.checkPrices('Year\tEUR/MWh\n2042\t85,50\n2044\t0', YEARS, 'merchant', null, EACH);
  assert.equal(two.problem, null);
  assert.deepEqual(used(two), [[2042, '85.5'], [2044, '0']], 'a gap stays a gap and zero is a price');
  const both = Prices.checkPrices('Year;Market price (EUR/MWh);CO2 price\n2042;80;12\n2043;81;13', YEARS, 'merchant', null, EACH);
  assert.deepEqual([both.targets, used(both), used(both, 'co2')], [['merchant', 'co2'], [[2042, '80'], [2043, '81']], [[2042, '12'], [2043, '13']]]);
  assert.deepEqual(used(Prices.checkPrices('80\n81\n82', YEARS, 'merchant', null, EACH)), [[2042, '80'], [2043, '81'], [2044, '82']]);
});

test('pasted prices with two meanings, wrong years or missing values are refused as a whole', () => {
  const problem = (text, only = 'merchant', mark = null) => Prices.checkPrices(text, YEARS, only, mark, EACH);
  assert.equal(problem('2042\t1.234').needsMark, true);
  assert.deepEqual(used(problem('2042\t1.234', 'merchant', ',')), [[2042, '1234']]);
  assert.deepEqual(used(problem('2042\t1.234', 'merchant', '.')), [[2042, '1.234']]);
  for (const [text, words] of [['2042\t80\n2042\t81', /twice/], ['2041\t80', /cannot be entered/], ['2042\t80\n2043\t', /missing|cells/], ['2042\t-5', /zero or more/], ['2042\t=A1', /not a number/],
    ['80\n81', /Add the year/], ['2042\t80\t12', /column names/], ['Year\tPower price\n2042\t1', /Unknown column/], ['2042\t80 MWh', /unit/], ['42\t80', /calendar year/]]) {
    assert.match(problem(text).problem ?? '', words, text);
  }
});

test('prices in the money of one year are raised once, in the open', () => {
  const real = (year, rise) => Prices.checkPrices('2042\t50\n2043\t50', YEARS, 'merchant', null, { kind: 'fixed_year', year, rise });
  assert.deepEqual(used(real('2042', '2')), [[2042, '50'], [2043, '51']]);
  assert.deepEqual(used(real('2041', '10')), [[2042, '55'], [2043, '60.5']]);
  assert.deepEqual(used(real('2026', '0')), [[2042, '50'], [2043, '50']]);
  for (const [year, rise] of [['', '2'], ['2026', ''], ['26', '2'], ['2026', '80']]) assert.ok(real(year, rise).problem);
});

test('first and last year of a cost: what is typed, what is left out, what is sent', () => {
  const draft = Years.draftFrom([{ line_key: 'B.01', year: 2, amount_keur: 0 }, { line_key: 'B.01', year: 7, amount_keur: 12.5 }], [{ line_key: 'B.01', first_year: 3, last_year: 5 }]);
  assert.deepEqual(Years.setAside(draft, 'B.01', 10), [{ year: 2, text: '0' }, { year: 7, text: '12.5' }]);
  assert.deepEqual(Years.toRequest(draft), { overrides: [{ line_key: 'B.01', year: 2, amount_keur: 0 }, { line_key: 'B.01', year: 7, amount_keur: 12.5 }], active_years: [{ line_key: 'B.01', first_year: 3, last_year: 5 }] });
  const open = { ...draft, 'l|B.01': '' };
  assert.deepEqual(Years.toRequest(open).active_years, [{ line_key: 'B.01', first_year: 3, last_year: null }]);
  assert.ok(Years.errorOf({ ...draft, 'l|B.01': '2' }, 'l|B.01', 10) && Years.errorOf({ ...draft, 'f|B.01': '11' }, 'f|B.01', 10) && !Years.errorOf(draft, 'l|B.01', 10));
  assert.deepEqual(Years.changedKeys(draft, { ...draft, 'y|B.01|7': '12.50' }), []);
  assert.deepEqual(Years.changedKeys(draft, { ...draft, 'y|B.01|2': '' }), ['y|B.01|2'], 'an empty year is not a zero');
});
