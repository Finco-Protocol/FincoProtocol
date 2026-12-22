// B1a: reading typed and pasted cells of the shared table (pure). It re-writes text exactly (no floating point) and refuses what
// has two meanings. The server stays the judge of the value itself.
import { detectDelimiter, normaliseLabel, parseDelimitedChecked } from "../editing/costPaste";
import { formatDecimal, parseDecimal } from "../editing/decimal";
import { isIsoDate } from "../workflow/ModelWorkflowValidation";

export type CellKind = "text" | "date" | "number" | "percent" | "choice";
export type DecimalMark = "." | ",";
export interface CellColumn {
  id: string;
  label: string;
  kind: CellKind;
  /** Other headings and words accepted in a paste. */
  aliases?: readonly string[];
  /** Units that may be written after the number. Any other one is refused: it would change what the number means. */
  units?: readonly string[];
  choices?: ReadonlyArray<{ value: string; label: string; aliases?: readonly string[] }>;
}

export type CellRead = { ok: true; value: string } | { ok: false; message: string; twoMeanings?: true };

const pad = (n: string) => n.padStart(2, "0");

/** One separator followed by exactly three digits reads as thousands in one country and as decimals in another. */
export const hasTwoMeanings = (text: string) => /^[-+−]?\d{1,3}[.,]\d{3}$/.test(text.replace(/[\s  ]/g, "")) && !/^[-+−]?0[.,]/.test(text.trim());

/** The unit written after (or a euro sign before) a number, null without one. */
export function unitOf(raw: string): string | null {
  const hit = /^(€)|(€\/MWh|EUR\/MWh|€|EUR|MWh|GWh|%)$/i.exec(raw.trim());
  return hit ? hit[1] ?? hit[2] : null;
}

/** Reads one cell. An empty cell is a missing value, never zero. `mark`: the decimal mark the user chose for a paste, null while it is not
 *  known, "typed" for a cell typed here (a point is then the decimal mark, as shown; a comma works when it has one meaning). */
export function readCell(column: CellColumn, raw: string, mark: DecimalMark | "typed" | null): CellRead {
  const text = raw.trim();
  if (text === "") return { ok: true, value: "" };
  switch (column.kind) {
    case "text": return text.length > 200 ? { ok: false, message: "Use 200 characters or fewer." } : { ok: true, value: text };
    case "choice": {
      const hit = column.choices?.find((c) => [c.value, c.label, ...(c.aliases ?? [])].some((w) => normaliseLabel(w) === normaliseLabel(text)));
      return hit ? { ok: true, value: hit.value } : { ok: false, message: `Use one of: ${column.choices?.map((c) => c.label).join(", ")}.` };
    }
    case "date": {
      const local = /^(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})\.?$/.exec(text);
      const iso = local ? `${local[3]}-${pad(local[2])}-${pad(local[1])}` : text;
      return isIsoDate(iso) ? { ok: true, value: iso } : { ok: false, message: "Write a real date as 31.12.2045 or 2045-12-31." };
    }
    default: {
      const unit = unitOf(text);
      if (unit !== null && !(column.units ?? []).some((u) => u.toLowerCase() === unit.toLowerCase())) return { ok: false, message: `${unit} is not the unit of ${column.label}.` };
      const body = text.replace(/^€\s*|\s*(€|€\/MWh|EUR\/MWh|EUR|MWh|GWh|%)$/i, "").trim();
      if (mark === null && hasTwoMeanings(body)) return { ok: false, twoMeanings: true, message: `${body} can mean two numbers. Choose the decimal mark.` };
      if (mark === "typed" && body.includes(",") && hasTwoMeanings(body)) {
        return { ok: false, twoMeanings: true, message: `${body} can mean two numbers. Write ${body.replace(",", "")} or ${body.replace(",", ".")}.` };
      }
      const parsed = parseDecimal(body, mark === "," || mark === "." ? mark : "auto");
      const grouping = mark === "," ? "." : ",";
      // With a chosen mark the other sign may only group thousands ("1.234,5"), never sit anywhere else ("12.5" with a decimal comma).
      const oddGroups = (mark === "," || mark === ".") && body.includes(grouping) && !/^[-+−]?\d{1,3}([.,\s  ]\d{3})+([.,]\d*)?$/.test(body);
      if (!parsed.ok || oddGroups) return { ok: false, message: `${text} is not a number here.` };
      if (parsed.negative) return { ok: false, message: "Use zero or more." };
      const value = formatDecimal(parsed);
      if (column.kind === "percent" && Number(value) > 100) return { ok: false, message: "Use a number from 0 to 100." };
      return { ok: true, value };
    }
  }
}

export interface PastedCell { raw: string; value: string; error?: string }
export interface PastedRow { cells: Record<string, PastedCell> }
export interface PasteCheck {
  rows: PastedRow[];
  /** Columns found, in the order of the pasted text. */
  columns: string[];
  headings: boolean;
  /** At least one number has two meanings and no decimal mark is chosen. */
  needsMark: boolean;
  errors: number;
  /** Why nothing can be read at all. */
  fatal: string | null;
}

export const PASTE_ROWS = 200;

/**
 * Checks pasted text against the table. All or nothing: one wrong cell keeps every row out. A first row of column names decides the
 * order; without it the columns are taken in table order from `from`.
 */
export function checkPaste(text: string, columns: readonly CellColumn[], mark: DecimalMark | null, from = 0): PasteCheck {
  const none = (fatal: string): PasteCheck => ({ rows: [], columns: [], headings: false, needsMark: false, errors: 0, fatal });
  if (text.trim() === "") return none("Paste the rows first.");
  if (text.length > 100_000) return none("This is too much text for one paste.");
  const d = detectDelimiter(text);
  const { rows, malformedQuotes } = parseDelimitedChecked(text, d === "tab" ? "\t" : d);
  if (malformedQuotes) return none("A quotation mark is not closed. Copy the cells again.");
  const byName = (cell: string) => columns.find((c) => [c.id, c.label, ...(c.aliases ?? [])].some((w) => normaliseLabel(w) === normaliseLabel(cell)));
  const named = rows[0].map(byName);
  const headings = named.filter(Boolean).length >= Math.min(2, rows[0].length);
  if (headings) {
    const unknown = rows[0].filter((cell, i) => cell.trim() !== "" && !named[i]);
    if (unknown.length) return none(`Unknown column: ${unknown.join(", ")}.`);
    if (new Set(named.filter(Boolean)).size !== named.filter(Boolean).length) return none("A column is there twice.");
  }
  const order = headings ? named : rows[0].map((_, i) => columns[from + i]);
  const body = headings ? rows.slice(1) : rows;
  if (body.length === 0) return none("There are column names but no rows.");
  if (body.length > PASTE_ROWS) return none(`Paste at most ${PASTE_ROWS} rows at once.`);
  let errors = 0, needsMark = false;
  const out = body.map((cells): PastedRow => {
    const row: PastedRow = { cells: {} };
    cells.forEach((raw, i) => {
      const column = order[i];
      if (!column) { if (raw.trim() !== "") { row.cells[`extra-${i}`] = { raw, value: "", error: "There is no column for this value." }; errors += 1; } return; }
      const read = readCell(column, raw, mark);
      if (!read.ok) { errors += 1; if (read.twoMeanings) needsMark = true; }
      row.cells[column.id] = read.ok ? { raw, value: read.value } : { raw, value: "", error: read.message };
    });
    return row;
  });
  return { rows: out, columns: order.filter((c): c is CellColumn => Boolean(c)).map((c) => c.id), headings, needsMark, errors, fatal: null };
}
