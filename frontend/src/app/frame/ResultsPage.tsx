// B1e: the Results page. Failed checks come first, then three returns with their meaning, then the facts of the same run. It calculates nothing.
import type { ReactNode } from "react";
import { reportMetric } from "../reportFormatting";
import { useReportPrecision } from "../ReportPrecision";
import type { StatementsPayload } from "../types";

const day = (iso: string | null | undefined) => {
  const d = iso && /^\d{4}-\d{2}-\d{2}/.test(iso) ? new Date(`${iso.slice(0, 10)}T00:00:00Z`) : null;
  return d ? d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }) : "an undated period";
};
const exact = (v: number) => v.toLocaleString("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).replace("-", "−");

export function ResultsPage({ payload, chart, insights, units, children }: { payload: StatementsPayload; chart: ReactNode; insights?: ReactNode; units: ReactNode; children: ReactNode }) {
  const { precision } = useReportPrecision();
  const { results, integrity, state } = payload;
  const notes = results.notes ?? null, stale = state === "STALE", failed = integrity?.status === "FAIL", gap = integrity?.first_unfunded_cash;
  const metric = (label: RegExp) => results.metrics.find((m) => label.test(m.label));
  const lender = (key: string) => results.lender_metrics?.find((m) => m.key === key);
  const senior = results.senior_debt, noLoan = senior?.available === true && (senior.value_keur ?? 0) === 0;
  const shown = (m: { available: boolean; display: string | null } | undefined) => (m?.available && m.display ? reportMetric(m.display, "kEUR", precision) : "Not in this run");
  const money = (v: number | null | undefined) => (typeof v === "number" ? `${v.toLocaleString("en-GB", { maximumFractionDigits: precision })} k€` : "Not in this run");
  const returns = [["Project IRR", metric(/^project irr$/i), "The project after its own tax, before any funding."],
    ["Equity IRR", metric(/pure equity irr/i), "Share capital and premium paid in, dividends out."],
    ["Total sponsor IRR", metric(/total sponsor irr/i), "Share capital and shareholder loan together."]] as const;
  const facts: Array<[string, string]> = [["To fund", money(notes?.to_fund_keur)], ["Senior loan", noLoan ? "None" : money(senior?.available ? senior.value_keur : null)],
    ["Lowest cover (DSCR)", noLoan ? "n/a" : shown(lender("min_dscr"))], ["Senior loan repaid", noLoan ? "n/a" : notes?.senior_outstanding ? "Not fully repaid" : notes?.senior_repaid_on ? day(notes.senior_repaid_on) : "Not in this run"],
    ["Money back", shown(metric(/moic/i))],
    ["Checks", integrity?.status === "PASS" ? "All passed" : failed ? `${integrity?.failures.length || "Some"} failed` : "Not complete"]];
  const negative = notes?.negative_retained_earnings, dates = notes?.building_cost_dates;
  return <section className="wsf-results" data-financial-page="results" data-financial-state={state}>
    {failed && <div className="wsf-alert" role="alert" data-results-failed="true">
      <h2>This run fails its checks</h2>
      <p>{gap ? <><strong>{exact(gap.amount_keur)} k€</strong> is missing on <strong>{day(gap.period_end)}</strong>{gap.periods > 1 ? `, the first of ${gap.periods} dates` : ""}. </> : null}
        {integrity?.failures.length ? `Failed: ${integrity.failures.map((f) => f.title).filter(Boolean).join("; ")}. ` : null}Do not use these results for a decision.</p>
      <p className="wsf-actions">{gap && <a className="fm-btn" href="#financing">Choose how to cover it</a>}<a className="fm-btn" href="#diagnostics">See the checks</a></p></div>}
    {stale && <p className="wsf-note" role="status" data-stale-banner="true">The inputs changed after this run. These are the results before the change. Run again to update them.</p>}
    <div className="wsf-returns">{returns.map(([label, m, text]) => <div key={label} data-metric-label={m?.label ?? label} data-metric-available={m?.available ? "true" : "false"}>
      <h2>{label}</h2><strong>{shown(m)}</strong><span>{text}</span></div>)}</div>
    {dates && !dates.monthly && <p data-building-dates={dates.count}>Building costs are dated on {dates.count === 1 ? "one date" : dates.count === 2 ? "two dates" : `${dates.count} dates`}. Add a monthly plan for closer dates. <a href="#inputs/capex/monthly">Building costs by month</a></p>}
    <dl className="wsf-facts" data-results-facts="true">{facts.map(([k, v]) => <div key={k} data-fact={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
    {negative && <p className="wsf-note" role="note" data-negative-retained={negative.date ?? ""}>Dividends are paid while retained earnings are negative: first on {day(negative.date)}, {exact(negative.retained_earnings_keur)} k€. Check with your adviser whether this payout is allowed.</p>}
    <p>{[results.scenario && `Scenario: ${results.scenario}`, results.ran_at && `Run on ${results.ran_at}`].filter(Boolean).join(". ")}. <a href="#statements">Open the statements</a> · <a href="#debt-metrics">Open the loan</a></p>
    {insights}
    {units}
    {chart}
    {children}
  </section>;
}
