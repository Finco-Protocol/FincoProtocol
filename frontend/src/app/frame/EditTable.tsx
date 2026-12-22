// B1a: the shared table of the new workspace. Rows, columns and values belong to the page that shows it; the table only knows
// how to type, move, select, paste and open a row. It never saves and never runs.
import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { navigate, parseTsv, type GridModel } from "../editing/grid";
import { WorkflowDialog } from "../workflow/workflowShared";
import { checkPaste, readCell, type CellColumn, type DecimalMark, type PasteCheck } from "./paste";

export interface TableCell {
  /** Text in the unit of the column (percent as 70, not 0.7). */
  value: string;
  error?: string;
  /** Shown as text; the reason is read out with it. */
  fixed?: boolean;
  why?: string;
  choices?: ReadonlyArray<{ value: string; label: string; disabled?: boolean }>;
  /** Shown instead of the value when there is none. */
  empty?: string;
}
export interface TableRow { id: string; name: string; cells: Record<string, TableCell>; isNew?: boolean }
export interface CellChange { rowId: string; columnId: string; value: string; error?: string; typed?: string }

export interface EditTableProps {
  label: string;
  /** Singular noun for buttons: "contract". */
  noun: string;
  columns: readonly CellColumn[];
  rows: readonly TableRow[];
  /** The values stay visible but cannot be changed now (a save or a read is going on). */
  locked: boolean;
  readOnly: boolean;
  onChange: (changes: CellChange[]) => void;
  /** Checked rows of a paste. `at`: first row to fill; null = match by the first column, add the rest. */
  onPaste: (check: PasteCheck, at: number | null) => string | null;
  /** The cursor left a cell: the next edit is a new undo step. */
  onLeave: () => void;
  onUndo: () => void;
  onRedo: () => void;
  onDelete?: (ids: string[]) => void;
  canDelete?: (ids: string[]) => string | null;
  onCopy?: (ids: string[]) => string | null;
  details: (rowId: string) => ReactNode;
  add?: ReactNode;
}

function useNarrow(): boolean {
  const query = "(max-width: 700px)";
  const [narrow, setNarrow] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const list = window.matchMedia(query);
    const on = () => setNarrow(list.matches);
    list.addEventListener("change", on);
    return () => list.removeEventListener("change", on);
  }, []);
  return narrow;
}

/** Keeps what is being typed exactly as typed; after leaving the cell the read value is shown. */
function TextCell({ cell, column, id, label, locked, onChange, onLeave, position }: {
  cell: TableCell; column: CellColumn; id: string; label: string; locked: boolean;
  onChange: (value: string, error: string | undefined, typed: string) => void; onLeave: () => void; position: { r: number; c: number } | null;
}) {
  const [typed, setTyped] = useState<string | null>(null);
  const own = useRef(cell.value);
  // Undo, a paste or a new saved value replaces what was typed.
  useEffect(() => { if (cell.value !== own.current) { own.current = cell.value; setTyped(null); } }, [cell.value]);
  return <input id={id} type="text" autoComplete="off" aria-label={label} title={cell.error} inputMode={column.kind === "number" || column.kind === "percent" ? "decimal" : undefined}
    placeholder={cell.empty} readOnly={locked} value={typed ?? cell.value} aria-invalid={cell.error ? true : undefined} aria-describedby={cell.error ? `${id}-e` : undefined}
    data-cell={column.id} data-r={position?.r} data-c={position?.c}
    onChange={(e) => {
      const text = e.target.value;
      setTyped(text);
      const read = readCell(column, text, "typed");
      if (read.ok) { own.current = read.value; onChange(read.value, undefined, text); }
      else { own.current = text; onChange("", read.message, text); }
    }}
    onBlur={() => { if (!cell.error) setTyped(null); onLeave(); }} />;
}

export function EditTable(props: EditTableProps) {
  const { columns, rows, locked, readOnly, noun } = props;
  const narrow = useNarrow();
  const uid = useId().replace(/:/g, "");
  const root = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [message, setMessage] = useState<{ text: string; error: boolean } | null>(null);
  const [bulk, setBulk] = useState<{ column: string; text: string }>({ column: "", text: "" });
  const [paste, setPaste] = useState<{ text: string; mark: DecimalMark | null; at: { row: number; col: number } | null } | null>(null);
  const [removing, setRemoving] = useState(false);
  const [removingIds, setRemovingIds] = useState<string[]>([]);

  const ids = rows.map((r) => r.id);
  const chosen = ids.filter((id) => selected.has(id));
  const openRow = rows.find((r) => r.id === open) ?? null;
  const toggle = (id: string) => setSelected((prev) => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next; });

  const model: GridModel = { columns: columns.map((c) => c.id),
    rows: rows.map((r) => ({ id: r.id, editable: Object.fromEntries(columns.map((c) => [c.id, !readOnly && !r.cells[c.id]?.fixed])) })) };
  const focusCell = (r: number, c: number) => {
    const el = root.current?.querySelector<HTMLElement>(`[data-r="${r}"][data-c="${c}"]`);
    el?.focus(); if (el instanceof HTMLInputElement) el.select();
  };
  const onKeyDown = (event: React.KeyboardEvent) => {
    const el = event.target as HTMLElement;
    if (el.dataset?.r === undefined) return;
    const mod = (event.ctrlKey || event.metaKey) && !event.altKey;
    const key = event.key.toLowerCase();
    if (mod && key === "z") { event.preventDefault(); if (event.shiftKey) props.onRedo(); else props.onUndo(); return; }
    if (mod && key === "y") { event.preventDefault(); props.onRedo(); return; }
    // Tab keeps the browser's own order (it also reaches Open and the selection box); Enter and the arrows stay in the column.
    if (event.key === "Tab") return;
    const result = navigate(model, { row: Number(el.dataset.r), col: Number(el.dataset.c) }, { key: event.key, shiftKey: event.shiftKey, altKey: event.altKey,
      ctrlKey: event.ctrlKey, metaKey: event.metaKey, isComposing: event.nativeEvent.isComposing, target: { tagName: el.tagName, type: (el as HTMLInputElement).type } });
    if (result.kind === "move") { event.preventDefault(); focusCell(result.to.row, result.to.col); }
    else if (result.kind === "stay") event.preventDefault();
  };
  const onPasteEvent = (event: React.ClipboardEvent) => {
    const el = event.target as HTMLElement;
    if (el.dataset?.r === undefined || readOnly || locked) return;
    const text = event.clipboardData.getData("text/plain");
    const block = parseTsv(text);
    if (block.length <= 1 && (block[0]?.length ?? 0) <= 1) return;      // one value pastes as ordinary text
    event.preventDefault();
    setPaste({ text, mark: null, at: { row: Number(el.dataset.r), col: Number(el.dataset.c) } });
  };

  const applyBulk = () => {
    const column = columns.find((c) => c.id === bulk.column);
    if (!column) { setMessage({ text: "Choose what to change.", error: true }); return; }
    const read = readCell(column, bulk.text, "typed");
    if (!read.ok) { setMessage({ text: read.message, error: true }); return; }
    const closed = rows.filter((r) => selected.has(r.id) && (r.cells[column.id]?.fixed || r.cells[column.id]?.choices?.find((c) => c.value === read.value)?.disabled));
    if (closed.length) { setMessage({ text: `${column.label} cannot be changed for ${closed.map((r) => r.name).join(", ")}. Nothing was changed.`, error: true }); return; }
    props.onLeave();
    props.onChange(chosen.map((rowId) => ({ rowId, columnId: column.id, value: read.value, typed: bulk.text })));
    props.onLeave();
    setMessage({ text: `${column.label} set for ${chosen.length} ${noun}${chosen.length === 1 ? "" : "s"}. Not saved yet.`, error: false });
  };
  const remove = (which: string[]) => {
    const why = props.canDelete?.(which) ?? null;
    if (why) { setMessage({ text: why, error: true }); return; }
    setRemovingIds(which); setRemoving(true);
  };
  const copy = (which: string[]) => { const why = props.onCopy?.(which) ?? null; setMessage(why ? { text: why, error: true } : { text: "Copied. Not saved yet.", error: false }); };

  const control = (row: TableRow, column: CellColumn, at: { r: number; c: number } | null, prefix: string) => {
    const cell = row.cells[column.id] ?? { value: "" };
    const id = `${uid}-${prefix}-${ids.indexOf(row.id)}-${column.id}`;
    const label = `${column.label}, ${row.name || `new ${noun}`}`;
    const change = (value: string, error?: string, typed?: string) => { setMessage(null); props.onChange([{ rowId: row.id, columnId: column.id, value, error, typed }]); };
    const shown = column.kind === "choice" ? (cell.choices ?? column.choices)?.find((c) => c.value === cell.value)?.label ?? cell.value : cell.value;
    return <>
      {cell.fixed || readOnly
        ? <span className="wsf-fixed" data-cell={column.id} title={cell.why}>{shown || cell.empty || "—"}</span>
        : column.kind === "choice"
          ? <select id={id} aria-label={label} value={cell.value} disabled={locked} data-cell={column.id} data-r={at?.r} data-c={at?.c} aria-invalid={cell.error ? true : undefined}
              aria-describedby={cell.error ? `${id}-e` : undefined} onBlur={props.onLeave} onChange={(e) => change(e.target.value)}>
              {(cell.choices ?? column.choices ?? []).map((c) => <option key={c.value} value={c.value} disabled={"disabled" in c ? c.disabled : undefined}>{c.label}</option>)}</select>
          : <TextCell cell={cell} column={column} id={id} label={label} locked={locked} position={at} onLeave={props.onLeave} onChange={change} />}
      {cell.error && <small id={`${id}-e`} className="wsf-cell-error">{cell.error}</small>}
    </>;
  };

  const close = useCallback((id: string) => { setOpen(null); window.setTimeout(() => root.current?.querySelector<HTMLElement>(`[data-open-row="${CSS.escape(id)}"]`)?.focus(), 0); }, []);
  const panel = openRow && (
    <div role="group" className="wsf-side" aria-label={`Details of ${openRow.name || `new ${noun}`}`} data-table-details={openRow.name}
      onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); close(openRow.id); } }}>
      <div className="wsf-side-head"><h3>{openRow.name || `New ${noun}`}</h3><button type="button" className="fm-btn" onClick={() => close(openRow.id)}>Close</button></div>
      {narrow && <div className="wsf-form">{columns.map((c) => <div key={c.id} className="wsf-form-row"><span aria-hidden="true">{c.label}</span>{control(openRow, c, null, "f")}</div>)}</div>}
      {props.details(openRow.id)}
      {!readOnly && <div className="wsf-side-foot">
        {props.onCopy && <button type="button" className="fm-btn" disabled={locked} onClick={() => copy([openRow.id])}>Copy</button>}
        {props.onDelete && <button type="button" className="fm-btn" disabled={locked} data-delete-row="true" onClick={() => remove([openRow.id])}>Delete</button>}
      </div>}
    </div>);

  return (
    <div className={openRow ? "wsf-table-area is-open" : "wsf-table-area"} data-edit-table={noun} ref={root}>
      <div className="wsf-table-main">
        {narrow ? (
          <ul className="wsf-list">{rows.map((row) => {
            const bad = Object.values(row.cells).some((c) => c.error);
            return <li key={row.id}><button type="button" data-open-row={row.id} aria-expanded={open === row.id} onClick={() => setOpen(open === row.id ? null : row.id)}>
              <strong>{row.name || `New ${noun}`}</strong>{bad && <em>To fix</em>}
              <span>{columns.slice(1).map((c) => {
                const cell = row.cells[c.id];
                const text = c.kind === "choice" ? (cell?.choices ?? c.choices)?.find((o) => o.value === cell?.value)?.label ?? "" : cell?.value ?? "";
                return text ? (c.kind === "choice" || c.kind === "date" ? text : `${c.label} ${text}`) : "";
              }).filter(Boolean).join(" · ")}</span></button></li>;
          })}</ul>
        ) : (
          <div className="wsf-scroll" role="region" aria-label={props.label} tabIndex={0}>
            <table className="wsf-table" onKeyDown={onKeyDown} onPaste={onPasteEvent} onFocus={props.onLeave}>
              <thead><tr>{columns.map((c) => <th key={c.id} scope="col" data-kind={c.kind}>{c.label}</th>)}<th scope="col">Details</th>
                {!readOnly && <th scope="col"><input type="checkbox" aria-label={`Choose every ${noun}`} checked={chosen.length > 0 && chosen.length === ids.length}
                  onChange={() => setSelected(chosen.length === ids.length ? new Set() : new Set(ids))} /></th>}</tr></thead>
              <tbody>{rows.map((row, r) => (
                <tr key={row.id} data-row={row.name} data-new={row.isNew || undefined} aria-selected={selected.has(row.id) || undefined}>
                  {columns.map((c, ci) => ci === 0 ? <th key={c.id} scope="row" data-bad={row.cells[c.id]?.error ? true : undefined}>{control(row, c, { r, c: ci }, "t")}</th>
                    : <td key={c.id} data-kind={c.kind} data-bad={row.cells[c.id]?.error ? true : undefined}>{control(row, c, { r, c: ci }, "t")}</td>)}
                  <td><button type="button" className="wsf-link" data-open-row={row.id} aria-expanded={open === row.id} aria-label={`Details of ${row.name || `new ${noun}`}`}
                    onClick={() => setOpen(open === row.id ? null : row.id)}>{open === row.id ? "Close" : "Open"}</button></td>
                  {!readOnly && <td><input type="checkbox" aria-label={`Choose ${row.name || `new ${noun}`}`} checked={selected.has(row.id)} onChange={() => toggle(row.id)} /></td>}
                </tr>))}</tbody>
            </table>
          </div>)}
        {!readOnly && <div className="wsf-table-foot">
          {props.add}
          <button type="button" className="fm-btn" disabled={locked} data-paste-open="true" onClick={() => setPaste({ text: "", mark: null, at: null })}>Paste from Excel</button>
        </div>}
        {!readOnly && chosen.length > 0 && !narrow && <div className="wsf-bulk" role="group" aria-label={`Change ${chosen.length} chosen`} data-bulk={chosen.length}>
          <strong>{chosen.length} chosen</strong>
          <label>Change <select value={bulk.column} onChange={(e) => setBulk({ column: e.target.value, text: "" })}><option value="">Choose</option>
            {columns.slice(1).map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}</select></label>
          <label>to {(() => { const c = columns.find((x) => x.id === bulk.column);
            return c?.kind === "choice" ? <select value={bulk.text} onChange={(e) => setBulk({ ...bulk, text: e.target.value })}><option value="">Choose</option>
              {c.choices?.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select>
              : <input type="text" value={bulk.text} onChange={(e) => setBulk({ ...bulk, text: e.target.value })} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); applyBulk(); } }} />; })()}</label>
          <button type="button" className="fm-btn" disabled={locked || bulk.text.trim() === ""} data-bulk-apply="true" onClick={applyBulk}>Change {chosen.length}</button>
          {props.onCopy && <button type="button" className="fm-btn" disabled={locked} onClick={() => copy(chosen)}>Copy</button>}
          {props.onDelete && <button type="button" className="fm-btn" disabled={locked} data-bulk-delete="true" onClick={() => remove(chosen)}>Delete</button>}
        </div>}
        {message && <p className={message.error ? "wsf-alert" : "wsf-ok"} role={message.error ? "alert" : "status"} data-table-message={message.error ? "error" : "ok"}>{message.text}</p>}
      </div>
      {panel}
      {paste && <PastePanel paste={paste} columns={columns} rows={rows} noun={noun} onText={(text) => setPaste({ ...paste, text })} onMark={(mark) => setPaste({ ...paste, mark })}
        onCancel={() => setPaste(null)} onApply={(check) => {
          props.onLeave();
          const why = props.onPaste(check, paste.at ? paste.at.row : null);
          props.onLeave();
          if (why) return why;
          setPaste(null); setMessage({ text: `${check.rows.length} row${check.rows.length === 1 ? "" : "s"} pasted. Not saved yet.`, error: false });
          return null;
        }} />}
      {removing && <WorkflowDialog title={`Delete ${removingIds.length === 1 ? `"${rows.find((r) => r.id === removingIds[0])?.name || `new ${noun}`}"` : `${removingIds.length} ${noun}s`}?`}
        description="It is removed from the table now and from the project when you save. Undo brings it back." confirmLabel="Delete" danger
        onCancel={() => setRemoving(false)} onConfirm={() => { setRemoving(false); setSelected(new Set()); if (open && removingIds.includes(open)) setOpen(null); props.onLeave(); props.onDelete?.(removingIds); props.onLeave(); }} />}
    </div>
  );
}

/** Shows what would be entered, cell by cell, before anything changes. */
function PastePanel({ paste, columns, rows, noun, onText, onMark, onCancel, onApply }: {
  paste: { text: string; mark: DecimalMark | null; at: { row: number; col: number } | null }; columns: readonly CellColumn[]; rows: readonly TableRow[]; noun: string;
  onText: (text: string) => void; onMark: (mark: DecimalMark) => void; onCancel: () => void; onApply: (check: PasteCheck) => string | null;
}) {
  const [refusal, setRefusal] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const title = useId();
  useEffect(() => {
    opener.current = document.activeElement as HTMLElement | null;
    (box.current?.querySelector("textarea") ?? box.current)?.focus();
    return () => { const back = opener.current; if (back && document.contains(back)) back.focus(); };
  }, []);
  const check = paste.text.trim() === "" ? null : checkPaste(paste.text, columns, paste.mark, paste.at?.col ?? 0);
  const first = check ? check.rows.flatMap((r, i) => Object.entries(r.cells).filter(([, c]) => c.error).map(([id, c]) => `Row ${i + 1}, ${columns.find((x) => x.id === id)?.label ?? "extra column"}: ${c.error}`))[0] : undefined;
  const past = paste.at !== null && check !== null && paste.at.row + check.rows.length > rows.length;
  const problem = check?.fatal ?? first ?? (past ? "The pasted rows go past the end of the table. Use Paste from Excel to add rows." : null);
  const keys = (event: React.KeyboardEvent) => {
    if (event.key === "Escape") { event.stopPropagation(); onCancel(); return; }
    if (event.key !== "Tab") return;
    const stops = Array.from(box.current?.querySelectorAll<HTMLElement>("button:not(:disabled), textarea, input:not(:disabled), [tabindex='0']") ?? []);
    const a = stops[0], b = stops[stops.length - 1];
    if (event.shiftKey && document.activeElement === a) { event.preventDefault(); b?.focus(); }
    else if (!event.shiftKey && document.activeElement === b) { event.preventDefault(); a?.focus(); }
  };
  return (
    <div className="wsf-backdrop" onKeyDown={keys}>
      <div ref={box} className="wsf-dialog" role="dialog" aria-modal="true" aria-labelledby={title} tabIndex={-1} data-paste-check="true">
        <h2 id={title}>Check the pasted rows</h2>
        {paste.at === null && <label className="wsf-paste-text">Copy the rows in Excel and paste them here. Column names are optional.
          <textarea rows={4} value={paste.text} data-paste-text="true" onChange={(e) => { setRefusal(null); onText(e.target.value); }} /></label>}
        {check && (check.needsMark || paste.mark) && <fieldset className="wsf-mark" data-paste-mark={paste.mark ?? "ask"}><legend>Decimal mark in this text</legend>
          <label><input type="radio" name="wsf-mark" checked={paste.mark === ","} onChange={() => onMark(",")} /> Comma: 1.234,5</label>
          <label><input type="radio" name="wsf-mark" checked={paste.mark === "."} onChange={() => onMark(".")} /> Point: 1,234.5</label></fieldset>}
        {check && !check.fatal && <div className="wsf-scroll" role="region" aria-label="Pasted rows" tabIndex={0}><table className="wsf-table wsf-check">
          <thead><tr>{paste.at === null && <th scope="col">Row</th>}{check.columns.map((id) => <th key={id} scope="col">{columns.find((c) => c.id === id)?.label}</th>)}</tr></thead>
          <tbody>{check.rows.map((row, i) => {
            const name = row.cells[columns[0].id]?.value ?? "";
            return <tr key={i}>{paste.at === null && <td>{name !== "" && rows.some((r) => r.name === name) ? "Change" : `New ${noun}`}</td>}
              {[...check.columns, ...Object.keys(row.cells).filter((k) => k.startsWith("extra-"))].map((id) => { const cell = row.cells[id]; const column = columns.find((c) => c.id === id);
                return <td key={id} data-bad={cell?.error ? true : undefined} title={cell?.error}>{cell?.error ? cell.raw : column?.choices?.find((c) => c.value === cell?.value)?.label ?? cell?.value ?? ""}
                  {cell?.error && <span className="fm-sr-only"> {cell.error}</span>}</td>; })}</tr>;
          })}</tbody></table></div>}
        {(problem || refusal) && <p className="wsf-alert" role="alert" data-paste-problem="true">{refusal ?? problem} Nothing was entered.</p>}
        <div className="wsf-dialog-foot"><button type="button" className="fm-btn fm-btn-primary" disabled={!check || Boolean(problem)} data-paste-apply="true"
          onClick={() => { if (check) setRefusal(onApply(check)); }}>Enter {check && !check.fatal ? check.rows.length : ""} row{check?.rows.length === 1 ? "" : "s"}</button>
          <button type="button" className="fm-btn" onClick={onCancel}>Cancel</button></div>
      </div>
    </div>
  );
}
