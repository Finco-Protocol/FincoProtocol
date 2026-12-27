// N-03: which input moves the result most. One click, one request; the server runs every case and ranks them. Nothing is calculated or saved here.
import { useCallback, useEffect, useRef, useState } from "react";
import "../../styles/rcm-analysis.css";
import { useDirtyTotal } from "../workflow/workflowShared";
import { doneText, runTornado } from "./analysisApi";
import { DebtBasisNote, TREATMENT_COLUMNS, treatmentCells } from "./LoanInCases";
import { copyTsv, downloadCsv } from "./shared";
import type { TornadoCase, TornadoResult } from "./types";

const FAILURE: Record<string, string> = {
  MODEL_BUSY: "Another calculation is running. Wait a moment and try again.",
  MATRIX_CONTEXT_CHANGED: "The project changed during the calculation, so the result was dropped. Try again.",
  MATRIX_VERTICAL_UNSUPPORTED: "This comparison is available for solar, wind and data centre projects only.",
  CANCELLED: "Cancelled. Nothing was changed.",
};
const REASON: Record<string, string> = {
  SHOCK_NOT_APPLIED: "This project does not use this input.", BASE_VALUE_MISSING: "This input has no value.",
  REVENUE_V2_CONTRACTS_UNSUPPORTED: "The price is set in each contract, so it cannot be moved as one price.",
  CALCULATION_TIMEOUT: "The calculation took too long.",
};
const why = (reason: string) => REASON[reason.split(":")[0]] ?? (/^[A-Z0-9_]+(:|$)/.test(reason) ? "The model did not complete this case." : reason);

/** One row per case, base first: a plain grid with the loan and its treatment in the row of its own case. */
export function tornadoRows(result: TornadoResult): string[][] {
  const tail = [result.run.scenario, result.run.basis_hash];
  const head = ["Input", "Change", "Status", "Value used", ...result.metrics.flatMap((m) => [m.label, `${m.label} change (${m.unit})`]), "Senior loan", "Last repayment", ...TREATMENT_COLUMNS, "Scenario", "Saved version"];
  const base = result.base;
  return [head, ["Base", "", base.status, "", ...result.metrics.flatMap((m) => [m.available ? m.base : "Not available", ""]), base.debt.loan, base.debt.last_repayment, ...treatmentCells(base.debt), ...tail],
    ...result.drivers.flatMap((d) => d.cases.map((c) => [d.label, c.label, c.status === "OK" ? "OK" : `Failed: ${why(c.reason)}`, c.input,
      ...result.metrics.flatMap((m) => { const v = c.values[m.key]; return v.raw === null ? ["Not available", "Not available"] : [v.display, v.delta === null ? "Not available" : v.delta_display]; }),
      c.debt.loan, c.debt.last_repayment, ...treatmentCells(c.debt), ...tail]))];
}

export function TornadoPanel({ project, workbookHash }: { project: string; workbookHash: string }) {
  const [result, setResult] = useState<TornadoResult | null>(null);
  const [metric, setMetric] = useState("project_irr");
  const [busy, setBusy] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const [part, setPart] = useState<{ done: number; total: number | null } | null>(null);
  const [error, setError] = useState<{ code: string; text: string } | null>(null);
  const abort = useRef<AbortController | null>(null), sequence = useRef(0);
  const { total: unsaved } = useDirtyTotal();

  useEffect(() => () => { sequence.current += 1; abort.current?.abort(); }, [project]);
  useEffect(() => {
    if (!busy) return;
    const started = Date.now();
    setSeconds(0);
    const timer = window.setInterval(() => setSeconds(Math.round((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [busy]);

  const run = useCallback(async () => {
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    const mine = ++sequence.current;
    setBusy(true); setError(null); setPart(null);
    const answer = await runTornado(project, controller.signal, (done, total) => { if (mine === sequence.current) setPart({ done, total }); });
    if (mine !== sequence.current) return;
    setBusy(false);
    if (answer.ok) { setResult(answer); setMetric((m) => (answer.metrics.find((x) => x.key === m)?.available ? m : answer.metrics.find((x) => x.available)?.key ?? m)); }
    else setError({ code: answer.code, text: FAILURE[answer.code] ?? answer.message ?? "The calculation could not be done. Nothing was changed." });
  }, [project]);

  const old = Boolean(result && workbookHash && !workbookHash.startsWith(result.run.basis_hash));
  const chosen = result?.metrics.find((m) => m.key === metric);
  const rows = result ? tornadoRows(result) : [];
  return <section className="wsf-panel rcm-tornado" data-tornado="true" aria-labelledby="tornado-title">
    <h2 id="tornado-title">What changes the result most</h2>
    <p>Changes one input at a time, down and up, on the saved project, and runs the model for each. It can take several minutes when the loan follows from its cover. Nothing is saved.</p>
    {unsaved > 0 && <p role="status" data-tornado-unsaved="true">{unsaved === 1 ? "One change is" : `${unsaved} changes are`} not saved and not included.</p>}
    <p className="rcm-tornado-actions">
      <button type="button" className="rx-button" data-tornado-run="true" disabled={busy} onClick={() => void run()}>{result ? "Compare again" : "Compare inputs"}</button>
      {busy && <button type="button" className="rx-button rx-button-secondary" data-tornado-cancel="true" onClick={() => abort.current?.abort()}>Cancel</button>}
      {busy && <span role="status" data-tornado-progress="true">Calculating{part ? `, ${doneText(part)}` : ""}<span aria-hidden="true">, {seconds} s</span></span>}</p>
    {error && <p role={error.code === "CANCELLED" ? "status" : "alert"} className={error.code === "CANCELLED" ? undefined : "rx-status rx-status-error"} data-tornado-error={error.code}>{error.text}</p>}
    {result && chosen && <div data-tornado-result={metric} data-tornado-old={old}>
      {old && <p className="rx-banner rx-banner-stale" role="status">The saved inputs changed after this comparison. Compare again.</p>}
      <p className="rcm-tornado-actions"><label>Result <select value={metric} data-tornado-metric="true" onChange={(e) => setMetric(e.target.value)}>
        {result.metrics.map((m) => <option key={m.key} value={m.key} disabled={!m.available}>{m.label}{m.available ? "" : " (not available)"}</option>)}</select></label>
        <span data-tornado-base="true">Base: <strong>{chosen.base}</strong></span>
        <span><i className="is-low" /> input lower</span><span><i className="is-high" /> input higher</span></p>
      <ol className="rcm-bars">{chosen.order.map((key) => {
        const d = result.drivers.find((x) => x.key === key)!;
        const bar = (c: TornadoCase, side: string) => {
          const delta = c.values[metric].delta;
          if (delta === null || !chosen.largest) return null;
          const width = (Math.abs(delta) / chosen.largest) * 50;
          return <i className={side} style={{ width: `${width}%`, left: `${delta < 0 ? 50 - width : 50}%` }} />;
        };
        const words = (c: TornadoCase) => <span key={c.level} data-tornado-case={`${key}:${c.level}`} data-status={c.status}>{c.label}: <b>{c.status !== "OK" ? "n/a" : c.values[metric].delta === null ? "Not available" : c.values[metric].delta_display}</b></span>;
        const failed = d.cases.filter((c) => c.status !== "OK");
        return <li key={key} data-tornado-driver={key}><strong>{d.label}</strong>
          <span className="rcm-bar" aria-hidden="true"><span>{bar(d.cases[0], "is-low")}</span><span>{bar(d.cases[1], "is-high")}</span></span>
          <span className="rcm-bar-text">{d.cases.map(words)}{failed.length > 0 && <em>{why(failed[0].reason)}</em>}</span></li>;
      })}</ol>
      <DebtBasisNote basis={result.debt_basis} />
      <details><summary>All cases and the loan in each</summary>
        <div className="rcm-table-actions"><button type="button" className="rx-button rx-button-secondary" onClick={() => void copyTsv(rows)}>Copy table</button>
          <button type="button" className="rx-button rx-button-secondary" data-tornado-csv="true" onClick={() => downloadCsv("inputs-compared.csv", rows)}>Download CSV</button></div>
        <div className="rcm-scroll" tabIndex={0} role="region" aria-label="All cases"><table className="rcm-table" data-tornado-table="true">
          <thead><tr>{rows[0].slice(0, -4).map((h, i) => <th key={h} scope="col" className={i === 0 ? "rcm-sticky" : undefined}>{h}</th>)}</tr></thead>
          <tbody>{rows.slice(1).map((r, i) => <tr key={i}><th scope="row" className="rcm-sticky">{r[0]}</th>{r.slice(1, -4).map((v, j) => <td key={j} className={j > 2 ? "rcm-num" : undefined}>{v}</td>)}</tr>)}</tbody></table></div></details>
      <p className="rx-note" data-tornado-footer="true">{result.run.evaluations} model runs in {Math.max(1, Math.round(result.run.seconds))} s. {result.run.scenario}, saved version {result.run.basis_hash}
        {result.base.same_inputs_as_last_run ? ", the same inputs as the last run" : ""}.</p>
      {result.base.other_scenario_in_use && <p className="rx-note" data-tornado-base-only="true">These are changes to the base case, not to {result.base.other_scenario_in_use}, the scenario in use.</p>}
    </div>}
  </section>;
}
