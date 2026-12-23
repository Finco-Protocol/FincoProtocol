// B1b: the Production page of solar and wind. Hours and losses are edited here; every MWh shown comes from the server or from the last run.
import { useEffect, useRef } from "react";
import { useOptionalChanges } from "../editing/ChangesProvider";
import { sectionOfField } from "../editing/fieldSection";
import type { SheetFieldsPayload } from "../types";
import { AnnualEnergyConverter } from "../workflow/EffectiveProductionBasis";
import { validateSheetField } from "../workflow/SheetFieldsEditor";

const T = "project_setup.technical.";
export const PRODUCTION_FIELDS: ReadonlySet<string> = new Set(["p50_hours", "p90_10y_hours", "yield_loss_basis", "plant_availability_pct", "grid_availability_pct",
  "annual_degradation_pct", "capacity_factor"].map((k) => T + k));
const ALL = "NET_OF_PLANT_AND_GRID_AVAILABILITY", NONE = "GROSS_BEFORE_AVAILABILITY", PLANT = "NET_OF_PLANT_AVAILABILITY", GRID = "NET_OF_GRID_AVAILABILITY";
const n = (v: number, digits = 0) => v.toLocaleString("en-GB", { maximumFractionDigits: digits });
const pc = (v: number) => `${n(v * 100, 4)} %`;

export function ProductionPage({ data: read, disabled }: { data: SheetFieldsPayload | null; disabled: boolean }) {
  const store = useOptionalChanges();
  // While the values are read again after a save, the page keeps showing the last ones instead of disappearing.
  const kept = useRef<SheetFieldsPayload | null>(null);
  useEffect(() => { if (read) kept.current = read; }, [read]);
  const data = read ?? kept.current;
  if (!data) return <p role="status">Loading production.</p>;
  const off = disabled || !store || data.project.protected_reference;
  const field = (key: string) => data.fields.find((f) => f.field_id === T + key);
  const saved = (key: string) => String(field(key)?.value ?? "");
  const now = (key: string) => store?.get(sectionOfField(T + key), T + key)?.value ?? saved(key);
  const put = (key: string, label: string, value: string) => {
    const f = field(key);
    if (f) store?.stage({ section: sectionOfField(f.field_id), key: f.field_id, label, unit: f.unit ?? "", baseline: saved(key), value, error: validateSheetField(f, value) ?? undefined }, { coalesce: true });
  };
  const basis = data.production_basis ?? null, included = now("yield_loss_basis"), some = included === PLANT || included === GRID;
  const input = (key: string, label: string, unit: string, hint?: string) => {
    const f = field(key);
    if (!f) return null;
    const value = now(key), error = value === saved(key) ? null : validateSheetField(f, value);
    return <label className="wsf-field"><span>{label} <small>{unit}</small></span>
      <input type="text" inputMode="decimal" data-field-id={f.field_id} value={value} disabled={off || f.binding_label !== "bound"} placeholder="not entered" aria-invalid={!!error}
        onChange={(e) => put(key, label, e.target.value)} />
      {error ? <small role="alert">{error}</small> : hint && <small>{hint}</small>}</label>;
  };
  const template = (key: string, explicit: boolean | undefined, value: number | undefined) =>
    (now(key).trim() === "" && explicit === false && value !== undefined ? `Not entered. The run uses ${pc(value)} from the template.` : undefined);
  const option = (value: string, checked: boolean, title: string, text: string) => <label>
    <input type="radio" name="yield-includes" checked={checked} disabled={off} data-yield-basis={value} data-field-id={checked || (included === "" && value === ALL) ? `${T}yield_loss_basis` : undefined} onChange={() => put("yield_loss_basis", "Losses already in the hours", value)} />
    <span><strong>{title}</strong> {text}</span></label>;
  const loss = (name: string, value: number, embedded: boolean) => <tr data-production-step={name}><th scope="row">{name}</th><td className="num">{pc(value)}</td>
    <td>{embedded ? "already in the hours, not used again" : "applied"}</td></tr>;
  const changed = read === null || [...PRODUCTION_FIELDS, `${T}capacity_mw`].some((id) => { const e = store?.get(sectionOfField(id), id); return e !== undefined && e.value !== e.baseline; });
  const run = data.last_run_production ?? [], full = run.find((y) => y.complete);
  const p50 = field("p50_hours"), mw = Number(store?.get(sectionOfField(`${T}capacity_mw`), `${T}capacity_mw`)?.value ?? saved("capacity_mw"));
  return <div className="wsf-two" data-production-page="true">
    <section className="wsf-panel" aria-label="Production">
      <h2>Hours at full power</h2>
      <div className="wsf-fields">{input("p50_hours", "Expected year (P50)", "hours a year")}
        {input("p90_10y_hours", "Careful year (P90, 10 years)", "hours a year", now("p90_10y_hours").trim() === "" ? "Not entered. The run uses 90 % of the expected year." : undefined)}
        {input("annual_degradation_pct", "Ageing", "% a year", template("annual_degradation_pct", basis?.degradation_explicit, basis?.degradation_annual))}</div>
      {p50 && <AnnualEnergyConverter capacityMw={mw} disabled={off} staged={now("p50_hours") !== saved("p50_hours")} onHours={(hours) => put("p50_hours", "Expected year (P50)", hours)} />}
      <fieldset className="wsf-choice" disabled={off}><legend>What do these hours already include?</legend>
        {option(ALL, included === ALL, "All losses", "Used as they are.")}
        {option(NONE, included === NONE, "No losses", "The losses below are applied.")}
        {option(included === GRID ? GRID : PLANT, some, "Some losses", "Choose the one already included.")}
      </fieldset>
      {some && <div className="wsf-fields"><label className="wsf-field"><span>Already included</span><select value={included} disabled={off} data-yield-some="true"
        onChange={(e) => put("yield_loss_basis", "Losses already in the hours", e.target.value)}><option value={PLANT}>Plant stops</option><option value={GRID}>Grid stops</option></select></label></div>}
      {included === "" && <p data-yield-unanswered="true">Not answered. The run treats the hours as having no losses in them.</p>}
      <div className="wsf-fields">{input("plant_availability_pct", "Plant works", "% of the time", template("plant_availability_pct", basis?.plant_explicit, basis?.plant_assumption)
        ?? (included === ALL || included === PLANT ? "Already in the hours, so not used again." : undefined))}
        {input("grid_availability_pct", "Grid takes power", "% of the time", template("grid_availability_pct", basis?.grid_explicit, basis?.grid_assumption)
        ?? (included === ALL || included === GRID ? "Already in the hours, so not used again." : undefined))}</div>
      <p>Ageing starts in the second year of operation. An empty box is not 0.</p>
    </section>
    <aside className="wsf-panel" aria-label="How it adds up" data-production-sum={basis ? "READY" : "NONE"}>
      <h2>How it adds up</h2>
      {basis ? <>
        {changed && <p role="note" data-production-unsaved="true">Your unsaved changes are not in this calculation yet.</p>}
        <table className="wsf-table"><tbody>
          <tr data-production-step="Power"><th scope="row">Power</th><td className="num">{n(basis.capacity_mw, 3)} MW</td><td /></tr>
          <tr data-production-step="Hours"><th scope="row">Hours, expected year</th><td className="num">{n(basis.p50_hours, 2)}</td><td /></tr>
          {loss("Plant works", basis.plant_assumption, basis.plant_embedded)}
          {loss("Grid takes power", basis.grid_assumption, basis.grid_embedded)}
          <tr className="is-total" data-production-step="Total"><th scope="row">A full first year</th><td className="num">{n(basis.after_availability_mwh)} MWh</td><td /></tr>
        </tbody></table></> : <p>The saved values do not give a yearly amount yet.</p>}
      <h3>The last run</h3>
      {run.length === 0 ? <p data-production-no-run="true">The MWh by year appear after a run.</p> : <>
        {full && <p>{full.year}, its first full calendar year: <strong data-production-run-year={full.year}>{n(full.mwh)} MWh</strong></p>}
        <details><summary>All years of the last run</summary><table className="wsf-table"><thead><tr><th scope="col">Year</th><th scope="col" className="num">MWh</th></tr></thead>
          <tbody>{run.map((y) => <tr key={y.year}><th scope="row">{y.year}{y.complete ? "" : " (part)"}</th><td className="num">{n(y.mwh)}</td></tr>)}</tbody></table></details></>}
    </aside>
  </div>;
}
