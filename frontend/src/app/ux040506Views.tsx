import { useFramed } from "./frame/layout";
import { RunWord } from "./frame/Words";
import { HistoricalFinancingTax } from "./tax/InterestTaxEditor";
// UX-04/05/06 canonical surface views (CAPEX/OPEX batch editor, Run history, Diagnostics, Trust).
// The Financing/Revenue editors and the Run action moved to ./workflow in WF-React-2.  Presentation only: every value shown
// comes from a canonical JSON projection over the existing authorities, every
// mutation posts to the existing canonical writer route, and a surface whose
// backend contract is not established stays visibly gated — never fabricated.

import { DiagnosticsInsights } from "./diagnostics/DiagnosticsInsights";
import { TrustEvidence } from "./trust/TrustEvidence";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchCostLines,
  fetchDiagnostics,
  fetchRuns,
  fetchTrust,
  saveCostLinesBatch,
} from "./api";
import type { CostLinesPayload, PersistedIntegrity } from "./types";
import { RunIdentityLabel, runIdentityText } from "./runIdentity";
import { friendlyMessage, plain } from "./productLanguage";
import { CostLineManager } from "./workflow/CostLineManager";
import { buildCostLineEdits, classifyBatchAttempt, type CostLineEditWire } from "./costLinePayload";
import { useLeaveGuard, useReportDirty, useReportPending, useSingleFlight } from "./workflow/workflowShared";
import { StorageCashDiagnostics, StorageStatementUseBanner } from "./bess/StorageStatementUse";

type FetchState<T> = { state: "loading" } | { state: "error"; message: string } | { state: "ready"; data: T };

type CanonicalFailure = { ok: false; code: string; message?: string };

function useCanonical<T>(fetcher: () => Promise<T | CanonicalFailure>, deps: unknown[]): FetchState<T> & { retry: () => void } {
  const [state, setState] = useState<FetchState<T>>({ state: "loading" });
  const [nonce, setNonce] = useState(0);
  const lastDeps = useRef<string>("");
  useEffect(() => {
    let live = true;
    // Stale-while-revalidate: a retry (after a committed change) keeps the current
    // data on screen so editors and their status messages are not unmounted; a
    // change of project/sheet/scope still starts from the loading state.
    const key = JSON.stringify(deps);
    const sameScope = lastDeps.current === key;
    lastDeps.current = key;
    setState((prev) => (sameScope && prev.state === "ready" ? prev : { state: "loading" }));
    fetcher().then((result: T | CanonicalFailure) => {
      if (!live) return;
      if (!result || (result as { ok?: unknown }).ok !== true) {
        const failure = result as CanonicalFailure;
        setState({ state: "error", message: friendlyMessage(failure.code, failure.message, "This could not be loaded right now. Nothing was changed.") });
      } else {
        setState({ state: "ready", data: result as T });
      }
    });
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, nonce]);
  const retry = useCallback(() => setNonce((n) => n + 1), []);
  return Object.assign(state, { retry }) as FetchState<T> & { retry: () => void };
}

function ErrorNote({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="fm-banner" role="alert">
      <span className="fm-demo-label">UNAVAILABLE</span>
      <span className="fm-banner-copy">{message}</span>
      {onRetry && <button type="button" className="fm-btn" onClick={onRetry}>Retry</button>}
    </div>
  );
}

function LoadingNote() {
  return <p className="fm-info-note" role="status">Loading…</p>;
}

// ───────────────────────────── UX-04: CAPEX / OPEX line batches ─────────────────────────────

export function CostLinesView({ project, reloadKey = 0, onMutated, requestedSheet, requestNonce = 0 }: {
  project: string; reloadKey?: number; onMutated?: () => void;
  /** A jump link asking for one of the two line-item sheets (switching still asks before discarding staged edits). */
  requestedSheet?: "capex" | "opex"; requestNonce?: number;
}) {
  const [sheet, setSheet] = useState<"capex" | "opex">("capex");
  const fetcher = useCallback(() => fetchCostLines(project, sheet), [project, sheet]);
  const state = useCanonical(fetcher, [project, sheet]);
  const retryCosts = state.retry;
  useEffect(() => { if (reloadKey > 0) retryCosts(); }, [reloadKey, retryCosts]);
  const [staged, setStaged] = useState<Record<string, { label?: string; amount_keur?: string; inflation_pct?: string; notes?: string }>>({});
  const [status, setStatus] = useState<{ tone: "ok" | "error" | "conflict"; text: string } | null>(null);
  const [inFlight, setInFlight] = useState(false);
  // A batch whose response was lost: Save stays locked until the canonical state has been read back (never re-sent blindly).
  const [unknownBatch, setUnknownBatch] = useState<CostLineEditWire[] | null>(null);

  useEffect(() => { setStaged({}); setStatus(null); setUnknownBatch(null); }, [sheet, project]);
  useReportDirty(`cost-lines-${sheet}`, Object.keys(staged).length);
  useReportPending(`cost-lines-${sheet}`, inFlight);
  const singleFlight = useSingleFlight();
  const confirmIfDirty = useLeaveGuard();
  // Switching CAPEX <-> OPEX discards that sheet's staged edits and add form: ask first.
  const switchSheet = (next: "capex" | "opex") => {
    if (next !== sheet) confirmIfDirty(() => setSheet(next), { ignore: (key) => !key.startsWith("cost-") });
  };

  const lastRequest = useRef(requestNonce);          // a request that predates this mount is already history, not a new click
  useEffect(() => {
    if (!requestedSheet || requestNonce === lastRequest.current) return;
    lastRequest.current = requestNonce;
    switchSheet(requestedSheet);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestedSheet, requestNonce]);

  const saveBatch = () => singleFlight(runSaveBatch);

  const runSaveBatch = async () => {
    if (state.state !== "ready" || inFlight) return;
    const data = state.data;
    const built = buildCostLineEdits(sheet, staged, data.lines);
    if (!built.ok) {                                   // an invalid typed number: nothing is sent, every typed value stays on screen
      setStatus({ tone: "error", text: built.message });
      return;
    }
    const edits = built.edits;
    if (!edits.length) return;
    setInFlight(true);
    setStatus(null);
    const result = await saveCostLinesBatch({
      saveUrl: data.save.url,
      project,
      csrfToken: data.save.csrf_token,
      workbookVersion: data.save.workbook_version,
      contentHash: data.save.content_hash,
      sheet,
      edits,
    });
    if ("kind" in result) {
      if (result.kind === "unknown") setUnknownBatch(edits);
      setStatus({ tone: "conflict", text: result.message });
    } else if (result.ok) {
      setStatus({ tone: "ok", text: `${result.savedCount} line(s) saved atomically. The model was not run.` });
      setStaged({});
      state.retry();
      onMutated?.();
    } else {
      setStatus({ tone: "error", text: result.message });
    }
    setInFlight(false);
  };

  const reconcileBatch = async () => {
    if (!unknownBatch) return;
    setInFlight(true);
    setStatus({ tone: "conflict", text: "Checking the saved lines on the server…" });
    const fresh = await fetchCostLines(project, sheet);
    if (!fresh || (fresh as { ok?: unknown }).ok !== true) {
      setInFlight(false);
      setStatus({ tone: "error", text: "The saved lines could not be read. Nothing was changed; check the connection and try again." });
      return;
    }
    const verdict = classifyBatchAttempt(unknownBatch, (fresh as CostLinesPayload).lines);
    setUnknownBatch(null);
    state.retry();                                   // every line row_version / CAS token comes from the fresh read
    onMutated?.();
    if (verdict === "committed") {
      setStaged({});
      setStatus({ tone: "ok", text: "Reconciled: this batch had been committed on the server. It was not sent twice and the model was not run." });
    } else if (verdict === "not_committed") {
      setStatus({ tone: "ok", text: "Reconciled: the batch did not reach the server, so nothing changed. Your edits are kept — press Save to retry." });
    } else {
      setStatus({ tone: "conflict", text: "Reconciled: some lines changed elsewhere. Your edits are kept; review them, then Save against the latest version." });
    }
    setInFlight(false);
  };

  if (state.state === "loading") return <LoadingNote />;
  if (state.state === "error") return <ErrorNote message={state.message} onRetry={state.retry} />;
  const data = state.data;
  const stagedCount = Object.keys(staged).length;
  return (
    <section className="fm-card fm-section" aria-label={`${sheet === "capex" ? "CAPEX" : "OPEX"} line items`}>
      <div className="fm-card-title">
        <h2>{sheet === "capex" ? "CAPEX construction plan" : "OPEX operating profile"}</h2>
        <span className="fm-toolbar">
          <button type="button" className={`fm-btn ${sheet === "capex" ? "fm-btn-primary" : ""}`} aria-pressed={sheet === "capex"} onClick={() => switchSheet("capex")}>CAPEX</button>
          <button type="button" className={`fm-btn ${sheet === "opex" ? "fm-btn-primary" : ""}`} aria-pressed={sheet === "opex"} onClick={() => switchSheet("opex")}>OPEX</button>
        </span>
      </div>
      <p className="rx-save-scope" data-save-scope="cost-lines">
        <strong>Saves:</strong> every edited {sheet === "capex" ? "CAPEX" : "OPEX"} line below, together — all are saved or none.
        {" "}{sheet === "capex" ? "OPEX" : "CAPEX"} lines are a separate editor with their own Save. Saving does not run the model.
      </p>
      {data.project.protected_reference && <div className="fm-banner" role="note"><span className="fm-demo-label">READ-ONLY TEMPLATE</span><span className="fm-banner-copy">Read-only. Line items of a reference are immutable.</span></div>}
      {status && <div className="fm-info-note" role="status" data-tone={status.tone}>{status.text}</div>}
      <div className="fm-table-wrap rx-lines-scroll" role="region" tabIndex={0}
           aria-label={`${sheet === "capex" ? "CAPEX" : "OPEX"} line items, scrollable`} data-lines-scroll={sheet}>
        <table className="fm-table">
          <thead><tr><th>Label</th><th>Amount (kEUR)</th>{sheet === "opex" && <th>Inflation %</th>}<th>Notes</th><th>State</th></tr></thead>
          <tbody>
            {data.lines.map((line) => {
              const stagedLine = staged[line.sub_line_id] || {};
              const value = (key: "label" | "amount_keur" | "inflation_pct" | "notes") => stagedLine[key] !== undefined ? stagedLine[key] : (line[key] as string | number | null);
              return (
                <tr key={line.sub_line_id} data-stale={!line.active || undefined}>
                  <td><input className="fm-input" aria-label={`Label for ${line.label}`} disabled={inFlight || !line.active || data.project.protected_reference} value={String(value("label") ?? "")} onChange={(e) => setStaged((s) => ({ ...s, [line.sub_line_id]: { ...s[line.sub_line_id], label: e.target.value } }))} /></td>
                  <td><input className="fm-input" inputMode="decimal" aria-label={`Amount for ${line.label}`} disabled={inFlight || !line.active || data.project.protected_reference} value={String(value("amount_keur") ?? "")} onChange={(e) => setStaged((s) => ({ ...s, [line.sub_line_id]: { ...s[line.sub_line_id], amount_keur: e.target.value } }))} /></td>
                  {sheet === "opex" && <td><input className="fm-input" inputMode="decimal" aria-label={`Inflation for ${line.label}`} disabled={inFlight || !line.active || data.project.protected_reference} value={String(value("inflation_pct") ?? "")} onChange={(e) => setStaged((s) => ({ ...s, [line.sub_line_id]: { ...s[line.sub_line_id], inflation_pct: e.target.value } }))} /></td>}
                  <td><input className="fm-input" aria-label={`Notes for ${line.label}`} disabled={inFlight || !line.active || data.project.protected_reference} value={String(value("notes") ?? "")} onChange={(e) => setStaged((s) => ({ ...s, [line.sub_line_id]: { ...s[line.sub_line_id], notes: e.target.value } }))} /></td>
                  <td>{line.active ? (staged[line.sub_line_id] ? "staged" : "committed") : "inactive"}</td>
                </tr>
              );
            })}
            {!data.lines.length && <tr><td colSpan={5}><span role="status">No line items were projected for this sheet.</span></td></tr>}
          </tbody>
        </table>
      </div>
      <div className="fm-toolbar" style={{ marginTop: 10 }}>
        <button type="button" className="fm-btn fm-btn-primary" disabled={inFlight || !stagedCount || data.project.protected_reference || unknownBatch !== null} onClick={saveBatch}>
          Save {stagedCount || ""} staged line{stagedCount === 1 ? "" : "s"} atomically
        </button>
        <button type="button" className="fm-btn" disabled={inFlight || !stagedCount || unknownBatch !== null} onClick={() => setStaged({})}>Discard staged edits</button>
        {unknownBatch !== null && (
          <button type="button" className="fm-btn" disabled={inFlight} data-cost-reconcile="true" onClick={() => void reconcileBatch()}>Check saved state</button>
        )}
      </div>
      <p className="fm-info-note">If someone else changed one of these lines in the meantime, nothing is saved and you are asked to reload before saving again. Saving never runs the model.</p>
      <CostLineManager key={sheet} project={project} data={data} onChanged={() => { state.retry(); onMutated?.(); }} />
    </section>
  );
}

// ───────────────────────────── UX-05: Run + history ─────────────────────────────

export function RunsView({ project, showFinancingTax = false }: { project: string; showFinancingTax?: boolean }) {
  const framed = useFramed();
  const [selected, setSelected] = useState<{ project: string; run: string } | null>(null);
  const fetcher = useCallback(() => fetchRuns(project), [project]);
  const state = useCanonical(fetcher, [project]);
  const historyRows = state.state === "ready" ? state.data.runs : [];

  if (state.state === "loading") return <LoadingNote />;
  if (state.state === "error") return <ErrorNote message={state.message} onRetry={state.retry} />;
  return (
    <section className="fm-card fm-section" aria-label="Run history">
      <div className="fm-card-title"><h2>Run history</h2><span>immutable committed evidence</span></div>
      <p id="run-contract-note" className="fm-info-note">Runs are started with the <RunWord /> button in the bar at the top. Saving never starts a Run. If another change was saved since you loaded the page, the Run is refused until you reload, so old inputs are never run silently.</p>
      <div className="fm-table-wrap" {...(framed ? { role: "region", tabIndex: 0, "aria-label": "Table, scrollable" } : {})}>
        <table className="fm-table">
          <thead><tr><th>Run</th><th>Scenario</th><th>Origin</th><th>Model version</th><th>Saved version</th>{showFinancingTax && <th>Financing evidence</th>}</tr></thead>
          <tbody>
            {historyRows.map((run, index) => (
              <tr key={run.history_id ?? index}>
                <td data-run-history-row={run.history_id}><RunIdentityLabel snapshotId={run.runtime_snapshot_id} historyId={run.history_id} ranAt={run.ran_at} /></td>
                <td>{run.active_scenario_name ?? run.active_scenario_id ?? "—"}</td>
                <td style={{ whiteSpace: "nowrap" }}>{run.runtime_origin ?? "—"}</td>
                <td>{run.engine_version ?? "—"}</td>
                <td className="fm-mono" style={{ overflowWrap: "anywhere" }}>{run.composite_hash ?? "—"}</td>
                {showFinancingTax && <td>{run.history_id && <button type="button" className="rx-button"
                  aria-label={`View evidence for ${runIdentityText(run.runtime_snapshot_id)}`}
                  aria-pressed={selected?.project === project && selected.run === run.history_id}
                  onClick={() => setSelected({ project, run: run.history_id })}>View evidence</button>}</td>}
              </tr>
            ))}
            {!historyRows.length && <tr><td colSpan={showFinancingTax ? 6 : 5}><span role="status">NOT RUN — no committed Run exists for this project yet.</span></td></tr>}
          </tbody>
        </table>
      </div>
      {selected?.project === project && showFinancingTax &&
        <HistoricalFinancingTax key={selected.run} project={project} run={selected.run} />}
    </section>
  );
}

// ───────────────────────────── UX-06: diagnostics + trust ─────────────────────────────

const asText = (value: unknown): string | null => (typeof value === "string" && value.trim() ? value : null);

function readable(value: unknown): string {
  if (value === null || value === undefined || value === "") return "Unavailable";
  if (Array.isArray(value)) return value.map(readable).join("; ");
  if (typeof value === "object") return Object.entries(value as Record<string, unknown>)
    .map(([key, item]) => `${key.replace(/_/g, " ")}: ${readable(item)}`).join("; ");
  return String(value);
}

function IntegrityEvidence({ integrity }: { integrity: PersistedIntegrity | null }) {
  const framed = useFramed();
  return <section className="fm-card fm-section" aria-label="Current Run integrity">
    <div className="fm-card-title">{framed ? <h2>Current Run integrity</h2> : <h3>Current Run integrity</h3>}<span>{integrity?.overall ?? "UNAVAILABLE"}</span></div>
    <p className="fm-info-note">Internal consistency of the committed Run only. This is separate from input freshness, reference regression, certificate signing and FINCO Verify.</p>
    <p className="fm-info-note">Run: <RunIdentityLabel snapshotId={asText(integrity?.run_identity?.snapshot_id)} /></p>
    <p className="fm-info-note">Checks: {readable(integrity?.counts)}</p>
    {integrity?.checks?.length ? <div className="fm-table-wrap" {...(framed ? { role: "region", tabIndex: 0, "aria-label": "Table, scrollable" } : {})}><table className="fm-table">
      <thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead>
      <tbody>{integrity.checks.map((check, index) => <tr key={String(check.check_id ?? index)}>
        <td>{readable(check.title ?? check.check_id)}</td><td>{readable(check.status)}</td>
        <td>{readable(check.reason_code ?? check.detail)}</td>
      </tr>)}</tbody>
    </table></div> : <p className="fm-info-note">No committed integrity checks are available.</p>}
  </section>;
}

export function DiagnosticsView({ project }: { project: string }) {
  const framed = useFramed();
  const fetcher = useCallback(() => fetchDiagnostics(project), [project]);
  const state = useCanonical(fetcher, [project]);
  if (state.state === "loading") return <LoadingNote />;
  if (state.state === "error") return <ErrorNote message={state.message} onRetry={state.retry} />;
  const data = state.data;
  const insight = data.insight as Record<string, unknown>;
  const diagnostics = data.diagnostics as Record<string, unknown>;
  const checks = (diagnostics.checks as Array<Record<string, unknown>>) || [];
  const notClaims = String(insight.not_claims ?? "");
  return (
    <section className="fm-card fm-section" aria-label="Model checks and diagnostics">
      <div className="fm-card-title"><h2>Model checks &amp; diagnostics</h2><span>evaluated from the committed Last Run</span></div>
      <p className="fm-info-note" role="note">{plain(notClaims)}</p>
      <IntegrityEvidence integrity={data.integrity} />
      <StorageStatementUseBanner use={data.integrity?.storage_statement_use} />
      <StorageCashDiagnostics use={data.integrity?.storage_statement_use} />
      <p className="fm-info-note"><strong>Run state: {String(insight.run_state ?? data.run_state)}</strong> · {plain(String(insight.context_note ?? ""))}</p>
      <div className="fm-table-wrap" {...(framed ? { role: "region", tabIndex: 0, "aria-label": "Table, scrollable" } : {})}>
        <table className="fm-table">
          <thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead>
          <tbody>
            {checks.map((check, index) => (
              <tr key={String(check.check_id ?? index)}>
                <td>{plain(String(check.label ?? check.check_id ?? index))}</td>
                <td>{String(check.status ?? "—")}</td>
                <td>{plain(String(check.note ?? check.message ?? "—"))}</td>
              </tr>
            ))}
            {!checks.length && <tr><td colSpan={3}><span role="status">{String(diagnostics.message ?? "No diagnostics were evaluated for this Run state.")}</span></td></tr>}
          </tbody>
        </table>
      </div>
      <p className="fm-info-note">Diagnostics state: {readable(diagnostics.state)} · {checks.length} reported checks</p>
      <DiagnosticsInsights diagnostics={diagnostics} />
      <details className="rx-tech-details" data-diagnostics-audit="true"><summary>Advanced details / Audit trail</summary><p className="fm-info-note">Evidence identity: {readable(diagnostics.identity)}</p></details>
    </section>
  );
}

export function TrustView({ project }: { project: string }) {
  const fetcher = useCallback(() => fetchTrust(project), [project]);
  const state = useCanonical(fetcher, [project]);
  if (state.state === "loading") return <LoadingNote />;
  if (state.state === "error") return <ErrorNote message={state.message} onRetry={state.retry} />;
  const data = state.data;
  return (
    <section aria-label="Trust and integrity evidence">
      <p className="fm-info-note">Run freshness: {data.run_state}. Run: <RunIdentityLabel snapshotId={asText(data.identity?.snapshot_id)} /></p>
      <IntegrityEvidence integrity={data.integrity} />
      <TrustEvidence project={project} hasRun={Boolean(data.validation.load_url || data.certificate.load_url)} />
      <p className="fm-info-note">No project validation was triggered by this read. Unavailable evidence stays unavailable; none of these sections imply FINCO Verify.</p>
    </section>
  );
}
