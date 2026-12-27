// The lender's view of one saved run, in the words of the new workspace. Every figure and state comes from the stored credit review of that
// run (the same answer the present layout shows); nothing is calculated or judged here. A figure the run does not hold says so.
import { type ReactNode, useEffect, useState } from "react";
import { fetchCreditDecision } from "../credit/api";
import { Headroom } from "../credit/CreditDecisionPanel";
import type { CreditCell, CreditFinding, CreditPayload, CreditRunView } from "../credit/types";
import { debtMetricsRunLink } from "../debtmetrics/debtMetricsLink";
import { reportMetric } from "../reportFormatting";
import { useReportPrecision } from "../ReportPrecision";
import { PlainText } from "./PlainText";
import { sayPlain } from "./say";

type Read = { payload: CreditPayload } | { failure: { code?: string; message?: string } } | null;

/** The stored review of one run. Without a run id it is the review of the last run. */
export function useLenderReview(project: string, runId: string | null, reloadKey: string | number, wanted = true): { read: Read; run: CreditRunView | null; again: () => void } {
  const [read, setRead] = useState<Read>(null);
  const [nonce, setNonce] = useState(0);
  useEffect(() => {
    setRead(null);
    if (!wanted) return undefined;
    const controller = new AbortController();
    void fetchCreditDecision(project, runId ? [runId] : [], controller.signal).then((answer) => {
      if (!controller.signal.aborted) setRead(answer.ok ? { payload: answer } : { failure: answer });
    }).catch(() => { /* a newer request owns the page */ });
    return () => controller.abort();
  }, [project, runId, reloadKey, nonce, wanted]);
  const run = read && "payload" in read ? read.payload.data?.runs[0] ?? null : null;
  return { read, run: runId && run && run.identity.history_id !== runId ? null : run, again: () => setNonce((n) => n + 1) };
}

export const dayOf = (iso: unknown) => {
  const d = typeof iso === "string" && /^\d{4}-\d{2}-\d{2}/.test(iso) ? new Date(`${iso.slice(0, 10)}T00:00:00Z`) : null;
  return d ? d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }) : null;
};
const SET_BY: Record<string, string> = {
  GEARING: "The limit on the loan's share of the project", DSCR: "The cover the lender asks for", BOTH: "The share limit and the cover, at the same amount",
};
const setBy = (run: CreditRunView): string | null => (run.capacity.explicit_commitments ? "You entered the amount" : SET_BY[String(run.capacity.binding_constraint?.v ?? "")] ?? null);
const noLoan = (run: CreditRunView) => run.structure.commitment?.v === 0;
/** Repaid on, and whether that is before the date in the contract. Both are dates of the run. */
export function repayment(run: CreditRunView): { last: string | null; contract: string | null; early: boolean; repaid: boolean } {
  const tenor = run.structure.tenor ?? {}, last = tenor.last_debt_service_date?.v, contract = tenor.contractual_maturity_date?.v;
  return { last: dayOf(last), contract: dayOf(contract), repaid: run.structure.maturity?.status?.v === "REPAID",
    early: typeof last === "string" && typeof contract === "string" && last.slice(0, 10) < contract.slice(0, 10) };
}
const MISSING = "UNSUPPORTED_EVIDENCE_MISSING";
const tail = (f: CreditFinding) => f.id.split(":").pop() ?? "";
const OBSERVED_TO_LOOK_AT = new Set(["CD-LOCKUP", "CD-MATURITY"]);
// NOT_TRIGGERED…: the lowest cover stays above the level at which the loan would be in default.
const PASSED = new Set(["PASS", "COMPLIANT", "NOT_APPLICABLE", "NOT_TRIGGERED_UNDER_THIS_FLOOR"]);
/** What the run cannot say about its own checks and those of the loan. A run without a check result is never shown as passed. */
export const unchecked = (run: CreditRunView, all: CreditFinding[]) => new Set(notHeld(all).map(nameOf)).size + (["PASS", "FAIL", "INCOMPLETE"].includes(String(run.identity.integrity)) ? 0 : 1);
/** Findings that need a look: anything of the run that did not simply pass. What the run does not hold is listed apart. */
export const toLookAt = (all: CreditFinding[]) => all.filter((f) => f.classification !== MISSING
  && (f.status === "OBSERVED" ? OBSERVED_TO_LOOK_AT.has(tail(f)) : !PASSED.has(f.status)));
export const notHeld = (all: CreditFinding[]) => all.filter((f) => f.classification === MISSING);
const NAME: Record<string, string> = {
  "CD-F2": "The cash does not cover the loan payment in at least one period", "CD-SHORTFALL": "Periods in which the cash does not cover the loan payment",
  "CD-LOCKUP": "Payments to the owners are blocked in some periods", "CD-MATURITY": "The loan is not fully repaid at the end of its contract", "CD-INTEGRITY": "This run did not pass all its checks",
  "CD-EOD": "Lowest cover before default", "CD-COV-DSCR": "Cover in the loan agreement", "CD-F5": "Equity IRR", "CD-LLCR": "Cover over the loan's life (LLCR)", "CD-PLCR": "Cover over the project's life (PLCR)",
  "CD-SWEEP": "Early repayment from spare cash", "CD-BINDING": "What set the amount of the loan",
  "QM-SD-003": "Cover is the cash divided by the loan payment", "QM-SD-004": "Loan payments fit the cover the loan was set for", "QM-SD-005": "The loan calculation finished", "QM-SD-006": "The loan stays within its share limit",
  "QM-SD-007": "Lowest cover against the cover the loan was set for", "QM-CASH-002": "The amount the loan reserve has to reach", "QM-COV-001": "Lowest cover the lender accepts",
  "QM-COV-002": "Lowest cover against the level that blocks payments to the owners", "QM-COV-003": "Cover over the loan's life (LLCR)", "QM-COV-004": "The three cover limits are in the right order",
};
const nameOf = (f: CreditFinding) => NAME[tail(f)] ?? sayPlain(f.title);
const datesIn = (text: string) => [...text.matchAll(/\d{4}-\d{2}-\d{2}/g)].map((m) => dayOf(m[0])).join(", ") + (text.includes("…") ? " and more" : "");

/** One check of the loan that needs a look, with the figure of the run beside its limit. */
function Finding({ f }: { f: CreditFinding }) {
  return <li data-finding={tail(f)}><strong>{nameOf(f)}.</strong>{" "}
    {f.actual?.v != null && typeof f.actual.v === "number" && <>This run: {f.actual.d}. </>}{f.threshold?.v != null && <>Limit: {f.threshold.d}. </>}{typeof f.period === "string" && datesIn(f.period) && <>Periods to {datesIn(f.period)}.</>}</li>;
}

export function LenderReview({ project, runId, reloadKey }: { project: string; runId: string | null; reloadKey: string | number }) {
  const { precision } = useReportPrecision();
  const { read, run, again } = useLenderReview(project, runId, reloadKey);
  if (!read) return <p role="status">Loading the lender's view…</p>;
  if ("failure" in read) return <section className="wsf-panel" data-lender-review="failed"><h2>What the lender sees</h2>
    <p role="status"><PlainText message={read.failure.message ?? "This part could not be loaded."} code={read.failure.code} /></p><button type="button" className="fm-btn" onClick={again}>Try again</button></section>;
  if (!run || !read.payload.data) return null;
  const s = run.structure, c = run.capacity, findings = read.payload.data.findings, look = toLookAt(findings), unknown = [...new Set(notHeld(findings).map(nameOf))];
  const cell = (v: CreditCell | null | undefined, money = false) => (v && v.v !== null && v.v !== undefined ? <>{money ? reportMetric(`${v.d} kEUR`, "kEUR", precision) : v.d}</> : <span className="wsf-soft">Not in this run</span>);
  const row = (key: string, name: string, value: ReactNode, note?: ReactNode) => <tr data-lender-row={key}><th scope="row">{name}</th><td data-kind="number">{value}</td><td>{note}</td></tr>;
  if (noLoan(run)) return <section className="wsf-panel" data-lender-review="none"><h2>What the lender sees</h2><p>This run has no senior loan.</p></section>;
  const paid = repayment(run), tight = (c.tightest ?? []) as Array<{ date?: string; dscr?: CreditCell; target?: CreditCell; base_cfads?: CreditCell; debt_service?: CreditCell }>;
  return <>
    <section className="wsf-panel" data-lender-review={run.identity.history_id} aria-labelledby="wsf-lender">
      <h2 id="wsf-lender">How the loan was set</h2>
      <div className="wsf-scroll" tabIndex={0} role="region" aria-label="Loan figures"><table className="wsf-table"><thead><tr><th scope="col">Figure</th><th scope="col" data-kind="number">This run</th><th scope="col">Meaning</th></tr></thead><tbody>
        {row("amount", "Loan", cell(s.commitment, true), setBy(run) ? <>Set by: {setBy(run)}.</> : "The run does not say what set the amount.")}
        {!c.explicit_commitments && row("by-cover", "Most the cover allows", cell(c.dscr_debt_capacity, true))}
        {!c.explicit_commitments && row("by-share", "Most the share limit allows", cell(c.gearing_debt_capacity, true))}
        {row("share", "Share of the project", cell(s.actual_gearing), s.requested_gearing?.v != null && <>Limit: {s.requested_gearing.d}</>)}
        {row("cover", "Lowest cover (DSCR)", cell(c.min_dscr), c.target_dscr?.v != null && <>{c.cover_by_income ? <>The amount was set for {c.cover_by_income.contract.d} on contract income and {c.cover_by_income.market.d} on market income.</> : <>The amount was set for {c.target_dscr.d}.</>} Mean cover: {cell(c.avg_dscr)}</>)}
        {c.cover_by_income && row("cover-by-income", "Contracts in the lender's revenue", <>{c.cover_by_income.contract_share_lowest.d} to {c.cover_by_income.contract_share_highest.d}</>, "Each half-year has its own share, so it has its own cover.")}
        {c.bank_prices && row("bank-prices", "Market prices of the bank", <>{c.bank_prices.lowest} to {c.bank_prices.highest} €/MWh</>, <>For {c.bank_prices.first_year} to {c.bank_prices.last_year}. They set the loan; cash and returns use the project&apos;s own prices.</>)}
        {c.repayment_method && row("repayment-method", "Repayment", c.repayment_method.limit === "GEARING" ? "Same cover until the last date" : "As fast as the cover allows",
          c.repayment_method.limit === "GEARING" ? <>In the lender's case the cover is {c.repayment_method.cover_used.d}. The lender asks for {c.repayment_method.required_cover.d}.</> : "The cover sets the loan, so the same cover until the last date changes nothing.")}
        {row("llcr", "Lowest cover over the loan's life (LLCR)", cell(c.min_llcr))}
        {row("repaid", "Last loan payment", paid.last ?? <span className="wsf-soft">Not in this run</span>, paid.contract && <>{paid.early && paid.repaid ? "Repaid before the end of the contract" : "End of the contract"}: {paid.contract}</>)}
        {row("left", "Left to pay at the end of the contract", s.maturity?.status?.v === "OUTSTANDING_AT_MATURITY" && typeof s.maturity.balance_at_maturity?.v === "number" && Math.abs(s.maturity.balance_at_maturity.v) < 1 ? "Less than 1 kEUR, not 0" : cell(s.maturity?.balance_at_maturity, true))}
        {row("rate", "Interest rate", s.interest?.annual_rate_min?.v != null && s.interest.annual_rate_min.d !== s.interest.annual_rate_max?.d ? <>{s.interest.annual_rate_min.d} to {cell(s.interest.annual_rate_max)}</> : cell(s.interest?.annual_rate_min))}
        {row("reserve", "Loan reserve at the start", cell(s.reserve?.initial_dsra_funding, true))}
      </tbody></table></div>
      {tight.length > 0 && <><h3>Dates with the lowest cover</h3>
        <div className="wsf-scroll" tabIndex={0} role="region" aria-label="Dates with the lowest cover"><table className="wsf-table" data-lender-tightest="true"><thead><tr><th scope="col">Period ends</th><th scope="col" data-kind="number">Cover</th><th scope="col" data-kind="number">Cash for the loan</th><th scope="col" data-kind="number">Loan payment</th></tr></thead>
          <tbody>{tight.map((t, i) => <tr key={i}><th scope="row">{dayOf(t.date) ?? "Undated"}</th><td data-kind="number">{cell(t.dscr)}</td><td data-kind="number">{cell(t.base_cfads, true)}</td><td data-kind="number">{cell(t.debt_service, true)}</td></tr>)}</tbody></table></div></>}
      <h3>Checks of the loan</h3>
      {look.length === 0 ? <p data-lender-clear="true">No check of this loan failed. {["PASS", "FAIL", "INCOMPLETE"].includes(String(run.identity.integrity)) ? "" : "The main checks of this run could not be read. "}This is not a bank approval.</p>
        : <ul data-lender-findings={look.length}>{look.map((f, i) => <Finding key={`${f.id}-${i}`} f={f} />)}</ul>}
      {unknown.length > 0 && <details><summary>What this run cannot tell ({unknown.length})</summary><ul>{unknown.map((name) => <li key={name}>{name}</li>)}</ul>
        <p>These are not passed and not failed.</p></details>}
    </section>
    <details className="wsf-panel" data-lender-limits="true"><summary>Try other limits of a lender</summary><Headroom key={run.identity.history_id} project={project} historyIds={[run.identity.history_id]} /></details>
  </>;
}

/** Results: four things that stand out in the run on the page. It shows only when the stored review is of that same run. */
export function RunInsights({ project, snapshotId, reloadKey }: { project: string; snapshotId: string | null; reloadKey: string | number }) {
  const { read, run } = useLenderReview(project, null, reloadKey, Boolean(snapshotId));
  if (!snapshotId || !read || !("payload" in read) || !run || run.identity.snapshot_id !== snapshotId || !read.payload.data) return null;
  // Debt keeps the run that was chosen there last, so the link names the run these four things are about.
  const ofThisRun = (text: ReactNode) => <a {...debtMetricsRunLink(run.identity.history_id)}>{text}</a>;
  const findings = read.payload.data.findings, look = toLookAt(findings), named = look.filter((f) => tail(f) !== "CD-INTEGRITY"), paid = repayment(run), low = (run.capacity.tightest ?? [])[0];
  const cards: Array<[string, string, ReactNode]> = noLoan(run) ? [["loan", "Senior loan", "This run has none."]] : [
    ["set-by", "What set the loan", setBy(run) ?? "The run does not say."],
    ["weakest", "Lowest cover", low?.dscr?.v != null ? <>{low.dscr.d} in the period to {dayOf(low.date) ?? "an unknown date"}</> : "Not in this run"],
    ["repaid", "Loan repaid", paid.last && paid.repaid ? <>{paid.last}{paid.early && paid.contract && <>. The contract ends on {paid.contract}</>}</> : run.structure.maturity?.status?.v && paid.contract ? <>Not fully repaid by {paid.contract}</> : "Not in this run"],
  ];
  cards.push(["checks", "Checks of the loan", look.length ? ofThisRun(<>{look.length} to look at</>) : unchecked(run, findings) ? ofThisRun(<>None failed, {unchecked(run, findings)} could not be checked</>) : "None failed"]);
  return <section className="wsf-panel" data-run-insights={run.identity.history_id} aria-labelledby="wsf-stands-out"><h2 id="wsf-stands-out">What stands out</h2>
    <dl className="wsf-facts">{cards.map(([key, name, text]) => <div key={key} data-insight={key}><dt>{name}</dt><dd>{text}</dd></div>)}</dl>
    {named.length > 0 && <ul data-insight-findings={named.length}>{named.map((f, i) => <Finding key={`${f.id}-${i}`} f={f} />)}</ul>}
    <p>{ofThisRun("How the loan was set")}</p></section>;
}
