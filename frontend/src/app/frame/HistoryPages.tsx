// B1f: History in the new workspace: the saved runs, the model checks and the certificate, in plain words. The same reads as the present
// layout; identifiers and check codes stand under "Details for support".
import { useCallback, useState, type ReactNode } from "react";
import { fetchDiagnostics, fetchRuns, fetchTrust } from "../api";
import { parseRunSnapshotId } from "../runIdentity";
import { HistoricalFinancingTax } from "../tax/InterestTaxEditor";
import { FriendlyError } from "../productLanguage";
import { isFailure, requestCertificate, requestReferenceRegression, type TrustCertificate, type TrustFailure, type TrustValidation } from "../trust/api";
import type { RunHistoryEntry, RunsPayload } from "../types";
import { committeeReportUrl, downloadLastRunWorkbook, historicalExportUrl } from "../workflow/workflowApi";
import { LoadingNote, UnavailableNote, useCanonicalRead } from "../workflow/workflowShared";
import { sayPlain } from "./say";

export function Support({ children }: { children: ReactNode }) {
  return <details className="wsf-support" data-support-details="true"><summary>Details for support</summary>{children}</details>;
}
const when = (run: { runtime_snapshot_id?: string | null; ran_at?: string | null } | undefined) =>
  (run ? parseRunSnapshotId(run.runtime_snapshot_id)?.label ?? run.ran_at ?? "time not stored" : "");
const Table = ({ label, children }: { label: string; children: ReactNode }) => <div className="wsf-scroll" tabIndex={0} role="region" aria-label={label}><table className="wsf-table">{children}</table></div>;

export function HistoryRuns({ project, freshness, showFunding, reloadKey }: { project: string; freshness: string; showFunding: boolean; reloadKey: number }) {
  const read = useCanonicalRead<RunsPayload>(useCallback(() => fetchRuns(project), [project]), [project], [reloadKey]);
  const [open, setOpen] = useState<string | null>(null);
  const [message, setMessage] = useState<{ bad: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  if (read.state === "loading") return <LoadingNote label="Loading the runs…" />;
  if (read.state === "error") return <UnavailableNote message={read.message} onRetry={read.reload} />;
  const { runs, exports } = read.data;
  const last = exports?.last_run as (NonNullable<RunsPayload["exports"]>["last_run"] & { historical_fallback?: { history_id: string } | null }) | undefined;
  const fallback = last && !last.available ? last.historical_fallback ?? null : null;
  const download = async () => {
    if (!last) return;
    setBusy(true); setMessage(null);
    const result = await downloadLastRunWorkbook(project, last.csrf_token);
    setBusy(false);
    setMessage(result.ok ? { bad: false, text: `Downloaded ${result.filename}.` } : { bad: true, text: sayPlain(result.message) });
  };
  if (!runs.length) return <section className="wsf-panel" data-history-runs="0"><h2>Runs</h2><p role="status">There is no run yet. Press Run at the top. Saving does not run the model.</p></section>;
  return <section className="wsf-panel" data-history-runs={runs.length} aria-label="Runs">
    <h2>Runs</h2>
    <p className="wsf-hint">A saved run never changes. {freshness === "STALE" ? "The inputs changed after the last run. Its download holds the inputs it was run with." : freshness === "CURRENT" ? "The last run uses the inputs as they are saved now." : "The scenario in use has no run with its saved inputs yet."}</p>
    {message && <p role={message.bad ? "alert" : "status"}>{message.text}</p>}
    <Table label="Saved runs">
      <thead><tr><th scope="col">Run</th><th scope="col">Scenario</th><th scope="col">Open</th><th scope="col">Excel</th><th scope="col">Report</th></tr></thead>
      <tbody>{runs.map((run: RunHistoryEntry, i) => <tr key={run.history_id ?? i} data-run-history-row={run.history_id}>
        <th scope="row">{when(run)}{i === 0 && <small> last run</small>}</th>
        <td data-user-text="true">{run.active_scenario_name ?? "Base"}</td>
        <td>{showFunding && run.history_id ? <button type="button" className="fm-btn" aria-label={`Funding and tax of the run ${when(run)}`} aria-expanded={open === run.history_id}
          onClick={() => setOpen(open === run.history_id ? null : run.history_id)}>Funding and tax</button> : "—"}</td>
        <td>{i === 0 && last?.available
          ? <button type="button" className="fm-btn" data-export-last-run="true" disabled={busy} onClick={() => void download()}>{busy ? "Preparing…" : "Download"}</button>
          : run.history_id ? <a className="fm-btn" href={historicalExportUrl(project, i === 0 && fallback ? fallback.history_id : run.history_id)} download data-export-last-run={i === 0 || undefined}
            aria-label={`Download the run ${when(run)}`}>Download</a> : "—"}</td>
        <td>{run.history_id ? <a className="fm-btn" href={committeeReportUrl(project, run.history_id)} download data-committee-report={run.history_id}
          aria-label={`Word report on the run ${when(run)}`}>Word</a> : "—"}</td></tr>)}</tbody></Table>
    <p><a href="#analysis">Compare runs</a></p>
    <Support>{runs.map((run, i) => <p key={run.history_id ?? i}>{when(run)}: {[run.history_id, run.runtime_snapshot_id, run.runtime_origin, run.engine_version, run.composite_hash].filter(Boolean).join(", ")}</p>)}</Support>
    {open && showFunding && <HistoricalFinancingTax key={open} project={project} run={open} />}
  </section>;
}

const STATE: Record<string, string> = { PASS: "Passed", FAIL: "Failed", WARNING: "Look at this", UNAVAILABLE: "Could not be checked", INCOMPLETE: "Some could not be checked", NOT_APPLICABLE: "Not needed", NOT_RUN: "No run yet" };
const word = (status: unknown) => STATE[String(status ?? "")] ?? sayPlain(String(status ?? "—")).toLowerCase();
const TITLES: Record<string, string> = {
  "Committed evidence is unaltered since commit": "The saved run was not changed", "Sources equal Uses (no plug)": "The money raised equals the project costs", "Assets = Liabilities + Equity": "The balance sheet balances",
  "Opening + draws - principal = closing": "The loan balance adds up in every period", "Interest = opening x rate x day fraction; DS = interest + principal": "Interest follows the balance, the rate and the days",
  "Reported DSCR = base CFADS / debt service": "The cover shown equals cash divided by loan payments", "No negative cash or reserve without a funding source": "Cash and reserves never go below zero",
  "Sculpted debt service fits inside CFADS / target DSCR": "Loan payments stay within the cover that was asked for", "XIRR flows reconcile with committed sponsor cash flows": "The returns match the cash flows of the owners",
};
type Row = Record<string, unknown>;
const text = (v: unknown) => (typeof v === "string" && v.trim() ? v : "");

function ChecksTable({ rows, label }: { rows: Row[]; label: string }) {
  return <Table label={label}><thead><tr><th scope="col">Check</th><th scope="col">Result</th></tr></thead>
    <tbody>{rows.map((c, i) => { const title = text(c.title) || text(c.label), why = text(c.detail) || text(c.note) || text(c.message);
      return <tr key={text(c.check_id) || i} data-model-check={text(c.check_id)} data-check-status={text(c.status)}><th scope="row">{TITLES[title] ?? (sayPlain(title) || "Model check")}</th>
        <td>{word(c.status)}{c.status !== "PASS" && c.status !== "NOT_APPLICABLE" && why && <span>. {sayPlain(why)}</span>}</td></tr>; })}</tbody></Table>;
}

export function HistoryChecks({ project, reloadKey }: { project: string; reloadKey: number }) {
  const read = useCanonicalRead(useCallback(() => fetchDiagnostics(project), [project]), [project], [reloadKey]);
  if (read.state === "loading") return <LoadingNote label="Loading the checks…" />;
  if (read.state === "error") return <UnavailableNote message={read.message} onRetry={read.reload} />;
  const { integrity } = read.data, diagnostics = read.data.diagnostics as Row;
  const own = (integrity?.checks ?? []) as unknown as Row[], more = (diagnostics.checks as Row[] | undefined) ?? [];
  const groups = [more.filter((c) => c.status !== "PASS" && c.status !== "NOT_APPLICABLE"), more.filter((c) => c.status === "PASS" || c.status === "NOT_APPLICABLE")];
  if (!own.length && !more.length) return <section className="wsf-panel" data-history-checks="none"><h2>Model checks</h2><p role="status">There is no run to check yet. Press Run at the top.</p></section>;
  return <>
    <section className="wsf-panel" data-history-checks={integrity?.overall ?? "UNAVAILABLE"}><h2>Model checks</h2>
      <p><strong>{integrity?.overall === "PASS" ? "All main checks passed." : integrity?.overall === "FAIL" ? "A main check failed. Do not rely on these results before it is fixed." : "Some main checks could not be made."}</strong></p>
      <p className="wsf-hint">The checks test whether the figures of the last run agree with each other. They do not say whether the inputs are right or whether a bank would lend.</p>
      <ChecksTable rows={own} label="Main checks" /></section>
    {more.length > 0 && <section className="wsf-panel"><h2>More checks</h2>
      {groups[0].length > 0 ? <ChecksTable rows={groups[0]} label="Checks to look at" /> : <p>Nothing to look at.</p>}
      <details><summary>{groups[1].length} checks passed or not needed</summary><ChecksTable rows={groups[1]} label="Checks that passed" /></details>
      <Support>{[...own, ...more].map((c, i) => <p key={i}>{[c.check_id, c.status, c.reason_code, c.title].filter(Boolean).join(": ")}</p>)}</Support></section>}
  </>;
}

export function HistoryCertificate({ project, reloadKey }: { project: string; reloadKey: number }) {
  const read = useCanonicalRead(useCallback(() => fetchTrust(project), [project]), [project], [reloadKey]);
  const [busy, setBusy] = useState<"" | "certificate" | "validation">("");
  const [certificate, setCertificate] = useState<TrustCertificate | null>(null);
  const [validation, setValidation] = useState<TrustValidation | null>(null);
  const [failure, setFailure] = useState<{ which: string; error: TrustFailure } | null>(null);
  if (read.state === "loading") return <LoadingNote label="Loading…" />;
  if (read.state === "error") return <UnavailableNote message={read.message} onRetry={read.reload} />;
  const ask = async (which: "certificate" | "validation") => {
    if (busy) return;
    setBusy(which); setFailure(null);
    if (which === "certificate") { const r = await requestCertificate(project); if (isFailure(r)) setFailure({ which, error: r }); else setCertificate(r); }
    else { const r = await requestReferenceRegression(project); if (isFailure(r)) setFailure({ which, error: r }); else setValidation(r); }
    setBusy("");
  };
  const problem = (which: string) => failure?.which === which && <FriendlyError code={failure.error.code} message={failure.error.message} />;
  if (!read.data.validation.load_url && !read.data.certificate.load_url)
    return <section className="wsf-panel" data-history-certificate="none"><h2>Certificate</h2><p role="status">Run the model first. A certificate describes a saved run.</p></section>;
  return <>
    <section className="wsf-panel" data-trust-panel="certificate"><h2>Certificate</h2>
      <p className="wsf-hint">It shows that the saved run was not changed. It does not say that the results are right.</p>
      <button type="button" className="fm-btn" data-trust-load="certificate" disabled={busy !== ""} onClick={() => void ask("certificate")}>{busy === "certificate" ? "Asking…" : certificate ? "Ask again" : "Get certificate"}</button>
      {problem("certificate")}
      {certificate && (certificate.state === "AVAILABLE" ? <div data-trust-result="certificate">
        <p>Issued {certificate.issued_at?.slice(0, 16).replace("T", " ")} for the run {when({ runtime_snapshot_id: certificate.snapshot_id })}.</p>
        <Support><p>{Object.entries(certificate).filter(([, v]) => v !== null && v !== "").map(([k, v]) => `${k}: ${String(v)}`).join(", ")}</p></Support></div>
        : <p role="status" data-trust-result="certificate" data-trust-state="unavailable">{certificate.reason === "SIGNING_KEY_UNAVAILABLE" ? "Certificates are not set up here yet." : "The certificate could not be made. Run the model again and try once more."}</p>)}
    </section>
    <section className="wsf-panel" data-trust-panel="validation"><h2>Test of the model itself</h2>
      <p className="wsf-hint">It runs the example projects and compares them with their known results. It does not test your project.</p>
      <button type="button" className="fm-btn" data-trust-load="validation" disabled={busy !== ""} onClick={() => void ask("validation")}>{busy === "validation" ? "Testing…" : validation ? "Test again" : "Test the examples"}</button>
      {problem("validation")}
      {validation && (validation.state === "AVAILABLE" ? <div data-trust-result="validation"><p>{validation.pass_count ?? "—"} checks passed, {validation.fail_count ?? "—"} failed.</p>
        <Support><p>{[validation.validation_state, validation.authority, ...validation.gaps.map((g) => g.name)].filter(Boolean).join(", ")}</p></Support></div>
        : <p role="status" data-trust-result="validation" data-trust-state="unavailable">This test is not available here.</p>)}
    </section>
  </>;
}
