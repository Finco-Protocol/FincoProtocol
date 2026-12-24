import { Say } from "../frame/SayText";
import { SaveWord } from "../frame/Words";
import { useEffect, useMemo, useRef, useState, type ClipboardEvent, type KeyboardEvent } from "react";
import "../../styles/rcm-financing.css";
import { useOptionalChanges } from "../editing/ChangesProvider";
import { editId } from "../editing/pendingEdits";
import {
  advisoryProblems, configText, draftFromView, isReleasedReserveMode, RELEASED_RESERVE_MODES, RESERVE_MODE_LABEL, serializeBankability, type BankabilityDraft, type RatesMode, type ReserveMode, type TargetsMode,
} from "./serializeBankability";
import type { BankabilityView } from "./types";

const FIELD = "debt.bankability.configuration";
const EDIT_ID = editId("financing", FIELD);
const KEY_LABEL: Record<string, string> = {
  sizing_mode: "sizing method", lender_case: "lender case", day_count: "day count", targets: "DSCR targets", target_scalar: "DSCR target",
  repayment: "repayment plan", bank_prices: "bank prices", cover_by_income: "covers by income", rates_pct: "period all-in rates", fees: "construction fees", reserve: "reserve policy",
};

/** What changed, in words (the review shows this instead of the JSON document; the document itself is what is sent). */
export function bankabilityChangeSummary(savedText: string, draftText: string): string {
  if (draftText === "") return "Reset: remove the whole configuration";
  let saved: Record<string, unknown> = {}, next: Record<string, unknown> = {};
  try { saved = savedText ? JSON.parse(savedText) : {}; next = JSON.parse(draftText); } catch { return "Configuration changed"; }
  const keys = Array.from(new Set([...Object.keys(saved), ...Object.keys(next)])).filter((k) => k !== "version"
    && JSON.stringify(saved[k]) !== JSON.stringify(next[k]));
  return keys.length ? `Changed: ${Array.from(new Set(keys.map((k) => KEY_LABEL[k] ?? k))).join(", ")}` : "Configuration changed";
}

/** Market prices of the lender by year, beside the project's own; a column can be pasted from a spreadsheet. */
function BankPrices({ offered, draft, disabled, set }: {
  offered: NonNullable<BankabilityView["bank_prices"]>; draft: BankabilityDraft; disabled: boolean; set: (change: Partial<BankabilityDraft>) => void;
}) {
  const [percent, setPercent] = useState("90");
  const expected = new Map(offered.expected);
  const share = Number(percent);
  const usable = percent.trim() !== "" && Number.isFinite(share) && share >= 0;
  function paste(event: ClipboardEvent<HTMLInputElement>, row: number) {
    const text = event.clipboardData.getData("text");
    if (!/[\t\n]/.test(text)) return;
    event.preventDefault();
    const next = [...draft.bankPrice];
    text.replace(/\r/g, "").split("\n").filter((line) => line.trim() !== "").forEach((line, n) => {
      if (row + n < next.length) next[row + n] = (line.split("\t").pop() ?? "").trim();
    });
    set({ bankPrice: next });
  }
  if (offered.several_contracts && !draft.bankPrices) {
    return <p className="rx-note" data-bank-prices="several">With several sales contracts the bank uses the prices of the contracts and of the market entered there. Prices of its own are possible with one contract and the market.</p>;
  }
  return <>
    <label className="rcm-field">Market prices for the loan
      <select data-bank="bank_prices" value={draft.bankPrices ? "own" : ""} onChange={(e) => set({ bankPrices: e.target.value === "own" })}>
        <option value="">Same as the project</option>
        <option value="own" disabled={!offered.available}>The bank&apos;s own prices</option>
      </select></label>
    {draft.bankPrices && <>
      <p className="rx-note">These prices set the size of the loan and its payments. Cash and returns are shown with the project&apos;s own prices, on that same loan.</p>
      <div className="rcm-grid-actions">
        <label className="rcm-field">Share of the project&apos;s price (%)
          <input data-bank="bank_price_share" inputMode="decimal" value={percent} onChange={(e) => setPercent(e.target.value)} /></label>
        <button type="button" className="rx-button rx-button-secondary" data-bank-fill="prices" disabled={disabled || !usable || !expected.size}
          onClick={() => set({ bankPrice: draft.bankPrice.map((old, i) => {
            const price = expected.get(draft.bankPriceStart + i);
            return price === undefined ? old : String(Number((price * share / 100).toFixed(4)));
          }) })}>Fill from the project&apos;s prices</button>
      </div>
      <div className="rcm-scroll" tabIndex={0} role="region" aria-label="Bank prices by year (scrolls)">
        <table className="rcm-table" data-bank-prices="table">
          <thead><tr><th scope="col" className="rcm-sticky">Year</th><th scope="col">Project (EUR/MWh)</th><th scope="col">Bank (EUR/MWh)</th></tr></thead>
          <tbody>{draft.bankPrice.map((value, i) => {
            const year = draft.bankPriceStart + i, own = expected.get(year);
            return <tr key={year}><th scope="row" className="rcm-sticky">{year}</th><td>{own === undefined ? "—" : own.toFixed(2)}</td>
              <td><input aria-label={`Bank price ${year}`} data-bank-price={year} inputMode="decimal" value={value} disabled={disabled}
                onChange={(e) => set({ bankPrice: draft.bankPrice.map((old, n) => (n === i ? e.target.value : old)) })} onPaste={(e) => paste(e, i)} /></td></tr>;
          })}</tbody>
        </table>
      </div>
    </>}
  </>;
}

/** Typed editor for the canonical bankability configuration (sizing, lender case, rates, DSCR targets, fees, reserve).
 *  It serialises the form exactly like the Legacy editor. B1: it no longer saves on its own — the serialised document is staged as ONE
 *  Financing edit in the shell's pending-change store and is written by the single Save (same cell batch, same server validators,
 *  composite-hash CAS, CSRF). The server stays the only validator. */
export function BankabilityEditor({ project, view, editable, rawBaseline }: {
  project: string; view: BankabilityView; editable: boolean;
  /** The stored field text the document is staged against (the store compares baselines with exactly this text on reload). */
  rawBaseline: string;
}) {
  const store = useOptionalChanges();
  const staged = store?.get("financing", FIELD);
  const baseline = useMemo(() => draftFromView(view), [view]);
  const baselineText = useMemo(() => configText(view), [view]);
  const [draft, setDraft] = useState<BankabilityDraft>(baseline);
  const [confirmReset, setConfirmReset] = useState(false);
  const grid = useRef<HTMLTableElement>(null);
  const resetStaged = staged?.value === "" && rawBaseline !== "";

  // A new authoritative view re-bases a clean draft; a staged draft stays (the store flags it if its baseline moved).
  // Only a user action stages. Programmatic draft changes (a new saved view, a committed Save, Undo, a project switch) never do.
  const touched = useRef(false);
  // With nothing staged (never edited, undone, or committed by the one Save) the form shows the CURRENT saved configuration.
  useEffect(() => { if (!staged) { touched.current = false; setDraft(baseline); } }, [baseline, staged === undefined]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { touched.current = false; setDraft(baseline); setConfirmReset(false); }, [project]); // eslint-disable-line react-hooks/exhaustive-deps

  const draftText = serializeBankability(draft);
  const dirty = draftText !== baselineText;
  const problems = useMemo(() => (dirty ? advisoryProblems(draft, view) : []), [dirty, draft, view]);

  // Stage / unstage on every draft change (one coalesced Undo step per editing burst). Nothing is sent until the single Save.
  const lastStaged = useRef<string | null>(null);
  useEffect(() => {
    if (!store || !editable || resetStaged || !touched.current) return;
    const current = store.get("financing", FIELD);
    // Only a change of the user's draft re-stages. A new authoritative view never does: a staged document keeps the stored text it was
    // edited against (its baseline) and any conflict marker, so it is never silently re-based onto a configuration saved elsewhere.
    if (current && draftText === lastStaged.current) return;
    if (current?.conflict) return;
    if (!dirty) {
      if (current && lastStaged.current !== null) store.revert(EDIT_ID);
      lastStaged.current = null;
      return;
    }
    lastStaged.current = draftText;
    store.stage({ section: "financing", key: FIELD, label: "Bankability configuration", unit: "", baseline: current?.baseline ?? rawBaseline, value: draftText,
      error: problems.length ? problems.join(" ") : undefined,
      meta: { displayBaseline: "Saved configuration", displayValue: bankabilityChangeSummary(baselineText, draftText) } }, { coalesce: true });
  }, [draftText, dirty, problems]); // eslint-disable-line react-hooks/exhaustive-deps

  // The store is the authority: Undo / Discard / a committed Save in the ONE review moves this draft back with it.
  useEffect(() => {
    if (!staged) {
      if (lastStaged.current !== null) { lastStaged.current = null; touched.current = false; setDraft(baseline); }
      return;
    }
    if (staged.value === "" || staged.value === lastStaged.current) return;
    try {
      const restored = draftFromView({ ...view, config: JSON.parse(staged.value) });
      if (serializeBankability(restored) === staged.value) { lastStaged.current = staged.value; touched.current = false; setDraft(restored); }
    } catch { /* an unreadable staged value stays flagged by its own error; the form keeps showing the user's draft */ }
  }, [staged?.value]); // eslint-disable-line react-hooks/exhaustive-deps

  const set = <K extends keyof BankabilityDraft>(key: K, value: BankabilityDraft[K]) => { touched.current = true; setDraft((d) => ({ ...d, [key]: value })); };
  const periods = view.periods ?? [];
  const periodMode = draft.targetsMode === "periods";
  const rateMode = draft.ratesMode === "periods";

  // Excel-like grid: arrow keys move between rows of a column, Enter moves down, TSV paste fills downward (still a draft until Save)
  function moveFocus(event: KeyboardEvent<HTMLInputElement>, row: number, column: "target" | "rate") {
    const delta = event.key === "ArrowDown" || event.key === "Enter" ? 1 : event.key === "ArrowUp" ? -1 : 0;
    if (!delta) return;
    event.preventDefault();
    grid.current?.querySelector<HTMLInputElement>(`[data-grid-cell="${column}-${row + delta}"]`)?.focus();
  }
  function paste(event: ClipboardEvent<HTMLInputElement>, row: number, column: "target" | "rate") {
    const text = event.clipboardData.getData("text");
    if (!/[\t\n]/.test(text)) return;                       // a single value pastes normally
    event.preventDefault();
    touched.current = true;
    const lines = text.replace(/\r/g, "").split("\n").filter((l) => l.trim() !== "");
    const twoColumns = column === "target" && lines.some((l) => l.includes("\t"));
    setDraft((d) => {
      const targets = [...d.targets]; const rates = [...d.rates];
      lines.forEach((line, offset) => {
        const index = row + offset;
        if (index >= periods.length) return;
        const parts = line.split("\t");
        if (column === "target") { targets[index] = parts[0].trim(); if (parts[1] !== undefined) rates[index] = parts[1].trim(); }
        else rates[index] = parts[0].trim();
      });
      return { ...d, targets, rates, ratesMode: twoColumns ? "periods" : d.ratesMode };   // still drafts: nothing is saved or validated as final
    });
  }
  const fill = (key: "targets" | "rates", value: string) => { touched.current = true; setDraft((d) => ({ ...d, [key]: d[key].map(() => value) })); };

  if (!view.available) {
    return <section className="rx-card" data-bankability-state="unavailable"><h3 className="rcm-h3">Bankability configuration</h3>
      <p className="rx-empty" role="status" data-bankability-reason="true">{view.reason ?? "The bankability editor is unavailable for this project."}</p></section>;
  }
  const cfgFees = view.config?.fees;
  // A staged document in conflict is read-only until it is undone (the saved configuration moved underneath it).
  const disabled = !editable || !store || resetStaged || Boolean(staged?.conflict);
  const reserveLocked = !isReleasedReserveMode(baseline.reserveMode);   // a stored unreleased policy is read-only and preserved

  return (
    <section className="rx-card rcm-fin" data-bankability-editor="true" aria-labelledby="rcm-bank-title"
      data-state={staged?.conflict ? 'stale' : problems.length ? 'error' : staged ? 'dirty' : 'clean'}>
      <h3 id="rcm-bank-title" className="rcm-h3">Bankability configuration <span className="rcm-badge" data-bank-dirty={!!staged}>{staged ? "UNSAVED CHANGES" : "SAVED"}</span></h3>
      <p className="rx-note">Working inputs, project-owned across scenarios. Changes are staged and written by the one <strong><SaveWord /></strong>; the Last Run stays unchanged until you Run. The server validates every value.</p>
      {!editable && <p className="rx-status rx-status-conflict" role="status" data-bank-readonly="true">Read-only: templates cannot be edited. Start a project from this template to change financing terms.</p>}
      {staged?.conflict && <p className="rx-status rx-status-conflict" role="alert" data-bank-conflict="true">{staged.conflict.message} Your staged configuration is kept; review it, then undo it in the review or re-enter it.</p>}
      {resetStaged && <p className="rx-status rx-status-conflict" role="status" data-bank-reset-staged="true">Reset of the whole configuration is staged. Save changes to apply it, or undo it in the review.</p>}

      <fieldset className="rcm-fieldset" disabled={disabled}>
        <legend>B · Lender base case &amp; debt sizing</legend>
        <div className="rcm-grid2">
          <label className="rcm-field">Debt sizing method
            <select data-bank="sizing_mode" value={draft.sizingMode} onChange={(e) => set("sizingMode", e.target.value)}>
              <option value="">Existing project method (no override)</option>
              <option value="flat_dscr_sculpted">DSCR sculpting with gearing cap</option>
              <option value="gearing_cap">Gearing cap / level principal</option>
              {draft.sizingMode && !['flat_dscr_sculpted', 'gearing_cap', 'minimum_dscr_sculpted', 'frozen_excel_schedule'].includes(draft.sizingMode) && <option value={draft.sizingMode} disabled>Stored method · {draft.sizingMode} · read-only</option>}
              <option value="minimum_dscr_sculpted" disabled>Minimum-DSCR solver · unavailable</option>
              <option value="frozen_excel_schedule" disabled>Frozen schedule · read-only reference</option>
            </select></label>
          {view.renewable
            ? <label className="rcm-field">Lender production case
              <select data-bank="lender_case" value={draft.lenderCase} onChange={(e) => set("lenderCase", e.target.value)}>
                <option value="">Existing lender case (no override)</option>
                <option value="P_50">P50</option><option value="P90-10y">P90-10Y</option>
              </select></label>
            : <p className="rx-note">Renewable production-yield cases do not apply to this project.</p>}
        </div>
        {view.bank_prices && <BankPrices offered={view.bank_prices} draft={draft} disabled={disabled}
          set={(change) => { touched.current = true; setDraft((d) => ({ ...d, ...change })); }} />}
        <p className="rx-note">Lender sizing does not replace the operating production case. Requested gearing is a cap, not funded debt. Frozen schedules and minimum-DSCR mode are not executable here.</p>
        <p className="rx-note"><Say>Repayment profile follows this saved sizing selection: DSCR sculpting with gearing cap, or level principal. There is no independent facility repayment override here. Inherit preserves the existing strategy; Save does not Run.</Say></p>
      </fieldset>

      <fieldset className="rcm-fieldset" disabled={disabled}>
        <legend>C · Interest rate</legend>
        <div className="rcm-grid2">
          <label className="rcm-field"><Say>Rate authority</Say>
            <select data-bank="rates_mode" value={draft.ratesMode} onChange={(e) => set("ratesMode", e.target.value as RatesMode)}>
              <option value="inherit">Existing rate authority (no override)</option>
              <option value="periods">Explicit all-in rates by operating period</option>
            </select></label>
          <label className="rcm-field">Day-count convention
            <select data-bank="day_count" value={draft.dayCount} onChange={(e) => set("dayCount", e.target.value)}>
              <option value="">Existing day count (no override)</option>
              <option value="act_360">ACT/360</option><option value="act_365">ACT/365</option>
            </select></label>
        </div>
        <p className="rx-note">Annual all-in percentages by actual SEMESTRIAL debt period. Fixed/floating/hedge pricing modes are not supported by this editor.</p>
      </fieldset>

      <fieldset className="rcm-fieldset" disabled={disabled}>
        <legend>D · Repayment &amp; sculpting</legend>
        {view.full_term_repayment !== undefined && <>
          <label className="rcm-field">When the share limit sets the loan
            <select data-bank="repayment" value={draft.repayment} onChange={(e) => set("repayment", e.target.value)}>
              <option value="">Repay as fast as the cover allows (usual)</option>
              <option value="same_cover_full_term" disabled={!view.full_term_repayment}>Same cover until the last date</option>
            </select></label>
          <p className="rx-note">Repaid as fast as the cover allows, such a loan ends before its last date. With the same cover until the last date the payments are lower and the cover is higher than the lender asks for. When the cover sets the loan, both give the same plan.</p>
        </>}
        <div className="rcm-grid2">
          <label className="rcm-field"><Say>Target DSCR authority</Say>
            <select data-bank="targets_mode" value={draft.targetsMode} onChange={(e) => set("targetsMode", e.target.value as TargetsMode)}>
              <option value="inherit">Existing target authority (no override)</option>
              <option value="scalar">Single target for all periods</option>
              <option value="periods">Period-specific targets</option>
              {view.cover_by_income && <option value="income" disabled={!view.cover_by_income.available}>One for contract income, one for market income</option>}
            </select></label>
          <label className="rcm-field">Single target (x)
            <input data-bank="target_scalar" inputMode="decimal" value={draft.targetScalar} disabled={disabled || draft.targetsMode !== "scalar"} onChange={(e) => set("targetScalar", e.target.value)} />
          </label>
        </div>
        {draft.targetsMode === "income" && <>
          <div className="rcm-grid2">
            <label className="rcm-field">Cover of contract income (x)
              <input data-bank="cover_contract" inputMode="decimal" value={draft.coverContract} onChange={(e) => set("coverContract", e.target.value)} /></label>
            <label className="rcm-field">Cover of market income (x)
              <input data-bank="cover_market" inputMode="decimal" value={draft.coverMarket} onChange={(e) => set("coverMarket", e.target.value)} /></label>
          </div>
          <p className="rx-note">The payment of a period is the cash from contracts divided by its cover, plus the cash from the market divided by its cover. Operating cost and tax are shared by revenue. A period without cash carries no payment.</p>
        </>}
        <div className="rcm-grid-actions">
          <button type="button" className="rx-button rx-button-secondary" disabled={disabled || !periodMode} data-bank-fill="targets" onClick={() => { const v = window.prompt("Set every period's target DSCR (x) to:", draft.targets[0] ?? ""); if (v !== null) fill("targets", v.trim()); }}>Set all targets…</button>
          <button type="button" className="rx-button rx-button-secondary" disabled={disabled || !rateMode} data-bank-fill="rates" onClick={() => { const v = window.prompt("Set every period's all-in rate (%) to:", draft.rates[0] ?? ""); if (v !== null) fill("rates", v.trim()); }}>Set all rates…</button>
          <span className="rx-note">Tip: paste two tab-separated columns (target, rate) from a spreadsheet into the first cell to fill downward.</span>
        </div>
        <p className="rx-note">Periods are the actual SEMESTRIAL debt periods, including partial periods. Period targets require DSCR sculpting.</p>
        <div className="rcm-scroll" tabIndex={0} role="region" aria-label="Debt periods (scrolls horizontally)">
          <table className="rcm-table" ref={grid} data-bank-grid="true">
            <thead><tr><th scope="col" className="rcm-sticky">Period</th><th scope="col" className="rcm-left">Start</th><th scope="col" className="rcm-left">End</th><th scope="col">Target DSCR (x)</th><th scope="col">Annual all-in (%)</th></tr></thead>
            <tbody>
              {periods.map((p, i) => (
                <tr key={p.number}>
                  <th scope="row" className="rcm-sticky">{p.number} <small>[{p.index}]</small></th>
                  <td className="rcm-left">{p.start}</td><td className="rcm-left">{p.end}</td>
                  <td><input aria-label={`Target DSCR period ${p.number}`} data-grid-cell={`target-${i}`} inputMode="decimal" value={draft.targets[i] ?? ""} disabled={disabled || !periodMode}
                             onChange={(e) => { const next = [...draft.targets]; next[i] = e.target.value; set("targets", next); }}
                             onKeyDown={(e) => moveFocus(e, i, "target")} onPaste={(e) => paste(e, i, "target")} /></td>
                  <td><input aria-label={`All-in rate period ${p.number}`} data-grid-cell={`rate-${i}`} inputMode="decimal" value={draft.rates[i] ?? ""} disabled={disabled || !rateMode}
                             onChange={(e) => { const next = [...draft.rates]; next[i] = e.target.value; set("rates", next); }}
                             onKeyDown={(e) => moveFocus(e, i, "rate")} onPaste={(e) => paste(e, i, "rate")} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </fieldset>

      <fieldset className="rcm-fieldset" disabled={disabled}>
        <legend>E · Financing fees</legend>
        {view.fees_editable || cfgFees ? (
          <>
            <label className="rcm-check"><input type="checkbox" data-bank="fees_enabled" checked={draft.feesEnabled} onChange={(e) => set("feesEnabled", e.target.checked)} />
              {view.fees_editable ? " Set construction financing fees" : " Existing conflicting fee override — uncheck to remove it before Save/Run"}</label>
            {view.fees_editable && (
              <div className="rcm-grid3">
                {([["commitment_pct", "Commitment (% p.a.)"], ["structuring_pct", "Structuring (%)"], ["arrangement_pct", "Arrangement (%)"]] as const).map(([key, title]) => (
                  <label className="rcm-field" key={key}>{title}
                    <input data-bank-fee={key} inputMode="decimal" value={draft.fees[key]} disabled={disabled || !draft.feesEnabled}
                           onChange={(e) => set("fees", { ...draft.fees, [key]: e.target.value })} /></label>
                ))}
              </div>
            )}
          </>
        ) : <p className="rx-note" data-bank-fees-locked="true">Explicit construction pricing or materialized financing CAPEX owns fees. No competing manual fee input is permitted.</p>}
      </fieldset>

      <fieldset className="rcm-fieldset" disabled={disabled}>
        <legend>F · Reserve facilities</legend>
        {view.reserve_editable ? (
          <div className="rcm-grid3">
            <label className="rcm-field">Reserve policy
              <select data-bank="reserve_mode" value={draft.reserveMode} disabled={reserveLocked} onChange={(e) => set("reserveMode", e.target.value as ReserveMode)}>
                {reserveLocked
                  ? <option value={draft.reserveMode}>{RESERVE_MODE_LABEL[draft.reserveMode]} (stored, not released)</option>
                  : RELEASED_RESERVE_MODES.map((mode) => <option key={mode} value={mode}>{RESERVE_MODE_LABEL[mode]}</option>)}
              </select></label>
            <label className="rcm-field">Required reserve (kEUR)<input data-bank="requirement_keur" inputMode="decimal" value={draft.requirement} disabled={disabled || reserveLocked || draft.reserveMode !== "cash_fixed"} onChange={(e) => set("requirement", e.target.value)} /></label>
            {reserveLocked && <>
              <label className="rcm-field">Coverage (months)<input data-bank="months" value={draft.months} disabled readOnly /></label>
              <label className="rcm-field">DSRF commitment (kEUR)<input data-bank="commitment_keur" value={draft.commitment} disabled readOnly /></label>
              <label className="rcm-field">DSRF commitment fee (% p.a.)<input data-bank="fee_pct" value={draft.feePct} disabled readOnly /></label>
            </>}
          </div>
        ) : <p className="rx-note" data-bank-reserve-locked="true">The reserve funding of the CAPEX plan is already set elsewhere in the project, so it cannot be entered a second time here.</p>}
        {reserveLocked && view.reserve_editable && (
          <p className="rx-status rx-status-conflict" role="note" data-bank-reserve-unreleased="true">
            This project already stores the reserve policy “{RESERVE_MODE_LABEL[draft.reserveMode]}”. That policy is not released for editing in this release, so it is shown read-only
            and is saved back exactly as stored — nothing is changed or reset. Other bankability settings stay editable.
          </p>
        )}
        <p className="rx-note" data-bank-reserve-release-note="true">
          <Say>Released reserve policies: no override, NONE, and CASH_DSRA with a fixed amount (funds a cash reserve in Uses). Forward-looking debt-service coverage and DSRF standby
          support (commitment fees, drawn interest, replenishment, hybrid cash/facility cover) are not released and cannot be newly selected.</Say>
        </p>
      </fieldset>

      {problems.length > 0 && (
        <ul className="rx-status rx-status-error rcm-problems" role="alert" data-bank-problems="true">{problems.map((p) => <li key={p}>{p}</li>)}</ul>
      )}
      <div className="rcm-actions-row">
        <button type="button" className="rx-button rx-button-secondary" data-bank-discard="true" disabled={!store || !staged} onClick={() => { touched.current = false; store?.revert(EDIT_ID); setDraft(baseline); lastStaged.current = null; }}>Undo bankability changes</button>
        {!confirmReset
          ? <button type="button" className="rx-button rx-button-secondary" data-bank-reset="true" disabled={disabled || Object.keys(view.config ?? {}).length === 0} onClick={() => setConfirmReset(true)}>Reset configuration…</button>
          : <span role="group" aria-label="Confirm reset" data-bank-reset-confirm="true">Stage removal of the whole bankability configuration{reserveLocked ? ", including the stored reserve policy" : ""}?{" "}
            <button type="button" className="rx-button" data-bank-reset-yes="true" onClick={() => { lastStaged.current = ""; store?.stage({ section: "financing", key: FIELD, label: "Bankability configuration", unit: "", baseline: rawBaseline, value: "", meta: { displayBaseline: "Saved configuration", displayValue: bankabilityChangeSummary(baselineText, "") } }); setConfirmReset(false); }}>Stage reset</button>{" "}
            <button type="button" className="rx-button rx-button-secondary" onClick={() => setConfirmReset(false)}>Keep</button></span>}
      </div>
    </section>
  );
}
