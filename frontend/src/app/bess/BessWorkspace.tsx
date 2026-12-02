// FINCO53 - standalone Storage/BESS inputs (limited merchant release). Presentation only: every validation, Save and Run stays
// server-authoritative; values shown after a Run are the committed Last Run's own evidence, never recomputed here.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRegisterDiscard, useReportDirty } from "../workflow/workflowShared";
import { fetchBess, saveBess, type BessContract, type BessProjection } from "./bessApi";
import "./bess.css";

const BATTERY_FIELDS: Array<[string, string, string]> = [
  ["discharge_power_mw", "Discharge power", "MW"], ["charge_power_mw", "Charge power", "MW"],
  ["grid_import_limit_mw", "Grid import limit", "MW"], ["grid_export_limit_mw", "Grid export limit", "MW"],
  ["installed_energy_mwh", "Installed energy", "MWh"], ["usable_energy_mwh", "Usable DC energy", "MWh"],
  ["duration_hours", "Duration (usable MWh / discharge MW)", "hours"], ["soc_min", "Minimum state of charge", "fraction"],
  ["soc_max", "Maximum state of charge", "fraction"], ["charge_efficiency", "Charge efficiency", "fraction"],
  ["discharge_efficiency", "Discharge efficiency", "fraction"], ["round_trip_efficiency", "Round-trip efficiency", "fraction"],
  ["calendar_loss_per_year", "Calendar loss per year", "fraction/year"], ["cycle_loss_per_efc", "Cycle loss per full cycle", "fraction/EFC"],
  ["minimum_soh", "Minimum state of health", "fraction"], ["useful_life_years", "Physical useful life", "years"],
];
const DISPATCH_COLUMNS: Array<[string, string, string]> = [
  ["charge_mw", "Charge", "MW"], ["discharge_mw", "Discharge", "MW"], ["auxiliary_grid_mw", "Auxiliary grid", "MW"],
  ["buy_price_eur_mwh", "Buy price", "EUR/MWh"], ["sell_price_eur_mwh", "Sell price", "EUR/MWh"],
  ["import_charge_eur_mwh", "Import charge", "EUR/MWh"], ["export_charge_eur_mwh", "Export charge", "EUR/MWh"],
];
const EVIDENCE_COLUMNS: Array<[string, string]> = [
  ["gross_sale_revenue_keur", "Gross sales kEUR"], ["charging_purchase_cost_keur", "Charging purchases kEUR"],
  ["auxiliary_purchase_cost_keur", "Auxiliary purchases kEUR"], ["grid_import_charge_keur", "Import charges kEUR"],
  ["grid_export_charge_keur", "Export charges kEUR"], ["variable_om_keur", "Variable O&M kEUR"],
  ["net_after_variable_om_keur", "Net before fixed OPEX kEUR"], ["grid_import_mwh", "Grid import MWh"],
  ["grid_export_mwh", "Grid export MWh"], ["dc_throughput_mwh", "DC throughput MWh"], ["closing_soh", "Closing SOH"],
  ["cumulative_efc", "Cumulative cycles"], ["max_energy_residual_mwh", "Max energy residual MWh"],
];

type Draft = { battery: Record<string, string>; rows: Array<Record<string, string>>; rowMeta: Array<Record<string, unknown>>; variableOm: string; sourceRef: string };

function toDraft(contract: BessContract): Draft {
  const battery = Object.fromEntries(Object.entries(contract.configuration.battery).map(([k, v]) => [k, String(v)]));
  const dispatch = contract.configuration.dispatch ?? [];
  return {
    battery, variableOm: String(contract.variable_om_eur_per_dc_mwh), sourceRef: contract.configuration.source_ref,
    rows: dispatch.map((row) => Object.fromEntries(DISPATCH_COLUMNS.map(([key]) => [key, String(row[key])]))),
    rowMeta: dispatch.map((row) => Object.fromEntries(Object.entries(row).filter(([key]) => !DISPATCH_COLUMNS.some(([c]) => c === key)))),
  };
}

function num(text: string): number | null {
  const t = text.trim();
  if (t === "" || !/^[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/i.test(t)) return null;
  const v = Number(t);
  return Number.isFinite(v) ? v : null;
}

function fromDraft(base: BessContract, draft: Draft): { contract: BessContract } | { error: string } {
  const battery: Record<string, number> = {};
  for (const [key, label] of BATTERY_FIELDS) {
    const v = num(draft.battery[key] ?? "");
    if (v === null) return { error: `${label}: enter a number in the stated unit.` };
    battery[key] = v;
  }
  for (const key of ["initial_energy_mwh", "terminal_energy_mwh"]) battery[key] = base.configuration.battery[key] ?? 0;
  const dispatch = (base.configuration.dispatch_mode ?? "") !== "FIXED_DAILY_PLAN" ? (base.configuration.dispatch ?? []) : draft.rows.map((row, i) => {
    const out: Record<string, string | number | boolean> = { ...(draft.rowMeta[i] as Record<string, string | number | boolean>) };
    for (const [key, label] of DISPATCH_COLUMNS) {
      const v = num(row[key] ?? "");
      if (v === null) throw new Error(`Hour ${draft.rowMeta[i].utc_hour} · ${label}: enter a number in the stated unit.`);
      out[key] = v;
    }
    return out;
  });
  const variable = num(draft.variableOm);
  if (variable === null) return { error: "Variable O&M: enter a number in EUR per DC MWh (0 is allowed)." };
  if (!draft.sourceRef.trim()) return { error: "Source reference: describe where the plan comes from (required)." };
  return { contract: { ...base, variable_om_eur_per_dc_mwh: variable,
    configuration: { ...base.configuration, source_ref: draft.sourceRef.trim(), battery: { ...base.configuration.battery, ...battery }, dispatch } } };
}

/** Parse an Excel/CSV paste: 24 lines x 7 columns in the table's column order (an optional header line is ignored). */
export function parseDispatchPaste(text: string): { rows: string[][] } | { error: string } {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const rows = lines.map((l) => l.split(/\t|;|,(?=\s*[-\d.])/).map((c) => c.trim())).filter((cells) => cells.some((c) => num(c) !== null));
  if (rows.length !== 24) return { error: `Paste exactly 24 data rows (UTC hours 0-23); found ${rows.length}.` };
  for (const [i, cells] of rows.entries()) {
    if (cells.length !== DISPATCH_COLUMNS.length) return { error: `Row ${i + 1} has ${cells.length} columns; expected ${DISPATCH_COLUMNS.length} (${DISPATCH_COLUMNS.map((c) => c[1]).join(", ")}).` };
    const bad = cells.findIndex((c) => num(c) === null);
    if (bad >= 0) return { error: `Row ${i + 1}, ${DISPATCH_COLUMNS[bad][1]}: "${cells[bad]}" is not a number.` };
  }
  return { rows };
}

// Invariant columns (state of health, energy residual) keep up to 9 decimals so a small non-zero value is never displayed as 0 or 1.
const PRECISE_COLUMNS = new Set(["closing_soh", "max_energy_residual_mwh", "cumulative_efc"]);
function fmt(value: unknown, key = ""): string {
  if (value === null || value === undefined || value === "") return "—";
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString("en-US", { maximumFractionDigits: PRECISE_COLUMNS.has(key) ? 9 : 3 }) : String(value);
}

export default function BessWorkspace({ project, reloadKey, onSaved, onAvailable }: { project: string; reloadKey: number; onSaved: () => void; onAvailable?: (available: boolean) => void }) {
  const [data, setData] = useState<BessProjection | null>(null);
  const [state, setState] = useState<"loading" | "closed" | "error" | "ok">("loading");
  const [message, setMessage] = useState("");
  const [draft, setDraft] = useState<Draft | null>(null);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [paste, setPaste] = useState("");
  const [ack, setAck] = useState(false);
  const [changedElsewhere, setChangedElsewhere] = useState(false);
  const dirtyRef = useRef(false);
  dirtyRef.current = dirty;

  const load = useCallback(async (force = true) => {
    const result = await fetchBess(project);
    if (result.kind === "ok") {
      // Typed edits are never overwritten silently: while the draft is dirty a refresh only keeps the new tokens and evidence.
      if (!force && dirtyRef.current) { setData(result.data); setChangedElsewhere(true); setState("ok"); onAvailable?.(true); return; }
      setData(result.data); setDraft(toDraft(result.data.contract)); setDirty(false); setAck(false); setChangedElsewhere(false); setState("ok"); onAvailable?.(true);
    } else if (result.kind === "closed") { setState("closed"); onAvailable?.(false); }
    else { setState("error"); setMessage(result.message); onAvailable?.(false); }
  }, [project, onAvailable]);
  useEffect(() => { void load(false); }, [load, reloadKey]);
  useReportDirty("bess-contract", dirty ? 1 : 0);
  const registerDiscard = useRegisterDiscard();
  useEffect(() => registerDiscard((keys) => { if (keys.includes("bess-contract")) { dirtyRef.current = false; setDirty(false); void load(true); } }), [registerDiscard, load]);

  const readOnly = Boolean(data?.project.read_only);
  const edit = (apply: (d: Draft) => Draft) => { setDraft((d) => (d ? apply(d) : d)); setDirty(true); setStatus(null); };

  const hourly = (data?.contract.configuration.dispatch_mode ?? "") !== "FIXED_DAILY_PLAN";
  const evidenceStale = data ? data.evidence.present && !data.evidence.input_contract_matches_saved : false;

  async function save() {
    if (!data || !draft || busy) return;
    let built: ReturnType<typeof fromDraft>;
    try { built = fromDraft(data.contract, draft); } catch (e) { setStatus({ tone: "error", text: (e as Error).message }); return; }
    if ("error" in built) { setStatus({ tone: "error", text: built.error }); return; }
    setBusy(true);
    const result = await saveBess(data.save, project, built.contract);
    setBusy(false);
    if (result.kind === "saved") {
      setStatus({ tone: "ok", text: data.evidence.present ? "Saved. This does not Run the model; the last Run is now out of date until you Run again." : "Saved. This does not Run the model; no Run exists yet." });
      await load();
      onSaved();
    } else setStatus({ tone: "error", text: result.message });
  }

  function applyPaste() {
    const parsed = parseDispatchPaste(paste);
    if ("error" in parsed) { setStatus({ tone: "error", text: parsed.error }); return; }
    edit((d) => ({ ...d, rows: parsed.rows.map((cells) => Object.fromEntries(DISPATCH_COLUMNS.map(([key], i) => [key, cells[i]]))) }));
    setPaste(""); setStatus({ tone: "ok", text: "Pasted 24 rows into the table. Review them, then Save." });
  }

  const periods = useMemo(() => data?.evidence.periods ?? [], [data]);
  if (state === "closed") return null;
  if (state === "loading") return <p className="rx-boot-loading" role="status">Loading the Storage inputs…</p>;
  if (state === "error" || !data || !draft) return <p className="rx-banner" role="alert">{message}</p>;

  return (
    <section className="rx-card bess-panel" id="wf-inputs-bess" tabIndex={-1} data-bess-panel="true" aria-label="Storage battery and dispatch inputs">
      <header className="bess-head">
        <h3>Storage · battery, dispatch and prices <span className="bess-badge" data-bess-release="limited-merchant">Limited merchant release</span></h3>
        <p className="bess-note">Explicit user-declared plan. FINCO does not forecast prices or optimise dispatch. Save does not Run.</p>
        {data.starting_values && <p className="bess-warn" role="status" data-bess-starting="true">These are generic illustrative starting values (a 1 MW example scaled linearly to the declared discharge MW), not saved and not market data. Review every number, then confirm below and Save. A Run needs a Saved plan.</p>}
        {changedElsewhere && <p className="bess-warn" role="status" data-bess-changed-elsewhere="true">The project changed elsewhere while you were editing. Your typed values are kept; Save may be refused as stale. Discard your edits to reload the current inputs.</p>}
        {readOnly && <p className="bess-warn" role="note">Read-only — editing is unavailable for this project.</p>}
      </header>
      <details className="bess-scope"><summary>Supported scope and exclusions</summary>
        <ul>{data.supported_scope.map((s) => <li key={s}>{s}</li>)}</ul>
        <p>Not supported (refused with a typed message, never approximated):</p>
        <ul>{data.unsupported.map((u) => <li key={u.code}>{u.label} <code>{u.code}</code></li>)}</ul>
      </details>

      <fieldset disabled={readOnly || busy} className="bess-fieldset">
        <legend>Battery (explicit units)</legend>
        <div className="bess-grid">
          {BATTERY_FIELDS.map(([key, label, unit]) => (
            <label key={key} className="bess-field"><span>{label} <small>{unit}</small></span>
              <input inputMode="decimal" value={draft.battery[key] ?? ""} data-bess-field={key} aria-label={`${label} (${unit})`}
                onChange={(e) => edit((d) => ({ ...d, battery: { ...d.battery, [key]: e.target.value } }))} />
            </label>))}
          <label className="bess-field"><span>Variable O&amp;M <small>EUR/DC MWh</small></span>
            <input inputMode="decimal" value={draft.variableOm} data-bess-field="variable_om" aria-label="Variable O&M (EUR per DC MWh)"
              onChange={(e) => edit((d) => ({ ...d, variableOm: e.target.value }))} /></label>
          <label className="bess-field"><span>Plan source reference <small>text</small></span>
            <input value={draft.sourceRef} data-bess-field="source_ref" aria-label="Plan source reference"
              onChange={(e) => edit((d) => ({ ...d, sourceRef: e.target.value }))} /></label>
        </div>
        <p className="bess-note">Plan window {data.contract.configuration.start} → {data.contract.configuration.end} (UTC, end exclusive) must cover the full operating horizon. Initial and terminal stored energy are fixed at 0 MWh in this release.</p>
      </fieldset>

      <fieldset disabled={readOnly || busy || hourly} className="bess-fieldset">
        <legend>Daily dispatch plan and prices (UTC hour, repeated every day)</legend>
        {hourly ? <p className="bess-warn">An explicit hourly plan ({data.contract.configuration.dispatch_mode}) is kept unchanged when you Save and is not editable in this table.</p> : <>
          <div className="bess-table-scroll"><table className="bess-table" data-bess-dispatch="true">
            <thead><tr><th scope="col">UTC hour</th>{DISPATCH_COLUMNS.map(([k, l, u]) => <th key={k} scope="col">{l}<small> {u}</small></th>)}</tr></thead>
            <tbody>{draft.rows.map((row, i) => <tr key={i}><th scope="row">{String(draft.rowMeta[i].utc_hour).padStart(2, "0")}:00</th>
              {DISPATCH_COLUMNS.map(([key, label, unit]) => <td key={key}><input inputMode="decimal" value={row[key]} data-bess-cell={`${i}:${key}`}
                aria-label={`Hour ${draft.rowMeta[i].utc_hour} ${label} (${unit})`}
                onChange={(e) => edit((d) => ({ ...d, rows: d.rows.map((r, j) => (j === i ? { ...r, [key]: e.target.value } : r)) }))} /></td>)}</tr>)}</tbody>
          </table></div>
          <details className="bess-paste"><summary>Paste 24 rows from Excel / CSV</summary>
            <p className="bess-note">One line per UTC hour 0-23, columns in this order: {DISPATCH_COLUMNS.map((c) => `${c[1]} (${c[2]})`).join(", ")}. Nothing is saved until you press Save.</p>
            <textarea value={paste} rows={6} aria-label="Paste dispatch rows" onChange={(e) => setPaste(e.target.value)} />
            <button type="button" className="fm-btn" onClick={applyPaste} disabled={!paste.trim()}>Apply paste to table</button>
          </details></>}
      </fieldset>

      <div className="bess-actions">
        <button type="button" className="fm-btn fm-btn-primary" onClick={() => void save()} disabled={readOnly || busy || (!dirty && !data.starting_values) || (data.starting_values && !ack)} data-bess-save="true">{busy ? "Saving…" : "Save Storage inputs"}</button>
        {data.starting_values && !readOnly && <label className="bess-note"><input type="checkbox" checked={ack} data-bess-ack="true" onChange={(e) => setAck(e.target.checked)} /> I reviewed every price, power and efficiency above; they are my inputs, not market data.</label>}
        {dirty && <span className="bess-note" role="status">Unsaved changes</span>}
        {status && <span className={status.tone === "ok" ? "bess-ok" : "bess-err"} role={status.tone === "ok" ? "status" : "alert"} data-bess-status={status.tone}>{status.text}</span>}
      </div>

      <section className="bess-evidence" aria-label="Last Run Storage evidence" data-bess-evidence={data.evidence.present ? "present" : "absent"}>
        <h4>Last Run · merchant dispatch evidence {evidenceStale && <span className="bess-badge bess-stale" data-bess-stale="true">STALE — inputs changed after this Run</span>}</h4>
        {!data.evidence.present ? <p className="bess-note">No Run yet. Results appear only after a Run; nothing is estimated here.</p> : <div className="bess-table-scroll">
          <table className="bess-table" data-bess-evidence-table="true"><thead><tr><th scope="col">Period</th><th scope="col">Hours</th>{EVIDENCE_COLUMNS.map(([k, l]) => <th key={k} scope="col">{l}</th>)}</tr></thead>
            <tbody>{periods.map((p) => <tr key={String(p.period_index)}><th scope="row">{String(p.cash_date ?? p.period_index)}</th><td>{fmt(p.hours)}</td>
              {EVIDENCE_COLUMNS.map(([k]) => <td key={k} title={String(p[k] ?? "")}>{fmt(p[k], k)}</td>)}</tr>)}</tbody></table></div>}
        <p className="bess-note">This badge only compares the Storage contract. CAPEX, financing and timeline changes after a Run are shown by the workflow freshness indicator.</p>
        <p className="bess-note">EBITDA, CFADS, debt service, IRR and checks are in Results / Statements / Debt metrics from the same Run. Gross sales and every purchase/auxiliary/network cost are shown separately; no spread is netted.</p>
      </section>
    </section>
  );
}
