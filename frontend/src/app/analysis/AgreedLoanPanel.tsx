import { useEffect, useRef, useState } from "react";
import { downloadAgreedLoan, fetchAgreedLoanChoices, runAgreedLoan } from "./analysisApi";
import type { AgreedLoanChoices, AgreedLoanResult } from "./types";

/** Analysis > Sensitivity: a saved Run keeps its loan while prices or costs change. Shown only when the server offers it. */
export function AgreedLoanPanel({ project }: { project: string }) {
  const [choices, setChoices] = useState<AgreedLoanChoices | null>(null);
  const [run, setRun] = useState("");
  const [driver, setDriver] = useState("");
  const [levels, setLevels] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [shown, setShown] = useState<{ asked: { project: string; run: string; driver: string; levels: string }; result: AgreedLoanResult } | null>(null);
  const [open, setOpen] = useState(0);
  const abort = useRef<AbortController | null>(null);

  useEffect(() => {
    let live = true;
    void fetchAgreedLoanChoices(project).then((offered) => {
      if (!live) return;
      if (!offered.ok) { setError(offered.message ?? "The saved Runs could not be read."); return; }
      setChoices(offered);
      setRun(offered.runs.find((r) => r.usable)?.history_id ?? "");
      setDriver(offered.drivers[0].key);
      setLevels(offered.drivers[0].default_levels.join(", "));
    });
    return () => { live = false; abort.current?.abort(); };
  }, [project]);

  /** A Run made while this page is open changes which Runs can be used. */
  async function readRuns() {
    const offered = await fetchAgreedLoanChoices(project);
    if (!offered.ok) return;
    setChoices(offered);
    setRun((old) => (offered.runs.find((r) => r.history_id === old && r.usable) ?? offered.runs.find((r) => r.usable))?.history_id ?? "");
  }

  if (!choices) return error ? <section className="rx-card"><p className="rx-status rx-status-conflict" role="alert">{error}</p></section> : null;

  async function calculate() {
    const asked = { project, run, driver, levels: levels.replace(/\s/g, "") };
    const controller = new AbortController();
    abort.current = controller;
    setBusy(true); setError(""); setShown(null);
    const answer = await runAgreedLoan(asked, controller.signal);
    if (abort.current !== controller) return;
    setBusy(false);
    if (answer.ok) { setShown({ asked, result: answer }); setOpen(answer.view.cases.length - 1); }
    else {
      void readRuns();
      setError(answer.message ?? "The analysis could not be completed. Nothing was changed.");
    }
  }

  async function download() {
    if (!shown) return;
    setBusy(true); setError("");
    const problem = await downloadAgreedLoan(shown.asked, shown.result.result_digest);
    setBusy(false);
    if (problem) setError(problem);
  }

  const view = shown?.result.view;
  return (
    <section className="rx-card rcm-analysis" data-agreed-loan-panel="true" aria-labelledby="agreed-loan-title">
      <h2 id="agreed-loan-title">Same loan, other prices or costs <span className="rcm-badge">NOT A RUN · NOT SAVED</span></h2>
      <p className="rx-note" data-agreed-loan-basis="true">
        <strong>The loan stays as agreed.</strong> It is taken from a saved Run: same amount, dates and payments. Only the price or the operating
        cost changes, so you see whether that loan can still be paid. The other analyses on this page work the loan out again for each case.
      </p>
      {choices.runs.length === 0 ? <p className="rx-empty" role="status">Run the project first. This analysis needs a saved Run.</p> : (
        <form className="rcm-controls" onSubmit={(e) => { e.preventDefault(); void calculate(); }} data-agreed-loan-form="true">
          <label className="rcm-field">Take the loan from
            <select value={run} data-agreed-loan-run="true" onFocus={() => void readRuns()} onChange={(e) => setRun(e.target.value)}>
              {choices.runs.map((r, i) => <option key={r.history_id} value={r.history_id} disabled={!r.usable}>{r.ran_at.slice(0, 16).replace("T", " ")} · {r.scenario}{i === 0 ? " · last Run" : ""}{r.usable ? "" : " · inputs not kept"}</option>)}
            </select>
          </label>
          <label className="rcm-field">What changes
            <select value={driver} data-agreed-loan-driver="true" onChange={(e) => {
              setDriver(e.target.value);
              setLevels((choices.drivers.find((d) => d.key === e.target.value)?.default_levels ?? []).join(", "));
            }}>
              {choices.drivers.map((d) => <option key={d.key} value={d.key}>{d.label}</option>)}
            </select>
          </label>
          <label className="rcm-field">Changes (%, up to {choices.limits.max_cases})
            <input value={levels} data-agreed-loan-levels="true" onChange={(e) => setLevels(e.target.value)} />
          </label>
          <button type="submit" className="rx-button rx-button-primary" disabled={busy || !run} data-agreed-loan-calculate="true">{busy ? "Calculating…" : "Calculate"}</button>
          {busy && !shown && <button type="button" className="rx-button rx-button-secondary" data-agreed-loan-cancel="true" onClick={() => abort.current?.abort()}>Cancel</button>}
        </form>
      )}
      {error && <p className="rx-status rx-status-conflict" role="alert" data-agreed-loan-error="true">{error}</p>}
      {shown && view && (
        <div data-agreed-loan-result={shown.result.result_digest}>
          <h3 className="rcm-h3">{shown.result.driver.label}, loan from the Run of {shown.result.run.ran_at.slice(0, 16).replace("T", " ")} ({shown.result.run.scenario})</h3>
          <p className="rx-note">{view.loan.map(([label, value]) => `${label}: ${value}`).join(" · ")}</p>
          <div className="rcm-table-actions">
            <button type="button" className="rx-button rx-button-secondary" disabled={busy} data-agreed-loan-excel="true" onClick={() => void download()}>Download Excel</button>
          </div>
          <div className="rcm-scroll" tabIndex={0} role="region" aria-label="Result of each case (scrolls horizontally)">
            <table className="rcm-table" data-agreed-loan-table="true">
              <thead><tr><th scope="col" className="rcm-sticky">Case</th>{view.cases.map((c) => <th scope="col" key={c.name}>{c.name}</th>)}</tr></thead>
              <tbody>
                <tr><th scope="row" className="rcm-sticky">Bank loan</th>
                  {view.cases.map((c, i) => <td key={i} data-agreed-loan-outcome={i}>
                    {c.outcome}{c.failed && <span className="rcm-delta"><strong>{c.failed}.</strong> The returns below do not mean the project works.</span>}
                    {c.message && <span className="rcm-delta">{c.message}</span>}</td>)}</tr>
                {view.rows.map((row) => (
                  <tr key={row.key} data-agreed-loan-row={row.key}><th scope="row" className="rcm-sticky">{row.label}</th>
                    {row.values.map((v, i) => <td key={i} className="rcm-num">{v}</td>)}</tr>))}
              </tbody>
            </table>
          </div>
          <label className="rcm-field">Payments by date for
            <select value={open} data-agreed-loan-case="true" onChange={(e) => setOpen(Number(e.target.value))}>
              {view.cases.map((c, i) => <option key={i} value={i}>{c.name}</option>)}
            </select>
          </label>
          <div className="rcm-scroll" tabIndex={0} role="region" aria-label="Payments by date (scrolls horizontally)">
            <table className="rcm-table" data-agreed-loan-periods="true">
              <thead><tr>{view.period_columns.map((c, i) => <th scope="col" key={c} className={i === 0 ? "rcm-sticky" : undefined}>{c}</th>)}</tr></thead>
              <tbody>{view.periods[open].map((r) => (
                <tr key={r[0]}>{r.map((v, i) => (i === 0 ? <th scope="row" className="rcm-sticky" key={i}>{v}</th> : <td key={i} className="rcm-num">{v}</td>))}</tr>))}</tbody>
            </table>
          </div>
          <p className="rx-note">Method: {shown.result.result.method} · Result <code>{shown.result.result_digest.slice(0, 12)}</code></p>
        </div>
      )}
      <details><summary>How it is calculated</summary><ul>{choices.assumptions.map((t) => <li key={t}>{t}</li>)}</ul></details>
    </section>
  );
}
