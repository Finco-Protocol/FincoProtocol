// B1d: "Check before the run". One step instead of a confirmation screen and a second Run: it shows the exact values the server offered,
// writes the same server confirmation, and starts the Run only after the confirmation was read back. The server asks again only when one of
// these values changes; nothing here decides that.
import { useEffect, useRef, useState } from "react";
import type { BessConfirmationOffer } from "../api";
import { type ConfirmationSave, saveRunConfirmation, verifyConfirmation } from "../bess/bessApi";
import { useReportPending, useSingleFlight, useUnresolvedLock } from "../workflow/workflowShared";
import { PlainText } from "./PlainText";

const n = (value: number, digits = 3) => value.toLocaleString("en-US", { maximumFractionDigits: digits });

export function BatteryCheck({ project, offer, blocked, onConfirmed, onCancel }: {
  project: string; offer: BessConfirmationOffer; blocked: boolean; onConfirmed: (hash: string) => void; onCancel: () => void;
}) {
  const lockKey = `bess-run-confirmation:${project}`;
  const [locked, setLocked] = useUnresolvedLock(lockKey);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const singleFlight = useSingleFlight();
  const live = useRef(true);
  const box = useRef<HTMLElement>(null);
  useEffect(() => { live.current = true; box.current?.focus({ preventScroll: true }); box.current?.scrollIntoView({ block: "nearest" }); return () => { live.current = false; }; }, []);
  useReportPending(lockKey, busy || locked);

  const send = (ask: () => Promise<ConfirmationSave>) => void singleFlight(async () => {
    setBusy(true); setNote("");
    const result = await ask();
    if (!live.current) return;
    setBusy(false);
    if (result.kind === "saved") { setLocked(false); onConfirmed(result.hash); return; }
    setLocked(result.kind === "unknown");
    setNote(result.kind === "unknown" ? "We could not confirm that these values were stored. Check again before you run." : result.message);
  });

  const v = offer.values;
  return <section ref={box} tabIndex={-1} className="wsf-panel wsf-ready" aria-labelledby="wsf-ready-title" data-battery-check={locked ? "unknown" : busy ? "saving" : "open"} data-battery-check-scope={offer.scope}>
    <h2 id="wsf-ready-title">Check before the run</h2>
    <p>The run uses these costs and this tax. You are asked again only when one of them changes.</p>
    <div className="wsf-scroll" tabIndex={0} role="region" aria-label="Costs used by the run"><table className="wsf-table"><thead><tr><th scope="col">Item</th><th scope="col" data-kind="number">Amount</th><th scope="col">Terms</th></tr></thead>
      <tbody>
        <tr><th scope="row"><strong>Building costs</strong></th><td data-kind="number" data-bess-confirm-capex={v.hard_capex_total_keur}><strong>{n(v.hard_capex_total_keur)} k€</strong></td><td /></tr>
        {offer.capex_lines.map((line, i) => <tr key={`c${i}`}><th scope="row">{line.name}</th><td data-kind="number">{n(line.amount_keur)} k€</td><td>{line.book_life_years ? `Written off over ${line.book_life_years} years` : "Written off over the usual life of its kind"}</td></tr>)}
        <tr><th scope="row"><strong>Yearly costs, first year</strong></th><td data-kind="number"><strong>{n(v.fixed_opex_y1_total_keur)} k€</strong></td><td /></tr>
        {offer.fixed_opex_lines.map((line, i) => <tr key={`o${i}`}><th scope="row">{line.name || "Yearly cost"}</th><td data-kind="number">{line.y1_amount_keur === null ? "not entered" : `${n(line.y1_amount_keur)} k€`}</td>
          <td>{line.indexation_pct === undefined ? "" : `Rises ${n(line.indexation_pct, 6)} % a year`}</td></tr>)}
        <tr><th scope="row"><strong>Running cost by use</strong></th><td data-kind="number" data-bess-confirm-vom={v.variable_om_eur_per_dc_mwh}>{n(v.variable_om_eur_per_dc_mwh, 6)} €/MWh</td><td>For each MWh in and out of the battery</td></tr>
        <tr><th scope="row"><strong>Profit tax</strong></th><td data-kind="number" data-bess-confirm-cit={v.effective_cit_rate_pct}>{n(v.effective_cit_rate_pct, 6)} %</td>
          <td>Losses are carried forward for {v.loss_carryforward_years} years, up to {n(v.loss_carryforward_cap * 100, 2)} % of the profit. FINCO does not check the tax rules of the country.</td></tr>
      </tbody></table></div>
    {note && <p className="wsf-alert" role="alert" data-battery-check-note="true"><PlainText message={note} /></p>}
    {blocked && !locked && <p>Save your changes first. Then run again.</p>}
    <div className="wsf-dialog-foot">
      {locked ? <button type="button" className="fm-btn fm-btn-primary" disabled={busy} data-battery-check-verify="true" onClick={() => send(() => verifyConfirmation(project, offer))}>{busy ? "Checking…" : "Check now"}</button>
        : <button type="button" className="fm-btn fm-btn-primary" disabled={busy || blocked} data-battery-check-confirm="true" onClick={() => send(() => saveRunConfirmation(project, offer))}>{busy ? "Saving…" : "Confirm and run"}</button>}
      {!locked && <button type="button" className="fm-btn" disabled={busy} data-battery-check-cancel="true" onClick={onCancel}>Not now</button>}
      <a href="#inputs/capex" className="wsf-link">Open Costs</a><a href="#inputs/tax" className="wsf-link">Open Tax</a>
    </div>
  </section>;
}
