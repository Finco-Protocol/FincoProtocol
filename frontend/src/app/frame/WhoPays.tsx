// B1c: the owners' money. One question decides who pays the rest; the shareholder loan keeps its terms when it is not used.
// Every value goes to the shared pending changes through the one editor that owns this document. No amount is calculated here.
import { EQUITY_FIELDS, fieldApplies, fieldError, parseNonNegNumber, type EquityShlDraft } from "../financing/equityShlDoc";
import type { EquityShlOperatingPeriod } from "../financing/equityShlApi";

export type Payer = "LOAN" | "CAPITAL" | "NOBODY";
export const payerOf = (d: Pick<EquityShlDraft, "sponsorFundingMode" | "nobodyPays">): Payer =>
  d.sponsorFundingMode === "SHARE_CAPITAL_THEN_SHL" ? "LOAN" : d.nobodyPays ? "NOBODY" : "CAPITAL";

/** What to change in the draft for a choice. A loan that is no longer used keeps its terms; unusable typed terms fall back to the saved ones. */
export function choosePayer(payer: Payer, draft: EquityShlDraft, saved: EquityShlDraft): Partial<EquityShlDraft> {
  if (payer === "LOAN") return { sponsorFundingMode: "SHARE_CAPITAL_THEN_SHL", nobodyPays: false, keepShlTerms: false };
  const usable = (d: EquityShlDraft) => EQUITY_FIELDS.every((f) => !f.shl || !fieldApplies(f, { ...d, sponsorFundingMode: "SHARE_CAPITAL_THEN_SHL" })
    || !fieldError(f, { ...d, sponsorFundingMode: "SHARE_CAPITAL_THEN_SHL" })) && parseNonNegNumber(d.annualCouponPct, "").ok;
  const terms = usable(draft) ? draft : usable(saved) ? saved : null;
  const kept = terms && terms !== draft ? Object.fromEntries(EQUITY_FIELDS.filter((f) => f.shl).map((f) => [f.key, saved[f.key]])) : {};
  return { ...kept, sponsorFundingMode: "EQUITY_ONLY", nobodyPays: payer === "NOBODY", keepShlTerms: terms !== null };
}

export function WhoPays({ draft, saved, disabled, update, periods }: {
  draft: EquityShlDraft; saved: EquityShlDraft; disabled: boolean; update: (patch: Partial<EquityShlDraft>) => void; periods: EquityShlOperatingPeriod[];
}) {
  const payer = payerOf(draft), used = payer === "LOAN";
  const money = (key: "shareCapitalKeur" | "sharePremiumKeur" | "otherEquityBeforeShlKeur", field: string, label: string) =>
    <label className="wsf-field"><span>{label} <small>k€</small></span><input type="text" inputMode="decimal" value={draft[key]} disabled={disabled}
      data-eqshl-field={field} onChange={(e) => update({ [key]: e.target.value })} /></label>;
  const choice = (value: Payer, title: string, text: string) => <label><input type="radio" name="who-pays" checked={payer === value} disabled={disabled}
    data-who-pays={value} onChange={() => update(choosePayer(value, draft, saved))} /><span><strong>{title}</strong> {text}</span></label>;
  const pick = (key: keyof EquityShlDraft, field: string, label: string, options: Array<[string, string]>, off = false, map: (v: string) => Partial<EquityShlDraft> = (v) => ({ [key]: v })) =>
    <label className="wsf-field"><span>{label}</span><select value={String(draft[key])} disabled={disabled || off} data-eqshl-field={field}
      onChange={(e) => update(map(e.target.value))}>{options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>;
  const dated = periods.map((p): [string, string] => [String(p.period_index), `${p.period_start} to ${p.period_end}`]);
  return <div data-who-pays-editor={payer}>
    <div className="wsf-fields">
      {money("shareCapitalKeur", "share_capital_keur", "Share capital")}
      {money("sharePremiumKeur", "share_premium_keur", "Share premium")}
      {money("otherEquityBeforeShlKeur", "other_equity_before_shl_keur", "Other capital")}
      {pick("sponsorFundingTimingPolicy", "sponsor_funding_timing_policy", "When the owners pay", [["PRO_RATA_CONSTRUCTION", "Together with the loan, as costs arise"], ["ALL_AT_FC", "Everything at the start of building"]])}
    </div>
    <fieldset className="wsf-choice" disabled={disabled}><legend>Who pays whatever is left?</legend>
      {choice("LOAN", "Shareholder loan", "The owners lend the rest. It is repaid after the senior loan and the reserves.")}
      {choice("CAPITAL", "Share capital", "The owners pay the rest as capital. There is no shareholder loan.")}
      {choice("NOBODY", "Nobody. Show me the gap", "The amounts above are all there is. The run shows what is missing and stops.")}
    </fieldset>
    {payer === "NOBODY" && <p data-who-pays-note="true">Save and press Run: FINCO shows how much is missing. There are no results until somebody pays the rest.</p>}
    <details className="fin-shl-detail" data-fin-target="shl-detail" open={used || undefined}>
      <summary>Shareholder loan terms{!used && <small> · {draft.keepShlTerms ? "not used, kept for later" : "not used"}</small>}</summary>
      {used || draft.keepShlTerms ? <div className="wsf-fields" data-eqshl-shl-fields="true">
        <label className="wsf-field"><span>Yearly interest <small>%</small></span><input type="text" inputMode="decimal" value={draft.annualCouponPct} disabled={disabled}
          data-eqshl-field="annual_coupon_pct" onChange={(e) => update({ annualCouponPct: e.target.value })} /></label>
        {pick("repaymentMethod", "repayment_method", "Repayment", [["CASH_SWEEP", "From the cash that is left each half-year"], ["BULLET", "All at the end"]])}
        {pick("constructionPikEnabled", "construction_pik_enabled", "Interest while building", [["false", "None before the start of operation"], ["true", "Added to the loan"]], false, (v) => ({ constructionPikEnabled: v === "true" }))}
        {pick("constructionInterestMethod", "construction_interest_method", "Interest on that interest", [["SIMPLE", "No"], ["COMPOUND_PERIODIC", "Yes, every building period"]], !draft.constructionPikEnabled)}
        {pick("dayCountConvention", "day_count_convention", "Counting of days", [["PERIOD_AXIS_ACTUAL_YEAR", "Actual days, actual year"], ["ACT_365_FIXED", "Actual days, 365"], ["ACT_360", "Actual days, 360"]])}
        {pick("timingBasis", "timing_basis", "Repayment dates", [["COD_RELATIVE", "Follow the start of operation"], ["ABSOLUTE_INDEX", "Chosen half-years"]])}
        {draft.timingBasis === "ABSOLUTE_INDEX" && <>
          {pick("principalEligibilityStartPeriod", "principal_eligibility_start_period", "First repayment", [["", "Choose"], ...dated])}
          {pick("maturityPeriodIndex", "maturity_period_index", "Last repayment", [["", "Choose"], ...dated])}</>}
      </div> : <p>There are no stored terms. Choose <strong>Shareholder loan</strong> above to enter them.</p>}
    </details>
  </div>;
}
