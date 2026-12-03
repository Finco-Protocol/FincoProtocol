// FINCO53C (closed candidate): confirm the exact effective Storage costs and tax that a typed Run refusal offered.
// The values, scope, CAS and digest come ONLY from the server's structured offer (never parsed from text). Saving it is a
// Save, never a Run: saved / refused / UNKNOWN, with a committed read-back before "saved", a synchronous single-flight
// guard, and the shared unresolved lock + pending registry (Run, Save All and navigation are blocked while unresolved).
import { useEffect, useRef, useState } from "react";
import type { BessConfirmationOffer } from "../api";
import { useReportPending, useSingleFlight, useUnresolvedLock } from "../workflow/workflowShared";
import { saveRunConfirmation, verifyConfirmation } from "./bessApi";

const fmt = (n: number, digits = 3) => n.toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: digits });

export function BessRunConfirmation({ project, offer, onSaved }: { project: string; offer: BessConfirmationOffer; onSaved: (text: string) => void }) {
  // The parent keys this component by project + scope + digest + CAS: a changed offer always starts unacknowledged.
  const lockKey = `bess-run-confirmation:${project}`;
  const [locked, setLocked] = useUnresolvedLock(lockKey);
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ tone: "error" | "conflict"; text: string } | null>(null);
  const singleFlight = useSingleFlight();
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  useReportPending(lockKey, busy || locked);

  function settle(result: Awaited<ReturnType<typeof saveRunConfirmation>>) {
    if (!live.current) return;                       // no stale callback adopts a result into another view
    if (result.kind === "saved") {
      setLocked(false);
      onSaved("Confirmation saved and verified on the server. Press Run to calculate with exactly these values. Any later change to costs or tax needs a new confirmation.");
    } else if (result.kind === "refused") {
      setLocked(false); setChecked(false);
      setNote({ tone: "error", text: result.message });
    } else {
      setLocked(true);
      setNote({ tone: "conflict", text: result.message });
    }
  }

  async function confirm() {
    if (!checked || locked) return;
    await singleFlight(async () => {
      setBusy(true); setNote(null);
      const result = await saveRunConfirmation(project, offer);
      if (live.current) setBusy(false);
      settle(result);
    });
  }

  async function reconcile() {
    await singleFlight(async () => {
      setBusy(true);
      const result = await verifyConfirmation(project, offer);
      if (live.current) setBusy(false);
      settle(result);
    });
  }

  const v = offer.values;
  return (
    <section className="fm-info-note" aria-labelledby="bess-run-confirm-title" data-bess-run-confirmation={offer.digest.slice(0, 12)}
             data-bess-run-confirmation-scope={offer.scope} data-bess-run-confirm-state={locked ? "unknown" : busy ? "saving" : "open"}>
      <h3 id="bess-run-confirm-title">Confirm Storage costs and tax before Run</h3>
      <dl data-bess-run-confirmation-values="true">
        <dt>Scope</dt><dd>{offer.scope === "base" ? "Base case" : `Scenario ${offer.scope}`}</dd>
        <dt>Corporate income tax rate</dt><dd data-bess-confirm-cit={v.effective_cit_rate_pct} data-bess-confirm-cit-source={v.cit_rate_source}>
          {fmt(v.effective_cit_rate_pct, 6)} %{" "}
          {v.cit_rate_source === "ENTERED_BY_USER"
            ? "(entered by you)"
            : <strong>(template default: no rate was entered for this project; check it against your tax advice or enter the rate in Tax)</strong>}
        </dd>
        <dt>Hard CAPEX</dt><dd data-bess-confirm-capex={v.hard_capex_total_keur}>{fmt(v.hard_capex_total_keur)} kEUR ({offer.capex_lines.length} lines)</dd>
        <dt>Fixed OPEX, year 1</dt><dd>{fmt(v.fixed_opex_y1_total_keur)} kEUR ({offer.fixed_opex_lines.length} items)</dd>
        <dt>Variable O&amp;M</dt><dd data-bess-confirm-vom={v.variable_om_eur_per_dc_mwh}>{fmt(v.variable_om_eur_per_dc_mwh, 6)} EUR/DC-MWh</dd>
        <dt>Tax losses</dt><dd>carried forward {v.loss_carryforward_years} years, cap {fmt(v.loss_carryforward_cap * 100, 2)} %</dd>
      </dl>
      <details>
        <summary>CAPEX lines</summary>
        <ul>{offer.capex_lines.map((line, i) => <li key={i}>{line.name}: {fmt(line.amount_keur)} kEUR ({line.asset_class}
          {line.book_life_years ? `, book life ${line.book_life_years} years` : ", asset-class table life"}
          {line.spending_profile && line.spending_profile.length
            ? `, paid ${line.spending_profile.map((w, k) => fmt((k === 0 ? w + (line.y0_share ?? 0) : w) * 100, 6)).join(" / ")} % by construction period`
            : ""})</li>)}</ul>
      </details>
      <details>
        <summary>Fixed OPEX lines</summary>
        <ul>{offer.fixed_opex_lines.map((line, i) => <li key={i}>{line.name}: {fmt(line.y1_amount_keur ?? 0)} kEUR/year{line.indexation_pct !== undefined ? `, indexed ${fmt(line.indexation_pct, 6)} %/year` : ""}</li>)}</ul>
      </details>
      <p data-bess-confirm-cost-mode={offer.cost_mode ?? "TOTAL_ONLY"}>{v.tax_template} {offer.cost_mode === "ITEMIZED"
        ? `Itemized Storage cost lines (proposed labels, not approved categories). ${offer.tax_depreciation_basis ?? ""}`
        : "Total-only costs: Storage cost categories are not itemized for this Run; these totals are used as entered."} 0 % is a valid tax rate.</p>
      <label>
        <input type="checkbox" checked={checked} disabled={busy || locked} onChange={(e) => setChecked(e.target.checked)} data-bess-run-confirm-check="true" />
        {" "}I reviewed these exact values
      </label>
      {" "}
      <button type="button" className="fm-btn fm-btn-primary" disabled={!checked || busy || locked} onClick={confirm} data-bess-run-confirm-save="true">
        {busy ? "Saving…" : "Save confirmation"}
      </button>
      {locked && <>{" "}<button type="button" className="fm-btn" disabled={busy} onClick={reconcile} data-bess-run-confirm-verify="true">Check saved state</button></>}
      {note && <p role="alert" data-bess-run-confirm-note={note.tone}>{note.text}</p>}
    </section>
  );
}
