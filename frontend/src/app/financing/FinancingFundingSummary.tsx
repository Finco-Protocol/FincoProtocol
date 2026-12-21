import type { ConstructionFundingRow, FinancingStudioPayload, SuRow } from "./types";
import { isIsoDate } from "../workflow/ModelWorkflowValidation";
import "./financingFundingSummary.css";

type SourcesUses = FinancingStudioPayload["sources_uses"];

function amount(row: SuRow | number | string | null | undefined): number | null {
  const value = typeof row === "object" && row !== null ? row.value : row;
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function display(value: number | null): string {
  if (value === null) return "Not available";
  if (value !== 0 && Math.abs(value) < .01) return value.toPrecision(2);
  return new Intl.NumberFormat("en", { maximumFractionDigits: 2 }).format(value);
}

function runTime(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? "Not available" : new Intl.DateTimeFormat("en-GB", {
    dateStyle: "medium", timeStyle: "short", timeZone: "UTC",
  }).format(date) + " UTC";
}

const fundingSources = [
  ["senior_debt_keur", "Senior commitment"],
  ["junior_or_other_keur", "Junior / other project funding"],
  ["share_capital_and_other_equity_keur", "Equity (including premium and other equity)"],
  ["shareholder_loan_cash_keur", "Shareholder loan (SHL)"],
] as const;

const constructionColumns = [
  ["project_cash_uses_keur", "Project uses"],
  ["senior_draw_keur", "Senior draw"],
  ["junior_or_other_main_funding_draw_keur", "Junior / other draw"],
  ["share_capital_draw_keur", "Share capital"],
  ["share_premium_draw_keur", "Share premium"],
  ["other_committed_equity_draw_keur", "Other committed equity"],
  ["additional_equity_draw_keur", "Additional equity"],
  ["shl_cash_draw_keur", "SHL allocated to uses"],
  ["sponsor_shl_cash_contribution_keur", "SHL contribution (memo)"],
  ["total_sources_keur", "Total sources"],
  ["sources_uses_difference_keur", "Residual (sources − uses)"],
] as const;

function ConstructionFundingSchedule({ rows }: { rows: ConstructionFundingRow[] | undefined }) {
  // Projections without a full set of credible dates must not suggest they are a
  // complete dated cash schedule. Never fill gaps from current/working inputs.
  const dated = rows && rows.length > 0
    && rows.every(row => Number.isInteger(row.period) && !!row.date && isIsoDate(row.date))
    && new Set(rows.map(row => row.period)).size === rows.length;
  return <details className="fin-construction-funding" data-fin-construction-funding>
    <summary>Construction funding by period · Last Run</summary>
    <p>Source: the committed Last Run’s modeled construction allocations. Draws are not commitments or proof of cash paid. Funding outside construction periods is not shown.</p>
    {dated && rows ? <>
      <p>SHL allocated to project uses and the timing of sponsor SHL cash contributions are distinct. The memo column is not an additional source.</p>
      <div className="fin-construction-scroll" tabIndex={0} role="region" aria-label="Scrollable construction funding schedule">
        <table className="rcm-table" aria-label="Construction funding by period (kEUR)">
          <thead><tr><th scope="col">Period</th><th scope="col">Model date</th>{constructionColumns.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
          <tbody>{rows.map(row => <tr key={row.period} data-fin-construction-period={row.period}>
            <th scope="row">{row.period}</th>
            <td>{row.date}</td>
            {constructionColumns.map(([key]) => {
              const matches = row.fields.filter(field => field.component_key === key);
              return <td key={key} data-fin-construction-component={key}>{display(matches.length === 1 ? amount(matches[0]) : null)}</td>;
            })}
          </tr>)}</tbody>
        </table>
      </div>
    </> : <p role="status">No complete dated construction schedule was recorded for this Run.</p>}
  </details>;
}

/** Bound, committed evidence only. Working assumptions never add to or overwrite these amounts. */
export function FinancingFundingSummary({ sourcesUses, workingChanges = false, sizingAssumption, sponsorAssumption }: {
  sourcesUses: SourcesUses;
  workingChanges?: boolean;
  sizingAssumption?: string;
  sponsorAssumption?: string;
}) {
  const view = sourcesUses.view;
  const hasRun = sourcesUses.available && view?.run_kind === "LAST_RUN" && view.has_run;
  const current = hasRun && sourcesUses.identity_bound === true && !sourcesUses.different_case
    && view.freshness === "CURRENT" && !workingChanges;
  const f1 = view && hasRun && sourcesUses.identity_bound === true && view.has_financing_evidence ? view : null;
  const residual = f1 ? amount(f1.residual) : null;
  const status = view?.balance_status;
  const residualLabel = residual != null && status === "UNDERFUNDED" && residual < 0 ? "Unfunded"
    : residual != null && status === "OVERFUNDED" && residual > 0 ? "Excess funding" : "Unmatched amount";
  const residualAmount = status === "BALANCED" && residual !== null ? Math.abs(residual)
    : residualLabel !== "Unmatched amount" && residual !== null ? Math.abs(residual) : null;
  const date = hasRun && sourcesUses.run_at ? sourcesUses.run_at : null;
  return <section className="fin-funding-summary" aria-label="Sources and Uses" data-fin-funding-summary="true">
    <h3>Sources &amp; Uses</h3>
    <div className="fin-funding-columns">
      <div>
        <h4>Working inputs</h4>
        {(sizingAssumption || sponsorAssumption) && <dl className="fin-funding-rows">
          {sizingAssumption && <div><dt>Senior sizing</dt><dd>{sizingAssumption}</dd></div>}
          {sponsorAssumption && <div><dt>Sponsor selection</dt><dd>{sponsorAssumption}</dd></div>}
        </dl>}
        <p>Unmatched funding and first gap date are not calculated here. They need complete project uses, sized or committed debt, and dated funding flows.</p>
        <p>Save updates inputs only. Run separately to calculate funding under the applicable released rules.</p>
      </div>
      <div data-fin-funding-freshness={hasRun ? current ? "CURRENT" : "STALE" : "UNAVAILABLE"}>
        <h4 aria-live="polite">{hasRun ? current ? "Last Run" : "Last Run · not current for these inputs" : "Last Run"}</h4>
        {hasRun && sourcesUses.different_case && <p>This Run belongs to a different case.</p>}
        {date && <p>Run time: <time dateTime={date}>{runTime(date)}</time></p>}
        {f1 && <p>Modelled funding for this Run. The Senior commitment is not proof of disbursement.</p>}
        {f1 && f1.integrity !== "PASS" && <p>Funding balance does not establish Run Integrity or credit approval.</p>}
        {f1 ? <dl className="fin-funding-rows">
          <div><dt>Total uses</dt><dd>{display(amount(f1.total_uses))} <small>kEUR</small></dd></div>
          {fundingSources.map(([key, label]) => {
            const value = amount(f1.sources?.find(row => row.component_key === key));
            return <div key={key} data-fin-funding-source={key}><dt>{label}</dt><dd>{display(value)}{value !== null && <> <small>kEUR</small></>}</dd></div>;
          })}
          <div><dt>Total sources</dt><dd>{display(amount(f1.total_sources))} <small>kEUR</small></dd></div>
          <div data-fin-funding-residual={status}><dt>{residualLabel}</dt><dd>{display(residualAmount)}{residualAmount !== null && <> <small>kEUR</small></>}</dd></div>
        </dl> : <p>{hasRun ? "This Run has no complete, identity-bound Sources & Uses evidence." : sourcesUses.reason || "No committed Sources & Uses is available."}</p>}
        {f1 && sourcesUses.different_case === false && <ConstructionFundingSchedule rows={f1.construction_rows} />}
      </div>
    </div>
  </section>;
}
