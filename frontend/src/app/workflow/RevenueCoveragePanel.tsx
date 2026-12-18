import { contractCoverage, shareText, type Window } from "./contractCoverage";
import type { StreamDraft } from "./ModelWorkflowValidation";

export function RevenueCoveragePanel({streams, horizon}:{streams:StreamDraft[];horizon:Window|null}) {
  const rows=contractCoverage(streams,horizon);
  return <section className="fm-card" aria-label="Contract coverage" data-revenue-coverage="true">
    <strong>Contract coverage · working inputs</strong>
    <p className="fm-info-note">End dates are exclusive. Unallocated generation earns no booked revenue in an explicit book. CfD notional is not a second physical sale. This is a draft check, not a financial Run.</p>
    {!horizon && <p className="fm-info-note">Operating horizon unavailable; only entered dates are shown.</p>}
    {!rows.length ? <p>Enter valid delivery dates to see coverage.</p> : <div className="wf-table-wrap"><table className="fm-table"><thead><tr>
      <th>Delivery window</th><th>Physical sales</th><th>Unallocated</th><th>Financial hedge</th></tr></thead><tbody>
      {rows.map(r=><tr key={r.start} data-coverage-start={r.start}><td>{r.start} → {r.end}</td>
        <td>{r.physical.join(", ") || "No buyer"}<br/>PPA {shareText(r.ppa)} · Merchant {shareText(r.market)}{r.residual.length?" + explicit residual":""}
          {r.fixed.length>0&&<small> · {r.fixed.join("; ")}</small>}{r.issues.map(x=><p role="alert" key={x}>{x}</p>)}</td>
        <td>{r.open===null?(r.incomplete?"Incomplete draft":r.issues.length?"Invalid":"Needs physical MWh check"):shareText(r.open)}</td>
        <td>{r.overlays.length?r.overlays.join(", ")+" · "+shareText(r.hedge):"None"}</td></tr>)}</tbody></table></div>}
  </section>;
}
