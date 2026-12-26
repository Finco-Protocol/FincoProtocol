// B1d: the Battery page of the new workspace. It edits the draft of the existing battery document (one writer, one version check).
// Duration and energy returned are shown from the entered values; the proposed hours reach the draft only when the user accepts them.
import { useEffect, useMemo, useRef, useState } from "react";
import { amount, type BatteryNumbers, dec, fractionOf, hourName, hoursOf, percentOf, type PlanRow, product, proposePlan, readDay, sameAllDay } from "./batteryPlan";

type Battery = Record<string, string>;
export interface BatteryDraft { battery: Battery; rows: PlanRow[]; rowMeta: Array<Record<string, unknown>>; variableOm: string; sourceRef: string }
type Edit = (apply: (d: BatteryDraft) => BatteryDraft) => void;

const COLUMNS: Array<[string, string, string]> = [
  ["charge_mw", "Charge", "MW"], ["discharge_mw", "Sell", "MW"], ["auxiliary_grid_mw", "Own use", "MW"],
  ["buy_price_eur_mwh", "Buy at", "€/MWh"], ["sell_price_eur_mwh", "Sell at", "€/MWh"],
  ["import_charge_eur_mwh", "Fee when buying", "€/MWh"], ["export_charge_eur_mwh", "Fee when selling", "€/MWh"],
];
const LABELS: Record<string, string> = { charge_mw: "Charge", discharge_mw: "Discharge", auxiliary_grid_mw: "Auxiliary grid",
  buy_price_eur_mwh: "Buy price", sell_price_eur_mwh: "Sell price", import_charge_eur_mwh: "Import charge", export_charge_eur_mwh: "Export charge" };

function Box({ label, unit, name, value, onChange, disabled, help }: { label: string; unit: string; name: string; value: string; disabled: boolean; help?: string; onChange?: (v: string) => void }) {
  return <label className="wsf-field"><span>{label}{unit && <small> {unit}</small>}</span>
    {onChange ? <input type="text" inputMode="decimal" autoComplete="off" value={value} disabled={disabled} data-bess-field={name} aria-invalid={value.trim() !== "" && !dec(value) ? true : undefined} aria-label={unit ? `${label} (${unit})` : label}
      onChange={(e) => onChange(e.target.value)} /> : <output data-bess-field={name}>{value || "—"}</output>}
    {help && <small>{help}</small>}</label>;
}

/** A share is typed as a percentage and stored as the fraction the battery document has. */
function Percent({ value, onChange, ...rest }: { label: string; name: string; value: string; disabled: boolean; help?: string; onChange: (fraction: string) => void }) {
  const [text, setText] = useState<string | null>(null);
  const shown = text !== null && fractionOf(text) === value ? text : percentOf(value);
  return <Box {...rest} unit="%" value={shown} onChange={(t) => { setText(t); onChange(fractionOf(t)); }} />;
}

const num = (text: string) => { const d = dec(text); return d ? Number(d.n) / 10 ** d.s : NaN; };

function DayBars({ rows, stored }: { rows: readonly PlanRow[]; stored: readonly number[] | null }) {
  const charge = rows.map((r) => num(r.charge_mw)), sell = rows.map((r) => num(r.discharge_mw));
  const top = Math.max(1e-9, ...charge, ...sell), full = Math.max(1e-9, ...(stored ?? []));
  const W = 720, step = W / 24, y = (v: number, max: number, h: number) => (v / max) * h;
  return <figure className="wsf-day" data-battery-day="true">
    <figcaption><span><i className="is-buy" />Charging</span><span><i className="is-sell" />Selling</span><span>Power by hour, MW. Hours are in UTC.</span></figcaption>
    <svg viewBox={`0 0 ${W} 150`} role="img" aria-label="Charging and selling by hour of the day">
      <line x1="0" x2={W} y1="70" y2="70" />
      {rows.map((_, h) => <g key={h}>
        {sell[h] > 0 && <rect className="is-sell" x={h * step + 1} width={step - 2} y={70 - y(sell[h], top, 62)} height={y(sell[h], top, 62)} rx="2"><title>{`${hourName(h)}: sells ${amount(sell[h])} MW`}</title></rect>}
        {charge[h] > 0 && <rect className="is-buy" x={h * step + 1} width={step - 2} y="70" height={y(charge[h], top, 62)} rx="2"><title>{`${hourName(h)}: charges ${amount(charge[h])} MW`}</title></rect>}
        {h % 3 === 0 && <text x={h * step + 2} y="148">{h}</text>}</g>)}
    </svg>
    {stored && <><figcaption>Energy in the battery at the end of each hour, MWh. Highest: {amount(full)}.</figcaption>
      <svg viewBox={`0 0 ${W} 64`} role="img" aria-label="Energy in the battery by hour of the day">
        <line x1="0" x2={W} y1="60" y2="60" />
        {stored.map((v, h) => v > 0 && <rect key={h} className="is-held" x={h * step + 1} width={step - 2} y={60 - y(v, full, 54)} height={y(v, full, 54)} rx="2"><title>{`${hourName(h)}: ${amount(v)} MWh`}</title></rect>)}
      </svg></>}
  </figure>;
}

/** Hours with the same numbers are one line, so the whole day can be read at once. */
function DayTable({ rows }: { rows: readonly PlanRow[] }) {
  const spans: Array<{ from: number; to: number; row: PlanRow }> = [];
  rows.forEach((row, h) => { const last = spans[spans.length - 1]; if (last && COLUMNS.every(([k]) => last.row[k] === row[k])) last.to = h; else spans.push({ from: h, to: h, row }); });
  return <div className="wsf-scroll" tabIndex={0} role="region" aria-label="Proposed day"><table className="wsf-table" data-battery-proposal="true">
    <thead><tr><th scope="col">Hours, UTC</th>{COLUMNS.map(([k, l, u]) => <th scope="col" key={k} data-kind="number">{l} <small>{u}</small></th>)}</tr></thead>
    <tbody>{spans.map((s) => <tr key={s.from}><th scope="row">{hourName(s.from)} to {hourName(s.to + 1)}</th>{COLUMNS.map(([k]) => <td key={k} data-kind="number">{s.row[k]}</td>)}</tr>)}</tbody>
  </table></div>;
}

export function BatteryInputs({ draft, edit, disabled, hourly, years, paste, everyHour: everyHourEditor, onOpenProposal }: { draft: BatteryDraft; edit: Edit; disabled: boolean; hourly: string | null; years: number; paste: React.ReactNode;
  /** The editor of a plan with its own values for every hour; null while that is not available. */
  everyHour: React.ReactNode;
  /** True while prices or cycles are typed and the hours for them are not accepted yet. */
  onOpenProposal: (open: boolean) => void }) {
  const b = draft.battery, rows = draft.rows;
  const [way, setWay] = useState<"price" | "hours" | "every">(hourly && everyHourEditor ? "every" : "price");
  const first = (key: string, none: number) => { const h = rows.findIndex((r) => num(r[key]) > 0); return h < 0 ? none : h; };
  const [ask, setAsk] = useState<{ cycles: string; buy: string; sell: string; chargeFrom: number; sellFrom: number } | null>(null);
  const [note, setNote] = useState("");
  const proposing = ask !== null;
  useEffect(() => { onOpenProposal(proposing); }, [proposing, onOpenProposal]);

  const day = useMemo(() => (hourly ? null : readDay(b as unknown as BatteryNumbers, rows, years)), [b, rows, years, hourly]);
  // Back from the hours of a file: the day that repeats now is shown for editing.
  const wasHourly = useRef(hourly !== null);
  useEffect(() => { if (wasHourly.current && hourly === null) setWay("hours"); wasHourly.current = hourly !== null; }, [hourly]);
  const usable = num(b.usable_energy_mwh);
  const now = ask ?? {
    cycles: day && usable > 0 ? String(Number((day.boughtMwh * num(b.charge_efficiency) / usable).toFixed(3))) : "",
    buy: sameAllDay(rows, "buy_price_eur_mwh") ?? "", sell: sameAllDay(rows, "sell_price_eur_mwh") ?? "",
    chargeFrom: first("charge_mw", 2), sellFrom: first("discharge_mw", 18) };
  const plan = ask && !hourly ? proposePlan(b as unknown as BatteryNumbers, now, rows, draft.rowMeta.map((m) => m.available !== false)) : null;
  const proposed = plan?.ok ? readDay(b as unknown as BatteryNumbers, plan.rows, years) : null;

  const set = (changes: Battery) => { setNote(""); edit((d) => {
    const next = { ...d.battery, ...changes };
    const hours = hoursOf(next.usable_energy_mwh ?? "", next.discharge_power_mw ?? "");
    if (("usable_energy_mwh" in changes || "discharge_power_mw" in changes) && hours) next.duration_hours = hours;
    if ("charge_efficiency" in changes || "discharge_efficiency" in changes) next.round_trip_efficiency = product(next.charge_efficiency ?? "", next.discharge_efficiency ?? "") ?? next.round_trip_efficiency;
    return { ...d, battery: next };
  }); };
  const allDay = (key: string, value: string) => edit((d) => ({ ...d, rows: d.rows.map((r) => ({ ...r, [key]: value })) }));
  const box = (key: string, label: string, unit: string, help?: string) => <Box key={key} label={label} unit={unit} name={key} value={b[key] ?? ""} disabled={disabled} help={help} onChange={(v) => set({ [key]: v.replace(",", ".") })} />;
  const share = (key: string, label: string, help?: string) => <Percent key={key} label={label} name={key} value={b[key] ?? ""} disabled={disabled} help={help} onChange={(v) => set({ [key]: v })} />;
  const everyHour = (key: string, label: string, unit: string) => {
    const value = sameAllDay(rows, key);
    return value === null ? <div className="wsf-field" key={key}><span>{label}<small> {unit}</small></span><output data-bess-day={key}>Different by hour</output></div>
      : <Box key={key} label={label} unit={unit} name={`day:${key}`} value={value} disabled={disabled} onChange={(v) => allDay(key, v.replace(",", "."))} />;
  };
  const asked = (changes: Partial<typeof now>) => { setNote(""); setAsk({ ...now, ...changes }); };
  const hourPick = (key: "chargeFrom" | "sellFrom", label: string) => <label className="wsf-field"><span>{label}<small> UTC</small></span>
    <select value={now[key]} disabled={disabled} data-battery-ask={key} onChange={(e) => asked({ [key]: Number(e.target.value) })}>
      {rows.map((_, h) => <option key={h} value={h}>{hourName(h)}</option>)}</select></label>;

  return <>
    <section className="wsf-panel" aria-label="Battery">
      <div className="wsf-fields">
        {box("discharge_power_mw", "Power", "MW")}
        {box("usable_energy_mwh", "Usable energy", "MWh")}
        <Box label="Duration" unit="hours" name="duration_hours" value={dec(b.duration_hours) ? amount(num(b.duration_hours)) : ""} disabled help="Usable energy divided by power" />
        <Percent label="Energy returned" name="round_trip_efficiency" value={b.round_trip_efficiency ?? ""} disabled={disabled}
          help={`Sold energy per energy bought. Stored as ${percentOf(b.charge_efficiency ?? "")} % when charging and ${percentOf(b.discharge_efficiency ?? "")} % when selling.`}
          onChange={(v) => set({ charge_efficiency: "1", discharge_efficiency: v })} />
        {share("calendar_loss_per_year", "Ageing a year")}
        {share("cycle_loss_per_efc", "Ageing for each full cycle")}
      </div>
    </section>

    <section className="wsf-panel" aria-label="Trading">
      <h2>Trading</h2>
      {hourly && !everyHourEditor ? <p data-battery-hourly="true">This battery uses its own imported plan with a price for every hour ({hourly}). It is kept exactly as it was imported and cannot be changed here.</p> : <>
        {!hourly && <fieldset className="wsf-choice" disabled={disabled}><legend>How do you want to enter trading?</legend>
          <label><input type="radio" name="battery-way" checked={way === "price"} data-battery-way="price" onChange={() => setWay("price")} /><span><strong>One buy and one sell price</strong> FINCO proposes the hours. You check and accept.</span></label>
          <label><input type="radio" name="battery-way" checked={way === "hours"} data-battery-way="hours" onChange={() => { setWay("hours"); setAsk(null); }} /><span><strong>24 own hours</strong> Your hours and prices, the same every day.</span></label>
          {everyHourEditor && <label><input type="radio" name="battery-way" checked={way === "every"} data-battery-way="every" onChange={() => { setWay("every"); setAsk(null); }} /><span><strong>Own prices for every hour</strong> A file with every hour of all years.</span></label>}
        </fieldset>}
        {hourly || way === "every" ? everyHourEditor : way === "price" ? <>
          <div className="wsf-fields">
            {([["cycles", "Full cycles a day", ""], ["buy", "Buy at", "€/MWh"], ["sell", "Sell at", "€/MWh"]] as const).map(([key, label, unit]) =>
              <Box key={key} label={label} unit={unit} name={`ask:${key}`} value={now[key]} disabled={disabled} onChange={(v) => asked({ [key]: v.replace(",", ".") })} />)}
            {hourPick("chargeFrom", "Start charging")}{hourPick("sellFrom", "Start selling")}
          </div>
          {plan && !plan.ok && <p className="wsf-alert" role="alert" data-battery-cannot="true">{plan.message}</p>}
          {plan?.ok && <div className="wsf-proposal" data-battery-proposed="true">
            <h3>Proposed day</h3>
            <p>Charges at full power from {hourName(now.chargeFrom)} and sells at full power from {hourName(now.sellFrom)}. This is a fixed rule, not the best possible trading.</p>
            <DayTable rows={plan.rows} />
            {proposed?.problems.map((p) => <p className="wsf-alert" key={p}>{p}</p>)}
            <div className="wsf-dialog-foot">
              <button type="button" className="fm-btn fm-btn-primary" disabled={disabled} data-battery-accept="true"
                onClick={() => { edit((d) => ({ ...d, rows: plan.rows })); setAsk(null); setNote("These hours are now in your inputs. Save to store them."); }}>Use these hours</button>
              <button type="button" className="fm-btn" data-battery-dismiss="true" onClick={() => setAsk(null)}>Keep the present hours</button>
            </div></div>}
        </> : <>
          <div className="wsf-scroll wsf-day-table" tabIndex={0} role="region" aria-label="Daily hours and prices"><table className="wsf-table" data-bess-dispatch="true">
            <thead><tr><th scope="col">Hour, UTC</th>{COLUMNS.map(([k, l, u]) => <th key={k} scope="col" data-kind="number">{l} <small>{u}</small></th>)}</tr></thead>
            <tbody>{rows.map((row, i) => <tr key={i}><th scope="row">{hourName(i)}</th>
              {COLUMNS.map(([key, , unit]) => <td key={key} data-kind="number"><input type="text" inputMode="decimal" value={row[key]} disabled={disabled} data-bess-cell={`${i}:${key}`}
                data-bad={dec(row[key]) ? undefined : "true"} aria-invalid={dec(row[key]) ? undefined : true} aria-label={`Hour ${i} ${LABELS[key]} (${unit})`}
                onChange={(e) => edit((d) => ({ ...d, rows: d.rows.map((r, j) => (j === i ? { ...r, [key]: e.target.value } : r)) }))} /></td>)}</tr>)}</tbody>
          </table></div>
          {paste}
        </>}
        {note && <p className="wsf-ok" role="status" data-battery-note="true">{note}</p>}
        {!hourly && <><h3>The day FINCO will use</h3>
        {day ? <><p>Every day: buys {amount(day.boughtMwh)} MWh and sells {amount(day.soldMwh)} MWh. Prices: {sameAllDay(rows, "buy_price_eur_mwh") !== null && sameAllDay(rows, "sell_price_eur_mwh") !== null
          ? `buys at ${rows[0].buy_price_eur_mwh}, sells at ${rows[0].sell_price_eur_mwh} €/MWh.` : "different by hour."}</p>
          <DayBars rows={rows} stored={day.hours.map((h) => h.stored)} />
          {day.problems.slice(0, 4).map((p) => <p className="wsf-alert" key={p} data-battery-problem="true">{p}</p>)}</>
          : <p className="wsf-alert" data-battery-problem="true">Fill in every number of the battery and of the 24 hours. An empty box is not zero.</p>}</>}
      </>}
    </section>

    <details className="wsf-panel wsf-more-fields" data-battery-limits="true"><summary><strong>Limits and fees</strong> <span>Charge {b.charge_power_mw} MW, grid {b.grid_import_limit_mw} MW in and {b.grid_export_limit_mw} MW out, stored energy up to {percentOf(b.soc_max ?? "")} %</span></summary>
      <div className="wsf-fields">
        {box("charge_power_mw", "Charge power", "MW")}{box("grid_import_limit_mw", "Grid limit when buying", "MW")}{box("grid_export_limit_mw", "Grid limit when selling", "MW")}
        {box("installed_energy_mwh", "Installed energy", "MWh", "At least the usable energy")}
        {share("soc_min", "Lowest stored energy", "0 % in this version: the battery starts and ends each day empty")}{share("soc_max", "Highest stored energy")}
        {share("charge_efficiency", "Kept when charging")}{share("discharge_efficiency", "Kept when selling")}
        {share("minimum_soh", "Lowest allowed capacity", "Share of the energy it had when new")}{box("useful_life_years", "Life of the battery", "years")}
        {!hourly && <>{everyHour("import_charge_eur_mwh", "Fee when buying", "€/MWh")}{everyHour("export_charge_eur_mwh", "Fee when selling", "€/MWh")}{everyHour("auxiliary_grid_mw", "Own use", "MW")}</>}
        <Box label="Running cost by use" unit="€ for each MWh in and out of the battery" name="variable_om" value={draft.variableOm} disabled={disabled} onChange={(v) => edit((d) => ({ ...d, variableOm: v }))} />
        <label className="wsf-field"><span>Where the plan comes from</span><input type="text" value={draft.sourceRef} disabled={disabled} data-bess-field="source_ref" onChange={(e) => edit((d) => ({ ...d, sourceRef: e.target.value }))} /></label>
      </div></details>
  </>;
}
