import type { EffectiveProductionBasis as Basis } from "../types";

const quantity = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 2 });
const rate = new Intl.NumberFormat("en-GB", { style: "percent", maximumFractionDigits: 4 });

export function EffectiveProductionBasis({ basis, refreshing }: { basis: Basis | null; refreshing: boolean }) {
  // Use null for unavailable and deliberately retain an actual zero availability/volume.
  const values = basis && !refreshing ? basis : null;
  const rows = values ? [
    ["Gross annual P50", quantity.format(values.gross_mwh), "MWh", `${quantity.format(values.capacity_mw)} MW × ${quantity.format(values.p50_hours)} h/yr`],
    ["Plant availability", rate.format(values.plant_availability), "", "Resolved model setting"],
    ["Grid availability", rate.format(values.grid_availability), "", "Resolved model setting"],
    ["P50 after availability", quantity.format(values.after_availability_mwh), "MWh", "Both factors applied"],
    ["Annual degradation", rate.format(values.degradation_annual), "", "Applied from the second operating year"],
  ] : [];
  return <section className="wfx-group" data-effective-production-basis aria-label="Saved production basis">
    <h3 className="wf-group-head">Saved production basis</h3>
    <p className="wf-hint">Read-only reference from saved inputs. Unsaved edits are not included. Save does not update the Last Run.</p>
    {values ? <>
      <table className="wfx-table" aria-label="P50 production and adjustments">
        <thead><tr><th scope="col">Assumption</th><th scope="col">Value</th><th scope="col">Unit</th><th scope="col">Basis</th></tr></thead>
        <tbody>{rows.map(([label, amount, unit, source]) => <tr key={label}>
          <th scope="row">{label}</th><td>{amount}</td><td>{unit}</td><td>{source}</td>
        </tr>)}</tbody>
      </table>
      <p className="wf-hint">Full-year P50 illustration only, before calendar proration and period-specific adjustments. If your yield already includes availability losses, check which losses it includes before entering it as gross P50. Actual energy and revenue are in the Run results.</p>
    </> : <p className="wf-hint" role="status">{refreshing ? "Refreshing saved values…" : "Saved production basis unavailable."}</p>}
  </section>;
}
