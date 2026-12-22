import { useState } from "react";
import type { EffectiveProductionBasis as Basis } from "../types";
import { hoursFromAnnualMwh } from "./annualEnergy";

const quantity = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 2 });
const rate = new Intl.NumberFormat("en-GB", { style: "percent", maximumFractionDigits: 4 });

const origin = (explicit: boolean) => (explicit ? "Entered" : "Model default");
const factor = (explicit: boolean, embedded: boolean) =>
  `${origin(explicit)}; ${embedded ? "already in the entered hours, not applied again" : "applied"}`;

/** Read-only rows for the saved inputs or for one Run; the caller says which. */
export function ProductionBasisTable({ basis: v, label }: { basis: Basis; label: string }) {
  const anyEmbedded = v.plant_embedded || v.grid_embedded;
  const onset = v.degradation_annual === 0 ? "no loss in any year" : "applied from the second operating year";
  const rows = [
    [anyEmbedded ? "Entered annual P50" : "Gross annual P50", quantity.format(v.gross_mwh), "MWh", `${quantity.format(v.capacity_mw)} MW × ${quantity.format(v.p50_hours)} h/yr`],
    ["Plant availability", rate.format(v.plant_assumption), "", factor(v.plant_explicit, v.plant_embedded)],
    ["Grid availability", rate.format(v.grid_assumption), "", factor(v.grid_explicit, v.grid_embedded)],
    ["P50 after availability", quantity.format(v.after_availability_mwh), "MWh", v.plant_embedded && v.grid_embedded ? "Entered hours are already net" : anyEmbedded ? "Remaining factor applied" : "Both factors applied"],
    ["Annual degradation", rate.format(v.degradation_annual), "", `${origin(v.degradation_explicit)}; ${onset}`],
  ];
  return <table className="wfx-table" aria-label={label}>
    <thead><tr><th scope="col">Assumption</th><th scope="col">Value</th><th scope="col">Unit</th><th scope="col">Basis</th></tr></thead>
    <tbody>{rows.map(([name, amount, unit, source]) => <tr key={name}>
      <th scope="row">{name}</th><td>{amount}</td><td>{unit}</td><td>{source}</td>
    </tr>)}</tbody>
  </table>;
}

export function EffectiveProductionBasis({ basis, refreshing }: { basis: Basis | null; refreshing: boolean }) {
  // Use null for unavailable and deliberately retain an actual zero availability/volume.
  const values = basis && !refreshing ? basis : null;
  return <section className="wfx-group" data-effective-production-basis aria-label="Saved production basis">
    <h3 className="wf-group-head">Saved production basis</h3>
    <p className="wf-hint">Read-only reference from saved inputs. Unsaved edits are not included. Save does not update the Last Run.</p>
    {values ? <>
      <ProductionBasisTable basis={values} label="P50 production and adjustments" />
      <p className="wf-hint">Full-year P50 illustration only, before calendar proration and period-specific adjustments. If your yield already includes availability losses, choose them under “Yield already includes”. Actual energy and revenue are in the Run results.</p>
    </> : <p className="wf-hint" role="status">{refreshing ? "Refreshing saved values…" : "Saved production basis unavailable."}</p>}
  </section>;
}

/** Stages P50 hours from annual MWh. Nothing is saved until the user saves the P50 field. */
export function AnnualEnergyConverter({ capacityMw, disabled, staged, onHours }: {
  capacityMw: number; disabled: boolean; staged: boolean; onHours: (hours: string) => void;
}) {
  const [mwh, setMwh] = useState("");
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const apply = () => {
    const result = hoursFromAnnualMwh(mwh, capacityMw);
    setError(result.ok ? "" : result.message);
    setNote(result.ok ? `P50 hours set to ${quantity.format(Number(result.hours))} h/yr. Not saved yet.` : "");
    if (result.ok) onHours(result.hours);
  };
  return <div className="wfx-group" data-annual-energy-converter="true">
    <label htmlFor="wf-annual-mwh">Enter P50 as annual energy (MWh/yr)</label>{" "}
    <input id="wf-annual-mwh" className="fm-input wfx-annual-energy" type="text" inputMode="decimal" autoComplete="off" value={mwh} disabled={disabled}
           aria-invalid={error ? true : undefined} aria-describedby="wf-annual-mwh-note"
           onChange={(e) => { setMwh(e.target.value); setError(""); setNote(""); }}
           onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); apply(); } }} />{" "}
    <button type="button" className="fm-btn" disabled={disabled || !mwh.trim()} onClick={apply}>Set P50 hours</button>
    <p id="wf-annual-mwh-note" className={error ? "wf-error" : "wf-hint"} role={error ? "alert" : "status"}>
      {error || (staged && note) || `Divided by the capacity on screen, ${quantity.format(capacityMw)} MW. Changing capacity later does not change the hours.`}</p>
  </div>;
}
