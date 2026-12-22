// B1b: prices by calendar year pasted from Excel, checked before they reach the draft (pure). A price already in the money of its year
// is taken as it is. A price in the money of one fixed year is raised with one yearly rate the user types:
// price of year y = pasted price x (1 + rate) ^ (y - fixed year). Missing years stay missing; nothing is filled in between.
import { detectDelimiter, normaliseLabel, parseDelimitedChecked } from "../editing/costPaste";
import { readCell, type DecimalMark } from "./paste";

export type PriceTarget = "merchant" | "co2";
export interface PriceBasis { kind: "each_year" | "fixed_year"; year: string; rise: string }
export interface PriceCell { raw: string; pasted: string; value: string; error?: string }
export interface PriceRow { year: number | null; yearText: string; yearError?: string; cells: Partial<Record<PriceTarget, PriceCell>> }
export interface PriceCheck { targets: PriceTarget[]; rows: PriceRow[]; needsMark: boolean; problem: string | null }

const NAMES: Record<PriceTarget, string[]> = { merchant: ["market", "market price", "merchant", "merchant price", "price", "eur/mwh", "€/mwh", "eur mwh"], co2: ["co2", "co2 price", "certificate", "certificates"] };
const YEAR = ["year", "calendar year", "godina"];
const cleanName = (cell: string) => normaliseLabel(cell.replace(/[,(].*$/, ""));
const isName = (cell: string, names: readonly string[]) => names.some((n) => normaliseLabel(n) === normaliseLabel(cell) || normaliseLabel(n) === cleanName(cell));

/** Up to six decimals, without trailing zeros. The checked table shows exactly this text, and exactly this text goes to the draft. */
export const priceText = (value: number): string => value.toFixed(6).replace(/\.?0+$/, "");

export function readBasis(basis: PriceBasis): { ok: true; toYear: (price: number, year: number) => number } | { ok: false; message: string } {
  if (basis.kind === "each_year") return { ok: true, toYear: (price) => price };
  const rise = readCell({ id: "rise", label: "Rise", kind: "number", units: ["%"] }, basis.rise, "typed");
  if (!/^\d{4}$/.test(basis.year.trim()) || Number(basis.year) < 1900 || Number(basis.year) > 2200) return { ok: false, message: "Type the year whose money the prices are in, for example 2026." };
  if (!rise.ok || rise.value === "") return { ok: false, message: rise.ok ? "Type the yearly rise in %. 0 means the price stays the same." : rise.message };
  if (Number(rise.value) > 50) return { ok: false, message: "Use a yearly rise from 0 to 50 %." };
  const from = Number(basis.year), rate = Number(rise.value) / 100;
  return { ok: true, toYear: (price, year) => price * (1 + rate) ** (year - from) };
}

/**
 * `years` are the calendar years that can be edited, per destination. `only` is the destination of a paste without column names.
 * The first column is the year; one column of prices without years is accepted only when it has one price for each year shown.
 */
export function checkPrices(text: string, years: Readonly<Record<PriceTarget, readonly number[]>>, only: PriceTarget, mark: DecimalMark | null, basis: PriceBasis): PriceCheck {
  const none = (problem: string): PriceCheck => ({ targets: [], rows: [], needsMark: false, problem });
  if (text.trim() === "") return none("Paste the prices first.");
  if (text.length > 100_000) return none("This is too much text for one paste.");
  const d = detectDelimiter(text);
  const { rows: raw, malformedQuotes } = parseDelimitedChecked(text, d === "tab" ? "\t" : d);
  if (malformedQuotes) return none("A quotation mark is not closed. Copy the cells again.");
  const table = raw.filter((r) => r.some((c) => c.trim() !== "")).map((r) => { const out = [...r]; while (out.length > 1 && out[out.length - 1].trim() === "") out.pop(); return out; });
  if (!table.length) return none("Paste the prices first.");
  const named = !/^\d/.test(table[0][0].trim()) && table[0].some((c) => isName(c, YEAR) || isName(c, NAMES.merchant) || isName(c, NAMES.co2));
  const body = named ? table.slice(1) : table;
  if (!body.length) return none("There are column names but no prices.");
  if (body.length > 100) return none("Paste at most 100 years at once.");
  let targets: PriceTarget[], withYear: boolean;
  if (named) {
    withYear = isName(table[0][0], YEAR);
    targets = [];
    for (const cell of table[0].slice(withYear ? 1 : 0)) {
      const hit = isName(cell, NAMES.co2) ? "co2" : isName(cell, NAMES.merchant) ? (/^(price|eur|€)/i.test(cell.trim()) ? only : "merchant") : null;
      if (!hit) return none(`Unknown column: ${cell.trim() || "without a name"}. Use Year, Market price or CO2 price.`);
      if (targets.includes(hit)) return none("A price column is there twice.");
      targets.push(hit);
    }
    if (!targets.length) return none("There is no price column.");
  } else {
    withYear = body[0].length > 1;
    if (body[0].length > 2) return none("Add column names when you paste more than one price column: Year, Market price, CO2 price.");
    targets = [only];
  }
  const width = targets.length + (withYear ? 1 : 0);
  const odd = body.findIndex((r) => r.length !== width);
  if (odd >= 0) return none(`Row ${odd + 1} has ${body[odd].length} cells instead of ${width}. A comma may be read as a column: copy the cells from Excel.`);
  if (!withYear && (targets.length > 1 || body.length !== years[targets[0]].length)) {
    return none(`Add the year in the first column. There are ${body.length} prices for ${years[targets[0]].length} years.`);
  }
  const money = readBasis(basis);
  let needsMark = false, problem: string | null = money.ok ? null : money.message;
  const seen = new Set<number>();
  const rows = body.map((cells, i): PriceRow => {
    const yearText = withYear ? cells[0].trim() : String(years[targets[0]][i]);
    const whole = /^(1[89]|2[01])\d\d(\.0+)?$/.test(yearText) || yearText === "2200" ? Math.trunc(Number(yearText)) : null;
    const row: PriceRow = { year: whole, yearText, cells: {} };
    if (whole === null) row.yearError = "Use a calendar year, for example 2031.";
    else if (seen.has(whole)) row.yearError = `${whole} is there twice.`;
    else if (!targets.every((t) => years[t].includes(whole))) row.yearError = `${whole} cannot be entered here.`;
    if (whole !== null) seen.add(whole);
    targets.forEach((target, c) => {
      const text0 = cells[c + (withYear ? 1 : 0)];
      const read = readCell({ id: target, label: "Price", kind: "number", units: ["€/MWh", "EUR/MWh", "€", "EUR"] }, text0, mark);
      const cell: PriceCell = { raw: text0, pasted: read.ok ? read.value : "", value: "" };
      if (!read.ok) { cell.error = read.message; if (read.twoMeanings) needsMark = true; }
      else if (read.value === "") cell.error = "The price is missing. 0 is a price.";
      else if (whole !== null && money.ok) cell.value = basis.kind === "each_year" ? read.value : priceText(money.toYear(Number(read.value), whole));
      row.cells[target] = cell;
    });
    if (problem === null) problem = row.yearError ? `Row ${i + 1}: ${row.yearError}` : targets.map((t) => row.cells[t]?.error).filter(Boolean).map((e) => `Row ${i + 1}, ${yearText}: ${e}`)[0] ?? null;
    return row;
  });
  return { targets, rows, needsMark, problem };
}
