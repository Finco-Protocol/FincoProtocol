// Tax rules by year on the Tax page: typed by the user with their source, joined to the one Save, and the steps to the tax of the last run.
import { useEffect, useRef, useState } from "react";
import { useOptionalChanges } from "../editing/ChangesProvider";
import { editId } from "../editing/pendingEdits";
import { useReportPrecision } from "../ReportPrecision";
import { reportAmount } from "../reportFormatting";
import { documentOf, draftOf, emptyRow, problemsOf, type RowDraft, type RulesDraft } from "./taxRulesDraft";

interface Payload {
  ok: true; offered: boolean; available: boolean; field_id: string; saved: string; editable: boolean; years: [number, number] | null;
  classes: Array<{ key: string; label: string; amount_keur: number }>;
  run: null | { stale: boolean; not_written_off_keur: number; at_the_end: string; lines: Array<[string, string]>; years: Array<Record<string, number | string | null>> };
}

export function TaxRules({ project, reloadKey }: { project: string; reloadKey: number }) {
  const store = useOptionalChanges();
  const [data, setData] = useState<Payload | null>(null);
  const [failed, setFailed] = useState(false);
  const [draft, setDraft] = useState<RulesDraft | null>(null);
  const shown = useRef<string | null>(null);                        // the text the form shows now
  const staged = data?.offered ? store?.get("inputs", data.field_id) : undefined;

  useEffect(() => {
    const stop = new AbortController();
    fetch(`/v2/model-react/tax/rules?project=${encodeURIComponent(project)}`, { signal: stop.signal, headers: { Accept: "application/json" } })
      .then(async (r) => { if (!r.ok) throw new Error(String(r.status)); return r.json() as Promise<Payload>; })
      .then((p) => { setData(p); setFailed(false); }).catch(() => { if (!stop.signal.aborted) setFailed(true); });
    return () => stop.abort();
  }, [project, reloadKey]);

  // The change list is the authority: undo, discard and a finished Save move the form back with it.
  const current = staged?.value ?? data?.saved;
  useEffect(() => {
    if (current === undefined || current === shown.current) return;
    shown.current = current; setDraft(draftOf(current));
  }, [current]);

  if (failed) return <p className="wsf-alert" role="alert">The tax rules by year could not be read. Reload to try again.</p>;
  if (!data?.offered) return null;
  const off = !data.editable || !data.available || !store;
  const stage = (next: RulesDraft) => {
    const value = documentOf(next, data.classes), problems = problemsOf(next, data.classes);
    shown.current = value; setDraft(next);
    if (!store) return;
    if (value === data.saved && !problems.length) { if (staged) store.revert(editId("inputs", data.field_id)); return; }
    store.stage({ section: "inputs", key: data.field_id, label: "Tax rules by year", unit: "", baseline: staged?.baseline ?? data.saved, value,
      error: problems.length ? problems.join(" ") : undefined,
      meta: { displayBaseline: words(draftOf(data.saved)), displayValue: words(next) } }, { coalesce: true });
  };
  const problems = draft ? problemsOf(draft, data.classes) : [];
  const row = (i: number, change: Partial<RowDraft>) => draft && stage({ ...draft, rows: draft.rows.map((r, k) => (k === i ? { ...r, ...change } : r)) });

  return <section className="wsf-panel" aria-label="Tax rules by year" data-tax-rules={data.available ? "OPEN" : "CLOSED"}>
    <h2>Tax rules by year</h2>
    <p>Use this when the tax rate or the limits change over the years. You type each rule and where it comes from. FINCO does not confirm that a rule is the law of any country. Ask a tax adviser.</p>
    {!data.available && <p className="wsf-alert" role="note">Tax rules by year are not available now. Remove them to run this project.</p>}
    {!draft ? <p role="alert">The saved rules cannot be shown here.</p> : <>
      {draft.rows.length > 0 && <p data-tax-rules-replace="true">These rules decide the tax. The rate and the years for losses above are then not used. Choose there that all of the shareholder loan interest lowers the tax, with no yearly limit.</p>}
      {draft.rows.map((r, i) => <Row key={i} row={r} index={i} off={off} set={(change) => row(i, change)}
        remove={() => stage({ ...draft, rows: draft.rows.filter((_, k) => k !== i) })} />)}
      {draft.rows.length > 0 && <fieldset className="wsf-rule" disabled={off}><legend>Cost written off for tax</legend>
        <div className="wsf-fields">
          <label className="wsf-field"><span>How fast</span><select value={draft.ownWriteOff ? "own" : "project"} data-tax-rules-writeoff="true"
            onChange={(e) => stage({ ...draft, ownWriteOff: e.target.value === "own" })}><option value="project">As the project already does</option><option value="own">A share of the cost each year, by kind of cost</option></select></label>
          <label className="wsf-field"><span>What is left on the last day</span><select value={draft.atTheEnd} data-tax-rules-end="true"
            onChange={(e) => stage({ ...draft, atTheEnd: e.target.value as RulesDraft["atTheEnd"] })}><option value="write_off">Lowers the profit of the last year</option><option value="leave">Does not lower any tax</option></select></label>
        </div>
        {draft.ownWriteOff && <div className="wsf-fields">{data.classes.map((c) => <Text key={c.key} label={c.label} unit="% a year" name={`class-${c.key}`} value={draft.writeOff[c.key] ?? ""}
          set={(v) => stage({ ...draft, writeOff: { ...draft.writeOff, [c.key]: v } })} />)}</div>}
      </fieldset>}
      {problems.length > 0 && <ul className="wsf-alert" role="status" data-tax-rules-problems="true">{problems.map((p) => <li key={p}>{p}</li>)}</ul>}
      {data.editable && <div className="wsf-actions">
        {data.available && <button type="button" className="fm-btn" data-tax-rules-add="true" onClick={() => {
          const last = draft.rows.at(-1);
          stage({ ...draft, rows: [...draft.rows, last ? { ...last, bands: last.bands.map((b) => ({ ...b })), year: "", source: "" } : emptyRow(String(data.years?.[0] ?? ""))] });
        }}>{draft.rows.length ? "Add rules from a later year" : "Enter rules by year"}</button>}
        {draft.rows.length > 0 && <button type="button" className="fm-btn" data-tax-rules-clear="true" onClick={() => stage({ ...draft, rows: [] })}>Use one rate for all years</button>}
      </div>}
    </>}
    {data.run && <Steps run={data.run} />}
  </section>;
}

function words(d: RulesDraft | null): string {
  return !d ? "Saved rules" : d.rows.length ? `Rules from ${d.rows.map((r) => r.year.trim() || "?").join(", ")}` : "One rate for all years";
}

function Text({ label, unit, name, value, set, wide }: { label: string; unit?: string; name: string; value: string; set: (v: string) => void; wide?: boolean }) {
  return <label className={`wsf-field${wide ? " wsf-wide" : ""}`}><span>{label} {unit && <small>{unit}</small>}</span>
    <input type="text" inputMode={wide ? undefined : "decimal"} maxLength={wide ? 300 : 40} value={value} data-tax-rule={name} onChange={(e) => set(e.target.value)} /></label>;
}

function Row({ row, index, off, set, remove }: { row: RowDraft; index: number; off: boolean; set: (change: Partial<RowDraft>) => void; remove: () => void }) {
  const band = (k: number, change: Partial<RowDraft["bands"][number]>) => set({ bands: row.bands.map((b, i) => (i === k ? { ...b, ...change } : b)) });
  const by = row.kind === "by_revenue" ? "Revenue of the year up to" : "Profit up to";
  return <fieldset className="wsf-rule" disabled={off} data-tax-rule-row={index}><legend>{row.year.trim() ? `From ${row.year.trim()}` : "New rules"}</legend>
    <div className="wsf-fields">
      <Text label="First year" name="year" value={row.year} set={(year) => set({ year })} />
      <label className="wsf-field"><span>Tax rate</span><select value={row.kind} data-tax-rule="kind" onChange={(e) => {
        const kind = e.target.value as RowDraft["kind"];
        set({ kind, bands: kind === "single" ? row.bands.slice(-1) : row.bands.length > 1 ? row.bands : [{ upTo: "", pct: "" }, ...row.bands] });
      }}><option value="single">One rate</option><option value="by_revenue">One rate, by the revenue of the year</option><option value="by_profit">A rate for each part of the profit</option></select></label>
      {row.kind === "single" && <Text label="Rate" unit="%" name="pct-0" value={row.bands[0].pct} set={(pct) => band(0, { pct })} />}
      <Text label="A loss can be used for" unit="years" name="losses" value={row.losses} set={(losses) => set({ losses })} />
    </div>
    {row.kind !== "single" && <div data-tax-rule-bands="true">{row.bands.map((b, k) => <div className="wsf-fields" key={k}>
      {k < row.bands.length - 1 ? <Text label={by} unit="k€" name={`up-${k}`} value={b.upTo} set={(upTo) => band(k, { upTo })} /> : <p className="wsf-field"><span>Above that</span></p>}
      <Text label="Rate" unit="%" name={`pct-${k}`} value={b.pct} set={(pct) => band(k, { pct })} />
      {row.bands.length > 2 && k < row.bands.length - 1 && <button type="button" className="fm-btn" aria-label={`Remove rate ${k + 1}`} onClick={() => set({ bands: row.bands.filter((_, i) => i !== k) })}>Remove</button>}</div>)}
      <button type="button" className="fm-btn" onClick={() => set({ bands: [...row.bands.slice(0, -1), { upTo: "", pct: "" }, ...row.bands.slice(-1)] })}>Add a rate</button></div>}
    <div className="wsf-fields">
      <Text label="Interest of the owners' loan counts up to" unit="% a year, empty = no limit" name="owner-rate" value={row.ownerRate} set={(ownerRate) => set({ ownerRate })} />
      <Text label="Owners' loan counts up to" unit="× paid-in capital, empty = no limit" name="owner-ratio" value={row.ownerRatio} set={(ownerRatio) => set({ ownerRatio })} />
    </div>
    <label className="wsf-tick"><input type="checkbox" checked={row.limited} data-tax-rule="limited" onChange={(e) => set({ limited: e.target.checked })} /> Limit all interest that lowers the tax</label>
    {row.limited && <><div className="wsf-fields">
      <Text label="Share of income less running costs" unit="%" name="ebitda" value={row.ebitda} set={(ebitda) => set({ ebitda })} />
      <Text label="Always counts each year" unit="k€" name="floor" value={row.floor} set={(floor) => set({ floor })} />
      <Text label="Interest above it can be used for" unit="years" name="carry" value={row.carry} set={(carry) => set({ carry })} /></div>
      <p>The higher of the two amounts applies.</p></>}
    <Text label="Where these rules come from" name="source" wide value={row.source} set={(source) => set({ source })} />
    <div className="wsf-actions"><button type="button" className="fm-btn" data-tax-rule-remove={index} onClick={remove}>Remove these rules</button></div>
  </fieldset>;
}

function Steps({ run }: { run: NonNullable<Payload["run"]> }) {
  const { precision } = useReportPrecision();
  const show = (v: number | string | null | undefined) => (typeof v === "number" ? reportAmount(v, precision) : "—");
  const lines = run.lines.filter(([key]) => run.years.some((y) => typeof y[key] === "number" && y[key] !== 0));
  return <div data-tax-rules-run={run.stale ? "OLD" : "CURRENT"}>
    <h3>How the last run got to the tax, k€</h3>
    <p>{run.stale ? "These are results of the last run, before your changes. Run again to update them." : "Results of the last run."}</p>
    <div className="wsf-scroll wsf-years" tabIndex={0} role="region" aria-label="Steps to the tax by year"><table className="wsf-table">
      <thead><tr><th scope="col">Calendar year</th>{run.years.map((y) => <th scope="col" className="num" key={String(y.year)}>{y.year}</th>)}</tr></thead>
      <tbody>{lines.map(([key, label]) => <tr key={key} data-tax-step={key} className={key === "tax_keur" || key === "taxable_profit_keur" ? "is-total" : undefined}>
        <th scope="row">{label}</th>{run.years.map((y) => <td className="num" key={String(y.year)}>{show(y[key])}</td>)}</tr>)}
        <tr><th scope="row">Rules used from</th>{run.years.map((y) => <td className="num" key={String(y.year)} title={String(y.source ?? "")}>{y.rules_from}</td>)}</tr></tbody>
    </table></div>
    <p>Cost not yet written off for tax after the last day: {show(run.not_written_off_keur)} k€. {run.not_written_off_keur !== 0 && (run.at_the_end === "write_off" ? "It lowered the profit of the last year." : "It did not lower any tax.")} No sale of the plant is assumed.</p>
  </div>;
}
