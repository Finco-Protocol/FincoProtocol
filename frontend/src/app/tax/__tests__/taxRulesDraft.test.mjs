import assert from "node:assert/strict";
import test from "node:test";
import { build } from "esbuild";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
const dir = await mkdtemp(join(tmpdir(), "finco-tax-rules-"));
const outfile = join(dir, "taxRulesDraft.mjs");
await build({ entryPoints: [new URL("../taxRulesDraft.ts", import.meta.url).pathname], outfile, bundle: true, platform: "node", format: "esm" });
const T = await import(pathToFileURL(outfile));
test.after(() => rm(dir, { recursive: true, force: true }));

const saved = JSON.stringify({ version: 1, at_the_end: "leave", write_off_pct: { civil_grid: 5 }, rows: [
  { from_year: 2030, rate_kind: "by_profit", bands: [{ up_to_keur: 100, pct: 9 }, { up_to_keur: null, pct: 15 }], loss_years: 5, source: "Example", owner_rate_cap_pct: 5, owner_loan_ratio: null,
    interest_limit: { ebitda_pct: 30, floor_keur: 3000, carry_years: 3 } }] });
const classes = [{ key: "civil_grid", label: "Building work and grid" }];

test("a saved document comes back unchanged", () => {
  const d = T.draftOf(saved);
  assert.equal(T.documentOf(d, classes), saved);
  assert.deepEqual(T.problemsOf(d, classes), []);
  assert.equal(T.documentOf(T.draftOf(""), classes), "");
  assert.equal(T.draftOf("{"), null);
});

test("an empty value is named and never becomes 0", () => {
  const d = T.draftOf(saved);
  d.rows[0].bands[0].pct = ""; d.rows[0].losses = "1.5"; d.rows[0].source = " "; d.rows[0].floor = ""; d.writeOff = {};
  d.rows.push({ ...T.emptyRow("2030"), losses: "5", source: "x", bands: [{ upTo: "", pct: "10" }] });
  const text = T.problemsOf(d, classes).join("\n");
  for (const words of ["tax rate from 0 to 100", "whole years a loss", "where these rules come from", "always counts", "Building work and grid", "years must grow"]) assert.ok(text.includes(words), words);
  assert.equal(JSON.parse(T.documentOf(d, classes)).rows[0].bands[0].pct, null);
  assert.equal(T.numberOf("1 200,5"), 1200.5);
  assert.equal(T.numberOf("abc"), null);
});
