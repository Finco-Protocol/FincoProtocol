// B1e: where the cash of each year goes, from the yearly statement of the chosen run. Heights are drawn from the stored values; nothing is added up.
import { useState } from "react";
import { useReportPrecision } from "../ReportPrecision";
import { reportAmount } from "../reportFormatting";
import type { StatementsPayload } from "../types";

const PARTS: Array<[string, string, string]> = [["senior_total_ds_keur", "Senior loan", "#257de0"], ["shl_cash_interest_keur", "Shareholder loan interest", "#f47230"],
  ["shl_principal_keur", "Shareholder loan principal", "#00b894"], ["net_dividends_keur", "Dividends", "#f2a600"], ["cash_tax_keur", "Tax paid", "#ee7fac"]];
const W = 960, H = 260, LEFT = 58, BOTTOM = 226, TOP = 12;

export function CashChart({ payload }: { payload: StatementsPayload }) {
  const { precision } = useReportPrecision();
  const [at, setAt] = useState<number | null>(null);
  const sheet = payload.snapshot?.sheets.find((s) => s.id === "cashflow"), years = payload.snapshot?.annualPeriods ?? [];
  const parts = PARTS.flatMap(([id, label, color]) => {
    const values = sheet?.rows.find((r) => r.id === id)?.annual_v;
    return values && values.length === years.length && values.some((v) => v) ? [{ id, label, color, values }] : [];
  });
  if (!parts.length || !years.length) return null;
  const height = (i: number) => parts.reduce((top, p) => top + Math.max(0, p.values[i] ?? 0), 0);
  const max = Math.max(...years.map((_, i) => height(i))), step = 10 ** Math.floor(Math.log10(max / 2)), tick = [1, 2, 5, 10].map((k) => k * step).find((k) => max / k <= 5) ?? max;
  const slot = (W - LEFT - 8) / years.length, bar = Math.min(26, slot * 0.68), y = (v: number) => BOTTOM - (v / max) * (BOTTOM - TOP);
  const show = (v: number | null | undefined) => (typeof v === "number" ? reportAmount(v, precision) : "—");
  return <section className="wsf-panel" data-cash-chart={parts.length} aria-label="Where the cash goes">
    <h2>Where the cash goes, k€ a year</h2>
    <ul className="wsf-legend">{parts.map((p) => <li key={p.id}><i style={{ background: p.color }} />{p.label}</li>)}</ul>
    <div className="wsf-chart" tabIndex={0} role="region" aria-label="Chart of the use of cash"><svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Use of cash by year, ${years[0]} to ${years[years.length - 1]}. The values are in the table below.`} onMouseLeave={() => setAt(null)}>
      {Array.from({ length: Math.floor(max / tick) + 1 }, (_, k) => k * tick).map((v) => <g key={v}><line x1={LEFT} x2={W - 8} y1={y(v)} y2={y(v)} stroke="#d9e1e8" /><text x={LEFT - 8} y={y(v) + 4} textAnchor="end">{v.toLocaleString("en-GB")}</text></g>)}
      {years.map((year, i) => {
        let base = BOTTOM;
        const x = LEFT + slot * i + (slot - bar) / 2;
        return <g key={year} onMouseEnter={() => setAt(i)}><rect x={LEFT + slot * i} y={TOP} width={slot} height={BOTTOM - TOP} fill={at === i ? "#eef3f8" : "transparent"} />
          {parts.map((p) => { const h = (Math.max(0, p.values[i] ?? 0) / max) * (BOTTOM - TOP); if (h < 0.5) return null; base -= h;
            return <rect key={p.id} x={x} y={base} width={bar} height={Math.max(0.5, h - 2)} fill={p.color} data-cash-part={p.id} />; })}
          {(years.length <= 16 || i % 2 === 0) && <text x={x + bar / 2} y={BOTTOM + 18} textAnchor="middle">{year}</text>}</g>;
      })}
      <line x1={LEFT} x2={W - 8} y1={BOTTOM} y2={BOTTOM} stroke="#7d8fa1" /></svg>
      {at !== null && <div className="wsf-tip" style={at < years.length / 2 ? { left: `${((LEFT + slot * (at + 1)) / W) * 100}%` } : { right: `${100 - ((LEFT + slot * at) / W) * 100}%` }}>
        <strong>{years[at]}</strong>{parts.map((p) => <span key={p.id}><i style={{ background: p.color }} />{p.label} <b>{show(p.values[at])}</b></span>)}</div>}</div>
    <details><summary>The same values as a table</summary><div className="wsf-scroll wsf-years" tabIndex={0} role="region" aria-label="Use of cash by year"><table className="wsf-table">
      <thead><tr><th scope="col">k€</th>{years.map((v) => <th key={v} scope="col" className="num">{v}</th>)}</tr></thead>
      <tbody>{parts.map((p) => <tr key={p.id}><th scope="row">{p.label}</th>{p.values.map((v, i) => <td key={years[i]} className="num">{show(v)}</td>)}</tr>)}</tbody></table></div></details>
  </section>;
}
