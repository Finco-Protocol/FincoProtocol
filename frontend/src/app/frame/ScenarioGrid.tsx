// N-05: scenarios in columns, assumptions in rows. An empty cell is the same as base; a typed 0 is the scenario's own zero. Only what a
// run really uses is a row. The one Save in the header writes every changed scenario together; results come from each scenario's own run.
import { sendSave } from "./oneSave";
import { useCallback, useEffect, useRef, useState } from "react";
import { friendlyMessage } from "../productLanguage";
import { useReportPrecision } from "../ReportPrecision";
import { reportMetric } from "../reportFormatting";
import { useRegisterDiscard, useReportDirty, useReportPending, useSingleFlight } from "../workflow/workflowShared";
import { keepTyped } from "./keepTyped";
import type { StepResult } from "./saveInOrder";
import { type CheckResult, onlyOwnSaves, rememberOwnSave, useSeparateWriter, WRITER_ORDER } from "./writers";

type RowId = string;
interface Cell { own: boolean; value: string | null; text: string; typed: boolean }
interface Metric { raw: number | null; display: string | null; change: string | null }
interface Column {
  id: string; name: string; is_base: boolean; active: boolean; version: string | null; locked: string; problem: string; other: string[];
  cells: Record<RowId, Cell>; result: { state: "NOT_RUN" | "CURRENT" | "OLDER_INPUTS"; ran_at: string | null; metrics: Record<string, Metric> };
}
interface Grid {
  ok: true; read_only: string; content_hash: string; rows: Array<{ id: RowId; label: string; unit: string; typed: boolean; page: string; reset?: boolean }>; columns: Column[];
  metrics: Array<{ key: string; label: string }>; save: { url: string; csrf_token: string; workbook_version: string };
}
type Draft = Record<string, string>;
const KEY = "scenario-grid", URL_ = "/v2/model-react/scenario-grid";
const cellKey = (scenario: string, row: RowId) => `${scenario}|${row}`;
const same = (a: string, b: string) => a === b || (a !== "" && b !== "" && Number(a.replace(",", ".")) === Number(b.replace(",", ".")));
const valid = (v: string) => v === "" || (/^\d+([.,]\d+)?$/.test(v) && Number.isFinite(Number(v.replace(",", "."))));

/** A whole part a scenario holds for itself. Emptied, it is the same as the project again after Save. */
const OWN = "own";
const letGo = (g: Grid, c: Column, row: RowId) => !c.is_base && c.cells[row].own && Boolean(g.rows.find((r) => r.id === row)?.reset);
const draftOf = (g: Grid): Draft => Object.fromEntries(g.columns.filter((c) => !c.is_base).flatMap((c) => g.rows.filter((r) => letGo(g, c, r.id) || (r.typed && c.cells[r.id].typed))
  .map((r) => [cellKey(c.id, r.id), letGo(g, c, r.id) ? OWN : c.cells[r.id].value ?? ""])));

/** The name of a cell for the user. */
const nameIn = (g: Grid | null, key: string) => { const [id, row] = key.split("|");
  return `${g?.columns.find((c) => c.id === id)?.name ?? "Scenario"}, ${g?.rows.find((r) => r.id === row)?.label.toLowerCase() ?? row}`; };

/** What the project itself says now against what stood here when the values were typed: the base cells, and everything else of each typed
 *  scenario. After this page's own save (`own`) the project may differ, because the change was made here; a scenario that is not in use may not. */
function movedUnder(before: Grid, after: Grid, touched: readonly string[], own: boolean, named: readonly string[]): string[] {
  const said: string[] = [], label = (id: RowId) => after.rows.find((r) => r.id === id)?.label.toLowerCase() ?? id;
  const differs = (a: Column | undefined, b: Column | undefined) => after.rows.filter((r) => a?.cells[r.id]?.text !== b?.cells[r.id]?.text || a?.cells[r.id]?.own !== b?.cells[r.id]?.own);
  if (!own) for (const r of differs(before.columns.find((c) => c.is_base), after.columns.find((c) => c.is_base))) {
    said.push(`Base, ${label(r.id)}: was ${before.columns.find((c) => c.is_base)?.cells[r.id]?.text ?? "empty"}, now ${after.columns.find((c) => c.is_base)?.cells[r.id]?.text ?? "empty"}`);
  }
  for (const id of touched) {
    const was = before.columns.find((c) => c.id === id), now = after.columns.find((c) => c.id === id);
    if (!was || !now || was.version === now.version || (own && now.active)) continue;
    const rows = differs(was, now), rest = rows.filter((r) => !named.includes(cellKey(id, r.id)));       // `named`: already shown value by value
    if (!rows.length || rest.length) said.push(`${now.name}: ${rest.map((r) => label(r.id)).join(", ") || "other values"} changed`);
  }
  return said;
}

async function load(project: string): Promise<Grid | { ok: false; message: string }> {
  try {
    const response = await fetch(`${URL_}?project=${encodeURIComponent(project)}`, { credentials: "same-origin", headers: { Accept: "application/json" } });
    const body = await response.json() as Grid | { ok: false; code?: string; message?: string };
    return body.ok ? body : { ok: false, message: friendlyMessage(body.code ?? "", body.message, "The scenarios could not be read.") };
  } catch { return { ok: false, message: "The scenarios could not be read." }; }
}

export function ScenarioGrid({ project, reloadKey, onSaved }: { project: string; reloadKey: string; onSaved: () => void }) {
  const { precision } = useReportPrecision();
  const [grid, setGrid] = useState<Grid | null>(null);
  const [failure, setFailure] = useState("");
  const [saved, setSaved] = useState<Draft>({});
  const [draft, setDraft] = useState<Draft>({});
  const [clashes, setClashes] = useState<string[]>([]);
  // What changed under the typed values, by somebody else. Save waits until the user has looked at it.
  const [moved, setMoved] = useState<string[]>([]);
  // Typed values whose box is gone, because the scenario was removed or its price moved into the contracts. They are shown until the user lets them go.
  const [homeless, setHomeless] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const now = useRef({ saved, draft, grid, clashes }); now.current = { saved, draft, grid, clashes };
  const ticket = useRef(0);
  const singleFlight = useSingleFlight();
  const registerDiscard = useRegisterDiscard();
  const changed = Object.keys(draft).filter((k) => !same(draft[k], saved[k] ?? ""));
  useReportDirty(KEY, changed.length + homeless.length);
  useReportPending(KEY, busy);

  const read = useCallback(async (accept = false): Promise<Grid | null> => {
    const mine = ++ticket.current;
    const next = await load(project);
    if (mine !== ticket.current) return null;
    if (!next.ok) { setFailure(next.message); return null; }
    const theirs = draftOf(next), kept = keepTyped(now.current.saved, now.current.draft, theirs, same), before = now.current.grid;
    const typed = Object.keys(kept.values).filter((k) => k in theirs && !same(kept.values[k], theirs[k]));
    const under = accept || !before || !typed.length ? [] : movedUnder(before, next, Array.from(new Set(typed.map((k) => k.split("|")[0]))), onlyOwnSaves(before.content_hash, next.content_hash), kept.clashes);
    const { saved: had, draft: mine_ } = now.current, gone = Object.keys(mine_).filter((k) => !(k in theirs) && had[k] !== OWN && !same(mine_[k], had[k] ?? "")).map((k) => `${nameIn(before, k)}: yours ${mine_[k] || "empty"}`);
    setHomeless((h) => Array.from(new Set([...h, ...gone])));
    setFailure(""); setGrid(next); setSaved(theirs);
    setDraft(accept ? theirs : Object.fromEntries(Object.entries(kept.values).filter(([k]) => k in theirs)));
    // Reading once more does not answer a question the user has not answered yet.
    setClashes(accept ? [] : Array.from(new Set([...now.current.clashes, ...kept.clashes])).filter((k) => typed.includes(k)));
    setMoved((m) => typed.length && !accept ? Array.from(new Set([...m, ...under])) : []);
    return next;
  }, [project]);
  useEffect(() => { void read(); }, [read, reloadKey]);
  useEffect(() => registerDiscard((keys) => { if (keys.includes(KEY)) { setDraft(now.current.saved); setClashes([]); setMoved([]); setHomeless([]); } }), [registerDiscard]);

  const nameOf = (key: string) => nameIn(grid, key);
  const submitted = useRef<Draft | null>(null);
  const save = async (): Promise<StepResult> => {
    if (!grid) return { kind: "refused", message: "The scenarios are still loading." };
    if (homeless.length) return { kind: "refused", message: `A value you typed has no box in the table any more. ${homeless.join(". ")}. Look at it on the Scenarios page first.` };
    if (clashes.length) return { kind: "refused", message: "Someone else changed the same scenario. Choose which values to use." };
    if (moved.length) return { kind: "refused", message: "The project was changed elsewhere. Look at what changed first." };
    const wrong = changed.find((k) => !valid(draft[k].trim()));
    if (wrong) return { kind: "refused", message: `${nameOf(wrong)}: enter a number of 0 or more, or leave it empty.` };
    return await singleFlight(async (): Promise<StepResult> => {
      setBusy(true);
      submitted.current = Object.fromEntries(changed.map((k) => [k, draft[k]]));      // another page of the same Save may change the other values
      const edits = grid.columns.filter((c) => changed.some((k) => k.startsWith(`${c.id}|`))).map((c) => ({ scenario_id: c.id, version: c.version,
        values: Object.fromEntries(changed.filter((k) => k.startsWith(`${c.id}|`)).map((k) => [k.split("|")[1], draft[k].trim() === "" ? null : Number(draft[k].trim().replace(",", "."))])) }));
      try {
        const response = await sendSave({ key: KEY, hash: grid.content_hash, url: grid.save.url, fields: { workspace_document: { key: "scenarios", value: JSON.stringify({ edits }) } },
          init: { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({ project, csrf_token: grid.save.csrf_token, workbook_version: grid.save.workbook_version, content_hash: grid.content_hash, edits }) } });
        if (response.status >= 500) throw new Error("no usable answer");
        const body = await response.json() as { ok?: boolean; message?: string; reload?: boolean; content_hash?: string };
        if (!response.ok || !body.ok) { if (body.reload) await read(); return { kind: "refused", message: body.message ?? "The scenarios were not saved." }; }
        const fresh = await read(true);
        if (!fresh || !Object.entries(submitted.current ?? {}).every(([k, v]) => same(draftOf(fresh)[k] ?? "", v.trim()))) return { kind: "unknown", message: "The saved scenarios could not be read back." };
        rememberOwnSave(body.content_hash ?? null);
        onSaved();
        return { kind: "saved", hash: fresh.content_hash };
      } catch { return { kind: "unknown", message: "We could not confirm the scenarios." }; } finally { setBusy(false); }
    }) ?? { kind: "refused", message: "The scenarios are being saved." };
  };
  const check = async (): Promise<CheckResult> => {
    const sent = submitted.current, next = await load(project);
    if (!next.ok || !sent) return { kind: "unknown", message: "The saved scenarios could not be read." };
    const theirs = draftOf(next);
    if (Object.entries(sent).every(([k, v]) => same(theirs[k] ?? "", v.trim()))) { rememberOwnSave(next.content_hash); await read(true); onSaved(); return { kind: "saved", hash: next.content_hash }; }
    await read();
    return { kind: "not_saved" };
  };
  useSeparateWriter(grid && !grid.read_only ? { key: KEY, label: "Scenarios", order: WRITER_ORDER.scenarios, dirty: changed.length + homeless.length > 0, hash: grid.content_hash, save, check } : null);

  if (failure && !grid) return <section className="wsf-panel" data-scenario-grid="failed"><p role="alert">{failure} <button type="button" className="fm-btn" onClick={() => void read()}>Try again</button></p></section>;
  if (!grid) return <p role="status">Loading scenarios…</p>;
  const locked = busy || grid.read_only !== "";
  const figure = (m: Metric | undefined) => (m?.display ? reportMetric(m.display, "kEUR", precision) : "Not in this run");
  const notes = grid.columns.filter((c) => c.locked || c.problem);
  return <section className="wsf-panel" data-scenario-grid="ready" aria-label="Scenarios side by side">
    <h2>What each scenario changes</h2>
    <p className="wsf-hint">An empty cell uses the value of the project (base). 0 is a value of its own. Building and running costs are the same in every scenario.</p>
    {grid.read_only && <p>{grid.read_only}</p>}
    {homeless.length > 0 && <div className="wsf-alert" role="alert" data-scenario-homeless="true"><strong>Not saved, and no longer in this table.</strong> {homeless.join(". ")}.{" "}
      Someone removed the scenario, or its price now comes from its contracts. <button type="button" className="fm-btn" data-scenario-leave="true" onClick={() => setHomeless([])}>Leave it out</button></div>}
    {clashes.length + moved.length > 0 && <div className="wsf-alert" role="alert" data-scenario-clash="true"><strong>{clashes.length ? "Changed by someone else too." : "Changed elsewhere while you were typing."}</strong>{" "}
      {[...clashes.map((k) => `${nameOf(k)}: saved now ${saved[k] || "empty"}, yours ${draft[k] || "empty"}`), ...moved].join(". ")}.{" "}
      <button type="button" className="fm-btn" data-scenario-mine="true" onClick={() => { setClashes([]); setMoved([]); }}>Keep mine</button>{" "}
      <button type="button" className="fm-btn" data-scenario-theirs="true" onClick={() => { setDraft((d) => ({ ...d, ...Object.fromEntries((moved.length ? changed : clashes).map((k) => [k, saved[k] ?? ""])) })); setClashes([]); setMoved([]); }}>Use the saved ones</button></div>}
    <div className="wsf-scroll" tabIndex={0} role="region" aria-label="Scenarios, assumptions and results">
      <table className="wsf-table wsf-scenarios"><thead><tr><th scope="col">Assumption</th>{grid.columns.map((c) => <th key={c.id || "base"} scope="col" data-scenario-column={c.name}>{c.name}{c.active && <small> in use</small>}</th>)}</tr></thead>
        <tbody>{grid.rows.map((r) => <tr key={r.id} data-scenario-assumption={r.id}><th scope="row">{r.label}{r.unit && `, ${r.unit}`}</th>
          {grid.columns.map((c) => {
            const cell = c.cells[r.id], key = cellKey(c.id, r.id), typed = draft[key] ?? "";
            if (c.is_base) return <td key="base" className="num"><a href={`#${r.page}`}>{cell.text}</a></td>;
            if (r.typed && cell.typed) return <td key={c.id} data-bad={!valid(typed.trim()) || undefined}><input type="text" inputMode="decimal" className="num" data-scenario-cell={`${c.name}|${r.id}`}
              aria-label={`${r.label}, ${c.name}`} placeholder="Same as base" disabled={locked || c.locked !== ""} value={typed} onChange={(e) => { const v = e.target.value; setDraft((d) => ({ ...d, [key]: v })); }} /></td>;
            if (letGo(grid, c, r.id) && typed === "") return <td key={c.id} data-scenario-cell={`${c.name}|${r.id}`} data-scenario-let-go="true">Same as base after Save{" "}
              <button type="button" className="fm-btn" disabled={locked} aria-label={`Keep ${r.label.toLowerCase()} of ${c.name}`} onClick={() => setDraft((d) => ({ ...d, [key]: OWN }))}>Keep</button></td>;
            return <td key={c.id} data-scenario-cell={`${c.name}|${r.id}`} className={cell.own ? undefined : "is-same"}>{cell.own ? cell.text : cell.typed || r.id !== "price" ? "Same as base" : cell.text}
              {c.active && !locked && !c.locked && <> <a href={`#${r.page}`}>Change</a></>}
              {letGo(grid, c, r.id) && !c.locked && !grid.read_only && <> <button type="button" className="fm-btn" disabled={locked} data-scenario-reset={`${c.name}|${r.id}`}
                aria-label={`Use the project's ${r.label.toLowerCase()} in ${c.name}`} onClick={() => setDraft((d) => ({ ...d, [key]: "" }))}>Same as base</button></>}</td>;
          })}</tr>)}
          {grid.columns.some((c) => c.other.length > 0) && <tr><th scope="row">What-if change</th>{grid.columns.map((c) => <td key={c.id || "base"}>{c.other.join(", ")}</td>)}</tr>}
          <tr className="wsf-group"><th scope="row">Results of the last run</th>{grid.columns.map((c) => <td key={c.id || "base"} data-scenario-result={`${c.name}|${c.result.state}`}>
            {c.result.state === "NOT_RUN" ? "Not run yet" : c.result.state === "CURRENT" ? "Up to date" : "Out of date"}</td>)}</tr>
          {grid.metrics.map((m) => <tr key={m.key} data-scenario-metric={m.key}><th scope="row">{m.label}</th>{grid.columns.map((c) => <td key={c.id || "base"} className="num">
            {c.result.state === "NOT_RUN" ? "—" : figure(c.result.metrics[m.key])}{c.result.metrics[m.key]?.change && !c.is_base && <small> {c.result.metrics[m.key].change}</small>}</td>)}</tr>)}</tbody></table></div>
    <p className="wsf-hint">The small figure is the change from base. It is shown only when both results are up to date. A row without a box is changed on its own page while that scenario is in use; <strong>Same as base</strong> takes the scenario's own version away when you save.</p>
    {notes.map((c) => <p key={c.id} className="wsf-note" data-scenario-locked={c.name}><strong>{c.name}.</strong> {c.locked || c.problem}</p>)}
  </section>;
}
