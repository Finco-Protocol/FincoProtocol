// B1c: where the money comes from and how each amount is set. Amounts are those of the last run; nothing is added up or estimated here.
import type { ReactNode } from "react";
import type { EquityShlDraft } from "../financing/equityShlDoc";
import type { EquityShlLastRunSummary } from "../financing/equityShlApi";
import type { FinancingStudioPayload, SuRow } from "../financing/types";
import { useReportPrecision } from "../ReportPrecision";
import { reportAmount } from "../reportFormatting";
import { payerOf } from "./WhoPays";

export interface OwnersView { draft: EquityShlDraft; lastRun: EquityShlLastRunSummary | undefined; canBeAlone: boolean }
/** The state of the second read, which has the owners' terms and how their capital is split. A project type without such terms is NOT_APPLICABLE. */
export type OwnersRead = "LOADING" | "READY" | "FAILED" | "INVALID" | "NOT_APPLICABLE";
const num = (row: SuRow | number | string | null | undefined): number | null => {
  const v = typeof row === "object" && row !== null ? row.value : row;
  return typeof v === "number" && Number.isFinite(v) ? v : null;
};

export function FundingSources({ studio, senior, owners, read, onRetry, storage, changed, loading, unread = false, pair = false }: {
  studio: FinancingStudioPayload; storage: boolean; changed: boolean; loading: boolean; owners: OwnersView | null; read: OwnersRead; onRetry: () => void;
  /** The totals themselves could not be read again. */
  unread?: boolean;
  /** Two saved senior loans are in use. A run then takes the rest from share capital, whatever the owners chose for one loan. */
  pair?: boolean;
  /** The loan terms as entered now: they say how the amount is set, never the amount. */
  senior: { share: string; cover: string; method: string; none: boolean };
}) {
  const { precision } = useReportPrecision();
  const su = studio.sources_uses, view = su.view;
  const run = su.available && view?.run_kind === "LAST_RUN" && view.has_run && su.identity_bound === true && view.has_financing_evidence && !su.different_case ? view : null;
  const old = !!run && (run.freshness !== "CURRENT" || changed);
  const of = (key: string) => (run ? num(run.sources?.find((r) => r.component_key === key)) : null);
  const show = (v: number | null | undefined) => (typeof v === "number" ? reportAmount(v, precision) : "—");
  // The split of the owners' capital comes with a second read. Beside the totals of a run it is shown only when it belongs to that same run;
  // until then their capital is one amount of the run itself, named as such.
  const sameRun = !!su.run_snapshot_id && owners?.lastRun?.run_snapshot_id === su.run_snapshot_id;
  const own = run && sameRun && owners?.lastRun?.terms_persisted ? owners.lastRun : null;
  const split = !run || own || storage || read === "NOT_APPLICABLE" ? null
    : read === "LOADING" || loading ? { state: "loading", text: "How the owners' capital is split in this run is still loading.", retry: false }
    : read === "FAILED" ? { state: "failed", text: "How the owners' capital is split could not be read.", retry: true }
    : read === "INVALID" ? { state: "invalid", text: "The saved terms of the owners cannot be read. See Owners below.", retry: false }
    : !su.run_snapshot_id || !owners?.lastRun?.run_snapshot_id || (sameRun && !owners.lastRun.terms_persisted)
      ? { state: "not-stored", text: "This run did not store how the owners' capital is split. A new run stores it.", retry: false }
      : { state: "other-run", text: "Another run was made meanwhile. Load the page again to see how the owners' capital is split.", retry: true };
  const capital = of("share_capital_and_other_equity_keur"), ownersLoan = of("shareholder_loan_cash_keur"), junior = of("junior_or_other_keur");
  const payer = owners ? (pair ? "CAPITAL" : payerOf(owners.draft)) : storage ? "CAPITAL" : null;
  const most = owners?.draft.noSenior && !pair ? `. At most ${owners.draft.ownerLimitKeur || "—"} k€` : "";
  const entered = (v: string) => (v.trim() === "" ? "Not entered" : `${v} k€`);
  const row = (key: string, name: string, how: ReactNode, amount: ReactNode) => <tr key={key} data-funding-source={key}><th scope="row">{name}</th><td>{how}</td><td className="num">{amount}</td></tr>;
  const loan = senior.none ? "Not used" : <>The most the project can repay{senior.cover && <> at a cover of {senior.cover}</>}, and at most {senior.share || "—"} % of all that has to be paid</>;
  const residual = run ? num(run.residual) : null;
  return <section className="wsf-panel" aria-label="Where the money comes from" data-funding-sources={payer ?? (read === "NOT_APPLICABLE" ? "FIXED" : "UNKNOWN")}>
    <div className="wsf-scroll" tabIndex={0} role="region" aria-label="Sources of money"><table className="wsf-table">
      <thead><tr><th scope="col">Source</th><th scope="col">How the amount is set</th><th scope="col" className="num">{old ? "Last run, before your changes" : "Last run"}, k€</th></tr></thead>
      <tbody>
        {row("senior", pair ? "Two senior loans" : "Senior loan", senior.method || loan, senior.none && !run ? "—" : show(of("senior_debt_keur")))}
        {owners ? <>
          {row("capital", "Share capital", `Fixed amount: ${entered(owners.draft.shareCapitalKeur)}`, show(own?.share_capital_keur))}
          {row("premium", "Share premium", `Fixed amount: ${entered(owners.draft.sharePremiumKeur)}`, show(own?.share_premium_keur))}
          {row("other", "Other capital", `Fixed amount: ${entered(owners.draft.otherEquityBeforeShlKeur)}`, show(own?.other_equity_keur))}
          {row("rest", "More share capital", payer === "CAPITAL" ? `Pays the rest${most}` : "Not used", show(own?.additional_equity_keur))}
          {row("shl", "Shareholder loan", payer === "LOAN" ? `Pays the rest${most}` : pair ? "Not used with two senior loans" : owners.draft.keepShlTerms ? "Not used. Its terms are kept" : "Not used", show(of("shareholder_loan_cash_keur")))}
          {payer === "NOBODY" && row("gap", "Nobody", "The rest stays open. The run stops and shows the gap", "—")}
          {split && row("equity", "All capital of the owners", "Share capital and other capital together", show(capital))}
        </> : <>
          {row("capital", storage ? "Share capital" : "All capital of the owners", storage ? "Pays the rest" : "Share capital and other capital together", show(capital))}
          {(!storage || !!ownersLoan) && row("shl", "Shareholder loan", "", show(ownersLoan))}
        </>}
        {!!junior && row("junior", "Other loans", "", show(junior))}
        <tr className="is-off" data-funding-source="unavailable"><th scope="row">{pair ? "Mezzanine loan" : "Second loan, mezzanine"}</th><td>Not available yet</td><td className="num">—</td></tr>
        <tr className="is-total" data-funding-source="total"><th scope="row">All sources</th><td /><td className="num">{show(run ? num(run.total_sources) : null)}</td></tr>
        <tr className="is-total" data-funding-source="need"><th scope="row">What has to be paid</th><td>Building costs, fees, interest while building and first reserves</td><td className="num">{show(run ? num(run.total_uses) : null)}</td></tr>
      </tbody></table></div>
    {!run && unread && <p role="alert" data-funding-unread="true">The amounts could not be read. <button type="button" className="fm-btn" onClick={onRetry}>Load again</button></p>}
    {!run && !unread && (loading ? <p role="status">Loading the last run.</p> : <p data-funding-no-run="true">{su.different_case ? "The last run belongs to another scenario." : "Amounts appear after a run."}</p>)}
    {split && <p role={split.state === "failed" || split.state === "invalid" ? "alert" : "status"} data-funding-owners-pending={split.state}>{split.text}
      {split.retry && <> <button type="button" className="fm-btn" onClick={onRetry}>Load again</button></>}</p>}
    {owners && read === "FAILED" && !unread && <p role="alert" data-funding-owners-old="true">The owners' terms could not be read again. Those shown are from the last read and may have changed.
      {!split?.retry && <> <button type="button" className="fm-btn" onClick={onRetry}>Load again</button></>}</p>}
    {run && run.balance_status !== "BALANCED" && residual !== null && <p role="alert" data-funding-unbalanced="true"><strong>The sources of this run do not match the need.</strong> Difference: {show(residual)} k€.</p>}
    <p data-funding-cover={senior.none ? "n/a" : "used"}>{senior.none ? <>Debt cover: <strong>n/a</strong>, because there is no senior loan.</>
      : storage ? "A battery can also be paid with share capital only." : owners?.canBeAlone ? "The owners can also pay the project alone. Choose it under Owners." : read !== "READY" ? "" : "Solar and wind projects need a senior loan. A project without one is not available."}</p>
  </section>;
}
