// Canonical typed wire adapter for Solar/Wind Equity & SHL terms
// (`app/v2/react_equity_shl.py` / `app/workbook/equity_shl_config.py`).
// Browser formats and submits typed fields only; all math and validation live on the server.

export type SponsorFundingMode = "SHARE_CAPITAL_THEN_SHL" | "EQUITY_ONLY";
export type SponsorFundingTimingPolicy = "PRO_RATA_CONSTRUCTION" | "ALL_AT_FC";
export type ShlDayCountConvention =
  | "PERIOD_AXIS_ACTUAL_YEAR"
  | "ACT_365_FIXED"
  | "ACT_360";
export type ShlConstructionInterestMethod = "SIMPLE" | "COMPOUND_PERIODIC";
export type ShlRepaymentMethod = "CASH_SWEEP" | "BULLET";
export type ShlTimingBasis = "COD_RELATIVE" | "ABSOLUTE_INDEX";

export interface EquityShlShlDoc {
  annual_coupon_pct: number;
  day_count_convention: ShlDayCountConvention;
  construction_pik_enabled: boolean;
  construction_interest_method: ShlConstructionInterestMethod;
  repayment_method: ShlRepaymentMethod;
  priority: "SUBORDINATED_AFTER_SENIOR";
  timing_basis: ShlTimingBasis;
  principal_eligibility_start_period: number | null;
  maturity_period_index: number | null;
}

export interface EquityShlConfigDoc {
  schema_version: "EQUITY_SHL_CONFIG_V1";
  amount_unit: "kEUR";
  rate_unit: "human_percent_v1";
  sponsor_funding_mode: SponsorFundingMode;
  share_capital_keur: number;
  share_premium_keur: number;
  other_equity_before_shl_keur: number;
  sponsor_funding_timing_policy: SponsorFundingTimingPolicy;
  shl: EquityShlShlDoc | null;
  /** Only without a shareholder loan: its terms, kept for later (never used by a Run). */
  kept_shl?: EquityShlShlDoc;
  /** Only without a shareholder loan: nobody pays the rest, so a gap refuses the Run. */
  remainder_payer?: "NOBODY";
  /** Solar and wind without a senior loan, with the most the owners pay beyond the fixed capital. A Run that needs more is refused. */
  senior_facility?: "NONE";
  owner_limit_keur?: number;
}

export interface EquityShlOperatingPeriod {
  period_index: number;
  period_start: string;
  period_end: string;
  label: string;
}

export interface EquityShlCalendar {
  cod_date: string | null;
  financial_close: string | null;
  construction_months: number | null;
  horizon_years: number | null;
  senior_tenor_years: number | null;
  construction_period_count: number;
  senior_maturity_period_index: number | null;
  default_cod_relative_start_index: number | null;
  default_cod_relative_maturity_index: number | null;
  operating_periods: EquityShlOperatingPeriod[];
}

export interface EquityShlScope {
  label: string;
  scenario_id: string | null;
  is_base_case: boolean;
  overridden_in_scenario: boolean;
  has_base_configuration: boolean;
}

export interface EquityShlLastRunSummary {
  available: boolean;
  senior_debt_keur?: number | null;
  total_uses_keur?: number | null;
  total_sponsor_commitment_keur?: number | null;
  pure_equity_keur?: number | null;
  share_capital_keur?: number | null;
  share_premium_keur?: number | null;
  other_equity_keur?: number | null;
  additional_equity_keur?: number | null;
  derived_shl_cash_keur?: number | null;
  shl_construction_pik_keur?: number | null;
  opening_operating_shl_keur?: number | null;
  sponsor_funding_mode?: string | null;
  pure_equity_xirr?: number | null;
  total_sponsor_xirr?: number | null;
  pure_equity_npv_keur?: number | null;
  sponsor_npv_keur?: number | null;
  terms_persisted?: boolean;
  run_snapshot_id?: string | null;
}

export interface EquityShlProjection {
  applicable: boolean;
  reason?: string;
  protected_reference?: boolean;
  project_type?: string;
  authority_state?: "CONFIGURED_BASE" | "CONFIGURED_SCENARIO" | "INHERITED_FROM_BASE" | "LEGACY_DEFAULT";
  raw_json?: string;
  parse_error?: string;
  config?: EquityShlConfigDoc;
  calendar?: EquityShlCalendar;
  scope?: EquityShlScope;
  freshness?: { state: string; is_stale: boolean };
  last_run?: EquityShlLastRunSummary;
  /** Why a Run may refuse the saved money, in words; null when there is nothing to say. */
  run_note?: string | null;
  capabilities?: {
    construction_cash_pay_supported: boolean;
    solar_wind_zero_senior_supported: boolean;
    solar_wind_zero_senior_note: string;
  };
  base_token?: string;
  /** F-13 (read-only): which saved document the Run's SHL timing basis comes from (server mirrors the input adapter order). */
  shl_timing_authority?: ShlTimingAuthority;
}

/** EQUITY_SHL_TERMS: saved Equity & SHL terms with an SHL set the timing and the valuation policy's SHL timing basis is not used.
 *  VALUATION_POLICY: the valuation policy's basis is used. NO_SHL: equity only, no SHL. MODEL_DEFAULT: neither is saved.
 *  NO_SHL_FOR_PROJECT_TYPE (F-17): a project type without Equity & SHL terms (e.g. Storage) whose Run has no shareholder loan.
 *  UNAVAILABLE: not determined (a saved document cannot be read, or the source is not established for this project type). */
export interface ShlTimingAuthority {
  source: "EQUITY_SHL_TERMS" | "VALUATION_POLICY" | "NO_SHL" | "NO_SHL_FOR_PROJECT_TYPE" | "MODEL_DEFAULT" | "UNAVAILABLE";
  effective_basis: ShlTimingBasis | null;
  valuation_policy_basis: ShlTimingBasis | null;
  valuation_policy_basis_used: boolean;
}

export interface EquityShlSaveEnvelope {
  url: string;
  method: string;
  csrf_token: string;
  content_hash: string;
  workbook_version: string;
  base_token: string;
  max_bytes: number;
}

export interface EquityShlGetPayload {
  ok: true;
  project: { code: string; name: string; project_type: string; protected_reference: boolean };
  equity_shl: EquityShlProjection;
  save: EquityShlSaveEnvelope;
}

export type EquityShlReadResult =
  | EquityShlGetPayload
  | { ok: false; code: string; message?: string };

export type EquityShlSaveResult =
  | {
      ok: true;
      content_hash: string;
      workbook_version: string;
      base_token: string;
      equity_shl: EquityShlProjection;
      save: EquityShlSaveEnvelope;
    }
  | { ok: false; kind: "rejected"; status: number; code: string; message: string; reload?: boolean }
  | { ok: false; kind: "unknown"; message: string };

export async function fetchEquityShl(project: string, signal?: AbortSignal): Promise<EquityShlReadResult> {
  try {
    const query = new URLSearchParams({ project });
    const response = await fetch(`/v2/model-react/financing/equity-shl?${query.toString()}`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
      signal,
    });
    const body = (await response.json().catch(() => null)) as
      | EquityShlGetPayload
      | { ok?: boolean; code?: string; message?: string }
      | null;
    if (response.ok && body && body.ok === true) {
      return body as EquityShlGetPayload;
    }
    const err = (body ?? {}) as { code?: string; message?: string };
    return { ok: false, code: err.code || `HTTP_${response.status}`, message: err.message };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      return { ok: false, code: "ABORTED" };
    }
    return { ok: false, code: "SERVER_UNREACHABLE", message: "The FINCO Model server is unreachable." };
  }
}

export async function saveEquityShl(params: {
  saveUrl: string;
  project: string;
  csrfToken: string;
  contentHash: string;
  workbookVersion: string;
  baseToken: string;
  scenarioId: string | null;
  action: "save" | "clear" | "inherit";
  config?: EquityShlConfigDoc;
}): Promise<EquityShlSaveResult> {
  let response: Response;
  try {
    response = await fetch(params.saveUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "HX-Request": "true",
      },
      body: JSON.stringify({
        project: params.project,
        csrf_token: params.csrfToken,
        content_hash: params.contentHash,
        workbook_version: params.workbookVersion,
        base_token: params.baseToken,
        scenario_id: params.scenarioId,
        action: params.action,
        ...(params.action === "save" ? { config: params.config } : {}),
      }),
    });
  } catch {
    return {
      ok: false,
      kind: "unknown",
      message: "Result UNKNOWN — the connection failed before a definitive server response. Reload before saving again.",
    };
  }

  if (response.status >= 500) {
    return {
      ok: false,
      kind: "unknown",
      message: "Result UNKNOWN — the server encountered an internal error while saving. Reload to reconcile before saving again.",
    };
  }

  const body = (await response.json().catch(() => null)) as
    | {
        ok?: boolean;
        code?: string;
        message?: string;
        reload?: boolean;
        content_hash?: string;
        workbook_version?: string;
        base_token?: string;
        equity_shl?: EquityShlProjection;
        save?: EquityShlSaveEnvelope;
      }
    | null;

  if (!response.ok || !body || body.ok !== true) {
    return {
      ok: false,
      kind: "rejected",
      status: response.status,
      code: body?.code || `HTTP_${response.status}`,
      message: body?.message || "Save rejected. Nothing was changed.",
      reload: Boolean(body?.reload),
    };
  }

  // Mandatory fresh GET readback confirmation against saved base_token before unlocking/clearing dirty.
  const fresh = await fetchEquityShl(params.project);
  if (!fresh.ok || !fresh.equity_shl || fresh.equity_shl.base_token !== body.base_token) {
    return {
      ok: false,
      kind: "unknown",
      message: "Result UNKNOWN — the save returned success, but fresh readback could not confirm the saved terms. Reload to reconcile.",
    };
  }

  return {
    ok: true,
    content_hash: body.content_hash || fresh.save.content_hash,
    workbook_version: body.workbook_version || fresh.save.workbook_version,
    base_token: body.base_token || fresh.equity_shl.base_token || "",
    equity_shl: fresh.equity_shl,
    save: fresh.save,
  };
}
