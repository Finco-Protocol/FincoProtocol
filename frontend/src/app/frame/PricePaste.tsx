// B1b: the check table of pasted prices. It shows what was pasted, what would be entered and what is there now. Only the draft changes.
import { useState } from "react";
import { FrameDialog } from "./FrameDialog";
import type { DecimalMark } from "./paste";
import { checkPrices, type PriceBasis, type PriceTarget } from "./priceTable";

const LABEL: Record<PriceTarget, string> = { merchant: "Market price", co2: "CO2 price" };

export function PricePaste({ only, years, now, onCancel, onApply }: {
  only: PriceTarget; years: Readonly<Record<PriceTarget, readonly number[]>>; now: Readonly<Record<PriceTarget, Readonly<Record<number, string>>>>;
  onCancel: () => void; onApply: (values: Partial<Record<PriceTarget, Record<number, string>>>) => void;
}) {
  const [text, setText] = useState("");
  const [mark, setMark] = useState<DecimalMark | null>(null);
  const [basis, setBasis] = useState<PriceBasis>({ kind: "each_year", year: "", rise: "" });
  const check = text.trim() === "" ? null : checkPrices(text, years, only, mark, basis);
  const fixed = basis.kind === "fixed_year";
  const ready = check !== null && check.problem === null;
  const left = ready ? check.targets.map((t) => ({ t, years: years[t].filter((y) => !check.rows.some((r) => r.year === y)) })).filter((x) => x.years.length > 0) : [];
  return (
    <FrameDialog title="Check the pasted prices" onCancel={onCancel} data-price-paste={only}>
      <label className="wsf-paste-text">Copy the years and prices in Excel and paste them here: Year and {LABEL[only]} in €/MWh.
        <textarea rows={5} value={text} data-price-text="true" onChange={(e) => setText(e.target.value)} /></label>
      <fieldset className="wsf-mark"><legend>The prices are</legend>
        <label><input type="radio" name="wsf-basis" checked={!fixed} onChange={() => setBasis({ ...basis, kind: "each_year" })} /> in the money of each year</label>
        <label><input type="radio" name="wsf-basis" checked={fixed} data-price-real="true" onChange={() => setBasis({ ...basis, kind: "fixed_year" })} /> in the money of one year</label>
        {fixed && <><label>Year <input type="text" inputMode="numeric" size={5} value={basis.year} data-price-base-year="true" onChange={(e) => setBasis({ ...basis, year: e.target.value })} /></label>
          <label>Rise, % a year <input type="text" inputMode="decimal" size={5} value={basis.rise} data-price-rise="true" onChange={(e) => setBasis({ ...basis, rise: e.target.value })} /></label></>}
      </fieldset>
      {fixed && <p className="wsf-hint">Price used = pasted price × (1 + rise) for every year after {basis.year.trim() || "that year"}. FINCO does not raise these prices again.</p>}
      {check && (check.needsMark || mark) && <fieldset className="wsf-mark" data-price-mark={mark ?? "ask"}><legend>Decimal mark in this text</legend>
        <label><input type="radio" name="wsf-price-mark" checked={mark === ","} onChange={() => setMark(",")} /> Comma: 1.234,5</label>
        <label><input type="radio" name="wsf-price-mark" checked={mark === "."} onChange={() => setMark(".")} /> Point: 1,234.5</label></fieldset>}
      {check && check.rows.length > 0 && <div className="wsf-scroll" role="region" aria-label="Pasted prices" tabIndex={0}><table className="wsf-table wsf-check" data-price-check="true">
        <thead><tr><th scope="col">Year</th>{check.targets.map((t) => [<th key={`${t}p`} scope="col" data-kind="number">{LABEL[t]}, pasted</th>,
          <th key={`${t}u`} scope="col" data-kind="number">Used, €/MWh</th>, <th key={`${t}n`} scope="col" data-kind="number">Now</th>])}</tr></thead>
        <tbody>{check.rows.map((row, i) => <tr key={i} data-price-year={row.yearText}><th scope="row" data-bad={row.yearError ? true : undefined} title={row.yearError}>{row.yearText}</th>
          {check.targets.map((t) => { const c = row.cells[t]; return [<td key={`${t}p`} data-kind="number" data-bad={c?.error ? true : undefined} title={c?.error}>{c?.error ? c.raw : c?.pasted}</td>,
            <td key={`${t}u`} data-kind="number" data-price-used="true">{c?.value}</td>, <td key={`${t}n`} data-kind="number">{row.year !== null ? now[t][row.year] || "Empty" : ""}</td>]; })}</tr>)}</tbody></table></div>}
      {left.map(({ t, years: gap }) => <p key={t} className="wsf-hint" data-price-left={t}>{LABEL[t]}: {gap.length} year{gap.length === 1 ? "" : "s"} not in this paste ({gap[0]}{gap.length > 1 ? ` to ${gap[gap.length - 1]}` : ""}) stay as they are.</p>)}
      {check?.problem && <p className="wsf-alert" role="alert" data-price-problem="true">{check.problem} Nothing was entered.</p>}
      <div className="wsf-dialog-foot"><button type="button" className="fm-btn fm-btn-primary" disabled={!ready} data-price-apply="true" onClick={() => {
        if (!check || check.problem) return;
        onApply(Object.fromEntries(check.targets.map((t) => [t, Object.fromEntries(check.rows.map((r) => [r.year as number, r.cells[t]?.value ?? ""]))])));
      }}>Enter {ready ? check.rows.length : ""} year{ready && check.rows.length === 1 ? "" : "s"}</button>
        <button type="button" className="fm-btn" onClick={onCancel}>Cancel</button></div>
    </FrameDialog>
  );
}
