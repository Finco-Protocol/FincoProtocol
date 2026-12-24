// The tax rules by year as the user types them, and the document that is saved. No tax is calculated here; the server checks every value again.
export interface Band { upTo: string; pct: string }
export interface RowDraft {
  year: string; kind: "single" | "by_revenue" | "by_profit"; bands: Band[]; losses: string; source: string;
  ownerRate: string; ownerRatio: string; limited: boolean; ebitda: string; floor: string; carry: string;
}
export interface RulesDraft { rows: RowDraft[]; ownWriteOff: boolean; writeOff: Record<string, string>; atTheEnd: "write_off" | "leave" }

const text = (v: unknown) => (typeof v === "number" ? String(v) : "");
/** A comma as the decimal sign is accepted; an empty or unreadable value is `null`, never 0. */
export const numberOf = (v: string): number | null => {
  const s = v.trim().replace(/\s/g, "").replace(",", ".");
  return s === "" || !Number.isFinite(Number(s)) ? null : Number(s);
};

export const emptyRow = (year: string): RowDraft => ({
  year, kind: "single", bands: [{ upTo: "", pct: "" }], losses: "", source: "", ownerRate: "", ownerRatio: "", limited: false, ebitda: "", floor: "", carry: "" });

/** `null` for a saved text this page cannot show in full; it is then left as it is. */
export function draftOf(saved: string): RulesDraft | null {
  if (!saved.trim()) return { rows: [], ownWriteOff: false, writeOff: {}, atTheEnd: "write_off" };
  try {
    const d = JSON.parse(saved);
    const draft: RulesDraft = {
      atTheEnd: d.at_the_end, ownWriteOff: Object.keys(d.write_off_pct).length > 0,
      writeOff: Object.fromEntries(Object.entries(d.write_off_pct).map(([k, v]) => [k, text(v)])),
      rows: d.rows.map((r: Record<string, any>): RowDraft => ({
        year: text(r.from_year), kind: r.rate_kind, bands: r.bands.map((b: Record<string, unknown>) => ({ upTo: text(b.up_to_keur), pct: text(b.pct) })),
        losses: text(r.loss_years), source: r.source, ownerRate: text(r.owner_rate_cap_pct), ownerRatio: text(r.owner_loan_ratio),
        limited: r.interest_limit !== null, ebitda: text(r.interest_limit?.ebitda_pct), floor: text(r.interest_limit?.floor_keur), carry: text(r.interest_limit?.carry_years) })),
    };
    return draft;
  } catch { return null; }
}

/** What stops this draft from being saved, in words; one text per place. */
export function problemsOf(d: RulesDraft, classes: Array<{ key: string; label: string }>): string[] {
  const out: string[] = [];
  const years = d.rows.map((r) => numberOf(r.year));
  d.rows.forEach((r, i) => {
    const name = r.year.trim() ? `Rules from ${r.year.trim()}` : `Rules ${i + 1}`;
    const need = (v: string, what: string, high?: number, whole = false) => {
      const n = numberOf(v);
      if (n === null || n < 0 || (high !== undefined && n > high) || (whole && !Number.isInteger(n))) out.push(`${name}: enter ${what}.`);
    };
    const year = years[i];
    if (year === null || !Number.isInteger(year) || year < 1990 || year > 2200) out.push(`${name}: enter the first year.`);
    else if (i > 0 && years[i - 1] !== null && year <= (years[i - 1] as number)) out.push(`${name}: the years must grow from one set of rules to the next.`);
    r.bands.forEach((b, k) => {
      need(b.pct, "the tax rate from 0 to 100 %", 100);
      if (k < r.bands.length - 1) {
        need(b.upTo, "the amount up to which the rate applies");
        const before = k > 0 ? numberOf(r.bands[k - 1].upTo) : null, now = numberOf(b.upTo);
        if (before !== null && now !== null && now <= before) out.push(`${name}: each amount must be higher than the one before.`);
      }
    });
    need(r.losses, "for how many whole years a loss can be used", 100, true);
    if (r.ownerRate.trim()) need(r.ownerRate, "the highest interest rate from 0 to 100 %, or leave it empty", 100);
    if (r.ownerRatio.trim()) need(r.ownerRatio, "how many times the paid-in capital, or leave it empty", 1000);
    if (r.limited) { need(r.ebitda, "the share from 0 to 100 %", 100); need(r.floor, "the amount that always counts"); need(r.carry, "the whole years for unused interest", 100, true); }
    if (!r.source.trim()) out.push(`${name}: write where these rules come from.`);
  });
  if (d.rows.length && d.ownWriteOff) for (const c of classes) {
    const n = numberOf(d.writeOff[c.key] ?? "");
    if (n === null || n < 0 || n > 100) out.push(`${c.label}: enter the share written off each year, 0 if it is never written off.`);
  }
  return out;
}

/** The saved text of a draft; no rows means no rules, and the project keeps its one rate and limits. */
export function documentOf(d: RulesDraft, classes: Array<{ key: string }>): string {
  if (!d.rows.length) return "";
  const keys = new Set(classes.map((c) => c.key));
  return JSON.stringify({
    version: 1, at_the_end: d.atTheEnd,
    write_off_pct: d.ownWriteOff ? Object.fromEntries(Object.entries(d.writeOff).filter(([k]) => keys.has(k)).map(([k, v]) => [k, numberOf(v)])) : {},
    rows: d.rows.map((r) => ({
      from_year: numberOf(r.year), rate_kind: r.kind, bands: r.bands.map((b, i) => ({ up_to_keur: i === r.bands.length - 1 ? null : numberOf(b.upTo), pct: numberOf(b.pct) })),
      loss_years: numberOf(r.losses), source: r.source.trim(), owner_rate_cap_pct: numberOf(r.ownerRate), owner_loan_ratio: numberOf(r.ownerRatio),
      interest_limit: r.limited ? { ebitda_pct: numberOf(r.ebitda), floor_keur: numberOf(r.floor), carry_years: numberOf(r.carry) } : null })),
  });
}
