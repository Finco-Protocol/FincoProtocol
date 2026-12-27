// Typed payloads for the UX-02 React workspace projections (server-authored).
// Every type mirrors app/v2/react_workspace_router.py output; the React layer
// performs NO financial calculation — all values arrive as server-formatted
// display data.

export type FreshnessState = "NOT_RUN" | "CURRENT" | "STALE";

export interface FreshnessProjection {
  state: FreshnessState;
  basis: string;
  has_runtime: boolean;
  is_stale: boolean;
}

export interface RunIdentity {
  snapshot_id: string;
  ran_at: string;
  composite_hash: string;
  scenario: string;
  scenario_proven: boolean;
  engine_version: string;
}

export interface IntegritySummary {
  status: "PASS" | "FAIL" | "INCOMPLETE" | "UNAVAILABLE";
  label: string;
  counts: Record<string, unknown>;
  failures: Array<{ id: string | null; title: string | null; reason: string | null }>;
  first_unfunded_cash?: UnfundedCash;
  storage_statement_use?: StorageStatementUse;
}

/** Earliest measured cash deficit of the same Run without an evidenced funding source. */
export interface UnfundedCash { period_index: number | null; period_end: string | null; amount_keur: number; periods: number }

export interface StorageStatementUse {
  status: "DIAGNOSTIC_ONLY" | "EVIDENCE_UNAVAILABLE";
  reason_codes: string[];
  message: string;
}

export interface StorageCashDiagnosticPeriod {
  period_index: number;
  period_end: string | null;
  cash_before_reserves_keur: number | null;
  deficit_after_reserves_keur: number | null;
  signed_distribution_release_keur: number | null;
  cash_entering_shareholder_waterfall_keur: number | null;
  closing_unrestricted_cash_keur: number | null;
  reported_balance_residual_keur: number | null;
}

export interface StatusDimensions {
  run_context: string;
  input_freshness: string | null;
  input_freshness_basis: string;
  engine_currency: string;
  engine_persisted_version: string | null;
  engine_current_version: string | null;
  engine_identity_source: string;
  engine_reason: string;
  integrity: string;
  engine_superseded_treatment: string;
}

export interface EngineProjection {
  persisted_version: string | null;
  current_version: string | null;
  currency: string | null;
  treatment: string | null;
}

export interface ProjectIdentity {
  code: string;
  name: string;
  project_type: string;
  template_source?: string;
  protected_reference: boolean;
}

/** The project's vertical, from the canonical product-capability registry (absent on older payloads). */
export interface VerticalScope {
  key: string;
  public_name: string;
  registry_status: string;
  runnable: boolean;
  pilot_tier: "PILOT_CANDIDATE" | "LIVE" | "PREVIEW" | "RELEASE_CLOSED" | "UNCLASSIFIED";
  limitations: string[];
  status_note: string;
}

export interface R04BankCaseReadiness {
  applicable: boolean;
  runnable: boolean;
  status: "READY" | "BANK_CASE_SHORTFALL_BLOCKED" | "P50_CAP_EXCEEDED" | "INVALID_CONTRACT" | "NOT_APPLICABLE";
  cap_envelope_basis: string;
  base_yield_scenario?: string;
  bank_yield_scenario?: string;
  bank_case_hours?: number | null;
  p50_hours?: number | null;
  error_code: string | null;
  message: string;
  remediation: string | null;
  shortfall_periods: Array<{
    period_index?: number;
    period_start: string;
    period_end_exclusive: string;
    calendar_year: number;
    contracted_mwh: number;
    available_mwh: number;
    shortfall_mwh: number;
  }>;
}

export interface WorkspacePayload {
  ok: true;
  react_workspace: { version: string };
  project: ProjectIdentity;
  vertical?: VerticalScope;
  workbook: { version: string; composite_hash: string; scenario_id: string | null; scenario_name: string | null };
  freshness: FreshnessProjection;
  identity: RunIdentity | null;
  integrity: IntegritySummary | null;
  integrity_available: boolean;
  status_dimensions: StatusDimensions | null;
  engine: EngineProjection;
  bank_case_readiness?: R04BankCaseReadiness | null;
  /** A read-only echo of a specific existing Run refusal; absence is not a readiness certificate. */
  financing_run_block?: { code: string; message: string } | null;
  /** Present only while the server offers a calculation of unsaved changes. */
  trial?: { url: string; csrf_token: string };
}

export interface LibraryProject {
  code: string;
  project_id: string;
  name: string;
  project_type: string;
  template_source: string;
  protected_reference: boolean;
  reference: boolean;
  /** Release tier of the project's vertical (absent on older payloads). */
  vertical?: { key: string; public_name: string; pilot_tier: VerticalScope["pilot_tier"] };
  last_run: { available: boolean; freshness: string; snapshot_id: string; ran_at: string } | null;
}

export interface LibraryPayload {
  ok: true;
  react_workspace: { version: string };
  projects: LibraryProject[];
  references: LibraryProject[];
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
  clone_url: string;
  csrf_token: string;
}

/** One canonical statement row: display text plus the projection's own unit and numeric cell values. */
export interface StatementRowPayload {
  id: string;
  label: string;
  model: string[];
  annual: string[];
  kind?: string;
  /** Canonical row unit ("keur", "x", …); takes precedence over any label inference. */
  unit?: string | null;
  /** Canonical numeric cell values aligned with `model` / `annual` (null = not persisted). */
  model_v?: Array<number | null>;
  annual_v?: Array<number | null>;
}

export interface StatementSectionPayload {
  id: string;
  label: string;
  rowKeys: string[];
}

/** Server-adapted StatementSheet — mirrors the harvested statementContract shape. */
export interface StatementSheetPayload {
  id: string;
  label: string;
  title: string;
  unit: string;
  /** Distinct canonical row units of the sheet (e.g. ["keur", "x"]). */
  units?: string[];
  rows: StatementRowPayload[];
  sections?: StatementSectionPayload[];
  available: boolean;
  note: string;
  unavailable: string[];
  modelPeriods?: string[];
  annualPeriods?: string[];
  periodBands?: Array<{ label: string; span: number }>;
}

export interface StatementRunStatusPayload {
  label: string;
  runId: string;
  freshness: "unknown" | "current" | "stale" | "not run";
  integrity: "not evaluated";
  engineVersion: string | null;
  dataOrigin: "synthetic-demo" | "caller-provided" | "unavailable";
}

export interface ResultsPayload {
  available: boolean;
  metrics: Array<{ label: string; display: string; available: boolean; source: string }>;
  /** Lender / valuation metrics the committed Run did or did not publish (absent on older payloads). */
  lender_metrics?: Array<{ key: string; label: string; unit: string; available: boolean; display: string | null; reason: string }>;
  /** The Senior debt amount (kEUR) the committed Run itself persisted; absent/unavailable means "not in this Run" (never sized or defaulted here). */
  senior_debt?: { available: boolean; value_keur: number | null; reason: string } | null;
  /** Plain facts read from the statements this Run stored (absent on older servers, empty entries when the Run has no such rows). */
  notes?: {
    negative_retained_earnings: { date: string | null; retained_earnings_keur: number; dividends_keur: number; periods: number } | null;
    building_cost_dates: { count: number; monthly: boolean } | null;
    senior_repaid_on: string | null; senior_outstanding?: boolean; to_fund_keur: number | null;
  } | null;
  distributions: CanonicalTable | null;
  sponsor_table: CanonicalTable | null;
  sponsor_source: string | null;
  distribution_source: string | null;
  scenario: string | null;
  ran_at: string | null;
  engine_version: string | null;
}

/** Canonical single-view table (columns + rows of server-formatted cells). */
export interface CanonicalTable {
  id?: string;
  title?: string;
  available?: boolean;
  columns?: Array<{ index: number; date: string; label: string; year0?: boolean }>;
  rows?: Array<{ key: string; label: string; unit: string; total?: boolean; cells: Array<{ v: number | null; text: string; unit: string; neg: boolean }> }>;
  note?: string;
  unavailable?: string[];
}

export interface StatementsPayload {
  ok: true;
  react_workspace: { version: string };
  /** Corroborates the workspace identity; `code` / `project_type` are absent on older payloads. */
  project: { code?: string; name: string; project_type?: string; protected_reference: boolean };
  state: "NOT_RUN" | "CURRENT" | "STALE" | "UNAVAILABLE";
  message: string;
  snapshot: {
    annualPeriods: string[];
    modelPeriods: string[];
    periodBands: Array<{ label: string; span: number }>;
    sheets: StatementSheetPayload[];
    debtRowsByFacility: Record<string, StatementRowPayload[]>;
  } | null;
  status: StatementRunStatusPayload;
  results: ResultsPayload;
  freshness: FreshnessProjection;
  integrity: IntegritySummary | null;
  integrity_available: boolean;
  status_dimensions: StatusDimensions | null;
  banner: string;
}

export interface GridRowPayload {
  code: string;
  label: string;
  unit: string;
  field_id: string;
  value: string;
  editable: boolean;
  reason: string;
  min_value: number | null;
  max_value: number | null;
  step: string;
  modified_since_run: boolean;
  baseline: string;
  category_value: string;
  nav_tab: string;
  nav_group: string;
}

export interface GridCategoryPayload {
  code: string;
  label: string;
  total_display: string;
  rows: GridRowPayload[];
  editable_count: number;
  modified_count: number;
}

export interface GridSectionPayload {
  section_id: string;
  title: string;
  sheet_tab_id: string;
  categories: GridCategoryPayload[];
}

export interface GridProjectionPayload {
  sections: GridSectionPayload[];
  editable: boolean;
  editable_count: number;
  modified_since_run_count: number;
  baseline_note: string;
  content_hash: string;
  workbook_version: string;
  scenario_id: string;
}

export interface InputsPayload {
  ok: true;
  react_workspace: { version: string };
  project: { code: string; name: string; protected_reference: boolean };
  grid: GridProjectionPayload;
  save: {
    url: string;
    csrf_token: string;
    content_hash: string;
    workbook_version: string;
    scenario_id: string | null;
    max_cells: number;
    max_value_chars: number;
  };
  cost_line_boundary: { note: string; capex_opex_editable: boolean };
}

/** Typed recovery state returned (HTTP 409) instead of the grid when a stored draft cannot be materialised. */
export const RECOVERY_CODE = "WORKING_COPY_RECOVERY_REQUIRED" as const;

export interface RecoveryIssuePayload {
  snapshot_key: string;
  field_id: string | null;
  label: string;
  unit: string;
  stored_value: string;
  reason: string;
  repairable: boolean;
}

export interface RecoveryPayload {
  ok: false;
  code: typeof RECOVERY_CODE;
  message: string;
  project: { code: string; name: string; protected_reference: boolean };
  recovery: { code: string; message: string; complete: boolean; issues: RecoveryIssuePayload[] };
  save: InputsPayload["save"] | null;
  /** Canonical revenue-contract-book writer, offered only for a book-level recovery issue (owner, not protected). */
  contracts_save?: { url: string; csrf_token: string; content_hash: string; workbook_version: string } | null;
}

export function isRecoveryPayload(value: unknown): value is RecoveryPayload {
  const v = value as { ok?: unknown; code?: unknown; recovery?: { issues?: unknown } } | null;
  return Boolean(v && v.ok === false && v.code === RECOVERY_CODE && v.recovery && Array.isArray(v.recovery.issues));
}

// ── UX-04/05/06 canonical surface projections ──────────────────────────────

export interface SheetFieldPayload {
  field_id: string;
  label: string;
  value: string | null;
  display_value?: string | null;
  binding_label: string; // "bound" | "partial" | "display-only" | "template-locked"
  unit?: string | null;
  field_type?: string;
  section_id?: string;
  section_label?: string;
  options?: string[];
  option_labels?: Record<string, string>;
  required?: boolean;
  min_value?: number | null;
  max_value?: number | null;
  step?: string | null;
  help_text?: string | null;
}

export interface EffectiveProductionBasis {
  capacity_mw: number;
  p50_hours: number;
  gross_mwh: number;
  plant_availability: number;
  grid_availability: number;
  after_availability_mwh: number;
  degradation_annual: number;
  /** Which availability losses the entered hours already contain, and where each assumption comes from. */
  loss_basis: string;
  loss_basis_explicit: boolean;
  plant_assumption: number;
  plant_explicit: boolean;
  plant_embedded: boolean;
  grid_assumption: number;
  grid_explicit: boolean;
  grid_embedded: boolean;
  degradation_explicit: boolean;
}

export interface SheetFieldsPayload {
  ok: true;
  sheet: string;
  project: { code: string; protected_reference: boolean };
  fields: SheetFieldPayload[];
  production_basis?: EffectiveProductionBasis | null;
  /** MWh by calendar year recorded by the last run (solar and wind). */
  last_run_production?: Array<{ year: number; mwh: number; complete: boolean }>;
  save: {
    url: string;
    method: string;
    csrf_token: string;
    financing_csrf_token: string;
    content_hash: string;
    workbook_version: string;
  };
}

export interface CostLinePayload {
  sub_line_id: string;
  label: string;
  amount_keur: number | string | null;
  row_version: string;
  notes: string | null;
  inflation_pct: number | null;
  active: boolean;
  category: string;
}

/** WF-06B: server classification of a persisted line (FINCO identity only; never spreadsheet provenance). */
export interface CostLineProjectionLine {
  sub_line_id: string;
  finco_display_code: string;
  template_line_id: string | null;
  row_kind: "editable_run_bound" | "derived_runtime" | "heading" | "blank_slot" | "unresolved_mapping" | "unsupported";
  taxonomy_signed_off: boolean;
  /** Parent-level: the existing Run fold ever consumes lines under this parent (independent of taxonomy sign-off and of this line being active). */
  eligible_for_run_fold: boolean;
  /** This line is ACTIVE and its parent is eligible, i.e. the existing Run fold consumes it. */
  feeds_run_fold: boolean;
  lineage: "template" | "user" | "unverified";
  mapping_status: "PROVEN" | "UNRESOLVED";
  /** Read-only: saved amount / saved installed capacity (kEUR per MW as plain decimal text); `null` when the capacity basis is unavailable. */
  per_mw_keur?: string | null;
}

/** The explicit per-MW basis the server used (or why it could not). OPEX figures are per year. */
export interface CostLinesCapacityBasis {
  available: boolean;
  mw: string | null;
  basis: string;
  source_field: string;
  technology: string;
  reason: "MISSING" | "INVALID" | "AMBIGUOUS" | "UNSUPPORTED" | null;
  note: string | null;
  time_basis: "per year" | null;
}

export interface CostLineProjectionGroup {
  code: string;
  label: string;
  row_kind: "heading" | "derived_runtime";
  mapping_status: "PROVEN" | "UNRESOLVED" | "DERIVED";
  line_count: number;
  active_line_count: number;
  /** Sum of ACTIVE saved line amounts (kEUR). `null` for runtime-derived groups. Not a model result. */
  saved_total_keur: number | null;
  counts_toward_sheet_total: boolean;
}

export interface CostLinesFoldField {
  field: string; parents: string[]; active_line_count: number; saved_total_keur: number | null;
  mode: "REPLACE_BASE_WITH_ACTIVE_LINES" | "BASE_RETAINED_NO_ACTIVE_LINES"; post_fold_authority: string | null;
}

export interface CostLinesProjection {
  ledger: { version: string; template: string };
  /** Describes what the EXISTING Run fold does with these saved lines. Not a Run result. */
  fold: { kind: string; fields: CostLinesFoldField[]; note: string };
  lines: CostLineProjectionLine[];
  groups: CostLineProjectionGroup[];
  saved_total_keur: number;
  capacity?: CostLinesCapacityBasis;
  /** OPEX only: the six saved group base amounts (canonical scalar cells) and whether each can change the Run. */
  bases?: CostLineGroupBase[];
}

export interface CostLineGroupBase { group: string; field_id: string; value: string; editable: boolean; used_by_run: boolean; note: string | null }

export interface CostLineContingencyInfo {
  kind: "capex" | "opex";
  target: "C.13" | "B.13";
  pct: number | null;
  source: "project" | "scenario_override" | "reference_amount";
  reference_pct: number | null;
  basis_mode: string;
  editable: boolean;
  scenario_error?: string | null;
  scenario_id?: string | null;
  /** Batch E: the derived CAPEX contingency amount from the canonical authority over the SAVED group totals (read-only; null when unavailable, never a guessed 0). */
  /** The page total from the same folded costs a Run takes: lines once, then the percentage line over them (OPEX: first year). */
  page_total?: { lines_keur: number; reserve_keur: number; reserve_pct: number | null; total_keur: number } | null;
  derived?: { mode: "percentage" | "reference_amount"; basis_keur: number; amount_keur: number | null; all_in_total_keur: number | null } | null;
}

export interface CostLinesPayload {
  ok: true;
  sheet: "capex" | "opex";
  project: { code: string; protected_reference: boolean; read_only_reason?: string };
  lines: CostLinePayload[];
  /** WF-06B additive ledger classification and saved group subtotals; `null` when unavailable (never fabricated). */
  projection?: CostLinesProjection | null;
  /** WF06C: read-only scope guidance over the SAVED group totals (never an amount change); empty when nothing applies. */
  advisories?: Array<{ code: string; severity: "info"; groups: string[]; message: string }>;
  /** FINCO56: typed C.13 / B.13 percentage contingency authority (pure metadata; mutation command lives under save.contingency). */
  contingency?: CostLineContingencyInfo | null;
  save: {
    url: string;
    method: string;
    csrf_token: string;
    content_hash: string;
    workbook_version: string;
    max_batch_lines: number;
    contingency?: {
      url: string;
      method: string;
      csrf_token: string;
    };
  };
  /** WF-React-2: canonical line-management routes (add / deactivate / reactivate). */
  line_management: {
    csrf_tokens: Record<string, string>;
    add: { url: string; group_field: string };
    deactivate: { url: string };
    reactivate: { url: string };
    eligible_groups: Array<{ code: string; label: string }>;
    csrf_note: string;
  };
}

export interface RevenueContractsPayload {
  ok: true;
  project: { code: string; protected_reference: boolean };
  contracts: Record<string, unknown>;
  save: {
    url: string;
    method: string;
    csrf_token: string;
    content_hash: string;
    workbook_version: string;
  };
}

export interface RunHistoryEntry {
  history_id: string;
  project_code: string;
  runtime_snapshot_id: string;
  runtime_origin: string | null;
  ran_at: string;
  active_scenario_id: string | null;
  active_scenario_name: string | null;
  last_runtime_scenario_id: string | null;
  engine_version: string | null;
  workbook_version: string | null;
  composite_hash: string | null;
}

export interface RunsPayload {
  ok: true;
  project: { code: string; protected_reference: boolean };
  runs: RunHistoryEntry[];
  run_contract: { url: string; method: string; csrf_token: string; note: string };
  /** WF-React-2: read-only canonical export entry points. */
  exports?: {
    last_run: { url: string; method: string; csrf_token: string; authority: string; available: boolean; unavailable_reason: string; note: string };
    historical: { url: string; query: string[]; note: string };
  };
}

export interface ScenarioOverrideFieldPayload {
  field_id: string;
  label: string;
  unit: string;
  base_value: number | string | null;
  override_value: number | string | null;
  overridden: boolean;
}

export interface ScenarioOverridesPayload {
  ok: true;
  project: { code: string; protected_reference: boolean };
  scenario: { scenario_id: string; name: string; is_base_case: boolean };
  editable: boolean;
  fields: ScenarioOverrideFieldPayload[];
  interest_tax_override?: boolean;
  unsupported_override_keys: string[];
  mutations: {
    update: { url: string; csrf_token: string; fields: string[] };
    remove: { url: string; csrf_token: string; fields: string[] };
    note: string;
  };
}

export interface PersistedIntegrity {
  overall?: string;
  counts?: Record<string, number>;
  checks?: Array<Record<string, unknown>>;
  run_identity?: Record<string, unknown>;
  scope?: string;
  storage_statement_use?: StorageStatementUse & { periods: StorageCashDiagnosticPeriod[]; tolerance_keur: number };
}

export interface DiagnosticsPayload {
  ok: true;
  run_state: string;
  integrity: PersistedIntegrity | null;
  insight: Record<string, unknown>;
  diagnostics: Record<string, unknown>;
}

export interface DeferredTrustAction {
  state: "DEFERRED" | "UNAVAILABLE";
  reason: string;
  authority: string;
  scope: string;
  load_url: string | null;
  not_verify: true;
}

export interface TrustPayload {
  ok: true;
  run_state: string;
  identity: Record<string, unknown> | null;
  integrity: PersistedIntegrity | null;
  certificate: DeferredTrustAction;
  validation: DeferredTrustAction;
}

// ── UX-07 scenario management & compare ─────────────────────────────────────

export interface ScenarioRecordPayload {
  scenario_id: string;
  name: string;
  is_base_case: boolean;
  archived: boolean;
  override_count: number;
  updated_at: string | null;
  active: boolean;
}

export interface ScenariosPayload {
  ok: true;
  project: { code: string; protected_reference: boolean; read_only_reason?: string };
  active_scenario_id: string | null;
  active_scenario_name: string | null;
  scenarios: ScenarioRecordPayload[];
  /** The assumptions a scenario can override (canonical authority); everything else inherits. Absent on older payloads. */
  override_capability?: { supported: Array<{ field_id: string; label: string; unit: string }> };
  mutations: {
    create: { url: string; csrf_token: string; fields: string[] };
    select: { url: string; csrf_token: string; fields: string[] };
    rename: { url: string; csrf_token: string; fields: string[] };
    archive: { url: string; csrf_token: string; fields: string[] };
    note: string;
  };
}

export interface ScenarioRunEvidence {
  state: "AVAILABLE" | "UNAVAILABLE";
  snapshot_id?: string | null;
  ran_at?: string | null;
  history_id?: string | null;
  note?: string;
}

export interface ScenarioComparePayload {
  ok: true;
  base: { label: string; scenario_id: string | null; run_evidence: ScenarioRunEvidence };
  scenario: { label: string; scenario_id: string; archived: boolean; override_count: number; run_evidence: ScenarioRunEvidence } | null;
  differences: Array<{
    field_id: string;
    label?: string | null;
    unit?: string | null;
    base_value: unknown;
    scenario_value: unknown;
    explicitly_overridden: boolean;
    scenario_only: boolean;
  }>;
  kpi_compare: { available: false; reason: string };
}
