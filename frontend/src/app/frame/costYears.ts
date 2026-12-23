// B1b: running costs by year, the draft (pure). One flat list of typed texts: "y|line|3" the amount entered by hand for year 3,
// "f|line" and "l|line" the first and the last year. Nothing is escalated, added up or spread here; those figures come from the server.
import { readCell } from "./paste";

export interface HandAmount { line_key: string; year: number; amount_keur: number }
export interface ActiveYears { line_key: string; first_year: number; last_year: number | null }
export type Draft = Record<string, string>;

export const amountKey = (line: string, year: number) => `y|${line}|${year}`;
export const firstKey = (line: string) => `f|${line}`;
export const lastKey = (line: string) => `l|${line}`;

export function draftFrom(overrides: readonly HandAmount[], active: readonly ActiveYears[]): Draft {
  const out: Draft = {};
  for (const o of overrides) out[amountKey(o.line_key, o.year)] = String(o.amount_keur);
  for (const a of active) { out[firstKey(a.line_key)] = String(a.first_year); if (a.last_year !== null) out[lastKey(a.line_key)] = String(a.last_year); }
  return out;
}

const textOf = (draft: Draft, key: string) => (draft[key] ?? "").trim();
/** Same amount or year; "12" and "12.0" are one value, empty is only equal to empty. */
export const sameText = (a: string, b: string) => a.trim() === b.trim() || (a.trim() !== "" && b.trim() !== "" && figure(a) === figure(b));
function figure(text: string): number { const read = readCell({ ...AMOUNT, units: [] }, text.trim(), "typed"); return read.ok ? Number(read.value) : NaN; }
/** A draft as the server stores it: a first year of 1 says nothing on its own, and a last year alone starts in year 1. */
export const asStored = (draft: Draft): Draft => Object.fromEntries(Object.entries(draft).filter(([k, v]) => v.trim() !== "" && !(k.startsWith("f|") && Number(v) === 1)));

export const changedKeys = (saved: Draft, draft: Draft): string[] =>
  Array.from(new Set([...Object.keys(saved), ...Object.keys(draft)])).filter((k) => !sameText(textOf(saved, k), textOf(draft, k)));

/** First and last year of a line; an empty box means the first or the last year of operation. Null while a box is wrong. */
export function yearsOf(draft: Draft, line: string, horizon: number): { first: number; last: number | null } | null {
  const read = (text: string) => (/^\d{1,3}$/.test(text) && Number(text) >= 1 && Number(text) <= horizon ? Number(text) : null);
  const f = textOf(draft, firstKey(line)), l = textOf(draft, lastKey(line));
  const first = f === "" ? 1 : read(f), last = l === "" ? null : read(l);
  return first === null || (l !== "" && last === null) || (last !== null && last < first) ? null : { first, last };
}

export const isUsed = (years: { first: number; last: number | null } | null, year: number) =>
  years === null || (year >= years.first && (years.last === null || year <= years.last));

/** Years with an amount entered by hand that the first and last year leave out. */
export function setAside(draft: Draft, line: string, horizon: number): Array<{ year: number; text: string }> {
  const years = yearsOf(draft, line, horizon);
  return Array.from({ length: horizon }, (_, i) => i + 1).filter((y) => textOf(draft, amountKey(line, y)) !== "" && !isUsed(years, y))
    .map((year) => ({ year, text: textOf(draft, amountKey(line, year)) }));
}

const AMOUNT = { id: "amount", label: "Amount", kind: "number" as const, units: ["EUR"] };

export function errorOf(draft: Draft, key: string, horizon: number): string | null {
  const text = textOf(draft, key);
  if (text === "") return null;
  if (key.startsWith("y|") && Number(key.split("|")[2]) > horizon) return `The project runs for ${horizon} years. Clear this amount.`;
  if (key.startsWith("y|")) { const read = readCell({ ...AMOUNT, units: [] }, text, "typed"); return read.ok ? null : read.message; }
  if (!/^\d{1,3}$/.test(text) || Number(text) < 1 || Number(text) > horizon) return `Use a year of operation from 1 to ${horizon}.`;
  const line = key.slice(2);
  return key.startsWith("l|") && yearsOf(draft, line, horizon) === null && yearsOf({ ...draft, [key]: "" }, line, horizon) !== null
    ? "The last year cannot be before the first year." : null;
}

export function toRequest(draft: Draft): { overrides: HandAmount[]; active_years: ActiveYears[] } {
  const overrides: HandAmount[] = [], lines = new Set<string>();
  for (const key of Object.keys(draft)) {
    const text = textOf(draft, key);
    if (text === "") continue;
    const [kind, line, year] = key.split("|");
    if (kind !== "y") { lines.add(line); continue; }
    const read = readCell({ ...AMOUNT, units: [] }, text, "typed");
    if (read.ok) overrides.push({ line_key: line, year: Number(year), amount_keur: Number(read.value) });
  }
  return { overrides, active_years: Array.from(lines).sort().map((line) => ({ line_key: line,
    first_year: Number(textOf(draft, firstKey(line)) || "1"), last_year: textOf(draft, lastKey(line)) === "" ? null : Number(textOf(draft, lastKey(line))) })) };
}
