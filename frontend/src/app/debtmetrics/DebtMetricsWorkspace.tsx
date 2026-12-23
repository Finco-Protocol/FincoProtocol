import { useSay } from "../frame/say";
import { LenderReview } from "../frame/LenderReview";
import { useFramed } from "../frame/layout";
import { RunWord } from "../frame/Words";
import { useCallback, useEffect, useRef, useState } from "react";
import "../../styles/rcm-debtmetrics.css";
import { useReportPrecision } from "../ReportPrecision";
import { LoadingNote, UnavailableNote } from "../workflow/workflowShared";
import { fetchDebtMetrics, type DebtMetricsFailure, type DebtMetricsPayload } from "./api";
import { CovenantTable } from "./CovenantTable";
import { RUN_PARAM, selectedRunFromUrl } from "./debtMetricsLink";
import { DscrProfileChart } from "./DscrProfileChart";
import { KpiRow } from "./KpiRow";
import { PeriodSchedule, type ScheduleHandle } from "./PeriodSchedule";
import { PeriodStatusMatrix } from "./PeriodStatusMatrix";
import { ReservesPanel } from "./ReservesPanel";
import { DebtOverviewEvidence } from "../financing/DebtOverviewEvidence";
import { DM_SECTION_PARAM } from "../financing/FinancingStudio";

const RUN_TEXT: Record<string, string> = {
  "LAST RUN · CURRENT": "Completed · current Last Run", "LAST RUN · STALE": "Completed · Last Run is STALE (inputs changed since)", HISTORICAL: "Completed · historical Run",
};
/** Credit-summary wording of the Minimum DSCR condition; the canonical verdict (`ev.eod.status`) is unchanged and shown in the covenant monitor. */
const MIN_DSCR_WORD: Record<string, string> = { TRIGGERED: "Triggered", NOT_TRIGGERED_UNDER_THIS_FLOOR: "Met", NOT_CONFIGURED: "Not recorded", UNAVAILABLE: "Unavailable", NOT_APPLICABLE: "Not applicable" };
const MODEL_CONDITION = "Model-evaluated Event-of-Default condition on the Minimum DSCR entered for this Run. It is not a legally adjudicated Event of Default, nonpayment or default.";
const label = (v: string) => v.replace(/_/g, " ").toLowerCase().replace(/^./, (c) => c.toUpperCase());

/** Debt Metrics of ONE committed Run: covenant monitor, key metrics, DSCR profile, distribution & reserves and the dated schedule.  Read-only: it never
 *  runs the model, writes nothing and shows only what that Run persisted.  The three outcomes — Run, Integrity, Credit — are shown independently. */
export function DebtMetricsWorkspace({ project, reloadKey, onEditTerms, scenarioId = null, onEditFinancing }: {
  project: string; reloadKey: number; onEditTerms?: () => void; scenarioId?: string | null; onEditFinancing?: (group: "senior" | "equity") => void;
}) {
  const [runId, setRunId] = useState<string | null>(selectedRunFromUrl);
  const [state, setState] = useState<{ payload: DebtMetricsPayload } | { failure: DebtMetricsFailure } | null>(null);
  const [nonce, setNonce] = useState(0);
  const say = useSay();
  const framed = useFramed();
  const schedule = useRef<ScheduleHandle>(null);
  const { precision } = useReportPrecision();

  useEffect(() => {
    const controller = new AbortController();
    setState(null);
    (async () => {
      try {
        const result = await fetchDebtMetrics(project, runId, controller.signal);
        if (controller.signal.aborted) return;
        setState(result.ok ? { payload: result } : { failure: result });
      } catch { /* aborted: a newer request owns the view */ }
    })();
    return () => controller.abort();
  }, [project, runId, reloadKey, nonce]);

  const choose = useCallback((id: string) => {
    const next = id || null;
    setRunId(next);
    const url = new URL(window.location.href);
    if (next) url.searchParams.set(RUN_PARAM, next); else url.searchParams.delete(RUN_PARAM);
    window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
  }, []);

  if (!state) return <LoadingNote label="Loading the Debt Metrics…" />;
  // A refused read (e.g. a protected reference template) keeps the read-only financing evidence reachable: it reports its own refusal and
  // offers the existing read-only views; nothing here edits or recomputes.
  if ("failure" in state) return <div className="dm-root" data-debt-overview-unavailable="true">
    <UnavailableNote message={state.failure.message || "Debt Metrics are unavailable right now. Nothing was changed."} onRetry={() => setNonce((n) => n + 1)} />
    {onEditFinancing && !framed && <DebtOverviewEvidence project={project} scenarioId={scenarioId} reloadKey={reloadKey} open={new URLSearchParams(window.location.search).get(DM_SECTION_PARAM)} onEditFinancing={onEditFinancing} />}
  </div>;
  const { payload } = state;
  const run = payload.run;
  if (!run) {
    return <div className="dm-root" data-debt-overview-empty="true">
      <div className="dm-head">
        <h2 className="dm-title">{say("Debt overview")}</h2>
        {onEditFinancing && <a className="dm-link" href="#financing" data-dm-edit-financing="true" onClick={(e) => { e.preventDefault(); onEditFinancing("senior"); }}>{say("Edit funding inputs")}</a>}
      </div>
      <section data-dm-empty="true" className="dm-card"><h3 className="rcm-h3">Debt Metrics</h3>
        <p className="rx-empty" role="status">{framed ? "There is no run yet. Press Run at the top." : <>No committed Run yet. Enter and save inputs, then choose <RunWord />. No debt metric is estimated before a Run.</>}</p></section>
      {!framed && <DebtOverviewEvidence project={project} scenarioId={scenarioId} reloadKey={reloadKey} open={new URLSearchParams(window.location.search).get(DM_SECTION_PARAM)}
        onEditFinancing={(group) => onEditFinancing?.(group)} />}
    </div>;
  }
  const view = run.debt_metrics;
  const ev = view.evaluation;
  const stateText = RUN_TEXT[String(run.identity.state)] ?? label(String(run.identity.state));
  const integrity = run.integrity.status;
  return (
    <div className="dm-root" data-debt-metrics="true" data-dm-run={String(run.identity.history_id)} data-dm-state={String(run.identity.state)} data-dm-available={view.available}>
      <div className="dm-head">
        <h2 className="dm-title">{say("Debt overview")}</h2>
        {onEditFinancing && <a className="dm-link" href="#financing" data-dm-edit-financing="true" onClick={(e) => { e.preventDefault(); onEditFinancing("senior"); }}>{say("Edit funding inputs")}</a>}
        <label className="dm-picker">{say("Committed Run")}
          <select aria-label="Committed Run" value={String(run.identity.history_id)} onChange={(e) => choose(e.target.value)} data-dm-picker="true">
            {payload.history_rows.map((r) => <option key={r.history_id} value={r.history_id}>{r.is_last ? "Last Run · " : ""}{r.ran_at} · {r.scenario}</option>)}
          </select>
        </label>
      </div>

      <ul className="dm-chips" aria-label="Independent outcomes of this Run" data-dm-chips="true">
        <li className="dm-chip dm-chip-run" data-dm-chip="run"><span className="dm-chip-k">Run</span> {framed ? (stateText.includes("STALE") ? "The inputs changed after this run" : String(run.identity.state) === "HISTORICAL" ? "Earlier run" : "Up to date") : stateText}</li>
        <li className={`dm-chip dm-chip-int dm-int-${integrity.toLowerCase()}`} data-dm-chip="integrity" data-integrity={integrity}><span className="dm-chip-k">{framed ? "Model checks" : "Integrity"}</span> {framed && integrity !== "FAIL" ? (integrity === "PASS" ? "Passed" : "Some could not be checked") : integrity === "PASS" ? "PASS" : integrity === "FAIL" ? "FAIL — review before relying on results" : integrity === "INCOMPLETE" ? "INCOMPLETE — some checks could not be evaluated" : "Not available"}</li>
        {!framed && <li className="dm-chip dm-chip-credit" data-dm-chip="credit"><span className="dm-chip-k">Credit</span>
          <span data-dm-credit="coverage"> Coverage: {label(ev.coverage.status)}</span> ·
          <span data-dm-credit="covenant"> Covenant: {label(ev.covenant.status)}</span> ·
          <span data-dm-credit="eod" title={MODEL_CONDITION}> Minimum DSCR: {MIN_DSCR_WORD[ev.eod.status] ?? label(ev.eod.status)}</span></li>}
      </ul>
      {String(run.identity.state).includes("STALE") && <p className="rx-banner rx-banner-stale" role="status" data-dm-stale="true">STALE — these figures belong to the saved Run; the inputs changed after it. Terms edited since then apply to the next Run only. Save, then Run explicitly to update.</p>}
      {String(run.identity.state) === "HISTORICAL" && <p className="dm-note" role="status" data-dm-historical="true">Historical Run — evaluated against the terms recorded when it was committed, never against today&rsquo;s inputs.</p>}
      {integrity === "FAIL" && <div className="rx-status rx-status-error" role="alert" data-dm-integrity-fail="true"><strong>INTEGRITY FAIL — review this Run before relying on its financial results.</strong>
        <p>A completed calculation does not establish financial viability.</p>
        {run.integrity.failures.length > 0 && <ul>{run.integrity.failures.map((f, i) => <li key={f.id || i}>{f.title || f.id}{f.reason ? `: ${f.reason}` : ""}</li>)}</ul>}</div>}

      {framed && <LenderReview project={project} runId={String(run.identity.history_id)} reloadKey={reloadKey} />}
      {!view.available ? <section className="dm-card" data-dm-unavailable="true"><h3 className="rcm-h3">Debt Metrics unavailable for this Run</h3><p className="dm-na" role="status">{say(view.reason ?? "")}</p></section> : <>
        {framed && <KpiRow view={view} />}
        {!framed && <TermsPanel view={view} onEditTerms={onEditTerms} />}
        <CovenantTable rows={view.covenant_table} onJump={(i) => schedule.current?.jumpTo(i)} />
        {framed && onEditTerms && <p><button type="button" className="dm-link" onClick={onEditTerms} data-dm-edit-terms="true">Change the limits on the Funding page</button></p>}
        {!framed && <KpiRow view={view} />}
        <div className="dm-two">
          <DscrProfileChart view={view} />
          <ReservesPanel view={view} precision={precision} />
        </div>
        {view.period_matrix && !framed && <PeriodStatusMatrix matrix={view.period_matrix} periods={view.periods} onJump={(i) => schedule.current?.jumpTo(i)} />}
        <PeriodSchedule ref={schedule} view={view} precision={precision} runId={String(run.identity.history_id)} />
        {view.period_matrix && framed && <details><summary>State of every test in each period</summary>
          <PeriodStatusMatrix matrix={view.period_matrix} periods={view.periods} onJump={(i) => schedule.current?.jumpTo(i)} /></details>}
      </>}
      {!framed && <DebtOverviewEvidence project={project} scenarioId={scenarioId} reloadKey={reloadKey} open={new URLSearchParams(window.location.search).get(DM_SECTION_PARAM)}
        onEditFinancing={(group) => onEditFinancing?.(group)} />}
      <p className="dm-note" data-dm-disclosure="true">{framed ? "All figures come from this run. They are not a bank approval." : <>{view.basis_note} {payload.disclosure}</>}</p>
    </div>
  );
}

function TermsPanel({ view, onEditTerms }: { view: import("./types").DebtMetricsView; onEditTerms?: () => void }) {
  const t = view.contract_terms;
  const say = useSay();
  const show = (term: { status: string; raw: string | null }) => (term.status === "CONFIGURED" ? `${term.raw}x` : term.status === "INVALID" ? "Invalid value saved" : "Not configured");
  return (
    <section className="dm-card" data-dm-terms="true" aria-labelledby="dm-terms-h">
      <h3 id="dm-terms-h" className="rcm-h3">{say("Contractual DSCR terms recorded with this Run")}</h3>
      {!t.recorded ? <p className="dm-na" role="status" data-dm-terms-unrecorded="true">{t.reason}</p> : null}
      <dl className="dm-terms">
        <div><dt title={MODEL_CONDITION}>Minimum DSCR <span className="dm-tag">Input</span></dt><dd data-dm-term="eod">{t.recorded ? show(t.eod_minimum_dscr) : "Not recorded"}</dd></div>
        <div><dt>Contractual DSCR <span className="dm-tag">Input</span></dt><dd data-dm-term="contractual">{t.recorded ? show(t.contractual_dscr) : "Not recorded"}</dd></div>
        <div><dt>Achieved Minimum DSCR <span className="dm-tag dm-tag-result">Run result</span></dt>
          <dd data-dm-term="achieved">{view.kpis.achieved_min_dscr.available ? view.kpis.achieved_min_dscr.display : "Not available"}</dd></div>
      </dl>
      <p className="dm-note">{say(t.note)} {say("The Senior sizing target and the lock-up threshold are separate controls and are not these terms.")}{" "}
        {onEditTerms && <button type="button" className="dm-link" onClick={onEditTerms} data-dm-edit-terms="true">{say("Edit DSCR terms in Inputs → Financing")}</button>}</p>
      <p className="dm-note" data-dm-model-condition="true">{say(MODEL_CONDITION)}</p>
      <details className="dm-more"><summary>{say("Test basis")}</summary>
        <ul>{Object.entries(t.test_basis).map(([k, v]) => <li key={k}><strong>{label(k)}:</strong> {say(String(v))}</li>)}</ul></details>
    </section>
  );
}
