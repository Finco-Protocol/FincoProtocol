import { useId, useMemo, useState } from "react";
import {
  chartWindow, contractCoverage, elapsedFraction, isCoverageWindow, shareText,
  type Coverage, type CoverageLayer, type Window,
} from "./contractCoverage";
import type { R04Review } from "../api";
import { useFramed } from "../frame/layout";
import { isIsoDate, type StreamDraft } from "./ModelWorkflowValidation";
import "./revenueCoverage.css";

const paints = ["#25659c","#2b816d","#7752a3","#a95424","#556f2c","#685e9b","#b07124","#1b788d"];
const paint = (s: CoverageLayer) => s.type === "cfd" ? "#744e90" : s.type === "residual" ? "#487d83" :
  s.type === "merchant" ? "#21666a" : paints[s.styleIndex % paints.length];
const gwh = (mwh:number) => new Intl.NumberFormat("en",{maximumFractionDigits:3}).format(mwh/1000)+" GWh";
const annual = (mwh:number) => gwh(mwh)+"/year";
const shownShare=(n:number,r:Coverage) => r.reviewedVolume && Math.abs(n)>=.001 ? Number((n*100).toFixed(1))+"%" : shareText(n);
function name(s:CoverageLayer) {
  const title=s.type==="ppa"?"PPA":s.type==="cfd"?"CfD":"Merchant";
  const automatic=s.id.match(/^(?:ppa|merchant|cfd)(?:-(\d+))?$/i);
  const label=automatic?(automatic[1]?title+" "+automatic[1]:title):title+" "+s.id;
  return label+(s.type==="residual"?" (explicit residual)":"");
}
const windowText = ({start,end}: Window) => start + " to " + end;
const remainingText = (r: Coverage) => r.excess ? "Over-allocated by " + (r.incompletePhysical || (r.fixed.length && !r.reviewedVolume) ? "at least " : "") + shownShare(r.excess,r) :
  r.open !== null ? shareText(r.open) + " uncovered" :
  r.fixed.length ? "Needs physical MWh check" : r.incompletePhysical ? "Incomplete physical draft" : "Unresolved physical coverage";

const physicalText = (r:Coverage) => !r.physicalLayers.length && r.open===null ? "Share not yet resolved" :
  shownShare(r.physicalShare,r)+(r.reviewedVolume?" committed against reviewed P50":r.open===null?" known share":" allocated");
function subtotal(share:number, layers:CoverageLayer[], type:CoverageLayer["type"], incomplete:boolean) {
  if (!incomplete) return shareText(share);
  return layers.some(l=>l.type===type)?shareText(share)+" known":"not yet resolved";
}

function LayerKey({layer}:{layer:CoverageLayer}) {
  return <span aria-hidden="true" className="wf-coverage-key" data-coverage-paint={layer.type} style={{backgroundColor:paint(layer)}} />;
}

function CoveragePlot({rows, axis, cod, basis}:{rows:Coverage[];axis:Window;cod:string;basis:number|null}) {
  const panelId=useId();
  const [picked, setPicked]=useState<string|null>(null);
  const current=rows.find(r=>r.start===picked) ?? rows[0];
  const legend = useMemo(() => [...new Map(rows.flatMap(r => [...r.physicalLayers,...r.hedgeLayers]).map(s=>[s.key,s])).values()], [rows]);
  const top=Math.max(1.12, ...rows.map(r=>r.physicalShare));
  const y=(share:number) => (100*share/top)+"%";
  const x = (date: string) => 100*elapsedFraction(date,axis);
  const geometry = (r: Window) => ({left:x(r.start)+"%", width:(x(r.end)-x(r.start))+"%"});
  const annotate=(r:Coverage) => windowText(r)+". "+physicalText(r)+". "+remainingText(r)+". "+
    [...r.physicalLayers,...r.hedgeLayers].map(s=>name(s)+": "+shareText(s.share)).join("; ");
  const tickLabel=axis.start===cod ? "COD" : "Start";
  const tickDates:string[]=[];
  for (const {start} of rows) {
    const previous=tickDates[tickDates.length-1] ?? axis.start;
    if (x(start)-x(previous)>=15 && x(start)<=85) tickDates.push(start);
  }
  const labelFits = (r:Coverage, share:number) => x(r.end)-x(r.start)>=13 && share/top>=.085;
  const committedAmount=(s:CoverageLayer) => s.mwh!==undefined?" · "+gwh(s.mwh):basis===null?"":" · "+annual(basis*s.share);
  return <figure className="wf-coverage-figure" data-coverage-chart="true" data-chart-start={axis.start} data-chart-end={axis.end}>
    <figcaption className="wf-coverage-caption"><strong>Physical sales by delivery date</strong>
      <span>{current.reviewedVolume ? gwh(current.reviewedVolume.availableMWh)+" · available P50 in the reviewed year" :
        basis===null ? "Gross annual P50 reference unavailable" : annual(basis)+" · indicative gross P50 annual reference"}</span>
    </figcaption>
    <div className="wf-coverage-grid">
      <div className="wf-coverage-y" aria-hidden="true">
        <span style={{bottom:y(1)}}>100%</span>
        <span style={{bottom:y(.5)}}>50%</span>
        <span style={{bottom:y(0)}}>0%</span>
      </div>
      <div className="wf-coverage-plot" role="group" aria-label="Select a plotted delivery window">
        {rows.map(r=>{
          let used=0;
          return <button type="button" className="wf-coverage-window" key={r.start} style={geometry(r)}
            aria-label={annotate(r)} aria-pressed={current.start===r.start}
            data-chart-window={r.start} data-window-end={r.end} data-physical-share={r.physicalShare}
            aria-controls={panelId} onFocus={()=>setPicked(r.start)}
            onPointerMove={e=>{if(e.pointerType==="mouse" && (e.movementX!==0 || e.movementY!==0)) setPicked(r.start);}}
            onClick={()=>setPicked(r.start)}>
            {r.physicalLayers.map(l=>{
              const bottom=used; used+=l.share;
              return <span aria-hidden="true" key={l.key} className="wf-coverage-block" data-coverage-paint={l.type}
                data-contract-label={l.id} data-contract-share={l.share}
                style={{bottom:y(bottom),height:y(l.share),backgroundColor:paint(l)}}>
                {labelFits(r,l.share) && <b className="wf-coverage-band-label">{shownShare(l.share,r)}</b>}
              </span>;
            })}
            {r.open !== null && r.open > 0 && <span aria-hidden="true" className="wf-coverage-block" data-coverage-paint="uncovered" style={{bottom:y(1-r.open),height:y(r.open)}}>
              {labelFits(r,r.open) && <b className="wf-coverage-band-label">{shareText(r.open)} open</b>}
            </span>}
            {r.open === null && !r.excess && used < 1 && <span aria-hidden="true" className="wf-coverage-block" data-coverage-paint="unknown" style={{bottom:y(used),height:y(1-used)}} />}
            {r.excess > 0 && <span aria-hidden="true" className="wf-coverage-block" data-coverage-paint="excess" style={{bottom:y(1),height:y(r.excess)}} />}
          </button>;
        })}
        <span aria-hidden="true" className="wf-coverage-guide" style={{bottom:y(.5)}} />
        <span aria-hidden="true" className="wf-coverage-guide wf-coverage-limit" style={{bottom:y(1)}} />
      </div>
      {rows.some(r=>r.overlays.length>0) && <>
        <span className="wf-coverage-axis-label">CfD</span>
        <div className="wf-coverage-hedge-lane" aria-hidden="true">
          {rows.filter(r=>r.overlays.length>0).map(r=><span key={r.start} style={geometry(r)} className="wf-coverage-block" data-coverage-paint="cfd" />)}
        </div>
      </>}
      <div className="wf-coverage-dates"><span><strong>{tickLabel}</strong> {axis.start}</span><span>{axis.end}</span>
        {tickDates.map(d=><time className="wf-coverage-tick" key={d} dateTime={d} title={d} style={{left:x(d)+"%"}} aria-hidden="true">
          <span className="wf-coverage-tick-date">{d}</span><span className="wf-coverage-tick-year">{d.slice(0,4)}</span>
        </time>)}
      </div>
    </div>
    <ul className="wf-coverage-legend" role="list" aria-label="Chart legend">
      {legend.map(s=><li key={s.key}><LayerKey layer={s}/>{name(s)}</li>)}
      <li><span aria-hidden="true" className="wf-coverage-key" data-coverage-paint="uncovered" />Uncovered</li>
      {rows.some(r=>r.open===null&&!r.excess) && <li><span aria-hidden="true" className="wf-coverage-key" data-coverage-paint="unknown" />Not resolved</li>}
      {rows.some(r=>r.excess>0) && <li><span aria-hidden="true" className="wf-coverage-key" data-coverage-paint="excess" />Above 100%</li>}
    </ul>
    <div id={panelId} className="wf-coverage-detail">
      <label className="wf-coverage-period">Delivery window <select className="fm-input" value={current.start}
        onChange={e=>setPicked(e.target.value)}>
        {rows.map(r=><option key={r.start} value={r.start}>{windowText(r)}</option>)}
      </select></label>
      <p className="wf-coverage-fact" data-coverage-selected={current.start}>
        <strong>{physicalText(current)}</strong>
        {" · "+remainingText(current)}{basis!==null && !current.reviewedVolume && current.open!==null && current.open>0 && " · "+annual(basis*current.open)+" indicative unallocated"}
      </p>
      {current.reviewedVolume && <p className="fm-info-note" data-coverage-reviewed-volume="true">
        Matched calendar year: {gwh(current.reviewedVolume.committedMWh)} fixed commitments · {gwh(current.reviewedVolume.availableMWh)} reviewed P50
        {current.reviewedVolume.excessMWh>0 ? " · "+gwh(current.reviewedVolume.excessMWh)+" excess commitment":
          current.open!==null && current.open>0 ? " · "+gwh(current.reviewedVolume.availableMWh*current.open)+" unallocated":""}.
        The server's exact-slice review below still governs admissibility.
      </p>}
      {(current.physicalLayers.length>0 || current.hedgeLayers.length>0) && <ul className="wf-coverage-breakdown">
        {[...current.physicalLayers,...current.hedgeLayers].map(l=><li key={l.key}><LayerKey layer={l}/><span>{name(l)}: <strong>{shownShare(l.share,current)}</strong>{committedAmount(l)}
          {l.type==="cfd" && " notional, not physical sales"}</span></li>)}
      </ul>}
      {!current.reviewedVolume && current.fixed.map(s=><p key={s} className="fm-info-note">{s} · fixed contract rate, not plotted as an inferred share.</p>)}
      {current.residual.length>0 && !current.physicalLayers.some(s=>s.type==="residual") &&
        <p className="fm-info-note">Explicit residual Merchant: {current.residual.join(", ")}. Quantity not resolved here.</p>}
      {current.incompleteHedge && <p className="fm-info-note">Some CfD notional terms are incomplete.</p>}
      {current.issues.map(issue=><p key={issue} className="wf-error">{issue}</p>)}
    </div>
  </figure>;
}

export function RevenueCoveragePanel({streams, horizon, projectCod, grossAnnualBasis, physicalReview}:{
  streams:StreamDraft[];horizon:Window|null;projectCod:string;grossAnnualBasis:number|null;physicalReview:R04Review|null;
}) {
  const framed = useFramed();
  const saved = isCoverageWindow(horizon) ? horizon : null;
  const cod = isIsoDate(projectCod) ? projectCod : "";
  // The axis starts at COD. Do not invent physical sales before the saved model's operating grid.
  const enteredEnd = [...streams.filter(s=>isCoverageWindow({start:s.start_date,end:s.end_date})).map(s=>s.end_date)].sort().pop();
  const scoped = saved ? {start:cod>saved.start?cod:saved.start,end:saved.end} :
    cod && enteredEnd ? {start:cod,end:enteredEnd} : null;
  const rows = scoped && !isCoverageWindow(scoped) ? [] : contractCoverage(streams,scoped,physicalReview);
  const axis = chartWindow(cod,saved,rows);
  const visible = axis ? rows.filter(r=>r.end>axis.start) : [];
  const early = Boolean(cod && streams.some(s=>isIsoDate(s.start_date) && s.start_date<cod));
  const late = Boolean(saved && streams.some(s=>isIsoDate(s.end_date) && s.end_date>saved.end));
  const peak = rows.reduce<Coverage|null>((prior,r)=>r.excess>0 && (!prior || r.physicalShare>prior.physicalShare)?r:prior,null);
  return <section className="fm-card wf-coverage-panel" aria-label="Contract coverage" data-revenue-coverage="true">
    {framed ? <><h3>Who buys the production</h3>
      <p className="wsf-hint">From the values in the table above. A contract ends at the start of its end date. Production without a buyer earns nothing. A CfD moves money only and sells no MWh.
        {grossAnnualBasis!==null && " MWh a year are power × P50 hours, before losses and ageing."}</p></> : <>
    <strong>Contract coverage · working inputs</strong>
    <p className="fm-info-note">End dates are exclusive. Unallocated generation has no buyer in this contract book. A CfD is a financial hedge, not a second sale. This preview does not save or run the model.</p>
    {grossAnnualBasis!==null && <p className="fm-info-note">Indicative rate = saved capacity × P50 hours, before availability and degradation. It is not delivered energy or a volume calculated for a partial period.</p>}</>}
    {!saved && <p className="fm-info-note">The saved operating horizon is unavailable. The chart ends at the last entered date; coverage beyond that date is unknown.</p>}
    {!cod && <p className="fm-info-note">Saved commercial operation date (COD) unavailable.</p>}
    {cod && saved && saved.start!==cod && <p className="fm-info-note">The saved model calendar begins on {saved.start}. The chart starts at COD and shows only the overlap with that calendar; the legacy calendar has not been changed.</p>}
    {(early || late) && <p className="wf-error" role="status">{early ? "Delivery entered before COD is not shown as operating sales. " : ""}{late ? "Delivery after the saved operating horizon is not shown." : ""}</p>}
    {peak && <p className="wf-error" role="status" data-coverage-overlap="true">
      {framed ? `More than the production is sold: ${shownShare(peak.physicalShare,peak)} from ${peak.start} to ${peak.end}. Change the dates or the shares.`
        : `Overlap: physical sales reach ${shownShare(peak.physicalShare,peak)}. Check the highlighted periods.`}
    </p>}
    {visible.length && axis ? <CoveragePlot rows={visible} axis={axis} cod={cod} basis={grossAnnualBasis} /> :
      <p>Enter valid delivery dates within the operating horizon to see coverage.</p>}
    {!!visible.length && <details className="wf-coverage-table">
      <summary>Open exact dates and coverage table</summary>
      <div className="wf-table-wrap"><table className="fm-table"><caption>Contract coverage by delivery window. End dates are exclusive.</caption><thead><tr>
        <th scope="col">Delivery window</th><th scope="col">Physical sales</th><th scope="col">Coverage</th><th scope="col">Financial hedge</th></tr></thead><tbody>
        {visible.map(r=><tr key={r.start} data-coverage-start={r.start}><th scope="row">{r.start} → {r.end}</th>
          <td>{r.physical.join(", ") || (r.incompletePhysical?"Draft sales not yet dated":"No buyer")}<br/>
            PPA {subtotal(r.ppa,r.physicalLayers,"ppa",r.incompletePpa || (!!r.fixed.length && !r.reviewedVolume))} · Merchant {subtotal(r.market,r.physicalLayers,"merchant",r.incompleteMarket)}{r.residual.length?" + explicit residual":""}
            {r.fixed.length>0&&<small> · {r.fixed.join("; ")}</small>}{r.issues.map(issue=><p className="wf-error" key={issue}>{issue}</p>)}</td>
          <td>{remainingText(r)}</td>
          <td>{r.overlays.length?r.overlays.join(", ")+" · "+subtotal(r.hedge,r.hedgeLayers,"cfd",r.incompleteHedge):r.incompleteHedge?"Not yet resolved":"None"}</td></tr>)}
      </tbody></table></div>
    </details>}
  </section>;
}
