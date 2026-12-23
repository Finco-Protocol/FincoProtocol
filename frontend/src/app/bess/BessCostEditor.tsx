// FINCO53D (closed candidate): Storage hard CAPEX and fixed OPEX lines. Presentation only: the server validates every value,
// computes every total, and is the only writer (gated endpoint, bound CSRF, composite CAS). Save is never a Run. A mode change
// (total-only <-> itemized) shows the server's exact conversion preview and needs an explicit acknowledgment. saved / refused /
// UNKNOWN with a committed read-back before "saved", a synchronous single-flight guard and the shared unresolved lock.
import { useEffect, useMemo, useRef, useState } from "react";
import { useReportDirty, useReportPending, useSingleFlight, useUnresolvedLock } from "../workflow/workflowShared";
import { saveCosts, verifyCosts, type BessCosts, type CostDocument, type CostLines, type CostPreview, type CostSave } from "./bessApi";

import { useFramed } from "../frame/layout";
import { PlainText } from "../frame/PlainText";
import type { StepResult } from "../frame/saveInOrder";
import { useSeparateWriter, WRITER_ORDER } from "../frame/writers";

type CapexDraft = { id: string; label: string; amount: string; treatment: string; assetClass: string; life: string; profile: string[]; note: string };
type OpexDraft = { id: string; label: string; amount: string; index: string; note: string };
type Draft = { mode: "TOTAL_ONLY" | "ITEMIZED"; capex: CapexDraft[]; opex: OpexDraft[] };

const text = (v: number | null | undefined) => (v === null || v === undefined ? "" : String(v));
const fmt = (n: number | null | undefined, digits = 3) =>
  n === null || n === undefined || !Number.isFinite(n) ? "—" : n.toLocaleString("en-US", { maximumFractionDigits: digits });

function toDraft(doc: CostDocument, periods: number): Draft {
  return {
    mode: doc.mode,
    capex: doc.capex.map((r) => ({
      id: r.id, label: r.label, amount: text(r.amount_keur), treatment: r.treatment ?? "", assetClass: r.asset_class ?? "",
      life: text(r.book_life_years), note: r.note,
      profile: r.payment_profile_pct ? r.payment_profile_pct.map((v) => String(v)) : Array.from({ length: periods }, () => ""),
    })),
    opex: doc.fixed_opex.map((r) => ({ id: r.id, label: r.label, amount: text(r.y1_amount_keur), index: text(r.indexation_pct), note: r.note })),
  };
}

/** Client-side conversion only (text -> JSON number or null). Every rule is enforced by the server. */
function parseNumber(raw: string, what: string): number | null {
  const t = raw.trim();
  if (t === "") return null;
  if (!/^[-+]?(\d+\.?\d*|\.\d+)$/.test(t)) throw new Error(`${what}: enter a number (blank means not entered; 0 is a valid entry).`);
  return Number(t);
}

function fromDraft(draft: Draft): CostDocument {
  return {
    version: 1, mode: draft.mode,
    capex: draft.capex.map((r) => {
      const blankProfile = r.profile.every((v) => v.trim() === "");
      return {
        id: r.id, label: r.label.trim(), amount_keur: parseNumber(r.amount, `${r.label} amount`),
        treatment: (r.treatment || null) as "DEPRECIABLE" | "NON_DEPRECIABLE" | null, asset_class: r.assetClass || null,
        book_life_years: parseNumber(r.life, `${r.label} book life`), note: r.note.trim(),
        payment_profile_pct: blankProfile ? null : r.profile.map((v, i) => {
          const n = parseNumber(v, `${r.label} payment % in construction period ${i + 1}`);
          if (n === null) throw new Error(`${r.label}: enter a payment % for every construction period (0 is allowed).`);
          return n;
        }),
      };
    }),
    fixed_opex: draft.opex.map((r) => ({ id: r.id, label: r.label.trim(), y1_amount_keur: parseNumber(r.amount, `${r.label} year-1 amount`),
      indexation_pct: parseNumber(r.index, `${r.label} indexation`), note: r.note.trim() })),
  };
}

function LinesSummary({ lines, caption }: { lines: CostLines | null; caption: string }) {
  if (!lines) return <p className="bess-note">{caption}: not available.</p>;
  return (
    <div className="bess-table-scroll"><table className="bess-table bess-cost-summary">
      <caption>{caption}</caption>
      <thead><tr><th scope="col">Line</th><th scope="col">kEUR</th><th scope="col">Class</th><th scope="col">Life (y)</th><th scope="col">Payment % by period</th></tr></thead>
      <tbody>
        {lines.capex.map((l) => <tr key={`c-${l.name}`}><th scope="row">{l.name}</th><td>{fmt(l.amount_keur)}</td><td>{l.asset_class}</td>
          <td>{l.book_life_years ?? "class table"}</td><td>{l.payment_weights_pct.map((w) => fmt(w, 6)).join(" / ")}</td></tr>)}
        {lines.fixed_opex.map((l) => <tr key={`o-${l.name}`}><th scope="row">{l.name} (fixed OPEX)</th><td>{fmt(l.y1_amount_keur)} /yr</td>
          <td colSpan={2}>indexed {fmt(l.indexation_pct, 6)} %/yr</td><td /></tr>)}
      </tbody>
    </table></div>
  );
}

export function BessCostEditor({ project, costs, variableOm, readOnly, blocked, token = null, onSaved, onDirtyChange, together = false }: {
  project: string; costs: BessCosts; variableOm: number; readOnly: boolean; blocked: boolean; token?: string | null;
  /** Resolves with the new saved version when the caller reads it. */
  onSaved: (text: string) => Promise<string | undefined>;
  onDirtyChange?: (dirty: boolean) => void;
  /** The battery itself has unsaved changes: a confirmed cost basis is then stored with them, by the one Save. */
  together?: boolean;
}) {
  const framed = useFramed();
  const say = (plain: string, today: string) => (framed ? plain : today);
  const Title = framed ? "h2" : "h4";
  const periods = costs.construction_periods.length;
  const lockKey = `bess-costs:${project}`;
  const [locked, setLocked] = useUnresolvedLock(lockKey);
  const [draft, setDraft] = useState<Draft>(() => toDraft(costs.document, periods));
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ tone: "ok" | "error" | "conflict"; text: string } | null>(null);
  const [pendingAck, setPendingAck] = useState<{ preview: CostPreview; acknowledge: string; doc: CostDocument } | null>(null);
  const [reviewed, setReviewed] = useState(false);
  const [agreed, setAgreed] = useState<string | null>(null);      // confirmed here, sent with the next Save together with the battery
  const attempted = useRef<CostDocument | null>(null);
  const singleFlight = useSingleFlight();
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  useReportDirty("bess-costs", dirty ? 1 : 0);
  useEffect(() => { onDirtyChange?.(dirty || locked); }, [dirty, locked, onDirtyChange]);
  useReportPending(lockKey, busy || locked);

  const disabled = readOnly || blocked || busy || locked || !costs.save || !costs.readable;
  const edit = (apply: (d: Draft) => Draft) => { if (disabled) return; setDraft(apply); setDirty(true); setNote(null); setPendingAck(null); setReviewed(false); setAgreed(null); };

  async function settle(result: CostSave, doc: CostDocument): Promise<StepResult> {
    if (!live.current) return { kind: "unknown", message: "The cost lines were left before the answer came." };
    if (result.kind === "saved") {
      setLocked(false); attempted.current = null; setPendingAck(null); setAgreed(null); setDirty(false);
      const hash = await onSaved(result.unchanged ? "These cost lines were already saved (verified on the server). Nothing changed; not run."
        : "Cost lines saved and verified on the server (not run). Press Run: the confirmation will show these exact lines.");
      return { kind: "saved", hash };
    } else if (result.kind === "ack") {
      setPendingAck({ preview: result.preview, acknowledge: result.acknowledge, doc }); setReviewed(false); setAgreed(null);
      setNote({ tone: "conflict", text: say("This changes which costs the run uses. Compare both below and confirm. Nothing is stored yet.", "This changes the cost authority. Review the conversion below and acknowledge it; nothing was saved yet.") });
      return { kind: "refused", message: "Review and confirm the change of the cost basis on the Costs page." };
    } else if (result.kind === "refused") {
      setLocked(false); attempted.current = null; setNote({ tone: "error", text: result.message });
      return { kind: "refused", message: result.message };
    } else {
      setLocked(true); setNote({ tone: "conflict", text: result.message });
      return { kind: "unknown", message: "We could not confirm the battery cost lines." };
    }
  }

  const notNow: StepResult = { kind: "refused", message: "The battery cost lines cannot be saved now." };
  async function submit(acknowledge?: string): Promise<StepResult> {
    if (readOnly || blocked || locked || !costs.save || !costs.readable) return notNow;
    let doc: CostDocument;
    try { doc = acknowledge && pendingAck ? pendingAck.doc : fromDraft(draft); }
    catch (e) { setNote({ tone: "error", text: (e as Error).message }); return { kind: "refused", message: (e as Error).message }; }
    const save = costs.save;
    if (!save) return notNow;
    return await singleFlight(async () => {
      setBusy(true); setNote(null);
      attempted.current = doc;
      const result = await saveCosts(project, save, doc, acknowledge);
      if (live.current) setBusy(false);
      return settle(result, doc);
    }) ?? notNow;
  }

  async function reconcile(): Promise<StepResult> {
    const doc = attempted.current;
    if (!doc) { setLocked(false); setNote({ tone: "error", text: "The earlier Save is no longer known here. Reload to see the saved cost lines." }); return notNow; }
    return await singleFlight(async () => {
      setBusy(true);
      const result = await verifyCosts(project, doc);
      if (live.current) setBusy(false);
      return settle(result, doc);
    }) ?? notNow;
  }

  useSeparateWriter(framed ? {
    key: "bess-costs", label: "Battery costs", order: WRITER_ORDER.bessCosts, dirty, hash: token,
    save: () => submit(agreed ?? undefined),
    check: async () => {
      const seen = await reconcile();
      return seen.kind === "refused" ? { kind: "not_saved", message: seen.message } : seen;
    },
  } : null);

  const itemized = draft.mode === "ITEMIZED";
  const effective = costs.effective;
  const last = costs.last_run;
  const savedItemized = costs.mode === "ITEMIZED";
  const capexTotalDraft = useMemo(() => draft.capex.reduce((s, r) => s + (Number(r.amount) || 0), 0), [draft]);

  return (
    <section className={framed ? "wsf-panel bess-costs" : "bess-costs"} id="bess-costs" tabIndex={-1} aria-labelledby="bess-costs-title" data-bess-costs={costs.mode}
             data-bess-costs-state={locked ? "unknown" : busy ? "saving" : dirty ? "dirty" : "clean"}>
      <Title id="bess-costs-title">{say("Building and running costs of the battery", "Hard CAPEX and fixed OPEX")} <span className="bess-badge" data-bess-costs-mode={costs.mode}>
        {savedItemized ? say("Cost lines are used", "Itemized lines (saved)") : say("Totals are used", "Total-only (saved)")}</span></Title>
      <p className="bess-note">{say("Give every building cost its kind, its life in years and when it is paid. Nothing is filled in for you.", "Candidate in a closed release. Line names are proposed, editable labels, not approved categories. Nothing is defaulted: each used CAPEX line needs your asset class, book life and payment profile. Save does not Run.")}</p>
      {!costs.readable && <p className="bess-warn" role="alert">{say("The saved cost lines cannot be read. Enter them again before you run.", `The saved cost document cannot be read (${costs.error}). Runs are refused until it is replaced.`)}</p>}

      <dl className="bess-cost-totals" data-bess-cost-totals="true">
        <dt>{say("Building costs in use", "Effective hard CAPEX (Working Copy)")}</dt><dd data-bess-cost-capex={effective?.hard_capex_total_keur ?? ""}>{fmt(effective?.hard_capex_total_keur)} kEUR</dd>
        <dt>{say("Yearly costs in use, first year", "Effective fixed OPEX, year 1")}</dt><dd>{fmt(effective?.fixed_opex_y1_total_keur)} kEUR/year</dd>
        <dt>{say("Costs by use", "Dispatch-variable costs")}</dt><dd>{say(`Running cost by use is ${fmt(variableOm, 6)} €/MWh. It, the electricity bought and the grid fees are on the Battery page.`, `Variable O&M ${fmt(variableOm, 6)} EUR/DC-MWh, charging and auxiliary energy and grid fees per MWh stay in the battery plan above (not cost lines).`)}</dd>
        {savedItemized && <><dt>{say("Totals kept, not used", "Inactive total-only inputs")}</dt><dd data-bess-cost-inactive-total={costs.total_only_reference?.hard_capex_total_keur ?? ""}>
          {fmt(costs.total_only_reference?.hard_capex_total_keur)} kEUR {say("building", "CAPEX")}, {fmt(costs.total_only_reference?.fixed_opex_y1_total_keur)} kEUR/year {say("running", "OPEX: stored, not used")}</dd></>}
      </dl>
      {costs.effective_error && <p className="bess-warn" role="note">{framed ? <PlainText message={costs.effective_error} /> : `The Working Copy cannot be resolved yet: ${costs.effective_error}`}</p>}

      <fieldset disabled={disabled} className="bess-fieldset">
        <legend>{say("Which costs does the run use?", "Cost authority")}</legend>
        <label><input type="radio" name={`bess-cost-mode-${project}`} checked={!itemized} data-bess-cost-mode="TOTAL_ONLY"
          onChange={() => edit((d) => ({ ...d, mode: "TOTAL_ONLY" }))} /> {say("The totals entered below on this page", "Total-only (existing total CAPEX / OPEX inputs; limitation: no categories)")}</label>{" "}
        <label><input type="radio" name={`bess-cost-mode-${project}`} checked={itemized} data-bess-cost-mode="ITEMIZED"
          onChange={() => edit((d) => ({ ...d, mode: "ITEMIZED" }))} /> {say("These cost lines. They replace the totals", "Itemized lines below (replace the totals)")}</label>
      </fieldset>

      <details className="bess-cost-details" open={itemized || savedItemized}>
        <summary>{framed ? `Cost lines${itemized ? "" : " (not used while the totals are used)"}, building costs ${fmt(capexTotalDraft)} k€` : <>{itemized ? "Itemized lines (used when saved)" : "Itemized lines (prepared, not used while total-only)"} · draft CAPEX {fmt(capexTotalDraft)} kEUR</>}</summary>
        <fieldset disabled={disabled} className="bess-fieldset">
          <legend>{say("Building costs. The payments of one line add up to 100 %", "Hard CAPEX lines (kEUR; payment % per construction period, total 100 %)")}</legend>
          <div className="bess-table-scroll"><table className="bess-table bess-cost-table" data-bess-cost-capex-table="true">
            <thead><tr><th scope="col">Line</th><th scope="col">Amount <small>kEUR</small></th><th scope="col">{say("Written off", "Treatment")}</th>
              <th scope="col">{say("Kind", "Asset class")}</th><th scope="col">{say("Life", "Book life")} <small>years</small></th>
              {costs.construction_periods.map((p) => <th key={p.index} scope="col">P{p.index} %<small> {p.start}…{p.end}</small></th>)}
              <th scope="col">Note</th></tr></thead>
            <tbody>{draft.capex.map((r, i) => <tr key={r.id} data-bess-cost-row={r.id}>
              <th scope="row"><input value={r.label} aria-label={`CAPEX line ${i + 1} label`} data-bess-cost-label={r.id}
                onChange={(e) => edit((d) => ({ ...d, capex: d.capex.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)) }))} /></th>
              <td><input inputMode="decimal" value={r.amount} aria-label={`${r.label} amount (kEUR)`} data-bess-cost-amount={r.id} placeholder="not entered"
                onChange={(e) => edit((d) => ({ ...d, capex: d.capex.map((x, j) => (j === i ? { ...x, amount: e.target.value } : x)) }))} /></td>
              <td><select value={r.treatment} aria-label={`${r.label} depreciation treatment`} data-bess-cost-treatment={r.id}
                onChange={(e) => edit((d) => ({ ...d, capex: d.capex.map((x, j) => (j === i ? { ...x, treatment: e.target.value } : x)) }))}>
                <option value="">choose…</option><option value="DEPRECIABLE">{say("Over its life", "Depreciable")}</option>
                <option value="NON_DEPRECIABLE">{say("Never (not available)", "Non-depreciable (not supported)")}</option></select></td>
              <td><select value={r.assetClass} aria-label={`${r.label} asset class`} data-bess-cost-class={r.id}
                onChange={(e) => edit((d) => ({ ...d, capex: d.capex.map((x, j) => (j === i ? { ...x, assetClass: e.target.value } : x)) }))}>
                <option value="">choose…</option>{costs.asset_classes.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}</select></td>
              <td><input inputMode="numeric" value={r.life} aria-label={`${r.label} book life (years)`} data-bess-cost-life={r.id}
                onChange={(e) => edit((d) => ({ ...d, capex: d.capex.map((x, j) => (j === i ? { ...x, life: e.target.value } : x)) }))} /></td>
              {costs.construction_periods.map((p, k) => <td key={p.index}><input inputMode="decimal" value={r.profile[k] ?? ""}
                aria-label={`${r.label} payment % in construction period ${p.index}`} data-bess-cost-profile={`${r.id}:${k}`}
                onChange={(e) => edit((d) => ({ ...d, capex: d.capex.map((x, j) => (j === i ? { ...x, profile: Array.from({ length: periods }, (_, q) => (q === k ? e.target.value : x.profile[q] ?? "")) } : x)) }))} /></td>)}
              <td><input value={r.note} aria-label={`${r.label} note`}
                onChange={(e) => edit((d) => ({ ...d, capex: d.capex.map((x, j) => (j === i ? { ...x, note: e.target.value } : x)) }))} /></td>
            </tr>)}</tbody>
          </table></div>
          {draft.capex.some((r) => r.profile.length !== periods) && <p className="bess-warn" role="note">A saved payment profile does not match the current {periods} construction periods. It is never rescaled: re-enter it.</p>}
        </fieldset>
        <fieldset disabled={disabled} className="bess-fieldset">
          <legend>{say("Yearly costs. The rise applies from the second year", "Fixed OPEX lines (kEUR per year, year 1; annual indexation %)")}</legend>
          <div className="bess-table-scroll"><table className="bess-table bess-cost-table" data-bess-cost-opex-table="true">
            <thead><tr><th scope="col">Line</th><th scope="col">Year 1 <small>kEUR/year</small></th><th scope="col">{say("Yearly rise", "Indexation")} <small>%/year</small></th><th scope="col">Note</th></tr></thead>
            <tbody>{draft.opex.map((r, i) => <tr key={r.id} data-bess-cost-row={r.id}>
              <th scope="row"><input value={r.label} aria-label={`Fixed OPEX line ${i + 1} label`}
                onChange={(e) => edit((d) => ({ ...d, opex: d.opex.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)) }))} /></th>
              <td><input inputMode="decimal" value={r.amount} aria-label={`${r.label} year-1 amount (kEUR per year)`} data-bess-cost-opex={r.id} placeholder="not entered"
                onChange={(e) => edit((d) => ({ ...d, opex: d.opex.map((x, j) => (j === i ? { ...x, amount: e.target.value } : x)) }))} /></td>
              <td><input inputMode="decimal" value={r.index} aria-label={`${r.label} indexation (% per year)`} data-bess-cost-index={r.id}
                onChange={(e) => edit((d) => ({ ...d, opex: d.opex.map((x, j) => (j === i ? { ...x, index: e.target.value } : x)) }))} /></td>
              <td><input value={r.note} aria-label={`${r.label} note`}
                onChange={(e) => edit((d) => ({ ...d, opex: d.opex.map((x, j) => (j === i ? { ...x, note: e.target.value } : x)) }))} /></td>
            </tr>)}</tbody>
          </table></div>
        </fieldset>
        {framed ? <p className="bess-note">Each payment falls into the building period you give it. The life is used for the books and for the profit tax alike.</p> : <>
        <p className="bess-note">{costs.timing_disclosure}</p>
        <p className="bess-note">{costs.tax_life_disclosure}</p></>}
      </details>

      {agreed && <p className="bess-note" role="status" data-bess-cost-agreed="true">Confirmed. Save stores these costs together with the battery.</p>}
      {pendingAck && !agreed && <div className="bess-warn" role="alert" data-bess-cost-ack="true">
        <p><strong>{framed ? `The run will use ${pendingAck.preview.to_mode === "ITEMIZED" ? "the cost lines" : "the totals"}.` : `Conversion ${pendingAck.preview.from_mode} → ${pendingAck.preview.to_mode}.`}</strong> {say("Building costs", "Hard CAPEX")} {fmt(pendingAck.preview.old.hard_capex_total_keur)} → {fmt(pendingAck.preview.new.hard_capex_total_keur)} kEUR
          (difference {fmt(pendingAck.preview.difference.hard_capex_keur)} kEUR); {say("yearly costs", "fixed OPEX")} year 1 {fmt(pendingAck.preview.old.fixed_opex_y1_total_keur)} → {fmt(pendingAck.preview.new.fixed_opex_y1_total_keur)} kEUR/year.</p>
        <LinesSummary lines={pendingAck.preview.old.lines} caption="Before (currently effective)" />
        <LinesSummary lines={pendingAck.preview.new.lines} caption="After (effective once saved)" />
        {!framed && <ul>{pendingAck.preview.notes.map((n) => <li key={n}>{n}</li>)}</ul>}
        <label><input type="checkbox" checked={reviewed} disabled={busy || locked} data-bess-cost-ack-check="true" onChange={(e) => setReviewed(e.target.checked)} /> {say("I compared the amounts, the payments and the lives", "I reviewed this conversion (old total, new total, difference, timing and depreciation)")}</label>{" "}
        <button type="button" className="fm-btn fm-btn-primary" disabled={!reviewed || busy || locked} data-bess-cost-ack-save="true"
          onClick={() => together ? setAgreed(pendingAck.acknowledge) : void submit(pendingAck.acknowledge)}>{say("Use these costs", "Save with this conversion")}</button>{" "}
        <button type="button" className="fm-btn" disabled={busy} onClick={() => { setPendingAck(null); setNote(null); }}>Cancel</button>
      </div>}

      <div className="bess-actions">
        {!framed && <button type="button" className="fm-btn fm-btn-primary" disabled={disabled || !dirty || !!pendingAck} onClick={() => void submit()} data-bess-cost-save="true">
          {busy ? "Saving…" : "Save cost lines"}</button>}
        {locked && <>{" "}<button type="button" className="fm-btn" disabled={busy} onClick={() => void reconcile()} data-bess-cost-verify="true">Check saved state</button></>}
        {blocked && !readOnly && <span className="bess-note">Save or discard the battery input changes above first.</span>}
        {dirty && <span className="bess-note" role="status">Unsaved cost changes</span>}
        {note && <span className={note.tone === "ok" ? "bess-ok" : "bess-err"} role={note.tone === "ok" ? "status" : "alert"} data-bess-cost-note={note.tone}>{framed && note.tone !== "ok" ? <PlainText message={note.text} /> : framed ? "Saved." : note.text}</span>}
      </div>

      <details className="bess-cost-details" data-bess-cost-last-run={last ? last.mode : "none"}>
        <summary>{framed ? "Costs of the last run" : "Last Run cost lines"} {framed ? "" : last ? `(${last.mode === "ITEMIZED" ? "itemized" : "total-only"}, the Run's own record)` : "(no Run yet)"}</summary>
        {last ? <>
          <p className="bess-note">{fmt(last.hard_capex_total_keur)} kEUR {say("building costs", "hard CAPEX")}, {fmt(last.fixed_opex_y1_total_keur)} kEUR/year {say("yearly costs", "fixed OPEX")}. {say("These are the costs of that run, not the ones you edit now.", `${last.limitation ?? ""} This is the committed Run, not the current draft.`)}</p>
          <LinesSummary lines={last} caption={say("Costs used by the last run", "Lines used by the Last Run")} />
        </> : <p className="bess-note">No Run yet: nothing is estimated here.</p>}
      </details>
      {!framed && <details className="bess-cost-details"><summary>Not cost lines (to avoid double counting)</summary>
        <ul>{costs.excluded.map((x) => <li key={x.cost}>{x.cost}: {x.where}</li>)}</ul></details>}
    </section>
  );
}
