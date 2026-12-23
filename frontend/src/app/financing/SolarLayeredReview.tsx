import { Say } from "../frame/SayText";
import { useEffect, useRef, useState, type FormEvent } from "react";
import type { FinancingStudioPayload, SolarFinancingDraftTerms } from "./types";
import "./solarLayeredReview.css";

type Repayment = "LEVEL_PRINCIPAL" | "BULLET";
type Tier = "senior" | "mezzanine" | "shl";
type TierInput = { commitment_keur: string; rate_pct: string; draw_date: string; maturity_date: string; repayment: string };
type Summary = { uses_keur: number; senior_keur: number; mezzanine_keur: number; shl_keur: number; sponsor_equity_keur: number; min_senior_dscr: number | null; min_lender_coverage: number | null; max_bs_residual_keur: number };
type Shortfall = { date: string; cash_keur: number; senior_due_keur: number; mezzanine_due_keur: number; shl_due_keur: number; unfunded_keur: number };
type ConstructionShortfall = {date: string; closed_capex_uses_keur: number; same_day_facility_draws_keur: number; callable_equity_first_bucket_keur: number; unfunded_keur: number};
type Period = { date: string; cfads_keur: number; senior_service_keur: number; mezzanine_service_keur: number; shl_service_keur: number; senior_close_keur: number; mezzanine_close_keur: number; shl_close_keur: number; cash_tax_keur: number; shl_gross_interest_keur: number; shl_deductible_interest_keur: number | null; residual_cash_after_service_keur: number };
type FundingPeriod = {start: string; end: string; uses_keur: number; senior_draw_keur: number; mezzanine_draw_keur: number; shl_draw_keur: number; sponsor_equity_draw_keur: number; sources_keur: number};
type ReviewCase = { case: "BASE" | "FIXED_PPA_DOWNSIDE"; status: "RECONCILED" | "REFUSED"; code?: string; message?: string; shortfall?: Shortfall; construction_shortfall?: ConstructionShortfall; summary?: Summary; funding_periods?: FundingPeriod[]; periods?: Period[] };
const tiers: Tier[] = ["senior", "mezzanine", "shl"];
const labels = { senior: "Senior lender", mezzanine: "Mezzanine lender", shl: "Shareholder loan (SHL)" };
const fresh = (): TierInput => ({ commitment_keur: "", rate_pct: "", draw_date: "", maturity_date: "", repayment: "" });
const DRAFT_SCHEMA = "solar-fixed-financing-draft-v1";
function editorValues(terms: SolarFinancingDraftTerms | null | undefined) {
  const row = (tier: Tier): TierInput => {
    if (!terms) return fresh();
    const p = terms[tier];
    return { commitment_keur:String(p.commitment_keur), rate_pct:String(p.rate_pct),
      draw_date:p.draw_date, maturity_date:p.maturity_date,
      repayment:tier === "shl" ? "" : terms[tier].repayment };
  };
  return { book:{senior:row("senior"), mezzanine:row("mezzanine"), shl:row("shl")},
    choices:{ day:terms?.day_count ?? "", life:String(terms?.junior_idc_book_life_years ?? ""),
      gearing:String(terms?.max_lender_gearing_pct ?? ""),
      equity:String(terms?.committed_additional_equity_keur ?? ""), haircut:String(terms?.ppa_haircut_pct ?? "") } };
}
function effectiveTerms(staged: string | undefined, saved: SolarFinancingDraftTerms | null | undefined) {
  if (staged === undefined) return saved;
  try {
    const parsed = staged && JSON.parse(staged);
    return parsed?.schema === DRAFT_SCHEMA ? parsed.terms as SolarFinancingDraftTerms : null;
  } catch { return null; }
}
const format = new Intl.NumberFormat("en", {maximumFractionDigits: 2});
const residualFormat = new Intl.NumberFormat("en", {notation: "scientific", maximumSignificantDigits: 4});
const show = (v: unknown) => typeof v === "number" && Number.isFinite(v) ? format.format(v) : "Not recorded";
const ratio = (v: unknown) => typeof v === "number" && Number.isFinite(v) ? show(v) + "x" : "Not recorded";
function decimal(raw: string, label: string, min: number, max = Number.MAX_SAFE_INTEGER): number {
  const clean = raw.trim();
  const value = Number(clean);
  if (!/^\d+(?:\.\d+)?$/.test(clean) || !Number.isFinite(value) || value < min || value > max) {
    throw new Error(label + ": enter a number within the permitted range. Use a decimal point without separators.");
  }
  return value;
}
function date(value: string, label: string): string {
  const d = new Date(value + "T00:00:00Z");
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || !Number.isFinite(d.getTime()) || d.toISOString().slice(0, 10) !== value) {
    throw new Error(label + ": enter a valid date.");
  }
  return value;
}

function CaseResult({item}: {item: ReviewCase}) {
  const s = item.summary, f = item.shortfall, periods = item.periods, funding = item.funding_periods, construction = item.construction_shortfall;
  return <section className="solar-review-result" aria-label={item.case === "BASE" ? "Base case" : "Fixed PPA downside"}>
    <h4>{item.case === "BASE" ? "Base case" : "Fixed PPA downside"} · {item.status === "RECONCILED" ? "Reconciled preview" : "Refused"}</h4>
    {item.message && <p>{item.message}</p>}
    {item.code && <details><summary>Refusal details</summary><p><code>{item.code}</code></p></details>}
    {construction && <dl className="solar-review-metrics" aria-label="Financial Close funding shortfall">
      <div><dt>Financial Close</dt><dd>{construction.date}</dd></div>
      <div><dt>CAPEX due at close (kEUR)</dt><dd>{show(construction.closed_capex_uses_keur)}</dd></div>
      <div><dt>Same-day facility draws (kEUR)</dt><dd>{show(construction.same_day_facility_draws_keur)}</dd></div>
      <div><dt>Callable first-window equity (kEUR)</dt><dd>{show(construction.callable_equity_first_bucket_keur)}</dd></div>
      <div><dt>Unfunded at close (kEUR)</dt><dd>{show(construction.unfunded_keur)}</dd></div>
    </dl>}
    {f && <dl className="solar-review-metrics" aria-label="Contractual service shortfall">
      <div><dt>Shortfall date</dt><dd>{f.date}</dd></div>
      <div><dt>Available cash (kEUR)</dt><dd>{show(f.cash_keur)}</dd></div>
      <div><dt>Senior due (kEUR)</dt><dd>{show(f.senior_due_keur)}</dd></div>
      <div><dt>Mezzanine due (kEUR)</dt><dd>{show(f.mezzanine_due_keur)}</dd></div>
      <div><dt>SHL due (kEUR)</dt><dd>{show(f.shl_due_keur)}</dd></div>
      <div><dt>Unfunded (kEUR)</dt><dd>{show(f.unfunded_keur)}</dd></div>
    </dl>}
    {s && <dl className="solar-review-metrics">
      <div><dt>Project uses (kEUR)</dt><dd>{show(s.uses_keur)}</dd></div>
      <div><dt>Senior funding (kEUR)</dt><dd>{show(s.senior_keur)}</dd></div>
      <div><dt>Mezzanine funding (kEUR)</dt><dd>{show(s.mezzanine_keur)}</dd></div>
      <div><dt>SHL funding (kEUR)</dt><dd>{show(s.shl_keur)}</dd></div>
      <div><dt>Sponsor equity (kEUR)</dt><dd>{show(s.sponsor_equity_keur)}</dd></div>
      <div><dt>Minimum Senior DSCR</dt><dd>{ratio(s.min_senior_dscr)}</dd></div>
      <div><dt>Minimum combined lender coverage</dt><dd>{ratio(s.min_lender_coverage)}</dd></div>
      <div><dt>Largest balance-sheet residual (kEUR)</dt><dd>{typeof s.max_bs_residual_keur === "number" && Number.isFinite(s.max_bs_residual_keur) ? residualFormat.format(s.max_bs_residual_keur) : "Not recorded"}</dd></div>
    </dl>}
    {item.status === "RECONCILED" && !!funding?.length && <details>
      <summary>Construction draws and funding</summary>
      <div className="solar-review-scroll" role="region" aria-label="Construction draws and funding" tabIndex={0}>
        <table>
          <caption>All amounts in kEUR. Construction window end dates are exclusive.</caption>
          <thead><tr>{["Start", "End", "Uses", "Senior draw", "Mezzanine draw", "SHL draw", "Equity draw", "Sources"].map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
          <tbody>{funding.map(p => <tr key={p.start}><th scope="row">{p.start}</th><td>{p.end}</td>
            {[p.uses_keur,p.senior_draw_keur,p.mezzanine_draw_keur,p.shl_draw_keur,p.sponsor_equity_draw_keur,p.sources_keur].map((v,j) => <td key={j}>{show(v)}</td>)}</tr>)}</tbody>
        </table>
      </div>
    </details>}
    {item.status === "RECONCILED" && !!periods?.length && <details>
      <summary>Period cash flows and closing debt</summary>
      <div className="solar-review-scroll" role="region" aria-label="Period cash flows and closing debt" tabIndex={0}>
        <table>
          <caption>All amounts in kEUR. Closing balances are not payments. Tax follows the saved project policy. Cash after debt service is before distribution tests, not a lawful dividend.</caption>
          <thead><tr>{["Period end","CFADS","Senior service","Mezzanine service","SHL service","Senior closing","Mezzanine closing","SHL closing","Cash tax","SHL gross interest","SHL deductible interest","Cash after debt service"].map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
          <tbody>{periods.map((p,i) => <tr key={p.date + "-" + i}><th scope="row">{p.date}</th>
            {[p.cfads_keur,p.senior_service_keur,p.mezzanine_service_keur,p.shl_service_keur,p.senior_close_keur,p.mezzanine_close_keur,p.shl_close_keur,p.cash_tax_keur,p.shl_gross_interest_keur,p.shl_deductible_interest_keur,p.residual_cash_after_service_keur].map((v,j) => <td key={j}>{show(v)}</td>)}</tr>)}</tbody>
        </table>
      </div>
    </details>}
  </section>;
}

/** Local terms are staged for the same atomic Save; Calculate never writes or runs the model. */
export function SolarLayeredReview({studio, stale, onStage, stagedDraft, stageConflict, onRevert}: {
  studio: FinancingStudioPayload; stale: boolean; stagedDraft?: string; stageConflict?: string;
  onStage?: (value: string) => void; onRevert?: () => void;
}) {
  const saved = studio.solar_review?.saved_draft;
  const [book,setBook] = useState(() => editorValues(effectiveTerms(stagedDraft,saved?.terms)).book);
  const [choices,setChoices] = useState(() => editorValues(effectiveTerms(stagedDraft,saved?.terms)).choices);
  useEffect(() => {
    const next = editorValues(effectiveTerms(stagedDraft,saved?.terms));
    setBook(next.book); setChoices(next.choices);
  }, [stagedDraft,saved?.stored]);
  const [pending,setPending] = useState(false), [error,setError] = useState("");
  const [results,setResults] = useState<ReviewCase[] | null>(null);
  const request = useRef<AbortController | null>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; request.current?.abort(); }; }, []);
  const clear = () => { request.current?.abort(); request.current = null; setPending(false); setResults(null); setError(""); };
  useEffect(() => {
    if (!stale) return;
    request.current?.abort();
    request.current = null;
    setPending(false); setResults(null); setError("");
  }, [stale]);

  function termsFromForm(): SolarFinancingDraftTerms {
    const instrument = (k: Tier) => {
      const input = book[k], label = labels[k];
      const commitment_keur = decimal(input.commitment_keur, label + " commitment", 0, 1_000_000_000);
      const rate_pct = decimal(input.rate_pct, label + " annual rate", 0, 100);
      if (!(commitment_keur > 0) || (k === "shl" && !(rate_pct > 0))) throw new Error(label + ": enter a positive commitment" + (k === "shl" ? " and coupon." : "."));
      const draw_date = date(input.draw_date, label + " draw date");
      const maturity_date = date(input.maturity_date, label + " maturity date");
      if (draw_date >= maturity_date) throw new Error(label + ": maturity must follow the construction draw.");
      return {commitment_keur, rate_pct, draw_date, maturity_date};
    };
    const lender = (k: "senior"|"mezzanine") => {
      const repayment = book[k].repayment;
      if (repayment !== "LEVEL_PRINCIPAL" && repayment !== "BULLET") throw new Error(labels[k] + ": select a repayment method.");
      return {...instrument(k), repayment: repayment as Repayment};
    };
    const senior = lender("senior"), mezzanine = lender("mezzanine"), shl = instrument("shl");
    if (shl.maturity_date <= senior.maturity_date || shl.maturity_date <= mezzanine.maturity_date) throw new Error("SHL bullet maturity must follow both lender maturities.");
    if (choices.day !== "act_360" && choices.day !== "act_365") throw new Error("Select the lender day-count convention.");
    const junior_idc_book_life_years = decimal(choices.life, "Mezzanine IDC book life", 1, 100);
    if (!Number.isInteger(junior_idc_book_life_years)) throw new Error("Mezzanine IDC book life must be whole years.");
    const max_lender_gearing_pct = decimal(choices.gearing, "Maximum lender gearing", 0, 100);
    if (!(max_lender_gearing_pct > 0)) throw new Error("Maximum lender gearing must be positive.");
    const committed_additional_equity_keur = decimal(choices.equity, "Committed additional equity", 0, 1_000_000_000);
    const ppa_haircut_pct = choices.haircut.trim() === "" ? null : decimal(choices.haircut, "PPA downside haircut", 0.000001, 99.99);
    return {senior, mezzanine, shl, day_count:choices.day, junior_idc_book_life_years,
      max_lender_gearing_pct, committed_additional_equity_keur, ppa_haircut_pct};
  }

  function stageTerms() {
    if (stale || !onStage || stageConflict) return;
    clear();
    try { onStage(JSON.stringify({schema:DRAFT_SCHEMA, terms:termsFromForm()})); }
    catch (e) { setError(e instanceof Error ? e.message : "Check the entered terms."); }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (stale || request.current || !studio.solar_review?.csrf_token) return;
    clear();
    try {
      const terms = termsFromForm();
      const controller = new AbortController();
      request.current = controller; setPending(true);
      try {
        const response = await fetch("/v2/model-react/financing/solar-stack-review", {
          method:"POST", credentials:"same-origin", cache:"no-store", signal:controller.signal,
          headers:{"Content-Type":"application/json","Accept":"application/json"},
          body:JSON.stringify({project:studio.project.code, csrf_token:studio.solar_review.csrf_token,
            content_hash:studio.identity.content_hash, workbook_version:studio.identity.workbook_version,
            terms}),
        });
        const data = await response.json().catch(() => null);
        if (!alive.current || controller.signal.aborted || request.current !== controller) return;
        if (!response.ok || data?.ok !== true) {
          const message = typeof data?.message === "string" ? data.message : "The preview was refused. Check the saved inputs and your terms.";
          setError(response.status === 409 ? "Saved inputs changed. Reload Financing before retrying." :
            message + (typeof data?.code === "string" ? " (" + data.code + ")" : ""));
        } else if (data.committed_run === false && Array.isArray(data.cases)) {
          setResults(data.cases as ReviewCase[]);
        } else setError("The server did not confirm a preview-only result.");
      } catch {
        if (alive.current && !controller.signal.aborted && request.current === controller) setError("The preview could not be read. Retry without changing the saved model.");
      } finally {
        if (alive.current && request.current === controller) { request.current = null; setPending(false); }
      }
    } catch (e) { setError(e instanceof Error ? e.message : "Check the entered terms."); }
  }

  return <details className="solar-review" data-solar-stack-review="true" onToggle={e => { if (!e.currentTarget.open) clear(); }}>
    <summary data-solar-review-open="true"><span>Fixed Solar capital stack</span> <small>Draft &amp; preview only · Senior → Mezzanine → SHL</small></summary>
    <p>Ranked payment order: Senior, Mezzanine, then shareholder loan. Sponsor equity is separate. Both preview cases use the same fixed commitments and saved project inputs.</p>
    <p>Saving these terms creates a Base-case draft, not a production financing configuration. Base Run is refused while the draft is saved. To use the existing financing, remove the draft and save.</p>
    {saved?.status === "SAVED_DRAFT" && <p role="status" data-solar-draft-status="saved">Saved financing draft · Run not released</p>}
    {saved?.status === "INVALID_DRAFT" && <p role="alert">This saved draft is invalid. No financing was inferred. Remove it and save, or contact the project owner if removal is unavailable.</p>}
    {stagedDraft !== undefined && <p role="status" data-solar-draft-status="staged">{stagedDraft ? "Draft staged" : "Removal staged"}. Use Save changes to persist it.</p>}
    {stageConflict && <p role="alert">{stageConflict}</p>}
    <p>Use the project’s actual construction draw dates and lender maturities. Each facility has one draw. SHL construction interest is 0%; from COD the coupon is cash-paid, with its bullet after both lenders. No fees, reserves, VAT facility or PIK.</p>
    <form onSubmit={submit} autoComplete="off">
      <fieldset disabled={stale}>
        <legend>Fixed financing terms</legend>
        <div className="solar-review-tiers">{tiers.map(k => <fieldset key={k}>
          <legend>{labels[k]}</legend>
          {([
            ["commitment_keur","Commitment (kEUR)","text"], ["rate_pct",k === "shl" ? "Annual cash coupon from COD (%)" : "Fixed annual rate (%)","text"],
            ["draw_date","Construction draw date","date"], ["maturity_date",k === "shl" ? "Cash bullet maturity date" : "Contractual maturity date","date"],
          ] as const).map(([field,label,type]) => <label key={field}>{label}<input required type={type} inputMode={type === "text" ? "decimal" : undefined} value={book[k][field]}
            onChange={e => { clear(); setBook(old => ({...old,[k]:{...old[k],[field]:e.target.value}})); }} /></label>)}
          {k !== "shl" && <label>Repayment<select required value={book[k].repayment} onChange={e => { clear(); setBook(old => ({...old,[k]:{...old[k],repayment:e.target.value}})); }}>
            <option value="">Select</option><option value="LEVEL_PRINCIPAL">Level principal</option><option value="BULLET">Bullet</option>
          </select></label>}
        </fieldset>)}</div>
        <div className="solar-review-policies">
          <label>Lender day count<select required value={choices.day} onChange={e => { clear();setChoices({...choices,day:e.target.value}); }}>
            <option value="">Select</option><option value="act_360">ACT/360</option><option value="act_365">ACT/365</option>
          </select></label>
          {([
            ["life","Mezzanine construction interest: book life (years)"],
            ["gearing","Maximum combined lender gearing (%)"],
            ["equity","Committed additional equity (kEUR)"],
            ["haircut","Optional fixed PPA haircut (%)"],
          ] as const).map(([field,label]) => <label key={field}><Say>{label}</Say>
            <input required={field !== "haircut"} inputMode={field === "life" ? "numeric" : "decimal"} value={choices[field]}
              onChange={e => { clear();setChoices({...choices,[field]:e.target.value}); }} /></label>)}
        </div>
        <p><Say>Enter committed additional equity explicitly, including zero if intended. Equity must be callable when each window needs it. Leave the haircut blank for the base case only.</Say></p>
        <div className="solar-review-actions">
          <button type="submit" className="fm-btn" disabled={pending || stale}>{pending ? "Checking preview…" : "Calculate preview"}</button>
          {onStage && <button type="button" className="fm-btn fm-btn-primary" disabled={pending || stale}
            onClick={stageTerms}>Stage financing draft</button>}
          {onStage && saved?.stored && <button type="button" className="fm-btn" disabled={pending || stale}
            onClick={() => { clear(); onStage(""); }}>Stage removal</button>}
          {onRevert && <button type="button" className="fm-btn" onClick={onRevert}>Discard staged financing change</button>}
        </div>
      </fieldset>
    </form>
    {stale && <p role="status">Saved inputs need to be refreshed before using this preview.</p>}
    {!stale && error && <p role="alert">{error}</p>}
    {!stale && results && <div role="region" aria-label="Preview results">{results.map(item => <CaseResult key={item.case} item={item} />)}</div>}
  </details>;
}
