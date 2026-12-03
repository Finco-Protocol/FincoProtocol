import test from "node:test";
import assert from "node:assert/strict";
import { parseCellPrice, parsePastedAnnualPrices } from "../curvePaste.ts";

test("rejects Excel formulas and negative values", () => {
  for (const bad of ["=SUM(A1:A2)", "=10+20", "@SUM(1,2)", "+10", "-5", "NaN", "Infinity", "true"]) {
    const res = parseCellPrice(bad);
    assert.equal(res.ok, false, `Expected rejection for ${bad}`);
  }
  const zero = parseCellPrice("0");
  assert.equal(zero.ok, true);
  if (zero.ok) assert.equal(zero.value, 0);
});

test("parses 2-column TSV paste from Excel", () => {
  const res = parsePastedAnnualPrices("Year\tPrice\n2030\t75.12\n2031\t0\n2032\t81.50", [2030, 2031, 2032]);
  assert.equal(res.ok, true);
  if (res.ok) {
    assert.deepEqual(res.values, { 2030: "75.12", 2031: "0", 2032: "81.50" });
  }
});

test("rejects single-column paste with wrong row count", () => {
  const res = parsePastedAnnualPrices("70\n80", [2030, 2031, 2032]);
  assert.equal(res.ok, false);
});

test("rejects duplicate years and gaps", () => {
  assert.equal(parsePastedAnnualPrices("2030\t70\n2030\t71", [2030, 2031]).ok, false);
  assert.equal(parsePastedAnnualPrices("2030\t70\n2032\t72", [2030, 2031, 2032]).ok, false);
});
