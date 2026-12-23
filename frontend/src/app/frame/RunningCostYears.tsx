// B1b: running costs by year in the new workspace. One row per cost line: its first and last year, and the amount of every year of
// operation. An empty year follows the first-year amount and its yearly rise; a typed one replaces it for that year. All figures come
// from the server; the one Save in the header writes them.
import { sendSave } from "./oneSave";
import { useCallback, useEffect, useRef, useState } from "react";
import { groupDisplayName } from "../costGroupDisplay";
import { showKeur } from "../costAmounts";
import { useReportPrecision } from "../ReportPrecision";
import { FriendlyError } from "../productLanguage";
import { loadOpexAnnualEditor, loadOpexLineYears, type AnnualExceptionsMeta, type Failure, type LineRow, type Payload } from "../projection/OpexLineYears";
import { useRegisterDiscard, useReportDirty, useReportPending, useSingleFlight } from "../workflow/workflowShared";
import { amountKey, asStored, changedKeys, draftFrom, errorOf, firstKey, isUsed, lastKey, sameText, setAside, toRequest, yearsOf, type ActiveYears, type Draft } from "./costYears";
import { keepTyped } from "./keepTyped";
import type { StepResult } from "./saveInOrder";
import { type CheckResult, rememberOwnSave, useSeparateWriter, WRITER_ORDER } from "./writers";

type Editor = AnnualExceptionsMeta & { active_years?: ActiveYears[]; operating_years?: number | null; /** The kind of document this page writes when it joins the one Save. */ document_schema: string };
type Line = LineRow & { inherited_values?: Array<number | null> };
const KEY = "opex-years";
const lineKeyOf = (l: LineRow) => l.business_code ?? l.sub_line_id;
const list = (years: number[]) => (years.length === 1 ? `year ${years[0]}` : `years ${years.slice(0, -1).join(", ")} and ${years[years.length - 1]}`);

export function RunningCostYears({ project, reloadKey, onSaved }: { project: string; reloadKey: number; onSaved: () => void }) {
  const { precision } = useReportPrecision();
  const [data, setData] = useState<Payload | null>(null);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [saved, setSaved] = useState<Draft>({});
  const [draft, setDraft] = useState<Draft>({});
  const [clash, setClash] = useState<string | null>(null);
  const [asking, setAsking] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const singleFlight = useSingleFlight();
  const registerDiscard = useRegisterDiscard();
  const now = useRef({ saved, draft }); now.current = { saved, draft };
  const ticket = useRef(0);
  const changed = changedKeys(saved, draft);
  useReportDirty(KEY, changed.length);
  useReportPending(KEY, busy);

  const horizon = editor?.operating_years ?? data?.years.length ?? 0;
  // Years of operation, and later ones only while an amount is still stored there: it has to be cleared before the next Save.
  const shown = (data?.years ?? []).map((y, i) => [y, i] as const).filter(([y]) => y <= horizon || [...Object.keys(saved), ...Object.keys(draft)].some((k) => k.startsWith("y|") && k.endsWith(`|${y}`)));
  const lines: Line[] = (data?.groups ?? []).flatMap((g) => g.lines);
  const nameOf = (key: string) => { const [, line, year] = key.split("|"); const label = lines.find((l) => lineKeyOf(l) === line)?.label ?? line;
    return key.startsWith("y|") ? `${label}, year ${year}` : `${label}, ${key.startsWith("f|") ? "first" : "last"} year`; };

  /** Reads the saved project again. Everything typed here stays; a value changed on both sides stops the Save until the user chooses. */
  const read = useCallback(async (accept = false): Promise<Editor | null> => {
    const mine = ++ticket.current;
    const [rows, next] = await Promise.all([loadOpexLineYears(project), loadOpexAnnualEditor(project) as Promise<Editor | null>]);
    if (mine !== ticket.current) return null;
    if (!("years" in rows)) { setFailure(rows); return null; }
    const theirs = draftFrom(next?.overrides ?? [], next?.active_years ?? []);
    const { values, clashes } = keepTyped(now.current.saved, now.current.draft, theirs, sameText);
    setFailure(null); setData(rows); setEditor(next); setSaved(theirs);
    setDraft(accept ? theirs : values);
    if (accept) setClash(null);
    else if (clashes.length) setClash(clashes.join("\n"));
    return next;
  }, [project]);
  useEffect(() => { void read(); }, [read, reloadKey]);
  useEffect(() => registerDiscard((keys) => { if (keys.includes(KEY)) { setDraft(now.current.saved); setClash(null); setAsking(null); } }), [registerDiscard]);

  /** Years of lines that were switched off later: a run is refused while they are saved, so they are named and removed with one click. */
  const unused = lines.length ? Array.from(new Set(Object.keys(draft).filter((k) => (draft[k] ?? "").trim() !== "").map((k) => k.split("|")[1]))).filter((line) => !lines.some((l) => lineKeyOf(l) === line)) : [];
  const faults = [...changed, ...Object.keys(draft).filter((k) => k.startsWith("y|") && !changed.includes(k) && Number(k.split("|")[2]) > horizon)].filter((k) => errorOf(draft, k, horizon) !== null);
  /** Lines whose new first and last year leave out an amount entered by hand; the user agrees before anything is saved. */
  const agreed = useRef(new Set<string>());
  const asides = lines.map(lineKeyOf).filter((line) => (changed.includes(firstKey(line)) || changed.includes(lastKey(line))) && setAside(draft, line, horizon).length > 0);
  const agreement = (line: string) => `${line}|${draft[firstKey(line)] ?? ""}|${draft[lastKey(line)] ?? ""}|${setAside(draft, line, horizon).map((s) => s.year).join()}`;
  const open = asides.filter((line) => !agreed.current.has(agreement(line)));

  const submitted = useRef<{ draft: Draft; saved: Draft } | null>(null);
  const save = async (): Promise<StepResult> => {
    if (!editor || !data) return { kind: "refused", message: "The running costs by year are still loading." };
    if (clash) return { kind: "refused", message: "Someone else changed the same running costs. Choose which values to use." };
    if (faults.length) return { kind: "refused", message: `${nameOf(faults[0])}: ${errorOf(draft, faults[0], horizon)}` };
    if (unused.length) return { kind: "refused", message: "Costs that are no longer used still have amounts by year. Remove them under Running costs by year." };
    if (open.length) { setAsking(open[0]); return { kind: "refused", message: "Amounts entered by hand would not be used. Confirm this under Running costs by year." }; }
    return await singleFlight(async (): Promise<StepResult> => {
      setBusy(true);
      submitted.current = { draft: { ...draft }, saved: { ...saved } };
      try {
        const years = toRequest(draft);
        const response = await sendSave({ key: KEY, hash: editor.content_hash, url: editor.endpoint,
          fields: { opex_annual_exceptions_json: JSON.stringify({ schema_version: editor.document_schema, ...years }), opex_annual_exceptions_base_token: editor.base_token },
          init: { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({ project, csrf_token: editor.csrf_token, workbook_version: editor.workbook_version, content_hash: editor.content_hash,
              scenario_id: editor.scenario_id, base_token: editor.base_token, ...years }) } });
        if (response.status >= 500) throw new Error("no usable answer");
        const body = await response.json() as { ok?: boolean; message?: string; content_hash?: string };
        if (response.status === 409) { await read(); return { kind: "refused", message: "The project was changed by someone else. Your values are kept. Look at them and save again." }; }
        if (!response.ok || !body.ok) return { kind: "refused", message: body.message ?? "The running costs by year were not saved." };
        const fresh = await read(true);
        if (!fresh || fresh.content_hash !== body.content_hash) return { kind: "unknown", message: "The saved running costs could not be read back." };
        rememberOwnSave(fresh.content_hash);
        onSaved();
        return { kind: "saved", hash: fresh.content_hash };
      } catch { return { kind: "unknown", message: "We could not confirm the running costs by year." }; } finally { setBusy(false); }
    }) ?? { kind: "refused", message: "The running costs by year are being saved." };
  };
  const check = async (): Promise<CheckResult> => {
    const sent = submitted.current;
    const next = await loadOpexAnnualEditor(project) as Editor | null;
    if (!next || !sent) return { kind: "unknown", message: "The saved running costs could not be read." };
    const theirs = draftFrom(next.overrides, next.active_years ?? []);
    if (changedKeys(asStored(theirs), asStored(sent.draft)).length === 0) { rememberOwnSave(next.content_hash); await read(true); onSaved(); return { kind: "saved", hash: next.content_hash }; }
    await read();
    return { kind: "not_saved" };
  };
  useSeparateWriter(editor?.editable ? { key: KEY, label: "Costs", order: WRITER_ORDER.costYears, dirty: changed.length > 0, hash: editor.content_hash, save, check } : null);

  if (failure) return <FriendlyError code={failure.code} message={failure.message} />;
  if (!data) return <p role="status">Loading running costs by year…</p>;
  const set = (key: string, value: string) => setDraft((d) => { const next = { ...d }; if (value === "") delete next[key]; else next[key] = value; return next; });
  const locked = !editor?.editable || busy;
  const amount = (v: number | null | undefined) => (v === null || v === undefined ? "—" : showKeur(v, "kEUR", precision));
  const clashKeys = clash ? clash.split("\n") : [];

  return (
    <section className="wsf-panel" data-cost-years="ready" aria-label="Running costs by year">
      <h2>Running costs by year, kEUR</h2>
      <p className="wsf-hint">An empty year uses the first-year amount with its yearly rise. Type an amount to use it in that year instead; 0 means no cost. Years count from the start of operation.</p>
      {clashKeys.length > 0 && <div className="wsf-alert" role="alert" data-cost-years-clash="true">
        <strong>Changed by someone else too.</strong> {clashKeys.map((k) => `${nameOf(k)}: saved now ${saved[k] ?? "empty"}, yours ${draft[k] ?? "empty"}`).join(". ")}.{" "}
        <button type="button" className="fm-btn" data-cost-years-keep="true" onClick={() => setClash(null)}>Keep mine</button>{" "}
        <button type="button" className="fm-btn" data-cost-years-theirs="true" onClick={() => { setDraft((d) => { const next = { ...d }; clashKeys.forEach((k) => { if (saved[k] === undefined) delete next[k]; else next[k] = saved[k]; }); return next; }); setClash(null); }}>Use the saved ones</button></div>}
      {unused.length > 0 && <div className="wsf-alert" role="alert" data-cost-years-unused={unused.length}>
        <strong>{unused.length === 1 ? "One cost is" : `${unused.length} costs are`} no longer used but still {unused.length === 1 ? "has" : "have"} amounts or years here: {unused.join(", ")}.</strong> The model cannot run until they are removed.{" "}
        {!locked && <button type="button" className="fm-btn" data-cost-years-remove="true" onClick={() => setDraft((d) => Object.fromEntries(Object.entries(d).filter(([k]) => !unused.includes(k.split("|")[1]))))}>Remove them</button>}</div>}
      <div className="wsf-scroll" tabIndex={0} role="region" aria-label="Amounts by year">
        <table className="wsf-table wsf-years">
          <thead><tr><th scope="col">Cost</th><th scope="col">First year</th><th scope="col">Last year</th><th scope="col">Rise, % a year</th>{shown.map(([y]) => <th key={y} scope="col" data-kind="number">Year {y}</th>)}</tr></thead>
          <tbody>{data.groups.filter((g) => !g.derived && (g.lines.length > 0 || g.drivers.length > 0)).map((g) => [
            <tr key={g.code} className="wsf-group" data-cost-group={g.code}><th scope="row">{groupDisplayName(g.code, g.name)}</th><td /><td /><td />
              {shown.map(([, i]) => <td key={i} data-kind="number">{changed.length ? "" : amount(g.values[i])}</td>)}</tr>,
            ...(g.lines as Line[]).map((l) => {
              const line = lineKeyOf(l), years = yearsOf(draft, line, horizon), aside = setAside(draft, line, horizon);
              const wrong = [firstKey(line), lastKey(line), ...data.years.map((y) => amountKey(line, y))].map((k) => [k, errorOf(draft, k, horizon)] as const).find(([, e]) => e !== null);
              const yearBox = (key: string, label: string, empty: string) => <td data-bad={errorOf(draft, key, horizon) !== null || undefined}>
                <input type="text" inputMode="numeric" aria-label={`${l.label}, ${label}`} data-cost-year-box={key} placeholder={empty} disabled={locked} value={draft[key] ?? ""}
                  aria-invalid={errorOf(draft, key, horizon) !== null || undefined} onChange={(e) => set(key, e.target.value)} /></td>;
              return [<tr key={line} data-cost-line={line}>
                <th scope="row">{l.label}{(draft[firstKey(line)] || draft[lastKey(line)]) && !locked && <button type="button" className="wsf-link" data-cost-every-year={line}
                  onClick={() => { set(firstKey(line), ""); set(lastKey(line), ""); setAsking(null); }}>Every year</button>}</th>
                {yearBox(firstKey(line), "first year", "1")}{yearBox(lastKey(line), "last year", "End")}
                <td data-kind="number">{l.inflation_pct}</td>
                {shown.map(([y, i]) => {
                  const key = amountKey(line, y), used = isUsed(years, y);
                  return <td key={y} data-kind="number" data-cost-cell={`${line}:${y}`} data-cost-state={!used ? "off" : (draft[key] ?? "") !== "" ? "typed" : "rise"} data-bad={(used && errorOf(draft, key, horizon) !== null) || undefined}>
                    {used ? <input type="text" inputMode="decimal" aria-label={`${l.label}, year ${y}`} disabled={locked} value={draft[key] ?? ""} placeholder={amount((l.inherited_values ?? l.values)[i])}
                      onChange={(e) => set(key, e.target.value)} /> : <span title={draft[key] ? `${draft[key]} entered by hand is kept and not used` : "No cost in this year"}>0{draft[key] ? "*" : ""}</span>}</td>;
                })}
              </tr>,
              (aside.length > 0 || wrong) && <tr key={`${line}-note`} className="wsf-years-note"><td colSpan={4 + shown.length}>
                {wrong && <span className="wsf-cell-error" role="alert">{nameOf(wrong[0])}: {wrong[1]}</span>}
                {aside.length > 0 && <span data-cost-aside={line} role={asking === line ? "alert" : undefined}>* {l.label}: the amounts entered by hand for {list(aside.map((a) => a.year))} ({aside.map((a) => a.text).join(", ")} kEUR) are kept and not used. They count again when you widen or remove the years.{" "}
                  {open.includes(line) && <button type="button" className="fm-btn" data-cost-aside-agree={line} onClick={() => { agreed.current.add(agreement(line)); setAsking(null); setDraft((d) => ({ ...d })); }}>Do not use them</button>}</span>}
              </td></tr>];
            }),
            ...g.drivers.map((d, n) => <tr key={`${g.code}-${n}`}><th scope="row">{d.label}, from technical inputs</th><td /><td /><td />{shown.map(([, i]) => <td key={i} data-kind="number">{amount(d.values[i])}</td>)}</tr>),
          ])}
          <tr className="wsf-group"><th scope="row">Contingency, {data.contingency.rate_pct.toFixed(1)} %</th><td /><td /><td />{shown.map(([, i]) => <td key={i} data-kind="number">{changed.length ? "" : amount(data.contingency.by_year[i])}</td>)}</tr>
          <tr className="wsf-group" data-cost-total="true"><th scope="row">Total of these lines</th><td /><td /><td />{shown.map(([, i]) => <td key={i} data-kind="number">{changed.length ? "" : amount(data.totals.including_contingency[i])}</td>)}</tr>
          </tbody>
        </table>
      </div>
      {changed.length > 0 && <p className="wsf-hint">Totals are shown again after Save.</p>}
    </section>
  );
}
