// Batch C1 — "Standard lines" disclosure on the CAPEX / OPEX line grid.
//
// Opening the panel only READS the server's plan (nothing is written). Adding is a separate, explicitly confirmed command: it creates the
// ticked standard lines at an explicit amount of 0, is saved immediately (it is NOT part of the staged Save changes), never runs the model
// and marks the Last Run out of date. The panel never edits an amount, a timing or an existing line.
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { fetchCostLines } from "../api";
import { addStandardLines, allCreatedPresent, fetchStandardAdditions, groupAddable, selectedAddable, type StandardAdditionsPayload } from "./standardLines";

export interface StandardLinesPanelProps {
  project: string;
  sheet: "capex" | "opex";
  groupLabel: (code: string) => string;
  /** Why adding is not possible right now (refresh in progress, unresolved command, read-only project). */
  disabledReason?: string;
  /** Called after the server confirmed AND the fresh saved lines contain every created line: the grid reloads. */
  onAdded: (count: number) => void;
  /** An UNKNOWN outcome: the grid must lock further line commands until the user reloads. */
  onUnknown: () => void;
  onClose: () => void;
  /** Changes whenever the grid's saved identity changes: the plan and the CAS tokens are then re-read (never reused stale). */
  refreshKey?: string;
}

type Tone = "ok" | "error" | "conflict";

export function StandardLinesPanel({ project, sheet, groupLabel, disabledReason, onAdded, onUnknown, onClose, refreshKey }: StandardLinesPanelProps) {
  const id = useId();
  const [data, setData] = useState<StandardAdditionsPayload | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<{ tone: Tone; text: string } | null>(null);
  const [locked, setLocked] = useState(false);
  const inFlight = useRef(false);
  const [reread, setReread] = useState(0);

  useEffect(() => {
    let alive = true;
    void fetchStandardAdditions(project, sheet).then((res) => {
      if (!alive) return;
      if (res.ok !== true) { setLoadError(res.message || "The standard-line preview could not be loaded. Nothing was changed."); return; }
      setData(res);
      setConfirmed(false);   // a re-read can change the offered set: the explicit confirmation never carries over
      setSelected(new Set(res.plan.rows.filter((r) => r.addable).map((r) => r.code)));   // everything addable is ticked; the user confirms explicitly below
    });
    return () => { alive = false; };
  }, [project, sheet, refreshKey, reread]);

  const groups = useMemo(() => (data ? groupAddable(data.plan.rows) : []), [data]);
  const others = useMemo(() => (data ? data.plan.rows.filter((r) => !r.addable) : []), [data]);
  const codes = data ? selectedAddable(data.plan.rows, selected) : [];
  const baseOf = (group: string) => data?.group_bases?.find((b) => b.group === group)?.value ?? null;
  const blocked = Boolean(disabledReason) || locked || busy || !data?.can_apply;
  const canAdd = !blocked && confirmed && codes.length > 0;

  const toggle = (code: string) => setSelected((prev) => { const next = new Set(prev); if (next.has(code)) next.delete(code); else next.add(code); return next; });

  const add = async () => {
    if (!data || !canAdd || inFlight.current) return;
    inFlight.current = true; setBusy(true); setStatus(null);
    const result = await addStandardLines({ project, sheet, codes, apply: data.apply });
    if (result.kind === "unknown") { setLocked(true); setStatus({ tone: "conflict", text: result.message }); onUnknown(); }
    else if (result.kind === "refused") { setStatus({ tone: "error", text: result.message }); setConfirmed(false); if (result.status === 409) setReread((n) => n + 1); }
    else if (!result.changed) { setStatus({ tone: "ok", text: "Nothing to add: these lines were already in the project. Nothing was changed." }); setConfirmed(false); setReread((n) => n + 1); }
    else {
      const fresh = await fetchCostLines(project, sheet);
      if (fresh.ok === true && allCreatedPresent(result.created, fresh.lines)) { onAdded(result.created.length); }
      else { setLocked(true); setStatus({ tone: "conflict", text: "The outcome is UNKNOWN: the server answered but the saved project could not confirm every new line. Reload to reconcile - a repeat never duplicates a line." }); onUnknown(); }
    }
    inFlight.current = false; setBusy(false);
  };

  return (
    <div className="fm-card ci-stdlines" data-standard-lines={sheet} role="region" aria-label={`Standard ${sheet.toUpperCase()} lines`}>
      <p className="rx-note">Standard {sheet === "capex" ? "CAPEX" : "OPEX"} lines this project does not carry yet. Adding creates the ticked lines at an explicit <strong>0</strong>; existing lines, amounts and timing are not touched.
        {" "}<strong>This is saved immediately, separately from Save changes</strong>, never runs the model and marks the Last Run out of date.</p>
      {!data && !loadError && <p className="fm-info-note" role="status">Loading the standard lines…</p>}
      {loadError && <p className="fm-info-note" role="alert">{loadError}</p>}
      {data && (<>
        {data.refusal && <p className="fm-info-note" role="status" data-standard-refusal="true">{data.refusal}</p>}
        {disabledReason && <p className="fm-info-note" role="status">{disabledReason}</p>}
        {data.group_bases_unavailable && <p className="fm-info-note" role="status" data-standard-bases-unavailable="true">The group base amounts could not be read, so the double-count check is unknown: check the OPEX group base cells before entering amounts.</p>}
        <p className="fm-info-note" role="status" data-standard-summary="true">
          {data.plan.counts.ADD} can be added · {data.plan.counts.PRESENT} already in the project · {data.plan.counts.LABEL_EXISTS_IN_GROUP} covered by a line with the same name · {data.plan.counts.BLOCKED_FIELD_BASE_RETAINED} not addable.
        </p>
        {groups.length > 0 && (
          <div className="ci-paste-scroll">
            <table className="fm-table ci-paste-table" data-standard-table="true">
              <caption className="fm-sr-only">Standard lines that can be added at 0. Nothing has been added yet.</caption>
              <thead><tr><th scope="col"><span className="fm-sr-only">Add</span></th><th scope="col">Code</th><th scope="col">Line</th><th scope="col">Group</th><th scope="col">Starts at</th><th scope="col">Check</th></tr></thead>
              <tbody>
                {groups.flatMap((g) => g.rows.map((r) => (
                  <tr key={r.code} data-standard-row={r.code}>
                    <td><input type="checkbox" checked={selected.has(r.code)} disabled={blocked} aria-label={`Add ${r.label} (${r.code})`} onChange={() => { toggle(r.code); setConfirmed(false); }} /></td>
                    <td><code>{r.code}</code></td><td>{r.label}</td><td>{groupLabel(g.group)}</td>
                    <td className="ci-num">{r.amount_keur === 0 ? "0" : r.amount_keur} k€{r.inflation_pct !== null ? `, ${r.inflation_pct}% inflation` : ""}</td>
                    <td><small>{[r.overlap_note, baseOf(r.parent_group) ? `The group base amount (${baseOf(r.parent_group)} k€) is added to this group's lines: do not enter the same cost in both.` : null].filter(Boolean).join(" ") || "—"}</small></td>
                  </tr>)))}
              </tbody>
            </table>
          </div>)}
        {others.length > 0 && (
          <details className="ci-stdlines-others" data-standard-others="true">
            <summary>Not added ({others.length}): already in the project or not addable</summary>
            <ul>{others.map((r) => <li key={r.code}><code>{r.code}</code> {r.label} — <small>{r.detail}</small></li>)}</ul>
          </details>)}
        <ul className="rx-note">{data.plan.notes.map((n) => <li key={n}>{n}</li>)}</ul>
        <div className="fm-toolbar">
          <label className="ci-stdlines-confirm" htmlFor={`${id}-confirm`}>
            <input id={`${id}-confirm`} type="checkbox" data-standard-confirm="true" checked={confirmed} disabled={blocked || codes.length === 0} onChange={(e) => setConfirmed(e.target.checked)} />
            {" "}I understand: add {codes.length} line{codes.length === 1 ? "" : "s"} at 0 now, saved separately from Save changes.
          </label>
          <button type="button" className="fm-btn fm-btn-primary" data-standard-add="true" disabled={!canAdd} onClick={() => void add()}>
            {busy ? "Adding…" : `Add ${codes.length} line${codes.length === 1 ? "" : "s"} at 0`}
          </button>
          <button type="button" className="fm-btn" data-standard-close="true" onClick={onClose}>Close</button>
        </div>
      </>)}
      {status && <p className="fm-info-note" role={status.tone === "ok" ? "status" : "alert"} data-standard-status={status.tone}>{status.text}</p>}
      {!data && <div className="fm-toolbar"><button type="button" className="fm-btn" data-standard-close="true" onClick={onClose}>Close</button></div>}
    </div>
  );
}
