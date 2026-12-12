import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

// Batch C1: the pure helpers around the explicit "Standard lines" action. The server decides what is addable; the client only groups,
// selects and verifies. A created line that the fresh saved projection cannot show must never be reported as added.
const output = await mkdtemp(join(tmpdir(), 'finco-standard-lines-test-'));
await build({
  stdin: { contents: `export * from './standardLines';`, resolveDir: new URL('..', import.meta.url).pathname, loader: 'ts' },
  bundle: true, outfile: join(output, 'standardLines.mjs'), format: 'esm', platform: 'node',
});
const S = await import(pathToFileURL(join(output, 'standardLines.mjs')));
test.after(() => rm(output, { recursive: true, force: true }));

const row = (code, group, addable, status = addable ? 'ADD' : 'PRESENT') => ({ code, label: code, sheet: 'opex', parent_group: group, template_line_id: `x:${code}`, status, detail: '', addable, amount_keur: 0, inflation_pct: 0, overlap_note: null });

test('only addable rows are grouped, keeping the server order and merging adjacent rows of one group', () => {
  const groups = S.groupAddable([row('B.03.01', 'B.03', true), row('B.03.02', 'B.03', true), row('B.04.01', 'B.04', false), row('B.05.01', 'B.05', true)]);
  assert.deepEqual(groups.map((g) => [g.group, g.rows.map((r) => r.code)]), [['B.03', ['B.03.01', 'B.03.02']], ['B.05', ['B.05.01']]]);
});

test('selection can never include a row the server did not mark addable', () => {
  const rows = [row('B.03.01', 'B.03', true), row('B.04.01', 'B.04', false)];
  assert.deepEqual(S.selectedAddable(rows, new Set(['B.03.01', 'B.04.01', 'B.99.99'])), ['B.03.01']);
  assert.deepEqual(S.selectedAddable(rows, new Set()), []);
});

test('added is proven only when the fresh saved lines contain every created id', () => {
  const created = [{ sub_line_id: 'a' }, { sub_line_id: 'b' }];
  assert.equal(S.allCreatedPresent(created, [{ sub_line_id: 'a' }, { sub_line_id: 'b' }, { sub_line_id: 'c' }]), true);
  assert.equal(S.allCreatedPresent(created, [{ sub_line_id: 'a' }]), false);
  assert.equal(S.allCreatedPresent([], []), true);
});

test('a transport failure is UNKNOWN (never retried) and a typed refusal keeps the server message', async () => {
  const apply = { url: '/x', method: 'form', csrf_token: 't', content_hash: 'h', workbook_version: 'v' };
  globalThis.fetch = async () => { throw new TypeError('network'); };
  const unknown = await S.addStandardLines({ project: 'P', sheet: 'opex', codes: ['B.03.01'], apply });
  assert.equal(unknown.kind, 'unknown');
  let calls = 0, sent = '';
  globalThis.fetch = async (_url, init) => { calls += 1; sent = String(init.body); return new Response(JSON.stringify({ ok: false, code: 'STALE_WORKBOOK', message: 'The workbook changed. Nothing was changed.' }), { status: 409, headers: { 'content-type': 'application/json' } }); };
  const refused = await S.addStandardLines({ project: 'P', sheet: 'opex', codes: ['B.03.01', 'B.03.02'], apply });
  assert.deepEqual([refused.kind, refused.code, refused.status], ['refused', 'STALE_WORKBOOK', 409]);
  assert.equal(calls, 1);
  const params = new URLSearchParams(sent);
  assert.deepEqual(params.getAll('codes'), ['B.03.01', 'B.03.02']);
  assert.equal(params.get('confirm'), '1');
  globalThis.fetch = async () => new Response('<html>login</html>', { status: 200, headers: { 'content-type': 'text/html' } });
  assert.equal((await S.addStandardLines({ project: 'P', sheet: 'opex', codes: ['B.03.01'], apply })).kind, 'unknown');
});
