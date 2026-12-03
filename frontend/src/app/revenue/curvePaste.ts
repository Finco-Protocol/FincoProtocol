// Pure TSV/CSV paste & cell validation helpers for FINCO57 Revenue curves.
// Browser never evaluates spreadsheet formulas or calculates financial outputs.

export const MAX_PASTE_ROWS = 100;
export const MIN_CURVE_YEAR = 1900;
export const MAX_CURVE_YEAR = 2200;

export function parseCellPrice(raw: string): { ok: true; value: number; text: string } | { ok: false; message: string } {
  const text = raw.trim();
  if (!text) return { ok: false, message: "Enter a number (0 is valid)." };
  if (/^[=+@-]/.test(text)) {
    if (text.startsWith("-")) return { ok: false, message: "Negative prices and formulas are not supported." };
    return { ok: false, message: "Spreadsheet formulas (=, +, @) are rejected; enter numeric values only." };
  }
  if (/^(true|false|nan|inf|-inf|\+inf)$/i.test(text)) {
    return { ok: false, message: "Enter a finite number." };
  }

  let normalized = text.replace(/\s+/g, "");
  // Handle European decimal (single comma, no dot, not ambiguous 3-digit grouping like 1,000)
  if (normalized.includes(",") && !normalized.includes(".")) {
    const parts = normalized.split(",");
    if (parts.length === 2 && /^\d+$/.test(parts[0]) && /^\d+$/.test(parts[1])) {
      if (parts[1].length === 3 && Number(parts[0]) > 0) {
        return { ok: false, message: `Ambiguous separator in '${text}'; use '.' as decimal separator.` };
      }
      normalized = `${parts[0]}.${parts[1]}`;
    } else {
      return { ok: false, message: `Invalid number '${text}'.` };
    }
  } else if (normalized.includes(",") && normalized.includes(".")) {
    // Allow standard 1,234.56 grouping when comma strictly groups thousands before dot
    if (/^\d{1,3}(,\d{3})+(\.\d+)?$/.test(normalized)) {
      normalized = normalized.replace(/,/g, "");
    } else {
      return { ok: false, message: `Invalid number format '${text}'.` };
    }
  }

  if (!/^\d+(\.\d+)?$|^\.\d+$/.test(normalized)) {
    return { ok: false, message: `Invalid number '${text}'.` };
  }
  const num = Number(normalized);
  if (!Number.isFinite(num) || num < 0) {
    return { ok: false, message: "Price must be finite and non-negative." };
  }
  return { ok: true, value: num, text: normalized };
}

function parseStrictWholeYear(raw: string): { ok: true; year: number } | { ok: false; message: string } {
  const text = raw.trim();
  if (!text) return { ok: false, message: "Missing year." };
  if (/^[=+@-]/.test(text)) {
    return { ok: false, message: "Spreadsheet formulas are rejected in year column." };
  }
  if (!/^\d{4}$/.test(text)) {
    return { ok: false, message: `Year '${text}' must be a whole 4-digit calendar year.` };
  }
  const year = Number(text);
  if (year < MIN_CURVE_YEAR || year > MAX_CURVE_YEAR) {
    return { ok: false, message: `Year ${year} is out of range (${MIN_CURVE_YEAR}..${MAX_CURVE_YEAR}).` };
  }
  return { ok: true, year };
}

function splitPasteColumns(line: string): string[] {
  if (line.includes("\t")) return line.split("\t").map((s) => s.trim());
  if (line.includes(";")) return line.split(";").map((s) => s.trim());
  // CSV: split only when there are 2 columns cleanly (e.g. "2035, 72.50")
  if (line.includes(",")) {
    const parts = line.split(",").map((s) => s.trim());
    if (parts.length === 2 && /^\d{4}$/.test(parts[0])) return parts;
  }
  return [line.trim()];
}

export type PasteOutcome =
  | { ok: true; values: Record<number, string>; count: number }
  | { ok: false; message: string };

/**
 * Parse TSV/CSV pasted cells onto server-supplied calendar years.
 * - Rejects Excel formulas (=, +, -, @) without evaluation.
 * - Supports 2-column (year + price) or 1-column (price-only matching exact expectedYears count).
 * - Rejects duplicates, gaps/unknown years, non-numeric or negative prices, and >100 rows.
 */
export function parsePastedAnnualPrices(rawText: string, expectedYears: readonly number[]): PasteOutcome {
  const lines = rawText
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .split("\n")
    .map((l) => l.trim())
    .filter((l) => l.length > 0);

  if (lines.length === 0) {
    return { ok: false, message: "Paste at least one row before applying." };
  }
  if (lines.length > MAX_PASTE_ROWS) {
    return { ok: false, message: `Pasted data exceeds the maximum of ${MAX_PASTE_ROWS} rows.` };
  }
  if (expectedYears.length === 0) {
    return { ok: false, message: "No operating calendar years are available for this schedule." };
  }

  // Optional header row skip ("Year\tPrice")
  let dataLines = lines;
  const firstCols = splitPasteColumns(lines[0]);
  if (firstCols.length >= 2 && /year/i.test(firstCols[0]) && !/^\d/.test(firstCols[0])) {
    dataLines = lines.slice(1);
    if (dataLines.length === 0) {
      return { ok: false, message: "No data rows found after the header row." };
    }
  } else if (firstCols.length === 1 && /^(year|price|eur)/i.test(firstCols[0]) && !/^\d/.test(firstCols[0])) {
    dataLines = lines.slice(1);
    if (dataLines.length === 0) {
      return { ok: false, message: "No data rows found after the header row." };
    }
  }

  const firstDataCols = splitPasteColumns(dataLines[0]);
  const expectedSet = new Set(expectedYears);
  const out: Record<number, string> = {};

  if (firstDataCols.length === 1) {
    if (dataLines.length !== expectedYears.length) {
      return {
        ok: false,
        message: `Single-column paste has ${dataLines.length} value(s), but ${expectedYears.length} required calendar years are shown (${expectedYears[0]}–${expectedYears[expectedYears.length - 1]}). Include the Year column or paste all ${expectedYears.length} rows.`,
      };
    }
    for (let i = 0; i < dataLines.length; i += 1) {
      const cols = splitPasteColumns(dataLines[i]);
      if (cols.length !== 1) {
        return { ok: false, message: `Row ${i + 1} has inconsistent column count.` };
      }
      const parsed = parseCellPrice(cols[0]);
      if (!parsed.ok) {
        return { ok: false, message: `Row ${i + 1} (${expectedYears[i]}): ${parsed.message}` };
      }
      out[expectedYears[i]] = parsed.text;
    }
    return { ok: true, values: out, count: expectedYears.length };
  }

  for (let i = 0; i < dataLines.length; i += 1) {
    const cols = splitPasteColumns(dataLines[i]);
    if (cols.length !== 2) {
      return { ok: false, message: `Row ${i + 1} must have 2 columns (Year and EUR/MWh).` };
    }
    const yr = parseStrictWholeYear(cols[0]);
    if (!yr.ok) {
      return { ok: false, message: `Row ${i + 1}: ${yr.message}` };
    }
    if (!expectedSet.has(yr.year)) {
      return { ok: false, message: `Row ${i + 1}: Year ${yr.year} is outside the editable calendar years.` };
    }
    if (yr.year in out) {
      return { ok: false, message: `Duplicate year ${yr.year} in pasted rows.` };
    }
    const parsed = parseCellPrice(cols[1]);
    if (!parsed.ok) {
      return { ok: false, message: `Row ${i + 1} (${yr.year}): ${parsed.message}` };
    }
    out[yr.year] = parsed.text;
  }

  const pastedYears = Object.keys(out).map(Number).sort((a, b) => a - b);
  for (let j = 1; j < pastedYears.length; j += 1) {
    if (pastedYears[j] !== pastedYears[j - 1] + 1) {
      return {
        ok: false,
        message: `Pasted years must be contiguous (gap between ${pastedYears[j - 1]} and ${pastedYears[j]}).`,
      };
    }
  }
  return { ok: true, values: out, count: pastedYears.length };
}
