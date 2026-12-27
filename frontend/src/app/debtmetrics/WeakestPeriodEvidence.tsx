import type { WeakestPeriod } from "./types";
const money=(n:number|null)=>n==null?"Not recorded":new Intl.NumberFormat("en",{maximumSignificantDigits:12}).format(n*1000)+" EUR";
/** Whole euros are enough to read; an amount below one euro keeps its digits, and the details below keep all of them. */
const readable=(n:number|null)=>n==null||Math.abs(n)<0.001?money(n):new Intl.NumberFormat("en",{maximumFractionDigits:0}).format(n*1000)+" EUR";
export function WeakestPeriodEvidence({point:p,tail=false,rawAverage=null}:{point:WeakestPeriod;tail?:boolean;rawAverage?:number|string|null}) {
  return <section aria-label={tail?"Sub-resolution Senior service":"Weakest measurable Senior coverage period"} data-weakest-period={tail?undefined:p.period_index} data-sub-resolution-period={tail?p.period_index:undefined}>
    <h4>{tail?"Raw sub-resolution observation":"Weakest measurable Senior coverage"} · {p.date ?? "period "+p.period_index}</h4>
    <p>Base CFADS <strong>{readable(p.base_cfads_keur)}</strong> ÷ scheduled Senior service <strong>{readable(p.debt_service_keur)}</strong>. Sponsor and shareholder-loan service are not in this denominator.</p>
    {p.display_basis!=="RAW" && <p role="status"><strong>N/M · {p.display_basis==="ZERO_SERVICE"?"zero scheduled service":"service below cash resolution"}</strong>. This is not a covenant pass. No amount has been written off.</p>}
    {p.base_cfads_keur!==null && p.base_cfads_keur<0 && <p role="status"><strong>Negative cash available for debt service: {money(p.base_cfads_keur)}.</strong></p>}
    <details><summary>Inspect the denominator and facility balances</summary>
      <p>Principal {money(p.principal_keur)} · interest {money(p.interest_keur)} · opening {money(p.senior_opening_keur)} · closing {money(p.senior_closing_keur)}.</p>
      <p>Unrounded: base CFADS {money(p.base_cfads_keur)}, scheduled Senior service {money(p.debt_service_keur)}.</p>
      <p>Recorded shortfall {money(p.shortfall_keur)} · cash after Senior {money(p.cash_after_senior_keur)}. Raw recorded ratio: {p.dscr}x. {rawAverage!==null && <>Raw recorded average: {rawAverage}x.</>}</p>
      {p.facilities.length ? <div className="wf-table-wrap"><table className="rcm-table"><caption>Contracted facilities in this selected Run. CFADS is shared; standalone lender DSCR is unavailable because no lender-specific CFADS is allocated.</caption>
        <thead><tr>{["Facility","Total construction draws","Opening","Principal","Interest","Service","Closing","Maturity"].map(h=><th key={h} scope="col">{h}</th>)}</tr></thead>
        <tbody>{p.facilities.map(f=><tr key={f.instrument_id}><th scope="row">{f.instrument_id}</th>{[f.drawn_keur,f.opening_keur,f.principal_keur,f.interest_keur,f.debt_service_keur,f.closing_keur].map((n,i)=><td key={i}>{money(n)}</td>)}<td>{f.maturity_date}</td></tr>)}</tbody></table></div>:<p>{p.facility_reason}</p>}
    </details>
  </section>;
}
