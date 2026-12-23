import { Say } from "../frame/SayText";
import { isUnconfiguredFacility, unsupportedReason } from "./facilityState";
import { useReportPrecision } from "../ReportPrecision";
import { reportAmount } from "../reportFormatting";
import type { FinancingStudioPayload } from "./types";

/** Existing server-admitted rows, not new debt types or a second writer. A working commitment is not a Run. */
export function CapitalStructureSummary({studio}:{studio:FinancingStudioPayload}) {
  const {precision}=useReportPrecision();
  const cash=(v:number|null|undefined)=>typeof v==="number"&&Number.isFinite(v)?reportAmount(v,precision)+" kEUR":"Not recorded";
  const stack=studio.capital_stack, rows=(stack?.rows??[]).filter(r=>!isUnconfiguredFacility(r));
  const two=studio.multisenior?.active===true, result=studio.financing_evidence?.metrics?.find(m=>m.label==="Actual sized Senior debt");
  return <section aria-label="Capital structure at a glance" data-capital-structure-summary="true">
    <strong>Capital structure at a glance</strong>
    <div className="wf-table-wrap" tabIndex={0} role="region" aria-label="Saved instruments"><table className="rcm-table"><thead><tr><th>Instrument / legal role</th><th>Saved terms</th><th>Lender treatment</th><th>State</th></tr></thead><tbody>
      {rows.map(r=><tr key={r.instrument_id}><th scope="row">{r.name} · {r.type}</th><td>{cash(r.commitment_keur)} · {r.repayment}</td><td>{r.rank}</td><td>{r.status}{r.readiness && " · "+r.readiness}</td></tr>)}
      {!rows.length && <tr><th scope="row">Senior lender</th><td>See debt terms below</td><td>Senior service before sponsor returns</td><td>No saved multi-facility terms</td></tr>}
      <tr><th scope="row">Sponsor equity / shareholder loan</th><td>{studio.sponsor_view?.mode || "Not recorded"}</td><td>Do not treat shareholder lending as Senior service</td><td>{two?"Residual equity; no active SHL with this pair":"See sponsor funding terms below"}</td></tr></tbody></table></div>
    <p><strong><Say>Senior principal in the committed Run ·</Say> {studio.freshness.replace(/_/g," ")}:</strong> {cash(result?.value)}. {studio.freshness==="NOT_RUN"?<Say>No committed Run; staged terms are not funded cash.</Say>:"A recorded funding result, not an estimate from staged edits."}</p>
    <p>{two?"Credit stress: these contractual Senior commitments stay fixed. A weaker tariff changes coverage, not the contracted principal.":"A sizing case can re-size debt under its selected method. A flat DSCR target does not prove fixed debt survived a downside."}</p>
    {!!stack?.unsupported?.length && <details><summary>Which combinations are not executable?</summary><ul>{stack.unsupported.map(r=><li key={r.name}><strong>{r.name}:</strong> <Say>{unsupportedReason(r)}</Say></li>)}</ul></details>}
  </section>;
}
