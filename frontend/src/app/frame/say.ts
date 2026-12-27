// B1f: the parts both layouts share keep their texts; the new workspace shows the plain version of the same text. A sentence with its own
// plain version is in this list; any other one loses its codes and internal words. No figure, state or rule is changed here.
import { useCallback } from "react";
import { useFramed } from "./layout";
import { INTERNAL_WORDS, plainWords } from "./plainMessage";

const PLAIN: Record<string, string> = {
  // Debt
  "Debt overview": "Senior loan of one run", "Committed Run": "Run", "Edit funding inputs": "Change the funding",
  "Contractual DSCR terms recorded with this Run": "Cover the loan agreement asks for",
  "The two inputs are recorded with each Run when it is committed; editing them later never changes a historical Run.": "Each run keeps the limits it was run with.",
  "The Senior sizing target and the lock-up threshold are separate controls and are not these terms.": "The cover that sets the size of the loan is a different value.",
  "Edit DSCR terms in Inputs → Financing": "Change the limits on the Funding page",
  "Model-evaluated Event-of-Default condition on the Minimum DSCR entered for this Run. It is not a legally adjudicated Event of Default, nonpayment or default.": "This compares the cover with the limit you entered. It does not decide whether the loan agreement is broken.",
  "An Event-of-Default threshold or covenant status is a model-evaluated condition on the terms entered, not a legally declared default and not proof of a missed payment.": "This compares the cover with the limits you entered. It does not decide whether the loan agreement is broken.",
  "Covenant monitor": "Cover against each limit", "Metric": "Test", "Headroom": "Room left", "Basis and periods": "How it is measured",
  "Input (recorded with this Run)": "Entered value", "Run result": "From the run", "Existing control": "Entered value", "Sizing assumption · not a covenant": "Sets the size of the loan", "Observation": "For information",
  "Key debt metrics": "Main figures", "Persisted Run summary. Equals the mean of the applicable per-period DSCR.": "Mean over the periods with loan payments.",
  "Persisted actual gearing (Senior ÷ Total Project Uses).": "Senior loan divided by all project costs.", "Persisted terminal Senior state.": "The end of the loan contract. The loan can be repaid earlier.",
  "Not evidenced by this Run": "Not known from this run", "Debt schedule & covenant detail": "Loan by period", "Export CSV (raw values)": "Download CSV",
  "kEUR · ▲ funding · ▼ release (as persisted)": "kEUR · ▲ paid in · ▼ paid out",
  "The required DSRA amount is not persisted with a Run (it is derived by the engine); only the balance and its movements are.": "A run stores the balance of the reserve account, not the amount it has to hold.",
  "A standby reserve facility (DSRF) commitment and its drawings are not persisted with a Run. A cash DSRA balance is not a DSRF commitment.": "A run does not store a standby loan for reserves.",
  "Period-by-period debt schedule and covenant detail for this committed Run": "Senior loan and its tests by period", "Required, actual, headroom and status of each DSCR term for this committed Run": "Required cover, cover of the run, room left and state",
  "Test basis": "How the cover is measured", "Period status matrix": "State of each period", "DSCR & LLCR profile": "Cover by period",
  // Building costs by month
  "Default: per-category construction timing (no monthly override saved; no monthly amounts inferred pre-Run).": "No months are entered. Each cost follows the months of its own line.",
  "CAPEX spending profile": "Building costs by month", "PREVIEW IS NOT A RESULT": "Not a result", "Committed Last Run — Sources & Uses and IDC": "Last run: sources, costs and interest while building",
  // Running costs by year
  "Last Run — all-in OPEX by period": "Running costs of the last run by period",
  "Not available: this project has no committed Run yet. Last-Run OPEX is shown only from a committed immutable Run — no estimate is made from the working copy.": "There is no run yet. The amounts appear here after the first run.",
  "Not available: the committed Run's evidence does not carry operating-expense periods. Nothing is invented in its place.": "The last run has no running costs by period.",
  // Analysis
  "Last Run charts": "Charts of the last run", "Run history & compare": "Compare runs",
  "SHL cash interest receipt": "Shareholder loan interest received", "SHL principal receipt": "Shareholder loan repayment received",
  "CFADS is the PF waterfall's cash available to Senior debt service (fcf_banks_keur). DSCR and DSRA balance come from the Run's debt schedule and are shown only where its period date matches.":
    "CFADS is the cash available for loan payments. The cover (DSCR) and the reserve balance are shown in the periods with a loan.",
  "engine-derived target is not persisted with the Run": "The run does not hold the amount the reserve has to reach",
  "Investor evidence is unavailable for this Run. Save an agreement and Run; earlier allocations are not reconstructed.": "The last run has no split between owners. Save the owners and run the model.",
  "Minimum DSCR": "Lowest cover before default", "Contractual DSCR — covenant": "Cover in the loan agreement", "Debt-service coverage — 1.00x": "Cash covers the loan payments", "Lock-up DSCR": "Cover below which nothing is paid out",
  "Sizing target DSCR": "Target cover", "No value is configured for this term in this Run. No default is assumed.": "Not entered", "threshold not recorded with this Run": "Not in this run", "no LLCR covenant term is recorded with a Run": "Not in this run",
  "INACTIVE": "Payouts were not blocked", "ACTIVE": "Payouts were blocked", "AT OR ABOVE TARGET": "Reached", "BELOW TARGET": "Not reached",
  "UNAVAILABLE": "n/a", "Not configured": "Not entered", "NOT CONFIGURED": "Not entered", "NO DEFICIENCY FOUND": "Enough", "No deficiency found": "Enough", "Unavailable": "n/a",
  // Funding, results, comparison and field notes
  "describe funding and must reconcile with legal equity before Run.": "are the money of the owners. They have to add up to the share capital before the run.",
  "Project authority label": "Who approved the project terms",
  "Sponsor authority label": "Who approved the terms of the owners",
  "Credit coverage authority label": "Who approved the cover",
  "Rate authority": "Where the rate comes from",
  "Target DSCR authority": "Where the target cover comes from",
  "Repayment profile follows this saved sizing selection: DSCR sculpting with gearing cap, or level principal. There is no independent facility repayment override here. Inherit preserves the existing strategy; Save does not Run.": "Repayment follows the way the loan is sized: by cover with a limit on the loan share, or in equal parts.",
  "Released reserve policies: no override, NONE, and CASH_DSRA with a fixed amount (funds a cash reserve in Uses). Forward-looking debt-service coverage and DSRF standby support (commitment fees, drawn interest, replenishment, hybrid cash/facility cover) are not released and cannot be newly selected.": "A reserve can stay as it is, be left out, or hold a fixed amount of cash paid at the start. A reserve that follows future payments and a standby loan are not available.",
  "Enter committed additional equity explicitly, including zero if intended. Equity must be callable when each window needs it. Leave the haircut blank for the base case only.": "Enter the extra share capital, also when it is 0. It has to be available when it is needed. Leave the reduction empty for the base case only.",
  "Committed additional equity (kEUR)": "Extra share capital, kEUR",
  "Senior principal in the committed Run ·": "Senior loan in the last run ·",
  "IMMUTABLE EVIDENCE": "Never changes",
  "Committed Runs of this project, newest evidence first. Historical Runs never change; Save and Run are separate. Project results:": "Newest run first. A saved run never changes. Results of the project:",
  "Provenance": "Details for support",
  "NOT RUN — no committed Run exists for this project yet.": "There is no run yet.",
  "Select two or three committed Runs in the history above to compare them. The first selected Run is the reference.": "Choose two or three runs above to compare them. The first one is the base of the comparison.",
  "Reading the committed Run history…": "Reading the runs…", "Reading committed Run history…": "Reading the runs…",
  "Reading selected committed evidence…": "Reading the chosen runs…", "Reading committed Run evidence…": "Reading the last run…",
  "No committed Run; staged terms are not funded cash.": "There is no run yet. The terms above are not money that was paid.",
  "Technical source of each figure": "Details for support",
  "Only metrics the committed Run publishes are shown. Any other lender metric stays unavailable; none is estimated or replaced by zero. This is not a full set of lender-grade metrics.": "Only figures the run holds are shown. A figure it does not hold is never shown as 0.",
  "Technical source": "Details for support",
  "PIK and mezzanine accrual have no engine authority.": "Loans whose interest is added to the debt are not calculated.",
  "Residual funding is equity only in this mode.": "With these loans the rest can only be paid with share capital.",
  "Waterfall mechanisms beyond residual common equity": "Other ways of sharing the cash between owners",
  "Not persisted by the Run summary (sponsor valuation rate not set)": "No discount rate is entered",
  "Not persisted by the canonical clean sponsor schedule": "The run does not hold this figure",
  "Legacy snapshot key. Canonical key rev_ppa_base_tariff wins when present; this field is the fallback for snapshots pre-dating C2B2.": "An older place for the contract price. It is used only when the contract price above is empty.",
  "Legacy snapshot key. Canonical key rev_ppa_term_years wins when present.": "An older place for the length of the contract. It is used only when the length above is empty.",
  "Calendar-year merchant price schedule as JSON array: [{\"year\": 2042, \"price_eur_mwh\": 75.12}, ...]. Sorted ascending by year. When present, overrides market_prices_curve. Synthetic illustrative schedule; no external workbook source is embedded.": "Market price of each calendar year. Enter it in the table of market prices.",
};

/** The note of a field: its plain version, or nothing when it only explains how the value is stored. */
export function sayNote(text: string): string {
  const own = PLAIN[text.replace(/\s+/g, " ").trim()];
  return own ?? (INTERNAL_WORDS.test(text) || /[a-z]_[a-z]|[A-Z]_[A-Z]|\badapter\b|\bengine\b|\bpersisted\b/i.test(text) ? "" : text);
}

export function sayPlain(text: string): string {
  return PLAIN[text.replace(/\s+/g, " ").trim()] ?? plainWords(text);
}

/** `(text) => text` in the present layout, the plain version in the new workspace. */
export function useSay(): (text: string) => string {
  const framed = useFramed();
  return useCallback((text: string) => (framed ? sayPlain(text) : text), [framed]);
}
