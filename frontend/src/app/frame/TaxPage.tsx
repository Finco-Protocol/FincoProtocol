// B1c: the Tax page. On top the values the next run uses; below, how the last run got from profit to tax. No tax is calculated here.
import { useOptionalChanges } from "../editing/ChangesProvider";
import { sectionOfField } from "../editing/fieldSection";
import { useReportPrecision } from "../ReportPrecision";
import { reportAmount } from "../reportFormatting";

export interface TaxRateRow { field_id: string; value: string; label: string; unit: string }
export interface UsedRates { cit_rate_pct: number | null; loss_years: number | null }
const RATE = "tax.assumptions.cit_rate_pct", LOSS = "tax.assumptions.loss_carryforward_years";

/** The two values every project has. An empty one is not 0: the page says which value the run takes instead. */
export function TaxRates({ rows, used, disabled }: { rows: TaxRateRow[]; used: UsedRates | undefined; disabled: boolean }) {
  const store = useOptionalChanges();
  const one = (id: string, label: string, unit: string, instead: number | null | undefined, words: (v: string) => string) => {
    const row = rows.find((r) => r.field_id === id);
    if (!row) return null;
    const value = store?.get(sectionOfField(id), id)?.value ?? row.value ?? "";
    const check = (v: string) => (v.trim() === "" ? undefined : !Number.isFinite(Number(v)) || Number(v) < 0 ? "Enter a number of 0 or more."
      : id === RATE && Number(v) > 100 ? "The rate cannot be above 100 %." : id === LOSS && !Number.isInteger(Number(v)) ? "Enter whole years." : undefined);
    const error = check(value);
    return <label className="wsf-field"><span>{label} <small>{unit}</small></span>
      <input type="text" inputMode="decimal" value={value} disabled={disabled || !store} data-field-id={id} aria-invalid={!!error} placeholder="not entered"
        onChange={(e) => store?.stage({ section: sectionOfField(id), key: id, label, unit, baseline: row.value ?? "", value: e.target.value,
          error: check(e.target.value) }, { coalesce: true })} />
      {error ? <small role="alert">{error}</small> : value.trim() === "" && typeof instead === "number" ? <small data-tax-instead={id}>{words(String(instead))}</small> : null}</label>;
  };
  return <>{one(RATE, "Profit tax rate", "%", used?.cit_rate_pct, (v) => `Not entered. The run uses ${v} % from the template.`)}
    {one(LOSS, "Losses can be used for", "years", used?.loss_years, (v) => `Not entered. The run uses ${v} years from the template.`)}</>;
}

type Row = Record<string, number | string | null>;
const LINES: Array<[string, string, string?]> = [
  ["ebitda_keur", "Income less running costs"],
  ["allowed_aggregate_interest_keur", "Interest that lowers the tax"],
  ["other_deductions_keur", "Depreciation and other tax deductions"],
  ["taxable_income_before_losses_keur", "Taxable profit before losses", "sum"],
  ["loss_used_keur", "Earlier losses used"],
  ["taxable_profit_after_losses_keur", "Taxable profit", "sum"],
  ["cit_accrued_keur", "Profit tax", "sum"],
  ["loss_closing_keur", "Losses left for later years"],
  ["loss_expired_keur", "Losses that were too old to use"],
  ["disallowed_aggregate_interest_keur", "Interest that does not lower the tax"],
];

export function ProfitToTax({ years, stale, runAt }: { years: Row[] | undefined; stale: boolean; runAt?: string | null }) {
  const { precision } = useReportPrecision();
  const show = (v: number | string | null | undefined) => (typeof v === "number" ? reportAmount(v, precision) : "—");
  return <section className="wsf-panel" aria-label="From profit to tax" data-profit-to-tax={years?.length ? (stale ? "OLD" : "CURRENT") : "NONE"}>
    <h2>From profit to tax, k€</h2>
    {years?.length ? <>
      <p>{stale ? "These are results of the last run, before your changes. Run again to update them." : "Results of the last run."}{runAt ? ` ${runAt}` : ""}</p>
      <div className="wsf-scroll wsf-years" tabIndex={0} role="region" aria-label="From profit to tax by year"><table className="wsf-table">
        <thead><tr><th scope="col">Calendar year</th>{years.map((y) => <th scope="col" className="num" key={String(y.tax_year)}>{y.tax_year}</th>)}</tr></thead>
        <tbody>{LINES.map(([key, label, kind]) => <tr key={key} data-tax-line={key} className={kind === "sum" ? "is-total" : undefined}>
          <th scope="row">{label}</th>{years.map((y) => <td className="num" key={String(y.tax_year)}>{show(y[key])}</td>)}</tr>)}</tbody>
      </table></div></>
      : <p data-tax-no-run="true">{years ? "The last run has no tax by year." : "The years appear after a run."}</p>}
  </section>;
}
