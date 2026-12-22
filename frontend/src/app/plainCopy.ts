// Finance-language copy for the registry-driven editors (U02).
//
// The field registry's `help_text` is written for engineers (adapter names, internal
// controls, ticket codes).  It stays available behind a "Technical note" disclosure, but
// the visible hint is plain language.  Pure presentation: no value, label, unit, binding
// or validation is changed.

/** What to show for one field: a visible plain hint and, when different, the raw registry note. */
export interface FieldHelp { hint?: string; technical?: string }

// C06 Correction C: "Excel CF row NN" markers are canonical provenance citations (engineer-oriented), like the
// adapter and ticket markers below — they belong behind the Technical-note disclosure, never as a visible hint.
// This keeps provenance and caveats available (the disclosure is user-reachable) while a saved project's visible
// field hints stay plain-language product text (no prototype/demo/synthetic wording on screen).
const TECHNICAL_SIGNS = /\b(R\d+\/N\d+|PARTIAL|CAS|inputs_section|data-grid-source|input_adapter|adapter|ProjectInputs|ScenarioRunner|typed|period-rate|snapshot|authority|serializ\w*|canonical (adapter|Run)|scalar IS|workspace-draft|Excel CF row)\b/i;

const PLAIN_BY_FIELD: Record<string, string> = {
  "project_setup.identity.country_market": "Market code: XA, XB or XC for the generic reference markets, or the two-letter ISO country code of a real market.",
  "project_setup.identity.currency": "Display label only. The model calculates in EUR.",
  "project_setup.identity.scenario": "Label of the scenario this Working Copy is set to. Scenarios are managed in the Scenarios section.",
  "project_setup.technical.capacity_factor": "Calculated by the model from P50 operating hours (P50 hours ÷ 8,760 h/yr).",
  "project_setup.technical.yield_loss_basis": "Which availability losses your P50 and P90 hours already contain. A loss that is already included is not deducted again.",
  "project_setup.technical.plant_availability_pct": "Leave blank to use the model's default. Enter 0 only if the plant never runs.",
  "project_setup.technical.grid_availability_pct": "Leave blank to use the model's default. Enter 0 only if the grid never takes energy.",
  "project_setup.technical.annual_degradation_pct": "Yearly output loss from the second operating year. Leave blank to use the model's default; enter 0 for no degradation.",
  "debt.valuation.configuration": "Valuation discount policy and Shareholder Loan (SHL) timing basis (FIN-V2-3 structured contract). View and edit in Financing → Investors & sponsor.",
  "debt.senior.gearing_pct": "Senior debt as a share of the funding need.",
  "debt.senior.target_dscr": "Target debt service cover, as a multiple. If the detailed financing schedule sets cover period by period, this control is locked and the schedule controls it.",
  "debt.senior.interest_rate_pct": "All-in senior interest rate. If the detailed financing schedule sets the rate, this control is locked: the interest rate is controlled by the detailed financing schedule.",
  "revenue.ppa.indexation_policy": "When the tariff starts to escalate. \u201cContract anniversary\u201d counts annual steps from the Indexation Start Date below, which is then required.",
  "revenue.ppa.indexation_start_date": "Reference date from which annual escalation steps are counted. Required only when the policy is \u201cContract anniversary\u201d; leave blank otherwise.",
  "debt.bankability.configuration": "Detailed bankability settings. Edit them in the Bankability tab; they are not edited as free text here.",
  "debt.financing.instruments": "Senior facility structure, including a second senior facility. Editing it is not available yet; the Run uses only the selected scenario's scope.",
};

/** C06 Correction C product-truth rule: a field hint is product text shown on a saved, canonical project. Any help
 *  copy carrying prototype/demo/synthetic wording (registry provenance meta-language) is by definition engineer-oriented:
 *  it stays available behind the Technical-note disclosure and is never presented as the visible hint of a live field. */
const PRODUCT_TRUTH_SIGNS = /\b(synthetic|prototype|fictional|illustrative|demo)\b/i;

export function plainFieldHelp(fieldId: string, helpText: string | null | undefined): FieldHelp {
  let raw = (helpText ?? "").trim();
  if (fieldId === "project_setup.technical.capacity_factor" && raw.includes("8760 × capacity_mw")) {
    raw = "Computed: p50_hours / 8760. Stored in snapshot for display; engine recomputes from p50_hours.";
  }
  const plain = PLAIN_BY_FIELD[fieldId];
  if (plain) return { hint: plain, technical: raw && raw !== plain ? raw : undefined };
  if (raw && PRODUCT_TRUTH_SIGNS.test(raw)) return { technical: raw };
  if (raw && TECHNICAL_SIGNS.test(raw)) return { technical: raw };
  return { hint: raw || undefined };
}

/** Plain labels for the stored option values of registry selects (the stored value is unchanged; only what is read on screen). */
const PLAIN_OPTION_LABELS: Record<string, Record<string, string>> = {
  "project_setup.technical.yield_loss_basis": {
    GROSS_BEFORE_AVAILABILITY: "No availability losses (gross)",
    NET_OF_PLANT_AVAILABILITY: "Plant availability",
    NET_OF_GRID_AVAILABILITY: "Grid availability",
    NET_OF_PLANT_AND_GRID_AVAILABILITY: "Plant and grid availability (net)",
  },
  "revenue.ppa.indexation_policy": {
    FIRST_FULL_CALENDAR_YEAR_AS_BASE: "First full calendar year is the base year",
    AFTER_FIRST_FULL_OPERATING_YEAR: "Escalate after the first full operating year",
    CONTRACT_ANNIVERSARY: "Contract anniversary (from the Indexation Start Date)",
  },
};
export const plainOptionLabel = (fieldId: string, option: string): string | undefined => PLAIN_OPTION_LABELS[fieldId]?.[option];

/** Why a non-editable field cannot be typed over, by its binding label. */
export const BINDING_PLAIN: Record<string, string> = {
  "display-only": "Calculated by the model; it cannot be edited.",
  "template-locked": "Fixed when the project was created.",
  partial: "Shown for reference. It is not a direct input to the calculation, so it cannot be edited here.",
};

export const STRUCTURED_PLAIN = "Detailed configuration. It is not edited as free text here.";
