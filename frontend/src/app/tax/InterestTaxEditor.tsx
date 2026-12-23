import { sendSave } from "../frame/oneSave";
import { Say } from "../frame/SayText";
import { useCallback, useEffect, useRef, useState } from "react";
import { RunIdentityLabel } from "../runIdentity";
import {
  useDirtyTotal, useRegisterDiscard, useReportDirty, useReportPending, useSingleFlight, useUnresolvedLock,
} from "../workflow/workflowShared";
import { useFramed } from "../frame/layout";
import { ProfitToTax, TaxRates, type TaxRateRow, type UsedRates } from "../frame/TaxPage";
import { PlainText } from "../frame/PlainText";
import type { StepResult } from "../frame/saveInOrder";
import { isOwnSave, rememberOwnSave, useSeparateWriter, WRITER_ORDER } from "../frame/writers";

const endpoint = "/v2/model-react/tax/interest";
const modes = {
  fully_deductible: "Fully deductible",
  fully_non_deductible: "Non-deductible",
  custom_deductible_percentage: "Custom deductible share",
  subject_to_limitations: "Subject to annual limitation",
};
type Mode = keyof typeof modes;
type Config = {
  schema_version: string;
  shl_deductibility: Mode;
  custom_deductible_pct: number | null;
  atad_enabled: boolean;
  atad_ebitda_pct: number | null;
  atad_annual_threshold_keur: number | null;
};
type Draft = { mode: Mode; custom: string; enabled: boolean; ebitda: string; threshold: string };
type Row = Record<string, number | string | null>;
type Evidence = {
  interest: {
    status: string;
    shl_deductibility: Mode;
    shl_deductible_fraction: number | null;
    atad_enabled: boolean;
    interest_limit_basis: string;
    atad_ebitda_fraction: number | null;
    atad_annual_threshold_keur: number | null;
    tax_years?: Row[];
  };
  vat: {
    status: string;
    total_capitalized_vat_financing_cost_keur: number | null;
    vat_idc_keur: number | null;
    vat_commitment_fee_keur: number | null;
    effective_commitment_keur: number | null;
    peak_modeled_requirement_keur: number | null;
    periods?: Row[];
  };
  legal_reserve: {
    status: string;
    share_capital_cap_fraction: number | null;
    operating_periods?: Row[];
  };
};
type Payload = {
  ok: true;
  project: string;
  scenario_id: string | null;
  scenario_name: string | null;
  scenario_edit: boolean;
  scenario_override: boolean;
  editable: boolean;
  configured: boolean;
  lock_reason: string | null;
  effective: Config;
  rates?: UsedRates;
  save: { csrf_token: string; workbook_version: string; content_hash: string; base_token: string };
  run: (EvidenceResponse & { stale: boolean }) | null;
};

type EvidenceResponse = { snapshot_id: string; scenario_name: string | null; evidence: Evidence | null };

function EvidenceRunIdentity({ run }: { run: EvidenceResponse }) {
  return <p className="rx-note"><RunIdentityLabel snapshotId={run.snapshot_id} />
    {run.scenario_name && <> · {run.scenario_name}</>}
  </p>;
}

function draftFrom(config: Config): Draft {
  return {
    mode: config.shl_deductibility, enabled: config.atad_enabled,
    custom: String(config.custom_deductible_pct ?? ""),
    ebitda: String(config.atad_ebitda_pct ?? ""),
    threshold: String(config.atad_annual_threshold_keur ?? ""),
  };
}

/** Same terms, numbers compared as numbers ("30" equals "30.0"); terms that are switched off do not count. */
function sameDraft(a: Draft, b: Draft): boolean {
  const same = (x: string, y: string) => x.trim() === y.trim() || (x.trim() !== "" && y.trim() !== "" && Number(x) === Number(y));
  return a.mode === b.mode && a.enabled === b.enabled && (a.mode !== "custom_deductible_percentage" || same(a.custom, b.custom))
    && (!a.enabled || (same(a.ebitda, b.ebitda) && same(a.threshold, b.threshold)));
}

/** The saved terms in one line, for a choice between two versions. */
const shownTerms = (d: Draft) => [modes[d.mode] ?? d.mode, d.mode === "custom_deductible_percentage" ? `${d.custom} %` : "",
  d.enabled ? `annual interest limit ${d.ebitda} % of EBITDA or ${d.threshold} kEUR` : "no annual interest limit"].filter(Boolean).join(", ");

function requiredNumber(raw: string, label: string) {
  const num = Number(raw);
  if (!raw.trim() || !Number.isFinite(num) || num < 0) throw new Error(`${label} is required. Enter zero explicitly.`);
  return num;
}

function display(value: number | string | null | undefined) {
  if (value == null) return "Unavailable";
  return typeof value === "number"
    ? value.toLocaleString("en-GB", { maximumFractionDigits: 3 })
    : value;
}

function percentage(value: number | null | undefined) {
  return value == null ? "Unavailable" : `${display(value * 100)}%`;
}

function EvidenceTable({ label, columns, rows }: { label: string; columns: [string, string][]; rows: Row[] }) {
  return <div style={{ overflowX: "auto" }} tabIndex={0} role="region" aria-label={label}>
    <table className="rx-table">
      <thead><tr>{columns.map(([key, title]) => <th scope="col" key={key}>{title}</th>)}</tr></thead>
      <tbody>{rows.map((row, i) => <tr key={i}>
        {columns.map(([key]) => <td key={key}>{key === "tax_year" ? row[key] : display(row[key])}</td>)}
      </tr>)}</tbody>
    </table>
  </div>;
}

export function FinancingTaxEvidence({ evidence }: { evidence: Evidence | null }) {
  if (!evidence) return <p>Financing tax, VAT and legal reserve evidence is unavailable for this Run.</p>;
  const { interest, vat, legal_reserve: reserve } = evidence;
  return <>
    {interest.status === "CALCULATED" && <>
      <dl className="rcm-facts">
        <div><dt>SHL tax deduction in this Run</dt><dd>{modes[interest.shl_deductibility]}</dd></div>
        {interest.shl_deductible_fraction !== null && <div><dt>Deductible share</dt><dd>{percentage(interest.shl_deductible_fraction)}</dd></div>}
        <div><dt>Annual limit in this Run</dt><dd>{interest.atad_enabled ? `Higher of ${percentage(interest.atad_ebitda_fraction)} of tax EBITDA or ${display(interest.atad_annual_threshold_keur)} kEUR` : interest.interest_limit_basis === "TYPED_SOURCE_POLICY" ? "Project source-model limitation" : "Annual limit disabled"}</dd></div>
      </dl>
      {Boolean(interest.tax_years?.length) && <details>
        <summary>Annual interest deduction and tax (kEUR)</summary>
        <EvidenceTable label="Annual interest deduction and tax" rows={interest.tax_years ?? []} columns={[
          ["tax_year", "Tax year"], ["eligible_aggregate_interest_keur", "Eligible interest"],
          ["deduction_capacity_keur", "Capacity"], ["allowed_aggregate_interest_keur", "Allowed"],
          ["disallowed_aggregate_interest_keur", "Disallowed"], ["loss_closing_keur", "Closing losses"],
          ["taxable_profit_after_losses_keur", "Taxable profit"], ["cit_accrued_keur", "CIT accrued"],
        ]} />
      </details>}
    </>}
    <details>
      <summary>VAT facility</summary>
      <p className="rx-note">Capitalized facility financing costs flow to C.17. Posted VAT recovery and settlement are unavailable.</p>
      <dl className="rcm-facts">
        <div><dt>Capitalized VAT financing costs (kEUR)</dt><dd>{display(vat.total_capitalized_vat_financing_cost_keur)}</dd></div>
        <div><dt>Facility interest (kEUR)</dt><dd>{display(vat.vat_idc_keur)}</dd></div>
        <div><dt>Commitment fee (kEUR)</dt><dd>{display(vat.vat_commitment_fee_keur)}</dd></div>
        {vat.status === "MODELED_FINANCING" && <>
          <div><dt>Effective bridge commitment (kEUR)</dt><dd>{display(vat.effective_commitment_keur)}</dd></div>
          <div><dt>Peak modeled requirement (kEUR)</dt><dd>{display(vat.peak_modeled_requirement_keur)}</dd></div>
        </>}
      </dl>
      {Boolean(vat.periods?.length) && <EvidenceTable label="Modeled VAT bridge requirement" rows={vat.periods ?? []} columns={[
        ["period_end", "Period end"], ["modeled_vat_payable_keur", "Modeled VAT payable"],
        ["modeled_requirement_keur", "Modeled closing requirement"], ["modeled_undrawn_keur", "Modeled undrawn"],
      ]} />}
    </details>
    <details>
      <summary>Legal reserve and distributions</summary>
      {reserve.status === "CALCULATED"
        ? <p className="rx-note">The equity reserve is capped at {percentage(reserve.share_capital_cap_fraction)} of share capital.</p>
        : <p className="rx-note">{reserve.status === "STATEMENT_RESERVE_UNAVAILABLE"
          ? "The legal reserve balance is unavailable for this Run."
          : "No legal reserve statement policy is active in this Run."}</p>}
      {Boolean(reserve.operating_periods?.length) && <EvidenceTable label="Legal reserve and distributions" rows={reserve.operating_periods ?? []} columns={[
        ["period_end", "Period end"], ["opening_reserve_keur", "Opening reserve"],
        ["appropriation_keur", "Appropriation"], ["closing_reserve_keur", "Closing reserve"],
        ["closing_retained_earnings_keur", "Retained earnings"], ["distributable_keur", "Distributable"],
        ["gross_dividends_paid_keur", "Gross dividends"],
      ]} />}
    </details>
  </>;
}

export function HistoricalFinancingTax({ project, run }: { project: string; run: string }) {
  const [savedRun, setSavedRun] = useState<EvidenceResponse | null | undefined>(undefined);
  useEffect(() => {
    const controller = new AbortController();
    fetch(`${endpoint}/runs?project=${encodeURIComponent(project)}&run=${encodeURIComponent(run)}`, { signal: controller.signal })
      .then(async (response) => response.ok ? await response.json() as EvidenceResponse : null)
      .then((value) => { if (!controller.signal.aborted) setSavedRun(value); })
      .catch(() => { if (!controller.signal.aborted) setSavedRun(null); });
    return () => controller.abort();
  }, [project, run]);
  return <details className="rx-card" open>
    <summary>Interest tax, VAT and legal reserve</summary>
    {savedRun === undefined ? <p role="status"><Say>Reading committed Run evidence…</Say></p> : <>
      {savedRun && <EvidenceRunIdentity run={savedRun} />}
      <FinancingTaxEvidence evidence={savedRun?.evidence ?? null} />
    </>}
  </details>;
}

export function InterestTaxEditor({ project, scenarioId, reloadKey, onSaved, rateRows = [] }: {
  /** New workspace: the profit tax rate and the years of losses, edited through the shared pending changes. */
  rateRows?: TaxRateRow[];
  project: string; scenarioId: string | null; reloadKey: number; onSaved: () => void;
}) {
  const editorKey = `sheet-tax-interest:${project}:${scenarioId ?? ""}`;
  const [payload, setPayload] = useState<Payload | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const framed = useFramed();
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null);
  const [locked, setLocked] = useUnresolvedLock(editorKey);
  const readTicket = useRef(0);
  const mutationInFlight = useRef(false);
  const active = useRef(true);
  const { register } = useDirtyTotal();
  const registerDiscard = useRegisterDiscard();
  const singleFlight = useSingleFlight();
  const dirty = Boolean(payload && draft && JSON.stringify(draft) !== JSON.stringify(draftFrom(payload.effective)));
  useReportDirty(editorKey, dirty ? 1 : 0);
  useReportPending(editorKey, saving || locked);

  const read = useCallback(async (signal?: AbortSignal): Promise<Payload> => {
    const response = await fetch(`${endpoint}?project=${encodeURIComponent(project)}`, { signal, cache: "no-store" });
    if (!response.ok) throw new Error("Interest tax assumptions could not be loaded.");
    const next = await response.json() as Payload;
    if (next.project !== project || next.scenario_id !== scenarioId) throw new Error("Scenario changed. Reload the workspace.");
    return next;
  }, [project, scenarioId]);

  function accept(next: Payload) {
    ++readTicket.current;
    register(editorKey, 0);
    setDraft(draftFrom(next.effective));
    setPayload(next);
  }

  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    const ticket = ++readTicket.current;
    read(controller.signal).then((next) => {
      if (controller.signal.aborted || ticket !== readTicket.current || mutationInFlight.current) return;
      if (dirty || locked) {
        // A save made on this page moved the version but not these assumptions: the draft continues on the new version.
        setPayload((previous) => !previous ? previous
          : !locked && isOwnSave(next.save.content_hash) && JSON.stringify(next.effective) === JSON.stringify(previous.effective) ? next
            : { ...previous, run: next.run });
      } else {
        setPayload(next);
        setDraft(draftFrom(next.effective));
      }
    }).catch((error: Error) => {
      if (!controller.signal.aborted && ticket === readTicket.current && !mutationInFlight.current) {
        setNotice({ text: error.message, error: true });
      }
    });
    return () => controller.abort();
  }, [read, reloadKey, dirty, locked]);

  useEffect(() => registerDiscard((keys) => {
    if (!payload || !keys.includes(editorKey)) return;
    setDraft(draftFrom(payload.effective));
  }), [registerDiscard, payload, editorKey]);

  async function reconcile() {
    await singleFlight(async () => {
      mutationInFlight.current = true;
      setSaving(true);
      try {
        const current = await read();
        if (!active.current) return;
        accept(current);
        setLocked(false);
        setNotice({ text: "Saved assumptions reloaded. Review them before continuing.", error: false });
        onSaved();
      } catch {
        setNotice({ text: "Could not read the saved assumptions. Reload to reconcile before running.", error: true });
      } finally {
        mutationInFlight.current = false;
        setSaving(false);
      }
    });
  }

  /** The project was saved by someone else. The draft goes on when these terms did not change; otherwise the user decides. */
  async function continueDraft(): Promise<StepResult> {
    let current: Payload;
    try { current = await read(); } catch {
      setLocked(true);
      const message = "The project changed and the saved tax terms could not be read. Your terms are kept.";
      setNotice({ text: message, error: true });
      return { kind: "refused", message };
    }
    const same = Boolean(payload) && JSON.stringify(current.effective) === JSON.stringify(payload?.effective);
    if (same) setPayload(current); else setLocked(true);
    if (!same) theirs.current = shownTerms(draftFrom(current.effective));
    const message = same ? "The project was changed by someone else. Your tax terms are kept. Save again."
      : `Someone else changed the interest tax terms. Saved now: ${theirs.current}. Yours are kept. Choose on the Tax page which ones to use.`;
    setNotice({ text: message, error: true });
    return { kind: "refused", message };
  }

  const theirs = useRef("");
  async function keepMine() {
    await singleFlight(async () => {
      try {
        const current = await read();
        if (!active.current) return;
        setPayload(current);
        setLocked(false);
        setNotice({ text: "Your terms are kept and not saved yet.", error: false });
      } catch { setNotice({ text: "The saved tax terms could not be read. Try again.", error: true }); }
    });
  }

  async function submit(action: "save" | "clear" | "inherit"): Promise<StepResult> {
    if (!payload?.editable || !draft || locked || saving) return { kind: "refused", message: "The interest tax terms cannot be saved now." };
    let config: Config | null = null;
    if (action === "save") {
      try {
        config = {
          schema_version: payload.effective.schema_version,
          shl_deductibility: draft.mode,
          custom_deductible_pct: draft.mode === "custom_deductible_percentage" ? requiredNumber(draft.custom, "Deductible share (%)") : null,
          atad_enabled: draft.enabled,
          atad_ebitda_pct: draft.enabled ? requiredNumber(draft.ebitda, "Annual EBITDA share (%)") : null,
          atad_annual_threshold_keur: draft.enabled ? requiredNumber(draft.threshold, "Annual threshold (kEUR)") : null,
        };
      } catch (error) {
        setNotice({ text: (error as Error).message, error: true });
        return { kind: "refused", message: (error as Error).message };
      }
    }
    return await singleFlight(async (): Promise<StepResult> => {
      mutationInFlight.current = true;
      setSaving(true);
      setNotice(null);
      try {
        const response = await sendSave({
          key: editorKey, hash: payload.save.content_hash, url: endpoint,
          fields: { workspace_document: { key: "interest_tax", value: JSON.stringify({ action, config }), base_token: payload.save.base_token } },
          init: { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...payload.save, project, scenario_id: scenarioId, config, action }) },
        });
        if (response.status >= 500) throw new Error("Unknown save outcome");
        const result = await response.json();
        if (!response.ok) {
          if (response.status === 409 && framed) return await continueDraft();
          if (response.status === 409) setLocked(true);
          const message = typeof result.detail === "string" ? result.detail : "The assumptions could not be saved.";
          setNotice({ text: message, error: true });
          return { kind: "refused", message };
        }
        const current = await read();
        if (!active.current || current.save.content_hash !== result.content_hash) throw new Error("Saved state changed");
        accept(current);
        rememberOwnSave(current.save.content_hash);
        setNotice(framed ? null : { text: "Interest tax assumptions saved. Run the model to update results.", error: false });
        onSaved();
        return { kind: "saved", hash: current.save.content_hash };
      } catch {
        setLocked(true);
        setNotice({ text: "The save outcome needs review. Read back the saved assumptions before continuing.", error: true });
        try {
          const current = await read();
          if (active.current) setPayload(current);
        } catch { /* The lock stays in place until an authoritative read succeeds. */ }
        return { kind: "unknown", message: "We could not confirm the interest tax terms." };
      } finally {
        mutationInFlight.current = false;
        setSaving(false);
      }
    }) ?? { kind: "refused", message: "A save of the interest tax terms is already in progress." };
  }

  const submitted = useRef<string | null>(null);
  /** The saved terms the request was based on. */
  const submittedFrom = useRef<string | null>(null);
  useSeparateWriter(framed ? {
    key: editorKey, label: "Tax", order: WRITER_ORDER.interestTax, dirty, hash: payload?.save.content_hash ?? null,
    save: () => { submitted.current = JSON.stringify(draft); submittedFrom.current = JSON.stringify(payload?.effective); return submit("save"); },
    check: async () => {
      let current: Payload;
      try { current = await read(); } catch { return { kind: "unknown", message: "The saved tax terms could not be read." }; }
      setLocked(false);
      if (submitted.current !== null && sameDraft(draftFrom(current.effective), JSON.parse(submitted.current) as Draft)) {
        accept(current); rememberOwnSave(current.save.content_hash); setNotice(null); onSaved();
        return { kind: "saved", hash: current.save.content_hash };
      }
      if (submittedFrom.current !== null && submittedFrom.current !== JSON.stringify(current.effective)) {
        theirs.current = shownTerms(draftFrom(current.effective));
        setLocked(true);
        const message = `Someone else changed the interest tax terms. Saved now: ${theirs.current}. Choose on the Tax page which ones to use.`;
        setNotice({ text: message, error: true });
        return { kind: "not_saved", message };
      }
      setPayload(current); setNotice(null);
      return { kind: "not_saved" };
    },
  } : null);

  if (framed) {
    const off = !payload?.editable || saving || locked;
    const share = "How much of the shareholder loan interest lowers the tax?";
    return <div id="wf-inputs-interest-tax" tabIndex={-1} data-interest-tax-editor="true">
      <section className="wsf-panel" aria-label="What the next run uses">
        <h2>What the next run uses</h2>
        {payload?.scenario_edit && <p>Tax of scenario <strong>{payload.scenario_name}</strong>{payload.scenario_override ? "" : ". The interest rules are the same as base until you change them"}.</p>}
        {notice && <p className={notice.error ? "wsf-alert" : "wsf-ok"} role={notice.error ? "alert" : "status"}><PlainText message={notice.text} /></p>}
        {locked && <p className="wsf-actions"><button type="button" className="fm-btn" disabled={saving} onClick={() => void reconcile()}>Use the saved terms</button>
          <button type="button" className="fm-btn" disabled={saving} data-tax-keep="true" onClick={() => void keepMine()}>Keep my terms</button></p>}
        <div className="wsf-fields"><TaxRates rows={rateRows} used={payload?.rates} disabled={!payload || (!payload.editable && !payload.lock_reason)} /></div>
        {payload && draft ? <>
          {payload.lock_reason && <p role="note"><PlainText message={payload.lock_reason} /></p>}
          <div className="wsf-fields">
            <label className="wsf-field"><span>{share}</span><select value={draft.mode} disabled={off} data-tax-interest="mode" onChange={(e) => setDraft({ ...draft, mode: e.target.value as Mode })}>
              <option value="fully_deductible">All of it</option><option value="fully_non_deductible">None of it</option>
              <option value="custom_deductible_percentage">A share of it</option><option value="subject_to_limitations">What the yearly limit allows</option></select></label>
            {draft.mode === "custom_deductible_percentage" && <label className="wsf-field"><span>That share <small>%</small></span>
              <input type="text" inputMode="decimal" disabled={off} value={draft.custom} data-tax-interest="share" onChange={(e) => setDraft({ ...draft, custom: e.target.value })} /></label>}
          </div>
          <label className="wsf-tick"><input type="checkbox" checked={draft.enabled} disabled={off} data-tax-interest="limit" onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} /> Limit the interest that lowers the tax each year</label>
          {draft.enabled && <><div className="wsf-fields">
            <label className="wsf-field"><span>Share of income less running costs <small>%</small></span><input type="text" inputMode="decimal" disabled={off} value={draft.ebitda} data-tax-interest="ebitda" onChange={(e) => setDraft({ ...draft, ebitda: e.target.value })} /></label>
            <label className="wsf-field"><span>Always allowed each year <small>k€</small></span><input type="text" inputMode="decimal" disabled={off} value={draft.threshold} data-tax-interest="threshold" onChange={(e) => setDraft({ ...draft, threshold: e.target.value })} /></label>
          </div><p>The higher of the two amounts applies. Interest above it does not move to later years.</p></>}
          {payload.editable && <div className="wsf-actions">
            {payload.configured && !payload.scenario_edit && <button type="button" className="fm-btn" disabled={off} onClick={() => void submit("clear")}>Use the template&apos;s interest rules</button>}
            {payload.scenario_override && <button type="button" className="fm-btn" disabled={off} onClick={() => void submit("inherit")}>Same as base</button>}
          </div>}
        </> : !notice && <p role="status">Loading the tax terms.</p>}
        <p data-tax-country="none">Rules of a country are not built in. A tax adviser has to confirm the rate and the limits.</p>
      </section>
      {payload && <ProfitToTax years={payload.run ? payload.run.evidence?.interest.tax_years ?? [] : undefined} stale={Boolean(payload.run?.stale)} />}
      {payload?.run && <details className="wsf-panel"><summary>More from the last run: value added tax and legal reserve</summary><FinancingTaxEvidence evidence={payload.run.evidence} /></details>}
    </div>;
  }

  return <section id="wf-inputs-interest-tax" tabIndex={-1} className="rx-card"
    aria-label="Interest tax assumptions" data-interest-tax-editor="true">
    <h2>Interest deductibility</h2>
    <p className="rx-note">Thin capitalization is unavailable. These settings affect tax deductions. The SHL agreement controls contractual interest. A deductible share is not a reduction in cash owed to the sponsor. Tax expense and tax cash paid are distinct; inspect the committed Run for the cash effect.</p>
    {notice && <p role={notice.error ? "alert" : "status"}>{notice.text}</p>}
    {locked && <button type="button" className="rx-button" disabled={saving} onClick={() => void reconcile()}>{framed ? "Use the saved terms" : "Read saved assumptions"}</button>}
    {locked && framed && <button type="button" className="rx-button" disabled={saving} data-tax-keep="true" onClick={() => void keepMine()}>Keep my terms</button>}
    {payload && draft && <>
      <p className="rx-note">{payload.scenario_name || "Base Case"} · {payload.scenario_override ? "Scenario override" :
        payload.scenario_edit && payload.configured ? "Inherited from Base Case" : payload.configured ? "Saved assumptions" : "Model settings"}</p>
      {payload.lock_reason && <p>{payload.lock_reason}</p>}
      <form onSubmit={(event) => { event.preventDefault(); if (!framed) void submit("save"); }}>
        <fieldset disabled={!payload.editable || saving || locked} className="rcm-fieldset">
          <legend>Working assumptions</legend>
          <div className="rcm-grid3">
            <label className="rcm-field">SHL tax deduction
              <select value={draft.mode} onChange={(event) => setDraft({ ...draft, mode: event.target.value as Mode })}>
                {Object.entries(modes).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
              </select>
            </label>
            {draft.mode === "custom_deductible_percentage" && <label className="rcm-field">Deductible share (%)
              <input type="number" step="any" min="0" max="100" required value={draft.custom} onChange={(e) => setDraft({ ...draft, custom: e.target.value })} />
            </label>}
            <label><input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} /> Annual interest limit (ATAD-style)</label>
            {draft.enabled && <>
              <label className="rcm-field">Annual EBITDA share (%)<input type="number" step="any" min="0" max="100" required value={draft.ebitda} onChange={(e) => setDraft({ ...draft, ebitda: e.target.value })} /></label>
              <label className="rcm-field">Annual threshold (kEUR)<input type="number" step="any" min="0" max="1000000000" required value={draft.threshold} onChange={(e) => setDraft({ ...draft, threshold: e.target.value })} /></label>
            </>}
          </div>
          {draft.enabled && <p className="rx-note">The annual capacity is the higher of the EBITDA-based amount and the annual threshold. Disallowed interest does not carry forward.</p>}
          {payload.editable && <div className="rcm-actions-row">
            {!framed && <button type="submit" className="rx-button" disabled={!dirty}>Save interest tax</button>}
            {payload.configured && !payload.scenario_edit && <button type="button" className="rx-button rx-button-secondary" onClick={() => void submit("clear")}>Reset to model settings</button>}
            {payload.scenario_override && <button type="button" className="rx-button rx-button-secondary" onClick={() => void submit("inherit")}>Inherit Base Case</button>}
          </div>}
        </fieldset>
      </form>
      {payload.run && <details>
        <summary>{payload.run.stale ? "Last Run · saved assumptions changed" : "Last Run · interest tax, VAT and reserve"}</summary>
        <EvidenceRunIdentity run={payload.run} />
        <FinancingTaxEvidence evidence={payload.run.evidence} />
      </details>}
    </>}
    {!payload && !notice && <p role="status">Loading interest tax assumptions…</p>}
  </section>;
}
