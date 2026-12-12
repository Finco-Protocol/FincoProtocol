// Batch C2 — "Paste rows" planning for the CAPEX / OPEX line grid (pure, framework-free, no network).
//
// Reads bounded clipboard text (TSV, or `;` / `,` separated), maps every pasted row onto an EXISTING editable saved line
// by its exact (normalised) description - optionally narrowed by a stable group code - and returns a PREVIEW.  It never
// saves, never creates a line, never runs the model and never guesses:
//   * the money unit and the decimal mark must be DECLARED by the user (`null` = not declared yet: nothing can be staged);
//   * a blank amount is MISSING, never 0 (an explicit `0` is a value);
//   * a row that matches no saved line is listed as "needs explicit creation" and is never staged (row creation is a separate,
//     separately versioned command that cannot join the atomic Save All batch);
//   * ambiguous, duplicated, invalid, unknown-group and read-only rows BLOCK staging as a whole (all-or-nothing, like cell paste).
// Staging itself goes through the existing pending-change store; the existing atomic cost-line writer re-validates every value
// server-side on Save.  Timing is never touched here.
import { formatDecimal, parseDecimal, shift, sumDecimals, type DecimalSeparator } from "./decimal";
import { numberValidator } from "./grid";

export const PASTE_MAX_CHARS = 100_000;
export const PASTE_MAX_ROWS = 200;
export const PASTE_MAX_CELL_CHARS = 200;
/** Paste-only sanity guard (kEUR): a larger figure is almost certainly a unit or typing error.  Not a financial rule; the server still validates every value. */
export const PASTE_MAX_KEUR = 1e12;

export type PasteUnit = "kEUR" | "EUR";
export type PasteDecimalMark = "." | ",";

/** A saved line the paste may address (the grid builds these from the server payload; nothing here is invented). */
export interface PasteTarget {
  id: string;
  label: string;
  /** Stable group code, e.g. `C.01` / `B.02`. */
  group: string;
  /** Exact saved amount text in kEUR. */
  amount: string;
  /** Active, project writable and not locked. */
  editable: boolean;
  /** An unsaved (staged) amount for this line, if the user already typed or pasted one.  The preview compares against it, never silently drops it. */
  staged?: string;
}

export type PasteRowStatus =
  | "ready" | "unchanged" | "blank" | "invalid" | "unknown_group"
  | "ambiguous" | "duplicate" | "no_match" | "not_editable" | "undeclared";

/** Statuses that stop the whole paste from being staged. */
export const BLOCKING_STATUS: ReadonlySet<PasteRowStatus> = new Set(["invalid", "unknown_group", "ambiguous", "duplicate", "not_editable"]);

export interface PreviewRow {
  /** 1-based position among the pasted data rows. */
  index: number;
  label: string;
  group: string | null;
  /** The text as pasted. */
  amountText: string;
  status: PasteRowStatus;
  message: string;
  targetId?: string;
  /** Saved and proposed amounts in kEUR (plain decimal text). */
  oldKeur?: string;
  newKeur?: string;
}

export interface PastePreview {
  /** `null` when the text itself could not be read (empty / too large / too many rows / too many columns). */
  fatal: string | null;
  rows: PreviewRow[];
  delimiter: "tab" | ";" | ",";
  headerRow: boolean;
  /** Both the unit and the decimal mark have been declared. */
  declared: boolean;
  counts: Record<PasteRowStatus, number>;
  blocking: number;
  ready: number;
  /** Exact totals over the rows that would change (kEUR), display-only. */
  totals: { before: string; after: string; delta: string } | null;
  /** Staging is allowed: declared, nothing blocking, at least one row ready. */
  canStage: boolean;
  /** Short reason staging is not available (for the disabled button). */
  stageBlockedReason: string;
}

export const normaliseLabel = (text: string): string => text.normalize("NFKC").toLowerCase().replace(/\s+/g, " ").trim();
export const normaliseGroup = (text: string): string => text.normalize("NFKC").toUpperCase().replace(/\s+/g, "").trim();

const HEADER_LABEL = new Set(["label", "description", "line", "name", "line item", "item"]);
const HEADER_AMOUNT = new Set(["amount", "value", "cost", "keur", "eur", "k€", "€"]);
/** A header that explicitly names the amount unit: `kEUR`, `EUR`, `k€`, `€`, or `Amount (kEUR)` / `Amount [EUR]`.  A generic `Amount` / `Cost` declares nothing (never guessed). */
const HEADER_AMOUNT_UNIT = /^(?:(?:amount|value|cost)\s*[(\[]\s*)?(k€|keur|€|eur)(?:\s*[)\]])?$/i;
const isAmountHeader = (cell: string): boolean => HEADER_AMOUNT.has(cell) || /^(?:amount|value|cost)\s*[(\[]\s*(?:k€|keur|€|eur)\s*[)\]]$/i.test(cell);
export function headerUnit(cell: string): PasteUnit | null {
  const m = HEADER_AMOUNT_UNIT.exec(cell.normalize("NFKC").trim());
  if (!m) return null;
  return /^k/i.test(m[1]) ? "kEUR" : "EUR";
}
const HEADER_GROUP = new Set(["group", "group code", "code", "category"]);

/** RFC-4180-style delimited reader (quoted cells may hold the delimiter, quotes and line breaks). */
export function parseDelimited(text: string, delimiter: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [], cell = "", quoted = false, started = false;
  const pushCell = () => { row.push(cell); cell = ""; started = false; };
  const pushRow = () => { pushCell(); rows.push(row); row = []; };
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"') { if (text[i + 1] === '"') { cell += '"'; i += 1; } else quoted = false; }
      else cell += ch;
    } else if (ch === '"' && !started && cell === "") { quoted = true; started = true; }
    else if (ch === delimiter) pushCell();
    else if (ch === "\r") { if (text[i + 1] === "\n") i += 1; pushRow(); }
    else if (ch === "\n") pushRow();
    else { cell += ch; started = true; }
  }
  if (cell !== "" || row.length > 0 || started) pushRow();
  while (rows.length > 0 && rows[rows.length - 1].every((c) => c.trim() === "")) rows.pop();
  return rows;
}

/** Like `parseDelimited`, but reports quotes that would make the cell boundaries ambiguous: an unterminated quoted cell, or text glued to a closing quote. */
export function parseDelimitedChecked(text: string, delimiter: string): { rows: string[][]; malformedQuotes: boolean } {
  let malformed = false, quoted = false, justClosed = false, atCellStart = true;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"') { if (text[i + 1] === '"') i += 1; else { quoted = false; justClosed = true; } }
      continue;
    }
    if (justClosed && ch !== delimiter && ch !== "\r" && ch !== "\n") malformed = true;
    justClosed = false;
    if (ch === '"' && atCellStart) { quoted = true; atCellStart = false; }
    else atCellStart = ch === delimiter || ch === "\r" || ch === "\n";
  }
  if (quoted) malformed = true;
  return { rows: parseDelimited(text, delimiter), malformedQuotes: malformed };
}

/** Deterministic delimiter choice: a tab anywhere wins (Excel clipboard), else `;` if any line has one, else `,`. */
export function detectDelimiter(text: string): "tab" | ";" | "," {
  if (text.includes("\t")) return "tab";
  const firstLine = text.split(/\r\n|\r|\n/).find((l) => l.includes(";")) ?? "";
  return firstLine ? ";" : ",";
}

const emptyCounts = (): Record<PasteRowStatus, number> => ({
  ready: 0, unchanged: 0, blank: 0, invalid: 0, unknown_group: 0, ambiguous: 0, duplicate: 0, no_match: 0, not_editable: 0, undeclared: 0,
});

function emptyPreview(fatal: string | null, declared: boolean, delimiter: PastePreview["delimiter"] = "tab"): PastePreview {
  return { fatal, rows: [], delimiter, headerRow: false, declared, counts: emptyCounts(), blocking: 0, ready: 0, totals: null, canStage: false, stageBlockedReason: fatal ?? "Paste rows first." };
}

/** kEUR text for a canonical plain-decimal amount typed in `unit` (exact decimal shift; no floating point). */
export function toKeur(canonical: string, unit: PasteUnit): string {
  if (unit === "kEUR") return canonical;
  const parsed = parseDecimal(canonical, ".");
  if (!parsed.ok) return canonical;
  return formatDecimal({ negative: parsed.negative, ...shift(parsed.integer, parsed.fraction, -3) });
}

export interface PlanOptions {
  unit: PasteUnit | null;
  decimalMark: PasteDecimalMark | null;
  /** Group codes that exist on this sheet (so an unknown group is distinguishable from an empty one). */
  knownGroups: ReadonlyArray<string>;
}

/** The pasted figure must follow the DECLARED number format: the other mark may only group thousands (exactly 3 digits per group).  Anything else would silently scale the amount. */
export function matchesDeclaredMark(raw: string, mark: PasteDecimalMark): boolean {
  let t = raw.trim().replace(/^[€$£]\s*|\s*(k€|keur|€|eur)$/i, "").replace(/[\s\u00a0\u202f]/g, "");
  const paren = /^\((.*)\)$/.exec(t);
  if (paren) t = paren[1];
  t = t.replace(/^[-+\u2212]/, "");
  const grouping = mark === "." ? "," : ".";
  if (!t.includes(grouping) && !t.includes(mark)) return true;
  const esc = (c: string) => `\\${c}`;
  return new RegExp(`^(\\d+|\\d{1,3}(${esc(grouping)}\\d{3})+)(${esc(mark)}\\d+)?$`).test(t);
}

const MARKER = "(k€|keur|€|eur)";
const MARKER_PREFIX = new RegExp(`^${MARKER}(?![a-z])\\s*`, "i");
const MARKER_SUFFIX = new RegExp(`(?<![a-z])\\s*${MARKER}$`, "i");
const unitOf = (marker: string): PasteUnit => (/^k/i.test(marker) ? "kEUR" : "EUR");

export type AmountCell = { ok: true; core: string; written: PasteUnit | null } | { ok: false; message: string };

/**
 * Paste-specific amount boundary.  Splits ONE amount cell into the bare number and the unit written next to it (prefix OR suffix:
 * `€ 1.500`, `1500 €`, `kEUR 2`, `2 k€`).  Only the euro markers `€` / `EUR` / `k€` / `kEUR` are understood; every other currency
 * symbol or code (`$`, `£`, `USD`, `GBP`, ...) and any other text is REFUSED - never converted, never read as euro, never stripped
 * into a different unit.  A marker on both sides, or any space variant (NBSP, narrow NBSP, full-width forms), cannot bypass this.
 */
export function readAmountCell(raw: string): AmountCell {
  // NFKC folds look-alike spaces, full-width forms and marker letters, but it would also turn footnote / circled digits (1500², ①) into real digits: refuse those first.
  if (/[\p{No}\p{Nl}]/u.test(raw)) return { ok: false, message: "Not a number (footnote or special digit characters are not read). Remove them from the cell." };
  const text = raw.normalize("NFKC").trim();
  let core = text, prefix: string | null = null, suffix: string | null = null;
  const pre = MARKER_PREFIX.exec(core);
  if (pre) { prefix = pre[1]; core = core.slice(pre[0].length); }
  const suf = MARKER_SUFFIX.exec(core);
  if (suf) { suffix = suf[1]; core = core.slice(0, suf.index); }
  if (prefix !== null && suffix !== null) return { ok: false, message: "The amount has a unit marker on both sides. Write it once (for example 1500 € or € 1500)." };
  // Any other currency symbol or code, or a word, is refused here. Remaining stray characters are refused by the declared-format check and the number validator.
  if (/\p{Sc}|[a-z]{2,}/iu.test(core)) {
    return { ok: false, message: "Only euro amounts can be pasted (€, EUR, k€, kEUR). Other currencies and text are refused and never converted. Remove the marker or fix the cell." };
  }
  // Spaces may only group thousands (1 234 567,5): otherwise "1 5" or "12 3456" would be glued into a different amount.
  const tokens = core.trim().split(/\s+/).filter((t) => t !== "");
  if (tokens.length > 1) {
    const last = tokens.length - 1;
    const grouped = tokens.every((t, i) => (i === 0 ? /^[(+\-\u2212]*\d{1,3}$/ : i === last ? /^\d{3}(?:[.,]\d+)?\)?$/ : /^\d{3}$/).test(t));
    if (!grouped) return { ok: false, message: "Spaces inside the number may only separate thousands in groups of exactly 3 digits (1 234 567)." };
  }
  const marker = prefix ?? suffix;
  return { ok: true, core: core.trim(), written: marker === null ? null : unitOf(marker) };
}

/** An explicit unit written INSIDE the cell (prefix or suffix) must agree with the declared unit (it is never silently overridden). */
export function cellUnit(raw: string): PasteUnit | null {
  const r = readAmountCell(raw);
  return r.ok ? r.written : null;
}

const negate = (text: string): string => (text.startsWith("-") ? text.slice(1) : `-${text}`);

const sameAmount = (a: string, b: string): boolean => {
  const x = parseDecimal(a, "."), y = parseDecimal(b, ".");
  if (!x.ok || !y.ok) return a.trim() === b.trim();
  return formatDecimal(x) === formatDecimal(y);
};

/** Builds the review table for a pasted block against the saved lines.  Pure and deterministic: same input, same preview. */
export function planCostPaste(text: string, targets: ReadonlyArray<PasteTarget>, options: PlanOptions): PastePreview {
  const declared = options.unit !== null && options.decimalMark !== null;
  if (text.trim() === "") return emptyPreview("Paste rows from your spreadsheet: description, amount and (optionally) a group code.", declared);
  if (text.length > PASTE_MAX_CHARS) return emptyPreview(`The pasted text is too large (limit ${PASTE_MAX_CHARS.toLocaleString("en-US")} characters). Nothing was read.`, declared);
  const delimiter = detectDelimiter(text);
  const parsed = parseDelimitedChecked(text, delimiter === "tab" ? "\t" : delimiter);
  if (parsed.malformedQuotes) return emptyPreview("A quoted cell is not closed correctly, so the columns cannot be read reliably. Fix the quotes and paste again. Nothing was read.", declared, delimiter);
  const grid = parsed.rows;
  if (grid.length === 0) return emptyPreview("Nothing to read.", declared, delimiter);

  // Optional header row: recognised only by explicit column names, never inferred from the data.
  let columns = { label: 0, amount: 1, group: 2 };
  let start = 0;
  const first = grid[0].map((c) => c.trim().toLowerCase());
  const li = first.findIndex((c) => HEADER_LABEL.has(c)), ai = first.findIndex((c) => isAmountHeader(c));
  if (li >= 0 && ai >= 0 && li !== ai) {
    const gi = first.findIndex((c) => HEADER_GROUP.has(c));
    columns = { label: li, amount: ai, group: gi };
    start = 1;
    // A header that explicitly names the unit must agree with the declared unit (a generic "Amount" / "Cost" declares nothing and is never guessed).
    const named = headerUnit(grid[0][ai]);
    if (named !== null && options.unit !== null && named !== options.unit) {
      return emptyPreview(`The amount column header says ${named === "kEUR" ? "kEUR (k€)" : "EUR (€)"} but the declared unit is ${options.unit === "kEUR" ? "kEUR (k€)" : "EUR (€)"}. Fix the unit or the header. Nothing was read.`, declared, delimiter);
    }
  }
  const mapped = new Set([columns.label, columns.amount, ...(columns.group >= 0 ? [columns.group] : [])]);
  const data = grid.slice(start).filter((r) => r.some((c) => c.trim() !== ""));
  if (data.length === 0) return emptyPreview("Only a header row was pasted.", declared, delimiter);
  if (data.length > PASTE_MAX_ROWS) return emptyPreview(`Too many rows (${data.length}; limit ${PASTE_MAX_ROWS}). Nothing was read.`, declared, delimiter);
  const widest = Math.max(...data.map((r) => r.length));
  if (widest > 12) return emptyPreview("Too many columns. Paste three columns: description, amount, optional group code. Nothing was read.", declared, delimiter);
  if (data.some((r) => r.some((c) => c.length > PASTE_MAX_CELL_CHARS))) return emptyPreview(`A cell is longer than ${PASTE_MAX_CELL_CHARS} characters. Nothing was read.`, declared, delimiter);

  const validator = options.decimalMark ? numberValidator({ allowNegative: false, separator: options.decimalMark as DecimalSeparator }) : null;
  const known = new Set(options.knownGroups.map(normaliseGroup));
  const byLabel = new Map<string, PasteTarget[]>();
  for (const t of targets) {
    const key = normaliseLabel(t.label);
    const list = byLabel.get(key);
    if (list) list.push(t); else byLabel.set(key, [t]);
  }

  const rows: PreviewRow[] = data.map((cells, i) => {
    const label = (cells[columns.label] ?? "").trim();
    const amountText = (cells[columns.amount] ?? "").trim();
    const groupText = columns.group >= 0 ? (cells[columns.group] ?? "").trim() : "";
    const group = groupText === "" ? null : normaliseGroup(groupText);
    const base: PreviewRow = { index: i + 1, label, group, amountText, status: "ready", message: "" };
    if (label === "") return { ...base, status: "invalid", message: "Description is missing." };
    if (columns.group < 0 && cells.length > 2) return { ...base, status: "invalid", message: "Extra columns without a group header. Use: description, amount, group code." };
    // Never drop a meaningful column silently: any filled cell outside the mapped description / amount / group columns blocks the row.
    if (cells.some((c, ci) => c.trim() !== "" && !mapped.has(ci))) return { ...base, status: "invalid", message: "This row has a filled column that is not description, amount or group. Remove it so nothing is read ambiguously." };
    if (group !== null && !known.has(group)) return { ...base, status: "unknown_group", message: `Group ${group} does not exist on this sheet.` };
    if (amountText === "") return { ...base, status: "blank", message: "Amount is missing. A blank amount is not treated as 0, so this row is skipped." };
    if (!validator || !options.unit || !options.decimalMark) return { ...base, status: "undeclared", message: "Choose the unit and number format to read this amount." };
    const cell = readAmountCell(amountText);
    if (!cell.ok) return { ...base, status: "invalid", message: cell.message };
    const written = cell.written;
    if (written !== null && written !== options.unit) return { ...base, status: "invalid", message: `The cell says ${written === "kEUR" ? "k€" : "€"} but the declared unit is ${options.unit === "kEUR" ? "k€" : "€"}. Fix the cell or the unit.` };
    if (!matchesDeclaredMark(cell.core, options.decimalMark)) return { ...base, status: "invalid", message: `Does not match the declared number format (${options.decimalMark === "." ? "1,234.56" : "1.234,56"}).` };
    const verdict = validator(cell.core);
    if (!verdict.ok) return { ...base, status: "invalid", message: verdict.message };
    const newKeur = toKeur(verdict.value, options.unit);
    if (!(Number(newKeur) <= PASTE_MAX_KEUR)) return { ...base, status: "invalid", message: "Amount is outside the plausible range for a paste. Check the unit." };
    let candidates = (byLabel.get(normaliseLabel(label)) ?? []).filter((t) => group === null || normaliseGroup(t.group) === group);
    // A retired line and a re-added line may share a name: the single active one is the unambiguous target.
    if (candidates.length > 1 && candidates.filter((t) => t.editable).length === 1) candidates = candidates.filter((t) => t.editable);
    if (candidates.length === 0) {
      return { ...base, status: "no_match", newKeur, message: "No saved line has this description" + (group ? ` in ${group}` : "") + ". Not staged: add the line explicitly first (adding is a separate, immediately saved action)." };
    }
    if (candidates.length > 1) {
      return { ...base, status: "ambiguous", newKeur, message: `${candidates.length} saved lines have this description (${candidates.map((c) => c.group).join(", ")}). Add the group code column to choose one.` };
    }
    const target = candidates[0];
    if (!target.editable) return { ...base, status: "not_editable", targetId: target.id, oldKeur: target.amount, newKeur, message: "This line is deactivated or the project is read-only." };
    const hasStaged = target.staged !== undefined && !sameAmount(target.staged, target.amount);
    if (hasStaged && sameAmount(target.staged as string, newKeur)) return { ...base, status: "unchanged", targetId: target.id, oldKeur: target.amount, newKeur, message: "Already staged with this amount." };
    if (!hasStaged && sameAmount(target.amount, newKeur)) return { ...base, status: "unchanged", targetId: target.id, oldKeur: target.amount, newKeur, message: "Same as the saved amount." };
    const note = hasStaged ? (sameAmount(target.amount, newKeur) ? `Reverts your unsaved edit (${target.staged}) to the saved amount.` : `Replaces your unsaved edit (${target.staged}).`) : "Will be staged; nothing is saved until you review and save.";
    return { ...base, status: "ready", targetId: target.id, oldKeur: target.amount, newKeur, message: note };
  });

  // Duplicates: two pasted rows that address the same saved line (or the same proposed new line) are both refused.
  const seen = new Map<string, number[]>();
  rows.forEach((r, i) => {
    if (r.status === "invalid" || r.status === "unknown_group" || r.status === "blank" || r.status === "undeclared") return;
    const key = r.targetId ?? `new:${normaliseLabel(r.label)}|${r.group ?? ""}`;
    const list = seen.get(key);
    if (list) list.push(i); else seen.set(key, [i]);
  });
  for (const idxs of seen.values()) {
    if (idxs.length < 2) continue;
    for (const i of idxs) rows[i] = { ...rows[i], status: "duplicate", message: `Pasted ${idxs.length} times (rows ${idxs.map((n) => n + 1).join(", ")}). Remove the duplicates.` };
  }

  const counts = emptyCounts();
  for (const r of rows) counts[r.status] += 1;
  const blocking = rows.filter((r) => BLOCKING_STATUS.has(r.status)).length;
  const ready = counts.ready;
  const changing = rows.filter((r) => r.status === "ready");
  let totals: PastePreview["totals"] = null;
  if (changing.length) {
    const before = sumDecimals(changing.map((r) => r.oldKeur ?? "0"));
    const after = sumDecimals(changing.map((r) => r.newKeur ?? "0"));
    const delta = sumDecimals([...changing.map((r) => r.newKeur ?? "0"), ...changing.map((r) => negate(r.oldKeur ?? "0"))]);
    if (before !== null && after !== null && delta !== null) totals = { before, after, delta };
  }
  let stageBlockedReason = "";
  if (!declared) stageBlockedReason = "Choose the unit and the number format first.";
  else if (blocking) stageBlockedReason = `${blocking} row${blocking === 1 ? "" : "s"} must be fixed before anything can be staged.`;
  else if (ready === 0) stageBlockedReason = "No row would change a saved amount.";
  return { fatal: null, rows, delimiter, headerRow: start === 1, declared, counts, blocking, ready, totals, canStage: stageBlockedReason === "", stageBlockedReason };
}
