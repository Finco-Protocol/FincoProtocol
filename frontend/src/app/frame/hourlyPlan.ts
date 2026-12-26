// A battery plan with its own values for every hour (pure). The file is read strictly: every hour of the plan once, in order, in UTC.
// Nothing is filled in, repeated, rounded or guessed. The hours are packed by column without losing a digit; the server checks them again.

export const HOUR_COLUMNS = ["charge_mw", "discharge_mw", "auxiliary_grid_mw", "buy_price_eur_mwh", "sell_price_eur_mwh", "import_charge_eur_mwh", "export_charge_eur_mwh"] as const;
export const HOUR_LABELS = ["Charge MW", "Sell MW", "Own use MW", "Buy at EUR/MWh", "Sell at EUR/MWh", "Fee when buying EUR/MWh", "Fee when selling EUR/MWh"] as const;
const FORMAT = "HOURLY_COLUMNS_V1", ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_", HOUR = 3_600_000;
const ORDER = [...HOUR_COLUMNS, "available", "source"] as const;
interface Column { places: number; width: number; text: string }
export interface PackedHours { format: string; first_hour: string; hours: number; sources: string[]; columns: Record<string, Column>; sha256: string }
/** One text for each value: seven numbers and "1" or "0" for a battery that works or stands still. */
export type HourRow = string[];
export type HoursRead = { ok: true; rows: HourRow[]; comma: boolean } | { ok: false; message: string };

export const isPacked = (dispatch: unknown): dispatch is PackedHours => !!dispatch && !Array.isArray(dispatch) && (dispatch as PackedHours).format === FORMAT;
export const hoursBetween = (start: string, end: string) => Math.round((Date.parse(end) - Date.parse(start)) / HOUR);
const count = (n: number) => n.toLocaleString("en-GB");
export const timeOf = (ms: number) => new Date(ms).toISOString().slice(0, 16).replace("T", " ");

/** "2031-01-01 05:00", "2031-01-01T05:00:00Z" or "1.1.2031 5:00". Other forms can mean two days, so they are not read. */
function moment(text: string): number | null {
  const iso = /^(\d{4})-(\d\d)-(\d\d)[T ](\d{1,2}):(\d\d)(?::(\d\d)(?:\.0+)?)?Z?$/.exec(text), dots = /^(\d{1,2})\.(\d{1,2})\.(\d{4})\.? (\d{1,2}):(\d\d)(?::(\d\d))?$/.exec(text);
  const p = iso ? [iso[1], iso[2], iso[3], iso[4], iso[5], iso[6]] : dots ? [dots[3], dots[2], dots[1], dots[4], dots[5], dots[6]] : null;
  if (!p) return null;
  const [y, m, d, h, min, s] = p.map((v) => Number(v ?? 0)), at = Date.UTC(y, m - 1, d, h, min, s), back = new Date(at);
  return back.getUTCMonth() === m - 1 && back.getUTCDate() === d && back.getUTCHours() === h && min < 60 && s < 60 ? at : null;
}

export function readHours(text: string, start: string, end: string): HoursRead {
  const no = (message: string): HoursRead => ({ ok: false, message });
  const lines = text.replace(/^\uFEFF/, "").split(/\r?\n/);
  while (lines.length && lines[lines.length - 1].trim() === "") lines.pop();
  let at = /^sep=.$/i.test(lines[0] ?? "") ? 1 : 0;
  const mark = [lines[at], lines[at + 1]].some((l) => l?.includes("\t")) ? "\t" : [lines[at], lines[at + 1]].some((l) => l?.includes(";")) ? ";" : ",";
  const cellsOf = (line: string) => line.split(mark).map((c) => c.trim().replace(/^"(.*)"$/, "$1"));
  if (lines[at] !== undefined && !/^\d/.test(cellsOf(lines[at])[0])) at += 1;      // one line with the names of the columns
  const needed = hoursBetween(start, end), first = Date.parse(start), rows: HourRow[] = [];
  let point = false, comma = false, grouped = true;
  for (let i = at; i < lines.length; i += 1) {
    const cells = cellsOf(lines[i]), line = `Line ${count(i + 1)}`, want = first + rows.length * HOUR;
    if (cells.length !== ORDER.length) return no(`${line} has ${cells.length} columns and ${ORDER.length} are needed: the time, ${HOUR_LABELS.join(", ")} and whether the battery works.`);
    const time = moment(cells[0]);
    if (time === null) return no(`${line}: the time "${cells[0]}" cannot be read. Write it as ${timeOf(want)}, in UTC.`);
    if (rows.length >= needed) return no(`${line} is after the last hour of the plan, ${timeOf(Date.parse(end) - HOUR)} UTC. The plan has ${count(needed)} hours.`);
    if (time !== want) return no(time < want && rows.length ? `${line}: the hour ${timeOf(time)} is there twice or out of order. The next hour is ${timeOf(want)} UTC.` : `${line}: the hour ${timeOf(want)} UTC is missing. The line has ${timeOf(time)}.`);
    for (let c = 1; c <= HOUR_COLUMNS.length; c += 1) {
      const v = cells[c];
      if (/^\d+$/.test(v)) continue;
      if (/^\d+\.\d+$/.test(v)) point = true;
      else if (/^\d+,\d+$/.test(v)) { comma = true; if (!/^[1-9]\d{0,2},\d{3}$/.test(v)) grouped = false; }
      else return no(`${line}, ${HOUR_LABELS[c - 1]}: ${v === "" ? "the box is empty. An empty box is not zero" : `"${v}" is not a number from zero up, written without spaces`}.`);
      if (point && comma) return no(`${line}, ${HOUR_LABELS[c - 1]}: the file has numbers with a comma and numbers with a point. Use one of them for decimals.`);
    }
    if (cells[8] !== "1" && cells[8] !== "0") return no(`${line}: write 1 when the battery works in that hour and 0 when it does not.`);
    rows.push(cells.slice(1));
  }
  if (rows.length !== needed) return no(rows.length === 0 ? "There are no hours in this file." : `The file ends at ${timeOf(first + (rows.length - 1) * HOUR)} UTC. The plan needs ${count(needed)} hours, up to ${timeOf(Date.parse(end) - HOUR)} UTC.`);
  if (comma && grouped) return no("Numbers such as 1,234 can mean two things. Write them with a point for decimals.");
  return { ok: true, rows: comma ? rows.map((r) => r.map((v) => v.replace(",", "."))) : rows, comma };
}

function column(values: readonly string[]): Column {
  let places = 0;
  const seen = new Map<string, [string, string]>();
  for (const v of values) if (!seen.has(v)) {
    const [whole, part = ""] = v.split("."), kept = part.replace(/0+$/, "");
    seen.set(v, [whole, kept]); places = Math.max(places, kept.length);
  }
  const whole = new Map([...seen].map(([v, [a, b]]) => [v, BigInt(a + b.padEnd(places, "0"))]));
  let top = 0n;
  whole.forEach((n) => { if (n > top) top = n; });
  let width = 1;
  while (top >= 64n ** BigInt(width)) width += 1;
  if (places > 17 || width > 9) throw new Error("A number has too many digits. Nothing was rounded.");
  const letters = new Map([...whole].map(([v, n]) => { let out = ""; for (let i = 0; i < width; i += 1) { out = ALPHABET[Number(n & 63n)] + out; n >>= 6n; } return [v, out]; }));
  const different = new Set(letters.values());
  return different.size === 1 ? { places, width: 0, text: [...different][0] } : { places, width, text: values.map((v) => letters.get(v)).join("") };
}

export async function packHours(rows: readonly HourRow[], start: string, source: string): Promise<PackedHours> {
  const columns = Object.fromEntries(ORDER.map((name, i) => [name, name === "source" ? { places: 0, width: 0, text: "A" } : column(rows.map((r) => r[i]))]));
  const lines = [FORMAT, start, String(rows.length), source, ...ORDER.map((n) => `${n}:${columns[n].places}:${columns[n].width}:${columns[n].text}`)];
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(lines.join("\n")));
  return { format: FORMAT, first_hour: start, hours: rows.length, sources: [source], columns, sha256: [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("") };
}

/** The hours as they were entered, without zeros at the end. */
export function unpackHours(plan: PackedHours, from = 0, to = plan.hours): HourRow[] {
  const known = ORDER.slice(0, 8).map(() => new Map<string, string>());
  const read = (name: string, slot: number, i: number) => {
    const { places, width, text } = plan.columns[name], chunk = width === 0 ? text : text.slice(i * width, (i + 1) * width);
    let out = known[slot].get(chunk);
    if (out === undefined) {
      let n = 0n;
      for (const letter of chunk) n = n * 64n + BigInt(ALPHABET.indexOf(letter));
      const digits = n.toString().padStart(places + 1, "0"), part = places ? digits.slice(-places).replace(/0+$/, "") : "";
      out = digits.slice(0, digits.length - places) + (part ? `.${part}` : "");
      known[slot].set(chunk, out);
    }
    return out;
  };
  return Array.from({ length: to - from }, (_, k) => ORDER.slice(0, 8).map((name, slot) => read(name, slot, from + k)));
}

/** A file for Excel with every hour of the plan. The decimal mark is the one Excel uses in the reader's language. */
export function hoursFile(rows: readonly HourRow[], start: string, comma: boolean): string {
  const first = Date.parse(start), line = (cells: readonly string[]) => cells.join(comma ? ";" : ",");
  return [line(["Time UTC", ...HOUR_LABELS, "Battery works (1 yes, 0 no)"]), ...rows.map((r, i) => line([timeOf(first + i * HOUR), ...(comma ? r.map((v) => v.replace(".", ",")) : r)]))].join("\r\n") + "\r\n";
}

export interface HoursSummary { charged: string; sold: string; stops: number; range: Array<[string, string]> }
/** Sums and the lowest and highest value of each column, so that a wrong column or decimal mark is seen before the hours are used. */
export function sumHours(rows: readonly HourRow[]): HoursSummary {
  const sum = (c: number) => { let s = 0; for (const r of rows) s += Number(r[c]); return s.toLocaleString("en-GB", { maximumFractionDigits: 1 }); };
  const range = HOUR_COLUMNS.map((_, c): [string, string] => { let low = rows[0][c], high = low; for (const r of rows) { if (Number(r[c]) < Number(low)) low = r[c]; if (Number(r[c]) > Number(high)) high = r[c]; } return [low, high]; });
  return { charged: sum(0), sold: sum(1), stops: rows.filter((r) => r[7] === "0").length, range };
}
