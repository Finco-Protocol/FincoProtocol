import { useEffect, useRef, useState } from "react";
import "../../styles/rcm-analysis.css";
import { FriendlyError } from "../productLanguage";
import { TIMING_FOCUS_EVENT, consumeTimingFocus } from "./timingFocus";
import type { GridSaveOutcome } from "../CanonicalInputGrid";

/** Inputs > Studios > Construction timing.  The saved inputs are the Commercial Operation Date and the construction duration; the construction START is
 *  derived by the model (COD minus the duration, month-end adjusted).  This studio shows that derived start and lets the user plan from a start date
 *  plus a duration, or a start date plus an end date.  Every date is calculated by the SERVER with the model's calendar convention — the browser does
 *  no date arithmetic — and nothing is saved until Save, which uses the existing atomic input writer. */
interface Saved { cod_date: string | null; construction_months: number | null; derived_start: string | null; duration: string | null; engine_reproducible: boolean; month_end_adjusted: boolean }
interface Plan {
  ok: boolean; message?: string; suggestions?: string[]; cod_date?: string; construction_months?: number; duration?: string; derived_start?: string;
  month_end_adjusted?: boolean; changed?: boolean; cells?: Array<{ field_id: string; value: string }>;
}
interface Span { first_day: string; last_day: string }
interface ExactDates { used: boolean; present: Span; exact: Span; present_last_construction_day: string; exact_last_construction_day: string; cell: { field_id: string; value: string } }
interface PaymentDays { available: boolean; collect: number; pay: number; max: number; field_id: string; saved: string }
interface ReturnMethod { available: boolean; used: boolean; keeps_cash: boolean; field_id: string; value: string; saved: string }
interface Payload { ok: true; payment_days?: PaymentDays; return_method?: ReturnMethod; exact_dates?: ExactDates; project: { code: string; protected_reference: boolean }; saved: Saved; limits: { min_months: number; max_months: number }; plan: Plan | null; basis: string }
type Failure = { code: string; message?: string };

async function load(project: string, query: Record<string, string>): Promise<Payload | Failure> {
  const params = new URLSearchParams({ project, ...Object.fromEntries(Object.entries(query).filter(([, v]) => v !== "")) });
  try {
    const response = await fetch(`/v2/model-react/construction-timing?${params}`, { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } });
    const body = await response.json().catch(() => null) as (Payload | (Failure & { ok: false })) | null;
    if (response.ok && body && body.ok === true) return body;
    return { code: (body as Failure | null)?.code ?? `HTTP_${response.status}`, message: (body as Failure | null)?.message };
  } catch {
    return { code: "SERVER_UNREACHABLE" };
  }
}

function DaysUntilPaid({ days, disabled, staged, onUse }: { days: PaymentDays; disabled: boolean; staged?: string; onUse: (value: string) => void }) {
  const now = staged || `${days.collect}/${days.pay}`;                 // what the next Save would keep
  const [collect, setCollect] = useState(now.split("/")[0]);
  const [pay, setPay] = useState(now.split("/")[1]);
  const good = [collect, pay].every((v) => /^\d{1,3}$/.test(v.trim()) && Number(v) <= days.max);
  const value = good ? `${Number(collect)}/${Number(pay)}` : "";
  const same = value === now;
  return <div data-payment-days={days.available ? "offered" : "closed"}>
    <h4>When money moves</h4>
    {!days.available && <p className="rx-note" role="status">These days are not available now. Set both to 0 to run this project.</p>}
    <div className="rcm-controls" role="group" aria-label="When money moves">
      <label className="rcm-field">Revenue is collected after (days)
        <input value={collect} inputMode="numeric" data-days-collect="true" aria-invalid={!good} onChange={(e) => setCollect(e.target.value)} /></label>
      <label className="rcm-field">Operating cost is paid after (days)
        <input value={pay} inputMode="numeric" data-days-pay="true" aria-invalid={!good} onChange={(e) => setPay(e.target.value)} /></label>
    </div>
    <p className="rx-note">Profit and tax stay in the period of the sale. The loan is sized on the money that has arrived. What is left is collected and paid after the last day of operation.</p>
    {!good && <p className="rx-status rx-status-error" role="status" data-days-invalid="true">Enter whole numbers of days from 0 to {days.max}.</p>}
    <div className="rcm-controls-actions"><button type="button" className="rx-button rx-button-secondary" data-days-use="true" disabled={disabled || !good || same} onClick={() => onUse(value)}>Use these days</button>
      {staged !== undefined && <span role="status" data-days-staged="true">These days are used but not saved yet.</span>}</div>
  </div>;
}

function LaterPayments({ method, disabled, staged, onUse }: { method: ReturnMethod; disabled: boolean; staged?: string; onUse: (value: string) => void }) {
  const used = staged === undefined ? method.used : staged !== "";
  return <div data-return-method={method.available ? (used ? "used" : "offered") : "closed"}>
    <h4>Later payments and the dates of the returns</h4>
    {!method.available && <p className="rx-note" role="status">This choice is not available now. Go back to the earlier method to run this project.</p>}
    <ul className="rx-note">
      {method.keeps_cash && <li>Cash is kept for tax and costs that are paid later. The owners are paid from the rest.</li>}
      <li>The project, equity and sponsor IRR use the same payment dates. Building costs count on the dates of the construction plan.</li>
      <li>The project IRR changes. {method.keeps_cash ? "The equity and sponsor IRR change when cash has to be kept." : "The equity and sponsor IRR do not change."} Earlier runs stay as they are.</li>
    </ul>
    <div className="rcm-controls-actions"><button type="button" className="rx-button rx-button-secondary" data-method-use={used ? "earlier" : "later"} disabled={disabled || (!used && !method.available)} onClick={() => onUse(used ? "" : method.value)}>{used ? "Go back to the earlier method" : "Use this method"}</button>
      {used && staged === undefined && <span role="status">This project uses it.</span>}
      {staged !== undefined && <span role="status" data-method-staged="true">Chosen but not saved yet.</span>}</div>
  </div>;
}

export function ConstructionTiming({ project, protectedReference, reloadKey, onSaveCells, onSaved, onStage, staged = false, exactStaged = false, daysStaged, methodStaged }: {
  project: string; protectedReference: boolean; reloadKey: number;
  onSaveCells?: (cells: Array<{ field_id: string; value: string }>) => Promise<GridSaveOutcome>; onSaved: () => void;
  /** New workspace: the planned dates join the other unsaved changes instead of being saved here. */
  onStage?: (cells: Array<{ field_id: string; value: string; saved?: string }>) => void;
  staged?: boolean;
  exactStaged?: boolean;
  /** The days among the unsaved changes, if any. */
  daysStaged?: string; methodStaged?: string;
}) {
  const [base, setBase] = useState<Payload | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [mode, setMode] = useState<"duration" | "end">("duration");
  const [start, setStart] = useState("");
  const [duration, setDuration] = useState("");
  const [unit, setUnit] = useState<"years" | "months">("years");
  const [end, setEnd] = useState("");
  // A plan answers exactly one set of inputs: it is stored with the inputs it was asked for and shown only while they are still the inputs on screen.
  const [planned, setPlanned] = useState<{ key: string; plan: Plan | null } | null>(null);
  const [saving, setSaving] = useState(false);
  const [outcome, setOutcome] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const seq = useRef(0);
  const startRef = useRef<HTMLInputElement | null>(null);
  const editable = Boolean(base) && !protectedReference && Boolean(onSaveCells);

  // FINCO53E-A: a delegated jump's focus intent is consumed once, only after the start input exists and the read is ready.
  useEffect(() => {
    if (!editable) return;
    const focusIfRequested = () => {
      if (startRef.current && consumeTimingFocus(project)) startRef.current.focus({ preventScroll: true });
    };
    focusIfRequested();
    window.addEventListener(TIMING_FOCUS_EVENT, focusIfRequested);
    return () => window.removeEventListener(TIMING_FOCUS_EVENT, focusIfRequested);
  }, [editable, project]);

  useEffect(() => {
    let live = true;
    void load(project, {}).then((r) => {
      if (!live) return;
      if ("saved" in r) { setBase(r); setFailure(null); if (r.saved.derived_start && r.saved.construction_months) { setStart(r.saved.derived_start); setUnit(r.saved.construction_months % 12 === 0 ? "years" : "months"); setDuration(String(r.saved.construction_months % 12 === 0 ? r.saved.construction_months / 12 : r.saved.construction_months)); } }
      else setFailure(r);
    });
    return () => { live = false; };
  }, [project, reloadKey]);

  const months = mode === "duration" && duration.trim() !== "" && /^\d+(\.\d+)?$/.test(duration.trim()) ? String(Number(duration) * (unit === "years" ? 12 : 1)) : "";
  // The saved timing is part of the key: once a Save has been read back, an answer given against the old saved state is no longer shown.
  const savedStamp = base ? [base.saved.cod_date, base.saved.construction_months, base.saved.derived_start] : null;
  const planKey = JSON.stringify([project, savedStamp, ...(mode === "duration" ? ["duration", start, months, duration.trim()] : ["end", start, end])]);
  const plan: Plan | null = planned !== null && planned.key === planKey ? planned.plan : null;
  const planPending = Boolean(base) && Boolean(start) && (mode === "duration" || Boolean(end)) && planned?.key !== planKey;

  // The plan is asked of the server whenever the inputs change; an answer for earlier inputs is never shown and never replaces a newer one.
  useEffect(() => {
    if (!base || !start) { ++seq.current; setPlanned(null); return; }
    if (mode === "duration" && !months) { ++seq.current; setPlanned({ key: planKey, plan: { ok: false, message: "Enter a positive duration that is a whole number of months (for example 15 years or 18 months)." } }); return; }
    if (mode === "end" && !end) { ++seq.current; setPlanned(null); return; }
    const mine = ++seq.current;
    const timer = window.setTimeout(() => {
      void load(project, mode === "duration" ? { start, months } : { start, end }).then((r) => {
        if (mine !== seq.current) return;
        setPlanned({ key: planKey, plan: "plan" in r ? r.plan : { ok: false, message: "The plan could not be read right now. Nothing was changed; change a value or try again." } });
      });
    }, 200);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base, project, planKey]);

  if (failure) return <FriendlyError code={failure.code} message={failure.message} />;
  if (!base) return <p className="rx-boot-loading" role="status" data-timing="loading">Loading construction timing…</p>;
  const saved = base.saved;

  async function save() {
    if (!plan?.ok || !plan.cells || !onSaveCells || saving) return;
    setSaving(true); setOutcome(null);
    const result = await onSaveCells(plan.cells);
    setSaving(false);
    if (result.kind === "saved") { setOutcome({ tone: "ok", text: "Construction timing saved. Your results are now out of date until you run the model." }); onSaved(); }
    else setOutcome({ tone: "error", text: (result as { message?: string }).message ?? "The timing was not saved. Nothing was changed." });
  }

  async function saveCells(cells: Array<{ field_id: string; value: string; saved?: string }>, done: string, failed: string) {
    if (saving) return;
    if (onStage) { onStage(cells); return; }
    if (!onSaveCells) return;
    setSaving(true); setOutcome(null);
    const result = await onSaveCells(cells.map(({ field_id, value }) => ({ field_id, value })));
    setSaving(false);
    if (result.kind === "saved") { setOutcome({ tone: "ok", text: done }); onSaved(); }
    else setOutcome({ tone: "error", text: (result as { message?: string }).message ?? failed });
  }
  async function useExact() {
    if (base?.exact_dates) await saveCells([base.exact_dates.cell], "Exact dates saved. Your results are now out of date until you run the model.", "Exact dates were not saved. Nothing was changed.");
  }

  const exact = base.exact_dates;
  const days = base.payment_days;
  const method = base.return_method;
  return (
    <section className="rx-card rcm-analysis" data-timing="ready" aria-label="Construction timing">
      <h3>Construction timing</h3>
      <p className="rx-note">{base.basis}</p>
      <dl className="rcm-facts">
        <div><dt>Commercial Operation Date (COD)</dt><dd data-timing-cod="true">{saved.cod_date ?? "Not set"}</dd></div>
        <div><dt>Construction duration</dt><dd data-timing-duration="true">{saved.duration ?? "Not set"}</dd></div>
        <div><dt>Construction start (derived)</dt><dd data-timing-derived="true">{saved.derived_start ?? "—"}</dd></div>
      </dl>
      {saved.month_end_adjusted && <p className="rx-note" data-timing-note="month-end">The start is month-end adjusted: it falls on the last day of a shorter month.</p>}
      {saved.cod_date && !saved.engine_reproducible && <p className="rx-status rx-status-conflict" role="status" data-timing-warning="true">The saved COD and duration cannot be reproduced exactly by the model (month-end). Pick a different date or duration below.</p>}
      {protectedReference || !onSaveCells ? (
        <p className="rx-empty" role="status" data-timing-readonly="true">{protectedReference ? "Templates are read-only. Start a project from this template to plan its timing." : "Timing can be planned from the project workspace."}</p>
      ) : (
        <>
          <div className="rcm-controls" role="group" aria-label="Plan the construction timing">
            <label className="rcm-field">Construction start date
              <input type="date" ref={startRef} value={start} data-timing-start="true" onChange={(e) => { setStart(e.target.value); setOutcome(null); }} />
            </label>
            <label className="rcm-field">Plan from
              <select value={mode} data-timing-mode="true" onChange={(e) => { setMode(e.target.value as "duration" | "end"); setOutcome(null); }}>
                <option value="duration">Start date + duration</option>
                <option value="end">Start date + end date (COD)</option>
              </select>
            </label>
            {mode === "duration" ? (
              <>
                <label className="rcm-field">Duration
                  <input value={duration} inputMode="decimal" data-timing-months="true" onChange={(e) => { setDuration(e.target.value); setOutcome(null); }} />
                </label>
                <label className="rcm-field">Unit
                  <select value={unit} data-timing-unit="true" onChange={(e) => setUnit(e.target.value as "years" | "months")}><option value="years">years</option><option value="months">months</option></select>
                </label>
              </>
            ) : (
              <label className="rcm-field">End date (COD)
                <input type="date" value={end} data-timing-end="true" onChange={(e) => { setEnd(e.target.value); setOutcome(null); }} />
              </label>
            )}
          </div>
          {plan && !plan.ok && (
            <p className="rx-status rx-status-error" role="status" data-timing-plan="invalid">{plan.message}
              {plan.suggestions && plan.suggestions.length > 0 && <> Nearest dates that work: {plan.suggestions.map((s) => <button key={s} type="button" className="rx-button rx-button-secondary" data-timing-suggestion={s} onClick={() => { setMode("end"); setEnd(s); }}>Use {s}</button>)}</>}
            </p>
          )}
          {planPending && <p className="rx-note" role="status" data-timing-plan="pending">Planning with the server…</p>}
          {plan?.ok && (
            <p className="rx-note" role="status" data-timing-plan="valid">
              COD {plan.cod_date} · {plan.duration} · construction starts {plan.derived_start}{plan.month_end_adjusted ? " (month-end adjusted)" : ""}.{plan.changed ? "" : " This is already saved."}
            </p>
          )}
          <div className="rcm-controls-actions">
            {onStage ? <button type="button" className="rx-button" data-timing-use="true" disabled={!plan?.ok || !plan.changed || !plan.cells}
              onClick={() => { if (plan?.cells) onStage(plan.cells); }}>Use these dates</button>
            : <button type="button" className="rx-button" data-timing-save="true" disabled={!plan?.ok || !plan.changed || saving} aria-busy={saving} onClick={() => void save()}>{saving ? "Saving…" : "Save timing"}</button>}
            {onStage && staged && <span role="status" data-timing-staged="true">These dates are used but not saved yet.</span>}
          </div>
          {exact && <div data-exact-dates={exact.used ? "used" : "offered"}>
            <h4>First and last day of operation</h4>
            {exact.used ? <p className="rx-note">This project uses exact dates: it operates from {exact.exact.first_day} to {exact.exact.last_day}.</p> : <>
              <div className="wsf-scroll" tabIndex={0} role="region" aria-label="Operating dates before and after"><table className="wsf-table"><thead><tr><th scope="col">Saved dates</th><th scope="col">Interest during construction until</th><th scope="col">First day of operation</th><th scope="col">Last day of operation</th></tr></thead><tbody>
                <tr data-exact-row="present"><th scope="row">Now</th><td>{exact.present_last_construction_day}</td><td>{exact.present.first_day}</td><td>{exact.present.last_day}</td></tr>
                <tr data-exact-row="exact"><th scope="row">With exact dates</th><td>{exact.exact_last_construction_day}</td><td>{exact.exact.first_day}</td><td>{exact.exact.last_day}</td></tr></tbody></table></div>
              <p className="rx-note">Exact dates can change income, costs and the loan. Earlier runs stay as they are.</p>
              <div className="rcm-controls-actions"><button type="button" className="rx-button rx-button-secondary" data-exact-use="true" disabled={saving || exactStaged} onClick={() => void useExact()}>Use exact dates</button>
                {exactStaged && <span role="status" data-exact-staged="true">Exact dates are used but not saved yet.</span>}</div></>}
          </div>}
          {days && <DaysUntilPaid key={daysStaged ?? `${days.collect}/${days.pay}`} days={days} disabled={saving} staged={daysStaged} onUse={(value) => void saveCells([{ field_id: days.field_id, value, saved: days.saved || "0/0" }],
            "Days saved. Your results are now out of date until you run the model.", "The days were not saved. Nothing was changed.")} />}
          {method && <LaterPayments method={method} disabled={saving} staged={methodStaged} onUse={(value) => void saveCells([{ field_id: method.field_id, value, saved: method.saved }],
            "Saved. Your results are now out of date until you run the model.", "The choice was not saved. Nothing was changed.")} />}
          {outcome && <p className={`rx-status ${outcome.tone === "ok" ? "rx-status-saved" : "rx-status-error"}`} role="status" data-timing-outcome={outcome.tone}>{outcome.text}</p>}
        </>
      )}
    </section>
  );
}
