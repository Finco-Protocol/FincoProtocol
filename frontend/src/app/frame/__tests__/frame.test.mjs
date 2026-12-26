import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtemp, rm, symlink } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

// B1a: the pure parts of the new workspace. Real sources, no copies.
const output = await mkdtemp(join(tmpdir(), 'finco-frame-'));
await build({ stdin: { contents: `export * as Save from './saveInOrder'; export * as One from './oneSave'; export * as Cap from './capability'; export * as Count from './count'; export * as Pages from './pages'; export * as Paste from './paste';
  export * as Table from './contractTable'; export * as Search from './search'; export * as Keep from './keepTyped'; export * as Prices from './priceTable'; export * as Years from './costYears'; export * as Bat from './batteryPlan'; export * as Hours from './hourlyPlan'; export * as Plain from './plainMessage'; export * as Pays from './WhoPays'; export * as Doc from '../financing/equityShlDoc'; export * as S from '../editing/pendingEdits'; export { buildSaveAllRequest } from '../editing/saveAll';`,
  resolveDir: new URL('..', import.meta.url).pathname, loader: 'ts' },
  bundle: true, outfile: join(output, 'frame.mjs'), format: 'esm', platform: 'node', packages: 'external', loader: { '.css': 'empty' }, jsx: 'automatic' });
await symlink(new URL('../../../../node_modules', import.meta.url).pathname, join(output, 'node_modules'));
const M = await import(pathToFileURL(join(output, 'frame.mjs')));
const { Save, Count, Pages, Paste, Table, Search, Keep, Prices, Years, Bat, Hours, Plain, S, buildSaveAllRequest } = M;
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

const BATTERY = { charge_power_mw: '20', discharge_power_mw: '20', grid_import_limit_mw: '22', grid_export_limit_mw: '20', usable_energy_mwh: '40', soc_min: '0', soc_max: '0.9',
  charge_efficiency: '0.9', discharge_efficiency: '0.9', calendar_loss_per_year: '0.01', cycle_loss_per_efc: '0.00001' };
const HOURS = Array.from({ length: 24 }, () => ({ charge_mw: '0', discharge_mw: '0', auxiliary_grid_mw: '0.2', buy_price_eur_mwh: '1', sell_price_eur_mwh: '2', import_charge_eur_mwh: '3', export_charge_eur_mwh: '4' }));
const ALL = HOURS.map(() => true);

test('the proposed battery day empties the battery exactly and changes only power and prices', () => {
  
  for (const [charge, discharge, cycles] of [['0.9', '0.9', '0.8'], ['1', '0.88', '0.7'], ['0.93', '0.947', '0.333'], ['1', '0.876543', '0.85']]) {
    const b = { ...BATTERY, charge_efficiency: charge, discharge_efficiency: discharge };
    const plan = Bat.proposePlan(b, { cycles, buy: '30', sell: '125.5', chargeFrom: 1, sellFrom: 17 }, HOURS, ALL);
    assert.equal(plan.ok, true, plan.message);
    const day = Bat.readDay(b, plan.rows, 1);
    assert.deepEqual(day.problems, []);
    assert.equal(day.hours[23].stored, 0);
    assert.ok(Math.abs(day.boughtMwh * Number(charge) - Number(cycles) * 40) < 0.002);
    assert.ok(Math.abs(day.soldMwh - day.boughtMwh * Number(charge) * Number(discharge)) < 1e-9);
    assert.ok(plan.rows.every((r) => r.auxiliary_grid_mw === '0.2' && r.import_charge_eur_mwh === '3' && r.buy_price_eur_mwh === '30' && r.sell_price_eur_mwh === '125.5'));
    assert.ok(plan.rows.every((r) => Number(r.charge_mw) <= 20 && Number(r.discharge_mw) <= 20 && !(Number(r.charge_mw) && Number(r.discharge_mw))));
  }
});

test('a battery day that cannot be done is explained, never cut', () => {
  
  const ask = (o) => Bat.proposePlan(BATTERY, { cycles: '0.8', buy: '30', sell: '125', chargeFrom: 1, sellFrom: 17, ...o }, HOURS, ALL);
  assert.match(ask({ chargeFrom: 23, sellFrom: 0 }).message, /before midnight/);
  assert.match(ask({ sellFrom: 2 }).message, /Charging lasts until 03:00/);
  assert.match(ask({ sellFrom: 23 }).message, /cannot be sold|Not everything can be sold/);
  assert.match(ask({ buy: '' }).message, /0 is a price/);
  assert.equal(ask({ buy: '0' }).ok, true);
  assert.match(ask({ cycles: '0' }).message, /cycles/);
  assert.match(Bat.proposePlan(BATTERY, { cycles: '0.8', buy: '1', sell: '2', chargeFrom: 1, sellFrom: 17 }, HOURS, ALL.map((_, h) => h !== 1)).message, /not available at 01:00/);
  const full = ask({ cycles: '1' });
  assert.match(Bat.readDay(BATTERY, full.rows, 0).problems.join(' '), /would hold 40|would hold 39\.99/);
  const old = ask({ cycles: '0.85' });
  assert.deepEqual(Bat.readDay(BATTERY, old.rows, 1).problems, []);
  assert.match(Bat.readDay(BATTERY, old.rows, 22).problems.join(' '), /in the last year/);
  assert.equal(Bat.readDay(BATTERY, HOURS.map((r, i) => (i === 4 ? { ...r, charge_mw: '' } : r)), 1), null);
});

test('percentages keep every digit and missing is never zero', () => {
  
  assert.equal(Bat.percentOf('0.00001'), '0.001'); assert.equal(Bat.fractionOf('0.001'), '0.00001');
  assert.equal(Bat.fractionOf('87,6543'), '0.876543'); assert.equal(Bat.fractionOf(''), ''); assert.equal(Bat.percentOf(''), '');
  assert.equal(Bat.product('1', '0.88'), '0.88'); assert.equal(Bat.product('0.9', '0.9'), '0.81'); assert.equal(Bat.hoursOf('40', '0'), null);
});

const LOAN = { annual_coupon_pct: 7.25, day_count_convention: 'ACT_365_FIXED', construction_pik_enabled: true, construction_interest_method: 'COMPOUND_PERIODIC',
  repayment_method: 'BULLET', priority: 'SUBORDINATED_AFTER_SENIOR', timing_basis: 'ABSOLUTE_INDEX', principal_eligibility_start_period: 30, maturity_period_index: 30 };
const OWNERS = (extra = {}) => ({ config: { schema_version: 'EQUITY_SHL_CONFIG_V1', amount_unit: 'kEUR', rate_unit: 'human_percent_v1', sponsor_funding_mode: 'SHARE_CAPITAL_THEN_SHL',
  share_capital_keur: 1200, share_premium_keur: 0, other_equity_before_shl_keur: 0, sponsor_funding_timing_policy: 'ALL_AT_FC', shl: LOAN, ...extra } });

test('a shareholder loan that is not used keeps every term and comes back the same', () => {
  const { Doc, Pays } = M;
  const saved = Doc.draftFromProjection(OWNERS());
  for (const payer of ['CAPITAL', 'NOBODY']) {
    const next = { ...saved, ...Pays.choosePayer(payer, saved, saved) };
    assert.equal(Pays.payerOf(next), payer);
    const { doc } = Doc.buildConfigDoc(next);
    assert.equal(doc.shl, null); assert.deepEqual(doc.kept_shl, LOAN); assert.equal(doc.remainder_payer, payer === 'NOBODY' ? 'NOBODY' : undefined);
    const again = Doc.draftFromProjection({ config: doc });
    assert.deepEqual(Doc.buildConfigDoc({ ...again, ...Pays.choosePayer('LOAN', again, again) }).doc, OWNERS().config);
    const edits = Doc.equityStageInputs(saved, next, { discard: Doc.shlDiscardSummary(OWNERS()), confirmed: false, action: 'save' });
    assert.ok(edits.length && edits.every((e) => !e.error && e.key !== Doc.CONFIRM_KEY));               // nothing is lost, so nothing to confirm
    const back = Doc.draftFromEdits(saved, edits.map((e) => ({ ...e, id: e.key })));
    assert.deepEqual(back.draft, next);
  }
});

test('terms that were never entered are not invented and not kept', () => {
  const { Doc, Pays } = M;
  const saved = Doc.draftFromProjection(OWNERS({ sponsor_funding_mode: 'EQUITY_ONLY', shl: null }));
  const next = { ...saved, ...Pays.choosePayer('NOBODY', saved, saved) };
  const { doc } = Doc.buildConfigDoc(next);
  assert.equal('kept_shl' in doc, false); assert.equal(doc.remainder_payer, 'NOBODY');
  assert.equal(Doc.buildConfigDoc({ ...next, ...Pays.choosePayer('LOAN', next, saved) }).ok, false);        // interest must be entered
  const typed = Doc.draftFromProjection(OWNERS()); typed.annualCouponPct = '';
  assert.equal(Doc.buildConfigDoc({ ...typed, ...Pays.choosePayer('CAPITAL', typed, Doc.draftFromProjection(OWNERS())) }).doc.kept_shl.annual_coupon_pct, 7.25);
});

// ── B2: one request for every open editor ──
const { One, Cap } = M;
const editor = (key, label, over = {}) => { const log = []; return { key, label, log, save: async () => {
  if (over.stop) return over.stop;
  const response = await One.sendSave({ key, hash: over.hash ?? 'h1', url: 'http://x/own', init: {}, coded: over.coded, saved: over.saved, fields: over.fields ?? { workspace_document: { key: One.documentOf(key), value: key } } });
  const body = await response.json(); log.push([response.status, body]);
  if (response.status >= 500) return { kind: 'unknown', message: 'Not confirmed.' };
  if (!response.ok) return { kind: 'refused', message: body.error };
  return over.after ?? { kind: 'saved', hash: body.content_hash };
} }; };
const TAX = 'sheet-tax-interest:p:s', MARKET = 'revenue-curves:merchant';

test('one Save: all documents travel in one request and every editor reads back its own answer', async () => {
  const sent = [], tax = editor(TAX, 'Tax'), market = editor(MARKET, 'Revenue', { saved: async (hash) => ({ ok: true, mine: hash }) });
  const years = editor('opex-years', 'Costs', { fields: { opex_annual_exceptions_json: '{}', opex_annual_exceptions_base_token: 't' } });
  const order = []; let reread = 0;
  const report = await One.saveTogether([tax, market, years], ['Project'], 'h1', async (joint) => { sent.push(joint); order.push('sent'); assert.equal(One.afterJointSave(() => { reread += 1; }), true); One.afterJointSave(() => { reread += 1; }); return { kind: 'saved', hash: 'h2' }; });
  assert.deepEqual(sent, [{ workspace_documents: [{ key: 'interest_tax', value: TAX }, { key: 'merchant_curve', value: MARKET }], opex_annual_exceptions_json: '{}', opex_annual_exceptions_base_token: 't' }]);
  assert.deepEqual(report, { kind: 'saved', hash: 'h2' });
  assert.deepEqual([tax.log[0][1].content_hash, market.log[0][1].mine], ['h2', 'h2']);
  assert.equal(reread, 1, 'the workspace is read again once, after the last editor');
  assert.equal(One.afterJointSave(() => undefined), false);
  assert.equal(One.inJointSave(TAX), false);
});

test('one Save: a value an editor refuses itself, or an older project, means nothing is sent', async () => {
  for (const over of [{ stop: { kind: 'refused', message: 'Enter a rate.' } }, { hash: 'h0' }]) {
    const tax = editor(TAX, 'Tax', over), market = editor(MARKET, 'Revenue');
    const report = await One.saveTogether([tax, market], ['Costs'], 'h1', async () => assert.fail('nothing may be sent'));
    assert.deepEqual([report.kind, report.saved, report.notSaved, report.problems.map((p) => p.page)], ['refused', [], ['Costs', 'Tax', 'Revenue'], ['Tax']]);
    assert.equal(market.log[0][0], 422);
    if (over.hash) assert.deepEqual([tax.log[0][0], tax.log[0][1].reload], [409, true]);
  }
});

test('one Save: every refused part is named, a part without a fault is told it was held back', async () => {
  const tax = editor(TAX, 'Tax'), market = editor(MARKET, 'Revenue'), costs = editor('bess-costs', 'Battery costs', { coded: true });
  const problem = (document, page, over = {}) => ({ document, page, code: 'BAD', message: `${page} wrong.`, reload: false, ...over });
  const report = await One.saveTogether([tax, market, costs], [], 'h1', async () => ({ kind: 'refused', message: 'x', problems: [problem('interest_tax', 'Tax'),
    problem('bess_costs', 'Costs', { code: 'BESS_COST_CONVERSION_ACK_REQUIRED', detail: { acknowledge: 'a', preview: {} } })] }));
  assert.deepEqual(report.problems, [{ page: 'Tax', message: 'BAD: Tax wrong.' }, { page: 'Costs', message: 'BESS_COST_CONVERSION_ACK_REQUIRED: Costs wrong.' }]);
  assert.equal(market.log[0][1].code, 'NOTHING_SAVED');
  assert.deepEqual([costs.log[0][0], costs.log[0][1].error, costs.log[0][1].acknowledge], [409, 'BESS_COST_CONVERSION_ACK_REQUIRED', 'a']);
});

test('one Save: a missing answer stays open until every part was read again', async () => {
  const tax = editor(TAX, 'Tax'), market = editor(MARKET, 'Revenue');
  const lost = await One.saveTogether([tax, market], ['Project'], 'h1', async () => ({ kind: 'unknown', message: 'No answer.' }));
  assert.deepEqual([lost.kind, lost.saved, lost.open], ['unknown', [], ['changes', MARKET, TAX]]);
  const unread = await One.saveTogether([editor(TAX, 'Tax'), editor(MARKET, 'Revenue', { after: { kind: 'unknown', message: 'Not read.' } })], [], 'h1', async () => ({ kind: 'saved', hash: 'h2' }));
  assert.deepEqual([unread.kind, unread.hash, unread.saved, unread.notSaved, unread.open], ['unknown', 'h2', ['Tax'], ['Revenue'], [MARKET]]);
  const verdict = async (...kinds) => (await One.checkTogether(kinds.map((kind) => async () => ({ kind, message: '' })))).kind;
  assert.deepEqual([await verdict('saved', 'saved'), await verdict('saved', 'not_saved'), await verdict('not_saved', 'unknown')], ['saved', 'not_saved', 'unknown']);
});

test('one Save: one part that cannot be read, or a request that breaks, never leaves an editor waiting', { timeout: 5000 }, async () => {
  const broken = editor(MARKET, 'Revenue', { saved: async () => { throw new Error('Failed to fetch'); } }), tax = editor(TAX, 'Tax');
  const report = await One.saveTogether([tax, broken], ['Project'], 'h1', async () => ({ kind: 'saved', hash: 'h2' }));
  assert.deepEqual([report.kind, report.hash, report.saved, report.open], ['unknown', 'h2', ['Project', 'Tax'], [MARKET]]);
  assert.deepEqual([tax.log[0][0], broken.log[0][0]], [200, 503]);
  const both = [editor(TAX, 'Tax'), editor(MARKET, 'Revenue')];
  const lost = await One.saveTogether(both, [], 'h1', async () => { throw new Error('Failed to fetch'); });
  assert.deepEqual([lost.kind, lost.open, both.map((e) => e.log[0][0])], ['unknown', ['changes', MARKET, TAX], [503, 503]]);
  assert.equal(One.inJointSave(TAX), false);
});

test('one Save: a part that answered is not asked again and its answer still counts', async () => {
  const seen = [];
  const first = await One.checkTogether([async () => ({ kind: 'not_saved', message: 'Changed elsewhere.' }), async () => ({ kind: 'unknown', message: 'No answer.' })], [], (i, r) => seen.push([i, r.kind]));
  assert.deepEqual([first.kind, seen], ['unknown', [[0, 'not_saved'], [1, 'unknown']]]);
  const next = await One.checkTogether([async () => ({ kind: 'saved' })], [{ kind: 'not_saved', message: 'Changed elsewhere.' }]);
  assert.deepEqual(next, { kind: 'not_saved', message: 'Changed elsewhere.' });      // never a false "saved"
});

test('one Save: only what the server lists joins; an older server keeps the fixed order', () => {
  assert.equal(One.canJoin({ key: TAX }, []), false);
  assert.equal(One.canJoin({ key: TAX }, ['interest_tax']), true);
  assert.equal(One.canJoin({ key: 'bess-contract' }, ['interest_tax']), false);
  assert.equal(One.canJoin({ key: 'capex-profile' }, ['interest_tax']), false);
  assert.equal(One.canJoin({ key: 'opex-years' }, ['interest_tax']), true);
  assert.deepEqual(['cost-contingency-p-capex', 'cost-contingency-p-opex'].map(One.documentOf), ['contingency_capex', 'contingency_opex']);
  assert.equal(One.canJoin({ key: 'capex-profile', joins: true }, ['interest_tax']), true);      // released on the server
  assert.equal(One.canJoin({ key: 'capex-profile', joins: false }, ['interest_tax']), false);
  assert.equal(One.canJoin({ key: 'capex-profile', joins: true }, []), false);
});

test("a name somebody typed is never changed or removed from a sentence", () => {
  assert.equal(Plain.plainWords('Scenario "CAPEX_HIGH_1" was saved with its CAPEX.'), 'Scenario "CAPEX_HIGH_1" was saved with its building cost.');
  assert.equal(Plain.plainMessage('SCENARIO_NAME_TAKEN: The name "OPEX" is already used by another scenario.').text, 'The name "OPEX" is already used by another scenario.');
});

test("costs by year: what the server stores in another form is still the same value", () => {
  assert.equal(Years.sameText("12,5", "12.5"), true);
  assert.equal(Years.sameText("12,5", "125"), false);
  assert.deepEqual(Years.asStored({ "f|a": "1", "l|a": "4", "y|a|2": "0", "y|a|3": "" }), { "l|a": "4", "y|a|2": "0" });
});

test('how the server saves: unknown and unreadable answers are never an older server', () => {
  const ok = (save_all, over = {}) => Cap.readSupport({ ok: true, project: { code: 'p' }, save_all, ...over }, 'p');
  const full = { available: true, url: '/s', csrf_token: 't', workspace_documents: ['interest_tax'] };
  assert.equal(ok(full).state, 'together');
  assert.deepEqual(Cap.offeredBy(ok(full)), ['interest_tax']);
  assert.equal(ok({ ...full, workspace_documents: undefined }).state, 'in_order');
  assert.equal(ok(undefined).state, 'in_order');
  assert.deepEqual([ok({ available: false, reason: 'Read only.' }).state, ok({ available: false, reason: 'Read only.' }).reason], ['refused', 'Read only.']);
  for (const bad of [null, {}, { ok: false, code: 'SERVER_UNREACHABLE' }, { ok: true, project: { code: 'other' }, save_all: full }]) assert.equal(Cap.readSupport(bad, 'p').state, 'failed');
  for (const bad of ['yes', { ...full, workspace_documents: 'interest_tax' }, { ...full, workspace_documents: [1] }, { ...full, workspace_documents: null }, { ...full, url: '' }, { ...full, csrf_token: undefined }, { available: 'true' }]) assert.equal(ok(bad).state, 'failed');
  assert.deepEqual([Cap.offeredBy({ state: 'loading' }), Cap.offeredBy({ state: 'failed' }), Cap.capabilityOf({ state: 'loading' })], [[], [], null]);
});

test('what is said before a Save that needs more than one request', () => {
  const plan = (together, after, left = []) => Cap.planText({ together, after, left });
  assert.equal(plan(['Project', 'Tax'], []), null);
  assert.equal(plan([], ['Tax']), null);
  assert.equal(plan(['Project', 'Project', 'Tax'], ['Costs']), 'These changes cannot be saved in one step. First Project, Tax together, then one after the other: Costs. If one is refused, the ones before it stay saved.');
  assert.equal(plan([], ['Tax', 'Funding']), 'These changes cannot be saved in one step. One after the other: Tax, Funding. If one is refused, the ones before it stay saved.');
  assert.equal(plan(['Tax'], [], ['Financing']), 'Not part of this save: Financing. Finish or cancel it on its page.');
});

test('one Save: after a missing answer the record of the server decides, a later change by someone else is not "not saved"', async () => {
  const seen = [], part = (kind) => async () => { seen.push([One.madeHere('h2'), One.madeHere('h3')]); return { kind }; };
  const record = async () => ({ kind: 'saved', hash: 'h2', recorded: true });
  assert.deepEqual(await One.checkTogether([record, part('saved')]), { kind: 'saved' });
  assert.deepEqual(seen, [[true, false]], 'a newer version is not taken for this page\'s own');
  assert.deepEqual([One.madeHere('h3')], [true]);
  assert.deepEqual(await One.checkTogether([record, part('not_saved'), part('saved')]), { kind: 'settled', message: One.SAVED_THEN_CHANGED });
  assert.equal((await One.checkTogether([async () => ({ kind: 'settled', message: 'Changed again.', recorded: true }), part('saved')])).message, 'Changed again.');
  assert.equal((await One.checkTogether([async () => ({ kind: 'not_saved' }), part('saved')])).kind, 'not_saved');
  assert.equal((await One.checkTogether([record, part('unknown')])).kind, 'unknown');
  assert.deepEqual(await One.checkTogether([part('not_saved')], [{ kind: 'saved', hash: 'h2', recorded: true }]), { kind: 'settled', message: One.SAVED_THEN_CHANGED });
});

test('owners alone: the limit is asked, one document leaves, and the loan can come back', () => {
  const { Doc, Pays } = M;
  const saved = Doc.draftFromProjection(OWNERS());
  const alone = { ...saved, ...Pays.chooseLoan(true, saved) };
  assert.equal(Doc.buildConfigDoc(alone).ok, false);                                  // missing is not zero
  const doc = Doc.buildConfigDoc({ ...alone, ownerLimitKeur: '32000' }).doc;
  assert.equal(doc.senior_facility, 'NONE'); assert.equal(doc.shl.timing_basis, 'COD_RELATIVE'); assert.equal(doc.owner_limit_keur, 32000); assert.equal('remainder_payer' in doc, false);
  assert.deepEqual(Doc.draftFromProjection({ ...OWNERS(), config: doc }).ownerLimitKeur, '32000');
  assert.deepEqual(Doc.buildConfigDoc({ ...alone, ownerLimitKeur: '32000', ...Pays.chooseLoan(false, saved) }).doc, OWNERS().config);
});

// ── a battery plan with its own values for every hour ──
const START = '2031-01-01T00:00:00Z', END = '2031-01-03T00:00:00Z';
const hourLines = (n = 48, sell = (i) => 100 + i / 4) => Array.from({ length: n }, (_, i) => `2031-01-0${1 + Math.floor(i / 24)} ${String(i % 24).padStart(2, '0')}:00,0,0,0,30.5,${sell(i)},2,1,1`);
const readBack = (lines, end = END) => Hours.readHours(lines.join('\n'), START, end);

test('hours are read strictly: every hour once, in order, in UTC', () => {
  const good = readBack(['Time UTC,a,b,c,d,e,f,g,h', ...hourLines()]);
  assert.equal(good.ok, true); assert.equal(good.rows.length, 48); assert.deepEqual(good.rows[5], ['0', '0', '0', '30.5', '101.25', '2', '1', '1']);
  const l = hourLines(), at = (i, text) => l.map((x, k) => (k === i ? text : x));
  for (const [lines, says] of [
    [[...l.slice(0, 5), ...l.slice(6)], /Line 6: the hour 2031-01-01 05:00 UTC is missing/], [[...l.slice(0, 5), ...l.slice(4)], /twice or out of order/],
    [[l[1], l[0], ...l.slice(2)], /missing/], [l.slice(0, 40), /ends at 2031-01-02 15:00/], [[...l, l[47].replace('01-02 23', '01-03 00')], /after the last hour/],
    [at(3, l[3].replace('30.5', '')), /empty box is not zero/], [at(3, l[3].replace('30.5', '-1')), /not a number from zero/], [at(3, l[3].replace('30.5', 'NaN')), /not a number/],
    [at(3, l[3].replace('30.5', '1e3')), /not a number/], [at(3, l[3] + ',1'), /has 10 columns/], [at(3, l[3].replace(/1$/, 'yes')), /write 1 when/],
    [at(3, l[3].replace('2031-01-01 03:00', '01/02/2031 03:00')), /cannot be read/], [at(3, l[3].replace('03:00', '03:00+01:00')), /cannot be read/], [at(3, l[3].replace('2031-01-01 03:00', '2031-02-30 03:00')), /cannot be read/],
    [[], /no hours/]]) { const r = readBack(lines); assert.equal(r.ok, false, String(says)); assert.match(r.message, says); }
});

test('a decimal comma is read only when it is certain', () => {
  const semi = hourLines().map((x) => x.replaceAll(',', ';').replaceAll('.', ','));
  const r = readBack(['sep=;', 'Time;b;c;d;e;f;g;h;i', ...semi]);
  assert.equal(r.ok && r.comma, true); assert.equal(r.rows[1][3], '30.5');
  assert.match(readBack([...semi.slice(0, 47), semi[47].replace('30,5', '30.5')]).message, /comma and numbers with a point/);
  assert.match(readBack(hourLines(48, () => 1).map((x) => x.replaceAll(',', ';').replace('30.5', '1,234'))).message, /two things/);
  assert.equal(readBack(hourLines().map((x) => x.replaceAll(',', '\t').replace('2031-01-01', '1.1.2031').replace('2031-01-02', '2.1.2031'))).ok, true);
});

test('packed hours come back as they were and the file with all hours can be read again', async () => {
  const { rows } = readBack(hourLines());
  const packed = await Hours.packHours(rows, START, 'Own hours');
  assert.deepEqual(Hours.unpackHours(packed), rows);
  assert.deepEqual(packed.columns.import_charge_eur_mwh, { places: 0, width: 0, text: 'C' });
  assert.equal(packed.sha256, '4bcc943f4542b9015c6a7cd1de29937d90dc427fe7170cd9e7fe7141a7ea0836');      // the same as the server makes (tests/test_bess_hourly_columns.py)
  for (const comma of [false, true]) assert.deepEqual(Hours.readHours(Hours.hoursFile(rows, START, comma), START, END).rows, rows);
  await assert.rejects(Hours.packHours([['0', '0', '0', '0.123456789012345678', '0', '0', '0', '1']], START, 'x'), /Nothing was rounded/);
});
