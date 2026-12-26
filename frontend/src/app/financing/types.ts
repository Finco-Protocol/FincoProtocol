// Wire types of the RC-M Financing Studio adapter (app/v2/react_financing.py).  The view is the Legacy Debt-sheet context;
// the browser formats it and serialises typed inputs — validation and every economic rule stay on the server.

export interface BankabilityPeriod { number: number; index: number; start: string; end: string; target: number; rate_pct: number | null }

export interface BankabilityConfig {
  version?: number;
  sizing_mode?: string; lender_case?: string; day_count?: string;
  targets?: number[]; target_scalar?: number; rates_pct?: number[];
  fees?: { commitment_pct: number; structuring_pct: number; arrangement_pct: number };
  repayment?: "same_cover_full_term";
  bank_prices?: { start_year: number; prices_eur_mwh: number[] };
  cover_by_income?: { contract: number; market: number };
  reserve?: { mode: string; months: number; requirement_keur: number; commitment_keur: number; fee_pct: number };
}

export interface BankabilityView {
  available: boolean;
  reason?: string;
  config?: BankabilityConfig;
  lender?: string; renewable?: boolean; mode?: string; day_count?: string;
  fees_editable?: boolean; reserve_editable?: boolean; automatic_reserve?: boolean;
  fees?: { commitment_pct: number; structuring_pct: number; arrangement_pct: number };
  periods?: BankabilityPeriod[];
  scalar_target?: number;
  /** Present when the server knows the choice for this project; false = stored, but not available now. */
  full_term_repayment?: boolean;
  /** Market prices of the lender, one for each calendar year; `expected` is the project's own price of the year. */
  bank_prices?: { available: boolean; several_contracts: boolean; first_year: number; last_year: number;
    expected: Array<[number, number]>; start_year: number | null; prices_eur_mwh: number[] };
  cover_by_income?: { available: boolean };
}

export interface EvidenceMetric { label: string; value: number | null; display: string; source: string; reason: string }
export interface CapitalStackRow {
  instrument_id: string; name: string; type: string; rank: string; junior: boolean; editable: boolean;
  commitment_keur: number; currency: string; rate_type: string; rate_pct: number; day_count: string;
  repayment: string; grace_months: number; maturity_date: string;
  draws: Array<{ date: string; amount_keur: number }>; draws_total_keur: number; upfront_pct: number; commitment_fee_pct: number;
  status: string; executable: boolean; readiness: string | null;
}
export interface CapitalStack {
  available: boolean; reason?: string; status?: string; scope?: string; rows?: CapitalStackRow[];
  working?: { senior_commitments_keur: number; scheduled_draws_keur: number; reconciled: boolean; facility_count: number };
  last_run_label?: string; unsupported?: Array<{ name: string; reason: string; status: string }>; debt_service_priority?: string;
}

export interface SuRow { label: string; value: number | null; display: string; authority: string; reason: string; component_key?: string }
export interface ConstructionFundingRow { period: number; date: string | null; fields: SuRow[] }
export interface SourcesUsesView {
  run_kind: string; freshness: string; has_run: boolean; has_financing_evidence: boolean;
  sources?: SuRow[]; uses?: SuRow[]; total_sources?: SuRow | number | string | null; total_uses?: SuRow | number | string | null;
  residual?: SuRow | number | string | null; balance_status?: string; integrity?: string; integrity_note?: string;
  construction_rows?: ConstructionFundingRow[];
}

export interface DsraCashRow { period: number | string | null; date: string | null; cfads: EvidenceMetric; service: EvidenceMetric; funding: EvidenceMetric; release: EvidenceMetric }
export interface ReserveView {
  source_scope?: string;
  freshness?: string;
  activation?: string;
  draft_support?: string;
  support: string;
  target: string;
  months: number | null;
  requirement: EvidenceMetric;
  facility: EvidenceMetric;
  effective_detail?: string;
  last_run_initial_funded?: EvidenceMetric;
  last_run_peak_balance?: EvidenceMetric;
  last_run_target_status?: string;
}
export interface SponsorView {
  mode: string; equity: EvidenceMetric[]; other: EvidenceMetric[]; shl: EvidenceMetric[]; repayment: string; day_count: string;
  eligibility: number | null; maturity: number | null; returns: EvidenceMetric[]; valuation?: EvidenceMetric[];
}

export interface FinancingStudioPayload {
  ok: true;
  project: { code: string; protected_reference: boolean };
  editable: boolean;
  freshness: string;
  identity: { content_hash: string; workbook_version: string; scenario_id: string | null; scenario_name: string | null };
  save: { field_id: string; tokens_from: string };
  bankability: BankabilityView;
  senior_pricing_mode: string; senior_dscr_mode: string;
  debt_actual_senior_keur_display: string | null; debt_actual_gearing_pct_display: string | null;
  financing_evidence: { metrics: EvidenceMetric[]; cash_rows?: DsraCashRow[]; sizing_status?: string; sizing_reason?: string };
  reserve_view: ReserveView;
  sponsor_view: SponsorView;
  senior_detail_rows: Array<[string, string | null]>;
  senior_lock_reason: string | null;
  capital_stack: CapitalStack;
  solar_review?: { csrf_token: string; saved_draft?: SolarFinancingDraftView };
  multisenior: { available?: boolean; active?: boolean; scope?: string };
  sources_uses: {
    available: boolean; reason?: string; code?: string; view?: SourcesUsesView;
    run_at?: string | null; identity_bound?: boolean; different_case?: boolean; run_snapshot_id?: string | null;
  };
}

export interface SolarFinancingDrawTerms {
  commitment_keur: number; rate_pct: number; draw_date: string; maturity_date: string;
}
export interface SolarFinancingLenderTerms extends SolarFinancingDrawTerms {
  repayment: "LEVEL_PRINCIPAL" | "BULLET";
}
export interface SolarFinancingDraftTerms {
  senior: SolarFinancingLenderTerms; mezzanine: SolarFinancingLenderTerms; shl: SolarFinancingDrawTerms;
  day_count: "act_360" | "act_365"; junior_idc_book_life_years: number; max_lender_gearing_pct: number;
  committed_additional_equity_keur: number; ppa_haircut_pct: number | null;
}
export interface SolarFinancingDraftView {
  stored: string | null;
  terms: SolarFinancingDraftTerms | null;
  status: "NOT_SET" | "SAVED_DRAFT" | "INVALID_DRAFT";
}

// ── Investor & Sponsor agreement (app/v2/react_investors.py) ────────────────────────────────────────────────
export interface AgreementInvestor { investor_id: string; investment_class: string; ownership_fraction: number; commitment_keur: number }
export interface AgreementContribution { investor_id: string; cash_date: string; amount_keur: number }
export interface AgreementDocument {
  schema_version: number; agreement_id: string; version: number; currency: string; unit: string; policy: string;
  investors: AgreementInvestor[]; contributions: AgreementContribution[];
}
export interface InvestorEvidenceRow {
  investor_id: string; ownership_fraction: number; commitment_keur: number; total_paid_in_keur: number; uncalled_capital_keur: number;
  returned_capital_keur: number; residual_distributions_keur: number; unreturned_paid_in_keur: number;
  dpi: number | null; realized_moic: number | null; xirr: number | null; xirr_status: string;
}
export interface SponsorMetric { label: string; value: number | null; display: string; source: string; reason: string }
export interface InvestorHistoryEntry {
  history_id: string;
  ran_at: string;
  scenario_name: string;
  has_investor_evidence: boolean;
}
export interface InvestorPayload {
  ok: true; project: { code: string }; editable: boolean; state: string;
  selected_history_id?: string | null;
  identity: {
    scope?: "CURRENT" | "HISTORICAL";
    history_id?: string;
    snapshot_id?: string;
    ran_at?: string;
    content_hash: string;
    workbook_version: string;
    scenario_id?: string | null;
    scenario_name: string | null;
  };
  terms: AgreementDocument | null;
  workflow: { state: string; text: string };
  draft_warning?: {
    incomplete_draft: boolean;
    code: string;
    total_paid_in_keur: number;
    total_commitment_keur: number;
    mismatched_dates?: string[];
    funding_reference_state?: string;
    stale_funding_reference?: boolean;
    advisory_message?: string;
    message: string;
  } | null;
  evidence: { snapshot_id: string; agreement: { agreement_id: string; version: number }; investors: InvestorEvidenceRow[] } | null;
  unavailable: string;
  funding: Array<{ date: string; paid_in_keur: number }>;
  history?: InvestorHistoryEntry[];
  sponsor: {
    source_scope?: string;
    inputs_available?: boolean;
    inputs_unavailable_reason?: string;
    mode: string; equity: SponsorMetric[]; other: SponsorMetric[]; shl: SponsorMetric[]; repayment: string; day_count: string;
    eligibility: number | null; maturity: number | null; returns: SponsorMetric[]; valuation?: SponsorMetric[];
  };
  save: { url: string; csrf_token: string; next_version: number; saved_agreement_id: string; ledger_next_versions?: Record<string, number> } | null;
  export_url: string;
  not_released: string[];
}
