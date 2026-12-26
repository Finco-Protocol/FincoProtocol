// B1c: where the money comes from and how each amount is set. Amounts are those of the last run; nothing is added up or estimated here.
import type { ReactNode } from "react";
import type { EquityShlDraft } from "../financing/equityShlDoc";
import type { EquityShlLastRunSummary } from "../financing/equityShlApi";
import type { FinancingStudioPayload, SuRow } from "../financing/types";
import { useReportPrecision } from "../ReportPrecision";
import { reportAmount } from "../reportFormatting";
import { payerOf } from "./WhoPays";

export interface OwnersView { draft: EquityShlDraft; lastRun: EquityShlLastRunSummary | undefined; canBeAlone: boolean }
const num = (row: SuRow | number | string | null | undefined): number | null => {
  const v = typeof row === "object" && row !== null ? row.value : row;
  return typeof v === "number" && Number.isFinite(v) ? v : null;
};

export function FundingSources({ studio, senior, owners, storage, changed, loading }: {
  studio: FinancingStudioPayload; storage: boolean; changed: boolean; loading: boolean; owners: OwnersView | null;
  /** The loan terms as entered now: they say how the amount is set, never the amount. */
  senior: { share: string; cover: string; method: string; none: boolean };
}) {
  const { precision } = useReportPrecision();
  const su = studio.sources_uses, view = su.view;
  const run = su.available && view?.run_kind === "LAST_RUN" && view.has_run && su.identity_bound === true && view.has_financing_evidence && !su.different_case ? view : null;
  const old = !!run && (run.freshness !== "CURRENT" || changed);
  const of = (key: string) => (run ? num(run.sources?.find((r) => r.component_key === key)) : null);
  const show = (v: number | null | undefined) => (typeof v === "number" ? reportAmount(v, precision) : "—");
  // The owners' amounts come with a second read. Beside the totals of a run they are shown only when they belong to that same run.
  const sameRun = !!su.run_snapshot_id && owners?.lastRun?.run_snapshot_id === su.run_snapshot_id;
  const own = run && sameRun && owners?.lastRun?.terms_persisted ? owners.lastRun : null;
  const payer = owners ? payerOf(owners.draft) : storage ? "CAPITAL" : null;
  const most = owners?.draft.noSenior ? `. At most ${owners.draft.ownerLimitKeur || "—"} k€` : "";
  const entered = (v: string) => (v.trim() === "" ? "Not entered" : `${v} k€`);
  const row = (key: string, name: string, how: ReactNode, amount: ReactNode) => <tr key={key} data-funding-source={key}><th scope="row">{name}</th><td>{how}</td><td className="num">{amount}</td></tr>;
  const loan = senior.none ? "Not used" : <>The most the project can repay{senior.cover && <> at a cover of {senior.cover}</>}, and at most {senior.share || "—"} % of all that has to be paid</>;
  const residual = run ? num(run.residual) : null;
  return <section className="wsf-panel" aria-label="Where the money comes from" data-funding-sources={payer ?? "UNKNOWN"}>
    <div className="wsf-scroll" tabIndex={0} role="region" aria-label="Sources of money"><table className="wsf-table">
      <thead><tr><th scope="col">Source</th><th scope="col">How the amount is set</th><th scope="col" className="num">{old ? "Last run, before your changes" : "Last run"}, k€</th></tr></thead>
      <tbody>
        {row("senior", "Senior loan", senior.method || loan, senior.none && !run ? "—" : show(of("senior_debt_keur")))}
        {owners ? <>
          {row("capital", "Share capital", `Fixed amount: ${entered(owners.draft.shareCapitalKeur)}`, show(own?.share_capital_keur))}
          {row("premium", "Share premium", `Fixed amount: ${entered(owners.draft.sharePremiumKeur)}`, show(own?.share_premium_keur))}
          {row("other", "Other capital", `Fixed amount: ${entered(owners.draft.otherEquityBeforeShlKeur)}`, show(own?.other_equity_keur))}
          {row("rest", "More share capital", payer === "CAPITAL" ? `Pays the rest${most}` : "Not used", show(own?.additional_equity_keur))}
          {row("shl", "Shareholder loan", payer === "LOAN" ? `Pays the rest${most}` : owners.draft.keepShlTerms ? "Not used. Its terms are kept" : "Not used", show(of("shareholder_loan_cash_keur")))}
          {payer === "NOBODY" && row("gap", "Nobody", "The rest stays open. The run stops and shows the gap", "—")}
        </> : <>
          {row("capital", "Share capital", storage ? "Pays the rest" : "Loading", show(of("share_capital_and_other_equity_keur")))}
        </>}
        <tr className="is-off" data-funding-source="unavailable"><th scope="row">Second loan, mezzanine</th><td>Not available yet</td><td className="num">—</td></tr>
        <tr className="is-total" data-funding-source="total"><th scope="row">All sources</th><td /><td className="num">{show(run ? num(run.total_sources) : null)}</td></tr>
        <tr className="is-total" data-funding-source="need"><th scope="row">What has to be paid</th><td>Building costs, fees, interest while building and first reserves</td><td className="num">{show(run ? num(run.total_uses) : null)}</td></tr>
      </tbody></table></div>
    {!run && (loading ? <p role="status">Loading the last run.</p> : <p data-funding-no-run="true">{su.different_case ? "The last run belongs to another scenario." : "Amounts appear after a run."}</p>)}
    {run && owners && !sameRun && <p role="status" data-funding-owners-pending="true">The amounts of the owners for this run are not loaded yet.</p>}
    {run && run.balance_status !== "BALANCED" && residual !== null && <p role="alert" data-funding-unbalanced="true"><strong>The sources of this run do not match the need.</strong> Difference: {show(residual)} k€.</p>}
    <p data-funding-cover={senior.none ? "n/a" : "used"}>{senior.none ? <>Debt cover: <strong>n/a</strong>, because there is no senior loan.</>
      : storage ? "A battery can also be paid with share capital only." : owners?.canBeAlone ? "The owners can also pay the project alone. Choose it under Owners." : "Solar and wind projects need a senior loan. A project without one is not available."}</p>
  </section>;
}
