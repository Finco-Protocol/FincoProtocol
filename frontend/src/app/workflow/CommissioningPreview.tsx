import { useEffect, useState } from "react";
import { commissioningMargin, type UnbookedTestSale } from "./commissioningPreview";
import { isCoverageWindow, type Window } from "./contractCoverage";
import { isIsoDate } from "./ModelWorkflowValidation";

const emptySale:UnbookedTestSale={date:"",mwh:"",price:"",relatedCost:""};
const eur=new Intl.NumberFormat("en",{style:"currency",currency:"EUR"});
type Timing = { key: string; window: Window | null };

async function savedConstruction(project:string,cod:string,months:number,signal:AbortSignal):Promise<Window|null> {
  const params=new URLSearchParams({project});
  try {
    const response=await fetch("/v2/model-react/construction-timing?"+params,
      {credentials:"same-origin",cache:"no-store",headers:{Accept:"application/json"},signal});
    if (!response.ok) return null;
    const body=await response.json();
    const timing=body?.saved;
    const window={start:timing?.derived_start,end:timing?.cod_date};
    // The timing endpoint has no CAS stamp. Its immutable source inputs MUST equal the matched Project & Timeline read.
    return body?.ok===true && body.project?.code===project && timing?.engine_reproducible===true &&
      timing?.construction_months===months && window.end===cod && isCoverageWindow(window) ? window : null;
  } catch { return null; }
}

export function CommissioningPreview({project,cod,months,savedHash}:{project:string;cod:string;months:number|null;savedHash:string}) {
  const [enabled,setEnabled]=useState(false);
  const [timing,setTiming]=useState<Timing|null>(null);
  const [sale,setSale]=useState<UnbookedTestSale>(emptySale);
  const key=JSON.stringify([project,cod,months,savedHash]);
  const available=isIsoDate(cod) && !!savedHash && months!==null;
  useEffect(()=>{
    if (!enabled || !available || months===null) return;
    const abort=new AbortController();
    void savedConstruction(project,cod,months,abort.signal).then(window=>{
      if (!abort.signal.aborted) setTiming({key,window});
    });
    return ()=>abort.abort();
  },[enabled,available,key,project,cod,months]);

  const window=timing?.key===key ? timing.window : null;
  const value=enabled && window && available ? commissioningMargin(sale,window) : null;
  const field=(k:keyof UnbookedTestSale,label:string)=><label className="wf-field">
    <strong>{label}</strong>
    <input className="fm-input" value={sale[k]} type={k==="date"?"date":"text"}
      min={k==="date"?window?.start:undefined} inputMode={k==="date"?undefined:"decimal"} maxLength={24}
      onChange={e=>setSale({...sale,[k]:e.target.value})}/>
  </label>;

  return <section className="fm-card wf-commissioning-preview" aria-label="Pre-COD test generation preview" data-commissioning-preview="true">
    <label className="wf-commissioning-toggle">
      <input type="checkbox" checked={enabled} onChange={e=>{setEnabled(e.target.checked);setTiming(null);if(!e.target.checked) setSale(emptySale);}}/>
      Preview a pre-COD test sale
    </label>
    <p className="fm-info-note"><strong>Unbooked calculator.</strong> The entries are not saved and never change a Run, CAPEX, tax, reported cash or lender coverage.</p>
    {enabled && (!available || (timing?.key===key && !window)) && <p role="status">Usable saved construction dates could not be verified. Check Project &amp; Timeline before previewing a test sale.</p>}
    {enabled && available && timing?.key!==key && <p role="status">Checking the saved construction dates…</p>}
    {enabled && window && available && <>
      <p className="fm-info-note">Metered delivery must be from {window.start} to before {window.end} (COD). This margin is earned on delivery, not proof of collection. Do not include costs already in CAPEX.</p>
      <div className="wf-grid">
        {field("date","Metered delivery date")}
        {field("mwh","Electricity sold (MWh)")}
        {field("price","Realized sale price (EUR/MWh)")}
        {field("relatedCost","Related cost of electricity sold (EUR)")}
      </div>
      {value && "error" in value && <p role="status" className="wf-error">{value.error}</p>}
      {value && !("error" in value) && <dl className="wf-commissioning-result" data-commissioning-result="true">
        <div><dt>Gross proceeds</dt><dd>{eur.format(value.gross)}</dd></div>
        <div><dt>Related cost</dt><dd>{eur.format(value.relatedCost)}</dd></div>
        <div><dt>Unbooked margin (before tax)</dt><dd>{eur.format(value.margin)}</dd></div>
      </dl>}
      <p className="fm-info-note">Under IAS 16, sales while preparing an asset for intended use and their related costs go to profit or loss, not as a reduction of PPE. Separately qualifying asset-testing costs are distinct from the cost of the electricity sold. This tool neither determines the accounting availability date nor makes journal entries.</p>
    </>}
  </section>;
}
