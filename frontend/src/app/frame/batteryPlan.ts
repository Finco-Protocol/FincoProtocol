// B1d: the daily plan of a battery (pure). FINCO proposes hours from one buy and one sell price with a fixed rule: charge from the
// chosen hour at full power, then sell from the chosen hour at full power. Nothing is optimised and no money is counted here. The user
// sees the 24 hours and accepts them; the accepted hours are stored in the existing battery document. All steps are exact decimals,
// because the server requires the battery to be exactly empty at the end of the day.

export type PlanRow = Record<string, string>;
export interface BatteryNumbers {
  charge_power_mw: string; discharge_power_mw: string; grid_import_limit_mw: string; grid_export_limit_mw: string;
  usable_energy_mwh: string; soc_min: string; soc_max: string; charge_efficiency: string; discharge_efficiency: string;
  calendar_loss_per_year: string; cycle_loss_per_efc: string;
}
export interface PlanAsk { cycles: string; buy: string; sell: string; chargeFrom: number; sellFrom: number }
export type Plan = { ok: true; rows: PlanRow[] } | { ok: false; message: string };

/** An exact non-negative decimal: n / 10^s. */
interface Dec { n: bigint; s: number }
const TEN = 10n;
const pow = (k: number) => TEN ** BigInt(k);
export function dec(text: string | number | undefined): Dec | null {
  const t = String(text ?? "").trim();
  const m = /^\+?(\d*)(?:\.(\d*))?(?:e([-+]?\d+))?$/i.exec(t);
  if (!m || !((m[1] ?? "") + (m[2] ?? ""))) return null;
  const digits = (m[1] ?? "") + (m[2] ?? ""), s = (m[2] ?? "").length - Number(m[3] ?? 0);
  if (Math.abs(s) > 40) return null;
  return s >= 0 ? { n: BigInt(digits), s } : { n: BigInt(digits) * pow(-s), s: 0 };
}
const same = (a: Dec, b: Dec): [bigint, bigint, number] => { const s = Math.max(a.s, b.s); return [a.n * pow(s - a.s), b.n * pow(s - b.s), s]; };
const mul = (a: Dec, b: Dec): Dec => ({ n: a.n * b.n, s: a.s + b.s });
const add = (a: Dec, b: Dec): Dec => { const [x, y, s] = same(a, b); return { n: x + y, s }; };
const sub = (a: Dec, b: Dec): Dec => { const [x, y, s] = same(a, b); return { n: x - y, s }; };
const less = (a: Dec, b: Dec) => { const [x, y] = same(a, b); return x < y; };
const min = (a: Dec, b: Dec) => (less(b, a) ? b : a);
/** a / b rounded down to three decimals. */
const down = (a: Dec, b: Dec): Dec => { const [x, y] = same(a, b); return { n: (x * 1000n) / y, s: 3 }; };
const ZERO: Dec = { n: 0n, s: 0 };
export function show(d: Dec): string {
  const minus = d.n < 0n, digits = (minus ? -d.n : d.n).toString().padStart(d.s + 1, "0");
  const whole = digits.slice(0, digits.length - d.s), part = d.s ? digits.slice(-d.s).replace(/0+$/, "") : "";
  return `${minus ? "-" : ""}${whole}${part ? `.${part}` : ""}`;
}
export const toNumber = (d: Dec) => Number(show(d));

/** "0.88" ↔ "88": the stored fraction and the percentage on the screen, digit for digit. Text that is not a number stays as typed. */
export function percentOf(fraction: string): string { const d = dec(fraction); return d ? show(mul(d, { n: 100n, s: 0 })) : fraction; }
export function fractionOf(percent: string): string { const d = dec(percent.trim().replace(",", ".")); return d ? show({ n: d.n, s: d.s + 2 }) : percent; }
export function product(a: string, b: string): string | null { const x = dec(a), y = dec(b); return x && y ? show(mul(x, y)) : null; }
export function hoursOf(usable: string, power: string): string | null {
  const e = Number(usable), p = Number(power);
  return usable.trim() && power.trim() && e > 0 && p > 0 && Number.isFinite(e / p) ? String(e / p) : null;
}

export const hourName = (h: number) => `${String(h).padStart(2, "0")}:00`;

function numbers(b: BatteryNumbers): Record<keyof BatteryNumbers, Dec> | null {
  const out = {} as Record<keyof BatteryNumbers, Dec>;
  for (const key of ["charge_power_mw", "discharge_power_mw", "grid_import_limit_mw", "grid_export_limit_mw", "usable_energy_mwh", "soc_min", "soc_max",
    "charge_efficiency", "discharge_efficiency", "calendar_loss_per_year", "cycle_loss_per_efc"] as const) {
    const d = dec(b[key]); if (!d) return null; out[key] = d;
  }
  return out;
}

/** Replaces only the charge, the sale and the two prices of each hour; fees, own use and availability stay. */
export function proposePlan(battery: BatteryNumbers, ask: PlanAsk, rows: readonly PlanRow[], available: readonly boolean[]): Plan {
  const no = (message: string): Plan => ({ ok: false, message });
  const b = numbers(battery);
  if (!b || !b.charge_power_mw.n || !b.discharge_power_mw.n || !b.usable_energy_mwh.n || !b.charge_efficiency.n || !b.discharge_efficiency.n) return no("Enter the power, the energy and the energy returned first.");
  const cycles = dec(ask.cycles), buy = dec(ask.buy), sell = dec(ask.sell);
  if (!cycles || !cycles.n) return no("Enter the full cycles a day, for example 1.");
  if (!buy || !sell) return no("Enter the price to buy at and the price to sell at. 0 is a price.");
  if (rows.length !== 24) return no("The daily plan needs 24 hours.");
  const out = rows.map((row) => ({ ...row, charge_mw: "0", discharge_mw: "0", buy_price_eur_mwh: show(buy), sell_price_eur_mwh: show(sell) }));
  const own = rows.map((r) => dec(r.auxiliary_grid_mw) ?? ZERO);

  let bought = down(mul(cycles, b.usable_energy_mwh), b.charge_efficiency);
  let stored = mul(bought, b.charge_efficiency);
  let last = ask.chargeFrom;
  for (let h = ask.chargeFrom; h < 24 && bought.n > 0n; h++) {
    if (!available[h]) return no(`The battery is not available at ${hourName(h)}. Choose another hour.`);
    const room = sub(b.grid_import_limit_mw, own[h]);
    const step = min(bought, min(b.charge_power_mw, room));
    if (step.n <= 0n) return no("The grid limit leaves no room for charging.");
    out[h].charge_mw = show(step); bought = sub(bought, step); last = h;
  }
  if (bought.n > 0n) return no("This is too much to charge before midnight. Start charging earlier or use fewer cycles.");
  if (ask.sellFrom <= last) return no(`Charging lasts until ${hourName(last + 1)}. Start selling after that, on the same day (UTC).`);
  const cell = down(min(b.discharge_power_mw, b.grid_export_limit_mw), b.discharge_efficiency);
  if (cell.n <= 0n) return no("The selling power is too small for a daily plan.");
  for (let h = ask.sellFrom; h < 24 && stored.n > 0n; h++) {
    if (!available[h]) return no(`The battery is not available at ${hourName(h)}. Choose another hour.`);
    const step = min(stored, cell);
    out[h].discharge_mw = show(mul(step, b.discharge_efficiency)); stored = sub(stored, step);
  }
  if (stored.n > 0n) return no("Not everything can be sold before midnight. Start selling earlier or use fewer cycles.");
  if (out.some((r) => Math.max(r.charge_mw.length, r.discharge_mw.length) > 16)) return no("Use fewer decimals in the energy returned.");
  return { ok: true, rows: out };
}

export interface DayCheck { hours: Array<{ charge: number; sell: number; stored: number }>; boughtMwh: number; soldMwh: number; problems: string[] }

/** What the day does to the battery, hour by hour. The server checks every hour of the whole life again when it runs the model. */
export function readDay(battery: BatteryNumbers, rows: readonly PlanRow[], years: number): DayCheck | null {
  const b = numbers(battery);
  if (!b || !b.discharge_efficiency.n || !b.usable_energy_mwh.n) return null;
  const read = rows.map((r) => ({ charge: dec(r.charge_mw), sell: dec(r.discharge_mw), own: dec(r.auxiliary_grid_mw) }));
  if (rows.length !== 24 || read.some((r) => !r.charge || !r.sell || !r.own)) return null;
  const problems: string[] = [], hours: DayCheck["hours"] = [];
  const usable = toNumber(b.usable_energy_mwh), effOut = toNumber(b.discharge_efficiency);
  // Exact: energy in the battery x discharge efficiency = stored in grid terms.
  let level = ZERO, bought = ZERO, sold = ZERO, top = 0, topHour = 0, below = -1;
  read.forEach((r, h) => {
    const charge = r.charge as Dec, sell = r.sell as Dec, at = hourName(h);
    if (charge.n && sell.n) problems.push(`At ${at} the battery charges and sells at the same time.`);
    if (less(b.charge_power_mw, charge)) problems.push(`At ${at} the battery charges with more than ${show(b.charge_power_mw)} MW.`);
    if (less(b.discharge_power_mw, sell)) problems.push(`At ${at} the battery sells with more than ${show(b.discharge_power_mw)} MW.`);
    if (less(b.grid_import_limit_mw, add(charge, r.own as Dec))) problems.push(`At ${at} more than ${show(b.grid_import_limit_mw)} MW is taken from the grid.`);
    if (less(b.grid_export_limit_mw, sell)) problems.push(`At ${at} more than ${show(b.grid_export_limit_mw)} MW is sent to the grid.`);
    level = sub(add(level, mul(mul(charge, b.charge_efficiency), b.discharge_efficiency)), sell);
    bought = add(bought, charge); sold = add(sold, sell);
    const stored = toNumber(level) / effOut;
    if (level.n < 0n && below < 0) below = h;
    if (stored > top) { top = stored; topHour = h; }
    hours.push({ charge: toNumber(charge), sell: toNumber(sell), stored: Math.max(0, stored) });
  });
  if (below >= 0) problems.push(`At ${hourName(below)} the plan sells energy that the battery does not hold.`);
  else if (level.n > 0n) problems.push(`${amount(toNumber(level) / effOut)} MWh stays in the battery at midnight (UTC). It has to be empty then.`);
  const most = toNumber(b.soc_max);
  if (top > usable * most * (1 + 1e-12)) problems.push(`At ${hourName(topHour)} the battery would hold ${amount(top)} MWh. It can hold ${amount(usable * most)} MWh.`);
  else {
    const cycles = hours.reduce((sum, h) => sum + h.charge * toNumber(b.charge_efficiency) + h.sell / effOut, 0) / (2 * usable);
    const health = 1 - years * (toNumber(b.calendar_loss_per_year) + cycles * 365 * toNumber(b.cycle_loss_per_efc));
    if (years > 0 && top > usable * most * health) problems.push(`Ageing leaves about ${amount(Math.max(0, usable * most * health))} MWh in the last year. This plan needs ${amount(top)} MWh every day. Use fewer cycles a day.`);
  }
  return { hours, boughtMwh: toNumber(bought), soldMwh: toNumber(sold), problems };
}

export const amount = (value: number) => value.toLocaleString("en-US", { maximumFractionDigits: 3 });
export const yearsBetween = (from: string, to: string) => Math.max(0, (Date.parse(to) - Date.parse(from)) / 86_400_000 / 365.25);
/** One value for every hour, or null when the hours differ. */
export const sameAllDay = (rows: readonly PlanRow[], key: string): string | null => (rows.length && rows.every((r) => r[key] === rows[0][key]) ? rows[0][key] : null);
