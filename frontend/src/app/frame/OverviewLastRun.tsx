// B1f: the start page ends with the main results of the last run and a link to all of them. Nothing is estimated before a run.
import { useReportPrecision } from "../ReportPrecision";
import { reportMetric } from "../reportFormatting";
import type { StatementsPayload, WorkspacePayload } from "../types";
import { VerticalScopeBanner } from "../VerticalScope";

const SHOWN = /^(Project IRR|Pure Equity IRR|Total Sponsor IRR)$/i;
const NAME: Record<string, string> = { "pure equity irr": "Equity IRR", "total sponsor irr": "Total sponsor IRR" };

export function OverviewLastRun({ workspace, statements }: { workspace: WorkspacePayload; statements: StatementsPayload | null }) {
  const { precision } = useReportPrecision();
  const state = workspace.freshness.state;
  const rows = [...(statements?.results.metrics ?? []).filter((m) => SHOWN.test(m.label)), ...(statements?.results.lender_metrics ?? []).filter((m) => /min.*dscr/i.test(m.key))];
  return <section className="wsf-panel" aria-labelledby="wsf-last-run" data-overview-last-run={state}>
    <h2 id="wsf-last-run">Last run</h2>
    {state === "NOT_RUN" || !workspace.identity ? <p role="status">There is no run yet. Press Run at the top. Saving does not run the model.</p> : <>
      <p className="wsf-soft">{state === "CURRENT" ? "Uses the inputs as they are saved now." : "The inputs changed after this run. Run again to update the results."}</p>
      {!statements ? <p role="status">Loading the results…</p> : <dl className="wsf-facts">{rows.map((m) => <div key={m.label}><dt>{NAME[m.label.toLowerCase()] ?? (/dscr/i.test(m.label) ? "Lowest cover (DSCR)" : m.label)}</dt>
        <dd>{m.available ? reportMetric(m.display || "", "kEUR", precision) : "n/a"}</dd></div>)}</dl>}
      <p><a href="#results">All results</a></p></>}
    <VerticalScopeBanner vertical={workspace.vertical} />
  </section>;
}
