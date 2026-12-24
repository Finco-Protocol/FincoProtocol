/** Draft description, not settlement, validated delivery, or Run output. */
import type { SheetFieldsPayload } from "../types";
import type { R04Review, R04ReviewYear } from "../api";
import type { StreamDraft } from "./ModelWorkflowValidation";
import { isIsoDate } from "./ModelWorkflowValidation";

export type Window = { start: string; end: string };
export type CoverageLayer = {
  key: string;
  id: string;
  styleIndex: number;
  type: "ppa" | "merchant" | "residual" | "cfd";
  share: number;
  mwh?: number; // only an exact, matched full calendar year in the R04 review
};
export type Coverage = Window & {
  ppa: number; market: number; open: number | null; hedge: number;
  physical: string[]; residual: string[]; overlays: string[]; fixed: string[];
  issues: string[]; incomplete: boolean; physicalLayers: CoverageLayer[]; hedgeLayers: CoverageLayer[];
  physicalShare: number; excess: number; incompletePhysical: boolean;
  incompletePpa: boolean; incompleteMarket: boolean; incompleteHedge: boolean;
  reviewedVolume: {availableMWh:number;committedMWh:number;excessMWh:number} | null;
};

const EPSILON = 1e-9;
const pct = (n: number) => Number((100 * n).toFixed(7)) + "%";
const amount = (s: StreamDraft) => !!(s.annual_unit || s.annual_amount);
const residual = (s: StreamDraft) => s.type === "merchant" && s.volume_share === "" && s.merchantVolume !== "share";
const ratio = (s: StreamDraft) => {
  const n = Number(s.volume_share);
  return s.volume_share.trim() && Number.isFinite(n) && n >= 0 && n <= 1 ? n : null;
};
export const shareText = pct;

export function isCoverageWindow(value: unknown): value is Window {
  if (!value || typeof value !== "object") return false;
  const {start, end} = value as Partial<Window>;
  return typeof start === "string" && typeof end === "string" && isIsoDate(start) && isIsoDate(end) && start < end;
}

/** Both calendars with real dates; a contract on them may start on any day. */
export function isDatedCalendar(version: unknown): boolean {
  return ["OD-TIME-01/v1", "OD-TIME-02/v1"].includes(String(version ?? ""));
}

/** PeriodMeta.end_date is inclusive on a dated calendar. The half-open contract
 * lifetime ends the next UTC day; do not extend legacy contractual boundaries. */
export function operatingContractWindow(value: unknown, datedCalendar: boolean): Window | null {
  if (!isCoverageWindow(value)) return null;
  if (!datedCalendar) return value;
  const last = new Date(value.end+"T00:00:00Z");
  last.setUTCDate(last.getUTCDate()+1);
  const end = last.toISOString().split("T")[0];
  const window={start:value.start,end};
  return isCoverageWindow(window) ? window : null;
}

export function chartWindow(cod: string, operating: Window | null, rows: readonly Coverage[]): Window | null {
  const first = rows[0], last = rows[rows.length-1];
  const end = operating?.end ?? last?.end;
  if (!end) return null;
  const start = isIsoDate(cod) ? cod : operating?.start ?? first?.start;
  return start && start < end ? {start, end} : null;
}

/** Saved project values from the original Project & Timeline GET, not a mutable grid Save token.
 * The gross annual P50 reference is an indicative rate, never a prorated or deliverable volume. */
export function coverageProjectBasis(input: SheetFieldsPayload | null, project: string, hash: string, version: string): {
  grossAnnualMWh: number | null; cod: string; constructionMonths: number | null;
} | null {
  if (!input || input.sheet !== "project_setup" || !hash || !version || input.project.code !== project ||
      input.save.content_hash !== hash || input.save.workbook_version !== version) return null;
  const read = (field: string) => String(input.fields.find(f => f.field_id === "project_setup.technical." + field)?.value ?? "").trim();
  const number = (field: string) => {
    const raw = read(field);
    return /^\d+(?:\.\d+)?$/.test(raw) ? Number(raw) : NaN;
  };
  const capacity = number("capacity_mw"), hours = number("p50_hours"), months = number("construction_months");
  const mwh = capacity * hours;
  return {grossAnnualMWh:capacity>0 && hours>0 && Number.isFinite(mwh)?mwh:null, cod:read("cod_date"),
    constructionMonths:Number.isInteger(months) && months>=1 && months<=120 ? months : null};
}

const datedYear = (year:number):Window|null => Number.isInteger(year) && year>=1000 && year<9999
  ? {start:year+"-01-01",end:(year+1)+"-01-01"} : null;
const tightMWh = (a:number,b:number) => Number.isFinite(a) && Number.isFinite(b) && Math.abs(a-b)<=Math.max(1e-7,1e-13*Math.max(a,b));

/** Compare the same full calendar year, the same admitted pure-quantity PPAs and
 * the server's own P50 period energy. Do not divide nameplate or annual gross
 * reference by arbitrary delivery dates, or hide failed sub-period checks. */
function matchFixedYear(interval:Window, rows:{stream:StreamDraft;index:number}[], witness:R04ReviewYear|null, review:R04Review|null) {
  if (!witness || !review || !(witness.available_p50_mwh>0) || !Number.isFinite(witness.available_p50_mwh)) return null;
  const quantities=rows.map(({stream,index})=>({stream,index,mwh:Number(stream.annual_amount)*(stream.annual_unit==="GWh"?1000:1)}));
  if (quantities.some(({stream,mwh})=>!['MWh','GWh'].includes(stream.annual_unit) ||
      !/^(?:0|[1-9]\d*)(?:\.\d+)?$/.test(stream.annual_amount.trim()) || !Number.isFinite(mwh))) return null;
  const ids = quantities.map(q=>q.stream.id.trim()).sort();
  if (JSON.stringify(ids)!==JSON.stringify([...witness.contracts].sort())) return null;
  const sum=quantities.reduce((acc,q)=>acc+q.mwh,0);
  if (!tightMWh(sum,witness.committed_mwh)) return null;
  if (!witness.exceeded && review.exceeded_slices.some(slice=>slice.period_start<interval.end &&
    slice.period_end_exclusive>interval.start)) return null;
  return {quantities,availableMWh:witness.available_p50_mwh,committedMWh:witness.committed_mwh,
    excessMWh:Math.max(0,witness.committed_mwh-witness.available_p50_mwh)};
}

export function contractCoverage(streams: StreamDraft[], horizon?: Window | null, physicalReview?: R04Review | null): Coverage[] {
  const rows = streams.map((stream, index) => ({stream, index}));
  const validRows = rows.filter(({stream:s}) => isCoverageWindow({start:s.start_date,end:s.end_date}));
  const invalidDateTypes = new Set(rows.filter(({stream:s})=>!isCoverageWindow({start:s.start_date,end:s.end_date})).map(({stream:s})=>s.type));
  const hasAnnual = streams.some(s => s.type === "ppa" && amount(s));
  const cuts = new Set(validRows.flatMap(({stream:s}) => [s.start_date, s.end_date]));
  const window = isCoverageWindow(horizon) ? horizon : null;
  const review = physicalReview?.cap_envelope_basis==="P50" && isCoverageWindow({
    start:physicalReview.horizon_start,end:physicalReview.horizon_end_exclusive,
  }) ? physicalReview : null;
  const annualEvidence = new Map<string,{interval:Window;witness:R04ReviewYear}>();
  if (review && hasAnnual) {
    for (const witness of review.years) {
      const interval=datedYear(witness.year);
      if (!interval || interval.start<review.horizon_start || interval.end>review.horizon_end_exclusive ||
          (window && (interval.start<window.start || interval.end>window.end)) ||
          !validRows.some(({stream:s})=>s.type==="ppa" && amount(s) && s.start_date<=interval.start && s.end_date>=interval.end)) continue;
      annualEvidence.set(interval.start,{interval,witness});
      cuts.add(interval.start);cuts.add(interval.end);
    }
  }
  if (window) { cuts.add(window.start); cuts.add(window.end); }
  const dates = [...cuts].sort();
  const out: Coverage[] = [];
  for (let i=1;i<dates.length;i++) {
    const start=dates[i-1], end=dates[i];
    if (window && (start < window.start || end > window.end)) continue;
    const active = validRows.filter(({stream:s}) => s.start_date <= start && start < s.end_date);
    const physical = active.filter(({stream:s}) => s.type === "ppa" || s.type === "merchant");
    const overlays = active.filter(({stream:s}) => s.type === "cfd");
    const fixed = physical.filter(({stream:s}) => s.type === "ppa" && amount(s));
    const rest = physical.filter(({stream:s}) => residual(s));
    const normal = physical.filter(({stream:s}) => !residual(s) && !(s.type === "ppa" && amount(s)));
    const incompletePpa = invalidDateTypes.has("ppa") || normal.some(({stream:s})=>s.type==="ppa" && ratio(s)===null);
    const incompleteMarket = invalidDateTypes.has("merchant") || normal.some(({stream:s})=>s.type==="merchant" && ratio(s)===null);
    const incompleteHedge = invalidDateTypes.has("cfd") || overlays.some(({stream:s})=>ratio(s)===null);
    const incompletePhysical = incompletePpa || incompleteMarket;
    const incomplete = validRows.length !== streams.length || incompletePhysical || incompleteHedge;
    const layer = (s: StreamDraft, index: number, share: number, type: CoverageLayer["type"]): CoverageLayer =>
      ({key:s.uiKey ?? String(index), id:s.id || "Unnamed contract", styleIndex:index, share, type});
    const physicalLayers = normal.flatMap(({stream:s,index}) => {
      const share = ratio(s);
      return share === null || (s.type !== "ppa" && s.type !== "merchant") ? [] : [layer(s,index,share,s.type)];
    });
    const hedgeLayers = overlays.flatMap(({stream:s,index}) => {
      const share = ratio(s);
      return share === null ? [] : [layer(s,index,share,"cfd")];
    });
    const annual=annualEvidence.get(start);
    const checked=annual?.interval.end===end && fixed.length && !normal.length &&
      !incompletePhysical && !overlays.length && rest.length<=1
      ? matchFixedYear({start,end},fixed,annual.witness,review) : null;
    const reviewedVolume=checked?{availableMWh:checked.availableMWh,committedMWh:checked.committedMWh,excessMWh:checked.excessMWh}:null;
    if (checked) {
      for (const {stream,index,mwh} of checked.quantities) {
        physicalLayers.push({...layer(stream,index,mwh/checked.availableMWh,"ppa"),mwh});
      }
    }
    const total = (list: CoverageLayer[]) => list.reduce((sum,s) => sum+s.share,0);
    const ppa = total(physicalLayers.filter(s=>s.type==="ppa"));
    const market = total(physicalLayers.filter(s=>s.type==="merchant"));
    const assigned = ppa+market, issues:string[]=[];
    const excess = assigned > 1+EPSILON ? assigned-1 : 0;
    if (excess) issues.push("Physical commitments total "+pct(assigned)+"; correct the overlap.");
    if (reviewedVolume && !excess && reviewedVolume.excessMWh>0) issues.push("The reviewed annual commitment exceeds available P50. See the exact physical MWh review.");
    if (hasAnnual && overlays.length) issues.push("The physical annual-quantity book does not support a CfD overlay.");
    const unsupportedMerchantShare = hasAnnual && normal.some(({stream:s})=>s.type==="merchant");
    if (unsupportedMerchantShare) issues.push("An annual-quantity book requires a single residual Merchant, not an explicit Merchant share.");
    if (rest.length>1) issues.push("More than one residual Merchant covers this interval.");
    const definiteRemaining = !incompletePhysical && (!fixed.length || checked) && !unsupportedMerchantShare && !excess && !(reviewedVolume && reviewedVolume.excessMWh>0) && rest.length<=1
      ? assigned >= 1-EPSILON ? 0 : 1-assigned : null;
    if (rest.length===1 && definiteRemaining!==null) {
      const {stream,index}=rest[0];
      physicalLayers.push({...layer(stream,index,definiteRemaining,"residual"),...(checked?{mwh:Math.max(0,checked.availableMWh-checked.committedMWh)}:{})});
    }
    for (const ref of new Set(overlays.map(({stream:s})=>s.reference_stream_id||""))) {
      const covered=physical.find(({stream:s})=>s.type==="merchant" && s.id===ref)?.stream;
      if (!covered) { issues.push("CfD needs an active Merchant reference for this entire interval."); continue; }
      const available=residual(covered) ? definiteRemaining : ratio(covered);
      const hedged = overlays.filter(({stream:s})=>s.reference_stream_id===ref).reduce((sum,{stream:s}) => sum+(ratio(s)??0),0);
      if (available!==null && hedged>available+EPSILON) issues.push("CfD share exceeds referenced Merchant "+covered.id+" sales.");
    }
    out.push({start,end,ppa,market,open:definiteRemaining===null?null:rest.length?0:definiteRemaining,
      hedge:total(hedgeLayers),physical:physical.map(({stream:s})=>s.id),residual:rest.map(({stream:s})=>s.id),
      overlays:overlays.map(({stream:s})=>s.id),fixed:fixed.map(({stream:s})=>s.id+": "+s.annual_amount+" "+s.annual_unit+"/year"),
      issues,incomplete,physicalLayers,hedgeLayers,physicalShare:total(physicalLayers),excess,incompletePhysical,
      incompletePpa,incompleteMarket,incompleteHedge,reviewedVolume});
  }
  return out;
}

/** ISO, UTC differences: true date lengths, not equally wide contract slots. */
export function elapsedFraction(date: string, axis: Window) {
  const start = Date.parse(axis.start);
  const span = Date.parse(axis.end) - start;
  return Math.max(0, Math.min(1, (Date.parse(date) - start) / span));
}
