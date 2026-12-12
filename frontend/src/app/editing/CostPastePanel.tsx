// Batch C2 — "Paste rows" review panel for the CAPEX / OPEX line grid.
//
// A disclosure under the grid toolbar.  Everything here is local state: pasting, choosing the unit / number format and reading the
// preview send NOTHING to the server.  "Stage" hands the ready rows to the grid, which stages them in the shared pending-change store
// (the same store, review drawer, undo and Save Changes as typing in a cell).  Unmatched rows are only LISTED: creating a line is a
// separate, immediately saved command (the Add line form) that cannot join the atomic batch.  Timing is shown, never changed.
import { useId, useMemo, useState } from "react";
import { PASTE_MAX_CHARS, PASTE_MAX_ROWS, planCostPaste, type PasteDecimalMark, type PastePreview, type PasteRowStatus, type PasteTarget, type PasteUnit, type PreviewRow } from "./costPaste";

const STATUS_TEXT: Record<PasteRowStatus, string> = {
  ready: "Will stage", unchanged: "Unchanged", blank: "Missing amount", invalid: "Invalid", unknown_group: "Unknown group",
  ambiguous: "Ambiguous", duplicate: "Duplicate", no_match: "Needs creation", not_editable: "Not editable", undeclared: "Declare unit",
};

export interface CostPastePanelProps {
  sheet: "capex" | "opex";
  targets: ReadonlyArray<PasteTarget>;
  knownGroups: ReadonlyArray<string>;
  /** Shown beside each matched row (existing saved timing summary); omitted for OPEX where timing is the yearly series. */
  timingOf?: (targetId: string) => string;
  /** The paste is read-only while the grid cannot stage (read-only project, unresolved command, refresh in progress). */
  disabledReason?: string;
  /** Hands the ready rows to the grid (which stages them and closes the panel); `needCreation` = rows still needing an explicit Add line. */
  onStage: (rows: PreviewRow[], needCreation: number) => void;
  onClose: () => void;
}

export function CostPastePanel({ sheet, targets, knownGroups, timingOf, disabledReason, onStage, onClose }: CostPastePanelProps) {
  const id = useId();
  const [text, setText] = useState("");
  const [unit, setUnit] = useState<PasteUnit | "">("");
  const [mark, setMark] = useState<PasteDecimalMark | "">("");
  // The parent rebuilds these arrays every render: key the (up to 100k-character) parse on their content instead.
  const targetsKey = JSON.stringify(targets), groupsKey = knownGroups.join("|");
  const preview: PastePreview = useMemo(
    () => planCostPaste(text, targets, { unit: unit || null, decimalMark: mark || null, knownGroups }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [text, targetsKey, unit, mark, groupsKey]);
  const stage = () => {
    if (disabledReason || !preview.canStage) return;
    const ready = preview.rows.filter((r) => r.status === "ready");
    onStage(ready, preview.counts.no_match);
  };
  const unitLabel = sheet === "opex" ? "k€ per year" : "k€";
  return (
    <div className="fm-card ci-paste" data-cost-paste={sheet} role="region" aria-label={`Paste ${sheet.toUpperCase()} rows`}>
      <p className="rx-note">Paste rows from a spreadsheet: <strong>description</strong>, <strong>amount</strong> and (optional) <strong>group code</strong>, e.g. <code>C.01</code>. Only saved lines are matched; blank is never 0; nothing is sent to the server or saved here. Amounts are stored in {unitLabel}.</p>
      <div className="ci-paste-controls">
        <label htmlFor={`${id}-text`} className="fm-field-label">Pasted rows (up to {PASTE_MAX_ROWS} rows)</label>
        <textarea id={`${id}-text`} className="fm-input ci-paste-text" rows={5} spellCheck={false} maxLength={PASTE_MAX_CHARS + 1}
                  data-cost-paste-text="true" value={text} disabled={Boolean(disabledReason)} aria-describedby={`${id}-summary`}
                  onChange={(e) => setText(e.target.value)} />
        <label htmlFor={`${id}-unit`} className="fm-field-label">Unit of the pasted amounts</label>
        <select id={`${id}-unit`} className="fm-input" data-cost-paste-unit="true" value={unit} disabled={Boolean(disabledReason)} onChange={(e) => setUnit(e.target.value as PasteUnit | "")}>
          <option value="">Select the unit…</option>
          <option value="kEUR">k€ (thousand euro)</option>
          <option value="EUR">€ (euro)</option>
        </select>
        <label htmlFor={`${id}-mark`} className="fm-field-label">Number format</label>
        <select id={`${id}-mark`} className="fm-input" data-cost-paste-mark="true" value={mark} disabled={Boolean(disabledReason)} onChange={(e) => setMark(e.target.value as PasteDecimalMark | "")}>
          <option value="">Select the number format…</option>
          <option value=".">1,234.56 (dot is the decimal mark)</option>
          <option value=",">1.234,56 (comma is the decimal mark)</option>
        </select>
      </div>
      {disabledReason && <p className="fm-info-note" role="status">{disabledReason}</p>}
      <div id={`${id}-summary`} className="fm-info-note" role="status" data-cost-paste-summary="true">
        {preview.fatal ? preview.fatal : <>
          {!preview.declared && <strong>Choose the unit and the number format to read the amounts. </strong>}
          {preview.rows.length} row{preview.rows.length === 1 ? "" : "s"} read ({preview.delimiter === "tab" ? "tab" : preview.delimiter}-separated{preview.headerRow ? ", header recognised" : ""}) · {preview.ready} will stage · {preview.counts.unchanged} unchanged · {preview.counts.blank} missing · {preview.counts.no_match} need creation · {preview.blocking} blocking.
          {preview.totals && <> Affected lines: {preview.totals.before} → {preview.totals.after} k€ (change {preview.totals.delta}). Saved lines only; calculated groups and timing are not included.</>}
        </>}
      </div>
      {preview.rows.length > 0 && (
        <div className="ci-paste-scroll">
          <table className="fm-table ci-paste-table" data-cost-paste-table="true">
            <caption className="fm-sr-only">Preview of the pasted rows. Nothing has been staged or saved.</caption>
            <thead><tr><th scope="col">#</th><th scope="col">Description</th><th scope="col">Group</th><th scope="col">Saved ({unitLabel})</th><th scope="col">Pasted ({unitLabel})</th>{timingOf && <th scope="col">Timing (unchanged)</th>}<th scope="col">Result</th></tr></thead>
            <tbody>
              {preview.rows.map((r) => (
                <tr key={r.index} data-paste-status={r.status}>
                  <td>{r.index}</td><td>{r.label || "—"}</td><td>{r.group ?? "—"}</td>
                  <td className="ci-num">{r.oldKeur ?? "—"}</td><td className="ci-num">{r.newKeur ?? (r.amountText || "—")}</td>
                  {timingOf && <td>{r.targetId ? timingOf(r.targetId) : "—"}</td>}
                  <td><span className={`ws2-chip ${r.status === "ready" ? "ws2-chip-changed" : ""}`}>{STATUS_TEXT[r.status]}</span> <small>{r.message}</small></td>
                </tr>))}
            </tbody>
          </table>
        </div>)}
      <div className="fm-toolbar">
        <button type="button" className="fm-btn fm-btn-primary" data-cost-paste-stage="true" disabled={Boolean(disabledReason) || !preview.canStage} aria-describedby={preview.canStage || preview.fatal ? undefined : `${id}-why`} onClick={stage}>
          {preview.ready ? `Stage ${preview.ready} change${preview.ready === 1 ? "" : "s"}` : "Stage changes"}
        </button>
        <button type="button" className="fm-btn" disabled={text === ""} onClick={() => setText("")}>Clear</button>
        <button type="button" className="fm-btn" data-cost-paste-close="true" onClick={onClose}>Close</button>
        {!preview.canStage && !preview.fatal && <small id={`${id}-why`} className="rx-note">{preview.stageBlockedReason}</small>}
      </div>
    </div>
  );
}
