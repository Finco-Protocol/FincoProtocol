import assert from "node:assert/strict";
import test from "node:test";
import { readFile, writeFile, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import ts from "typescript";

const dir = await mkdtemp(join(tmpdir(), "finco-annual-energy-"));
for (const name of ["ModelWorkflowValidation", "annualEnergy"]) {
  const source = await readFile(new URL(`../${name}.ts`, import.meta.url), "utf8");
  const out = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2020 } }).outputText;
  await writeFile(join(dir, `${name}.mjs`), out.replace(/from "(\.\/[A-Za-z]+)"/g, 'from "$1.mjs"'));
}
const { hoursFromAnnualMwh } = await import(pathToFileURL(join(dir, "annualEnergy.mjs")));
test.after(() => rm(dir, { recursive: true, force: true }));

test("annual energy becomes full-load hours without display rounding", () => {
  assert.deepEqual(hoursFromAnnualMwh("100000", 40), { ok: true, hours: "2500" });
  assert.deepEqual(hoursFromAnnualMwh("70000", 50), { ok: true, hours: "1400" });
  const uneven = hoursFromAnnualMwh("100000", 35);
  assert.ok(Math.abs(Number(uneven.hours) * 35 - 100000) < 0.0001);
});

test("missing, zero, negative, impossible or non-numeric energy never yields hours", () => {
  for (const [mwh, mw] of [["", 40], ["0", 40], ["-5", 40], ["abc", 40], ["100000", 0], ["100000", -1], ["100000", NaN], ["350401", 40]]) {
    const result = hoursFromAnnualMwh(mwh, mw);
    assert.equal(result.ok, false, `${mwh} / ${mw}`);
    assert.ok(result.message);
  }
  assert.equal(hoursFromAnnualMwh("350400", 40).ok, true);
});
