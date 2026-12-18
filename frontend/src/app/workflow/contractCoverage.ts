// Draft-only view of the user's dated contract terms. No Run, pricing, generation,
// financial eligibility or MWh conversion is inferred by this presentation.
import type { StreamDraft } from "./ModelWorkflowValidation";
import { isIsoDate } from "./ModelWorkflowValidation";

export type Window = { start: string; end: string };
export type Coverage = Window & { ppa: number; market: number; open: number | null; hedge: number;
  physical: string[]; residual: string[]; overlays: string[]; fixed: string[]; issues: string[]; incomplete: boolean };
const pct = (n: number) => Number((100 * n).toFixed(7)) + "%";
const valid = (s: Pick<StreamDraft, "start_date" | "end_date">) =>
  isIsoDate(s.start_date) && isIsoDate(s.end_date) && s.start_date < s.end_date;
const amount = (s: StreamDraft) => !!(s.annual_unit || s.annual_amount);
const residual = (s: StreamDraft) => s.type === "merchant" && s.volume_share === "" && s.merchantVolume !== "share";
export const shareText = pct;

export function contractCoverage(streams: StreamDraft[], horizon?: Window | null): Coverage[] {
  const validRows = streams.filter(valid);
  const hasAnnual = streams.some(amount);
  const cuts = new Set(validRows.flatMap(s => [s.start_date, s.end_date]));
  if (horizon && isIsoDate(horizon.start) && isIsoDate(horizon.end) && horizon.start < horizon.end) {
    cuts.add(horizon.start); cuts.add(horizon.end);
  }
  const dates = [...cuts].sort();
  const out: Coverage[] = [];
  for (let i=1;i<dates.length;i++) {
    const start=dates[i-1], end=dates[i];
    if (horizon && (start < horizon.start || end > horizon.end)) continue;
    const active = validRows.filter(s => s.start_date <= start && start < s.end_date);
    const physical = active.filter(s => s.type === "ppa" || s.type === "merchant");
    const overlays = active.filter(s => s.type === "cfd");
    const fixed = physical.filter(amount);
    const rest = physical.filter(residual);
    const share = (s: StreamDraft) => Number(s.volume_share);
    const incomplete = validRows.length !== streams.length || active.some(s => !amount(s) && !residual(s) &&
      (s.volume_share.trim() === "" || !Number.isFinite(share(s)) || share(s) < 0 || share(s) > 1));
    const total = (rows: StreamDraft[]) => rows.reduce((v,s) => v + (Number.isFinite(share(s)) ? share(s) : 0), 0);
    const ppa = total(physical.filter(s=>s.type==="ppa"&&!amount(s)));
    const market = total(physical.filter(s=>s.type==="merchant"&&!residual(s)));
    const assigned=ppa+market, issues:string[]=[];
    if (assigned>1+1e-9) issues.push("Physical commitments total "+pct(assigned)+"; correct the overlap.");
    if (hasAnnual && overlays.length) issues.push("The physical annual-quantity book does not support a CfD overlay.");
    if (hasAnnual && physical.some(s=>s.type==="merchant" && !residual(s))) issues.push("An annual-quantity book requires a single residual Merchant, not an explicit Merchant share.");
    if (rest.length>1) issues.push("More than one residual Merchant covers this interval.");
    for (const ref of new Set(overlays.map(s=>s.reference_stream_id||""))) {
      const covered=physical.find(s=>s.type==="merchant" && s.id===ref);
      if (!covered) { issues.push("CfD needs an active Merchant reference for this entire interval."); continue; }
      const available=residual(covered) ? (fixed.length ? null : Math.max(0,1-assigned)) : share(covered);
      if (available!==null && total(overlays.filter(s=>s.reference_stream_id===ref))>available+1e-9)
        issues.push("CfD share exceeds referenced Merchant "+covered.id+" sales.");
    }
    out.push({start,end,ppa,market,open:incomplete||fixed.length||issues.length?null:rest.length?0:Math.max(0,1-assigned),
      hedge:total(overlays),physical:physical.map(s=>s.id),residual:rest.map(s=>s.id),overlays:overlays.map(s=>s.id),
      fixed:fixed.map(s=>s.id+": "+s.annual_amount+" "+s.annual_unit+"/year"),issues,incomplete});
  }
  return out;
}
