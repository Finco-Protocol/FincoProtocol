// Strict client-side contract for `debt.valuation.configuration` (FIN_V2_3_POLICY_V1),
// mirroring `app/workbook/financial_core_config.py` without inferring missing fields or
// overwriting preserved metadata, conventions, dates, coverage, or distinct authority labels.

import type { SheetFieldsPayload } from "../types";

export type ShlTimingBasis = "ABSOLUTE_INDEX" | "COD_RELATIVE";

export interface FinV23SectionCommon {
  authority_label: string;
  discount_convention: string;
  discount_rate_pct: number | null;
  periodic_rate_conversion?: string;
  periods_per_year?: number;
  first_cashflow_timing?: string;
}

export interface FinV23DatedSection extends FinV23SectionCommon {
  valuation_date_policy: string;
  explicit_valuation_date: string | null;
}

export interface FinV23CoverageSection extends FinV23SectionCommon {
  cfads_case: string | null;
  calculation_date_policy: string;
  llcr_cashflow_basis: string | null;
  plcr_cashflow_basis: string | null;
  denominator_basis: string | null;
  rolling_loan_life: string;
}

export interface FinV23PolicyDoc {
  schema_version: "FIN_V2_3_POLICY_V1";
  rate_unit: "human_percent_v1";
  shl_timing_basis: ShlTimingBasis;
  project: FinV23DatedSection | null;
  coverage: FinV23CoverageSection | null;
  sponsor: FinV23DatedSection | null;
}

export interface ShlPolicyDraft {
  basis: ShlTimingBasis;
  projectAuthority: string;
  projectRate: string;
  sponsorAuthority: string;
  sponsorRate: string;
  coverageAuthority: string;
  coverageRate: string;
  coverageCfadsCase: "" | "BASE" | "BANK";
  coverageConvention: "ACT_365_FIXED" | "PERIODIC_COMPOUNDING";
  coverageRollingLoanLife: "CONTRACTUAL_MATURITY" | "ACTUAL_REPAYMENT";
}

export const DEFAULT_AUTHORITY_PREFIX = "FINANCIAL_OWNER:";

export const EMPTY_POLICY_DRAFT: ShlPolicyDraft = {
  basis: "ABSOLUTE_INDEX",
  projectAuthority: DEFAULT_AUTHORITY_PREFIX,
  projectRate: "",
  sponsorAuthority: DEFAULT_AUTHORITY_PREFIX,
  sponsorRate: "",
  coverageAuthority: DEFAULT_AUTHORITY_PREFIX,
  coverageRate: "",
  coverageCfadsCase: "",
  coverageConvention: "ACT_365_FIXED",
  coverageRollingLoanLife: "CONTRACTUAL_MATURITY",
};

const TOP_KEYS = ["coverage", "project", "rate_unit", "schema_version", "shl_timing_basis", "sponsor"] as const;
const COMMON_KEYS = ["authority_label", "discount_convention", "discount_rate_pct"] as const;
const DATED_KEYS = ["explicit_valuation_date", "valuation_date_policy"] as const;
const PERIODIC_KEYS = ["first_cashflow_timing", "periodic_rate_conversion", "periods_per_year"] as const;
const COVERAGE_KEYS = [
  "calculation_date_policy",
  "cfads_case",
  "denominator_basis",
  "llcr_cashflow_basis",
  "plcr_cashflow_basis",
  "rolling_loan_life",
] as const;

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === "object" && !Array.isArray(v);
}

function isIsoDate(raw: unknown): raw is string {
  if (typeof raw !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(raw)) return false;
  const [y, m, d] = raw.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
}

export function isValidAuthorityLabel(raw: unknown): raw is string {
  if (typeof raw !== "string") return false;
  if (!raw.startsWith(DEFAULT_AUTHORITY_PREFIX)) return false;
  if (!raw.slice(DEFAULT_AUTHORITY_PREFIX.length).trim()) return false;
  if (raw.length > 200) return false;
  if (/RESEARCH/i.test(raw)) return false;
  return true;
}

function validateKeys(obj: Record<string, unknown>, required: readonly string[], allowed: readonly string[]): boolean {
  const keys = Object.keys(obj);
  for (const r of required) {
    if (!(r in obj)) return false;
  }
  const allowSet = new Set(allowed);
  return keys.every((k) => allowSet.has(k));
}

function validateRate(rate: unknown): rate is number | null {
  if (rate === null) return true;
  if (typeof rate !== "number" || !Number.isFinite(rate)) return false;
  return rate > -100 && rate <= 1000;
}

function validatePeriodic(part: Record<string, unknown>): boolean {
  const conv = part.discount_convention;
  if (conv !== "ACT_365_FIXED" && conv !== "PERIODIC_COMPOUNDING") return false;
  if (conv === "PERIODIC_COMPOUNDING") {
    return (
      part.periodic_rate_conversion === "AS_QUOTED_PER_MODEL_PERIOD"
      && typeof part.periods_per_year === "number"
      && Number.isInteger(part.periods_per_year)
      && part.periods_per_year > 0
      && part.first_cashflow_timing === "END_OF_FIRST_PERIOD"
    );
  }
  const prc = part.periodic_rate_conversion;
  if (prc !== undefined && prc !== null && prc !== "" && prc !== "AS_QUOTED_PER_MODEL_PERIOD") return false;
  const ppy = part.periods_per_year;
  if (ppy !== undefined && ppy !== null && (typeof ppy !== "number" || !Number.isInteger(ppy) || ppy <= 0)) return false;
  const fct = part.first_cashflow_timing;
  if (fct !== undefined && fct !== null && fct !== "" && fct !== "END_OF_FIRST_PERIOD") return false;
  return true;
}

function validateDatedSection(part: unknown, kind: "project" | "sponsor"): boolean {
  if (part === null) return true;
  if (!isPlainObject(part)) return false;
  const required = [...COMMON_KEYS, ...DATED_KEYS];
  const allowed = kind === "project" ? [...required, ...PERIODIC_KEYS] : required;
  if (!validateKeys(part, required, allowed)) return false;
  if (!isValidAuthorityLabel(part.authority_label)) return false;
  if (!validateRate(part.discount_rate_pct)) return false;
  if (kind === "sponsor" && part.discount_convention !== "ACT_365_FIXED") return false;
  if (!validatePeriodic(part)) return false;
  const validPolicies = kind === "project" ? ["FIRST_PROJECT_CASHFLOW_DATE", "EXPLICIT_DATE"] : ["FINANCIAL_CLOSE", "EXPLICIT_DATE"];
  if (typeof part.valuation_date_policy !== "string" || !validPolicies.includes(part.valuation_date_policy)) return false;
  if (part.valuation_date_policy === "EXPLICIT_DATE") {
    return isIsoDate(part.explicit_valuation_date);
  }
  return part.explicit_valuation_date === null;
}

function validateCoverageSection(part: unknown): boolean {
  if (part === null) return true;
  if (!isPlainObject(part)) return false;
  const required = [...COMMON_KEYS, ...COVERAGE_KEYS];
  const allowed = [...required, ...PERIODIC_KEYS];
  if (!validateKeys(part, required, allowed)) return false;
  if (!isValidAuthorityLabel(part.authority_label)) return false;
  if (!validateRate(part.discount_rate_pct)) return false;
  if (!validatePeriodic(part)) return false;
  if (part.cfads_case !== null && part.cfads_case !== "BASE" && part.cfads_case !== "BANK") return false;
  if (part.calculation_date_policy !== "FIRST_SENIOR_PERIOD_OPENING") return false;
  for (const basisKey of ["llcr_cashflow_basis", "plcr_cashflow_basis"] as const) {
    const v = part[basisKey];
    if (v !== null && v !== "RAW_SELECTED_CFADS" && v !== "SENIOR_ELIGIBLE_CFADS") return false;
  }
  if (part.denominator_basis !== null && part.denominator_basis !== "SENIOR_OPENING_BALANCE") return false;
  if (part.rolling_loan_life !== "CONTRACTUAL_MATURITY" && part.rolling_loan_life !== "ACTUAL_REPAYMENT") return false;
  return true;
}

export function parseFinV23Policy(raw: string): FinV23PolicyDoc | null {
  if (typeof raw !== "string" || raw.trim() === "") return null;
  if (new TextEncoder().encode(raw).length > 12000) return null;
  try {
    const obj: unknown = JSON.parse(raw);
    if (!isPlainObject(obj)) return null;
    if (!validateKeys(obj, TOP_KEYS, TOP_KEYS)) return null;
    if (obj.schema_version !== "FIN_V2_3_POLICY_V1" || obj.rate_unit !== "human_percent_v1") return null;
    if (obj.shl_timing_basis !== "ABSOLUTE_INDEX" && obj.shl_timing_basis !== "COD_RELATIVE") return null;
    if (!validateDatedSection(obj.project, "project")) return null;
    if (!validateCoverageSection(obj.coverage)) return null;
    if (!validateDatedSection(obj.sponsor, "sponsor")) return null;
    return obj as unknown as FinV23PolicyDoc;
  } catch {
    return null;
  }
}

export function normalizeAuthorityInput(raw: string): string {
  const t = raw.trim();
  if (!t) return DEFAULT_AUTHORITY_PREFIX;
  if (t.startsWith(DEFAULT_AUTHORITY_PREFIX)) return t;
  return `${DEFAULT_AUTHORITY_PREFIX}${t}`;
}

export function draftFromPolicy(parsed: FinV23PolicyDoc | null): ShlPolicyDraft {
  if (!parsed) return { ...EMPTY_POLICY_DRAFT };
  const cov = parsed.coverage;
  return {
    basis: parsed.shl_timing_basis,
    projectAuthority: parsed.project?.authority_label ?? DEFAULT_AUTHORITY_PREFIX,
    projectRate: parsed.project?.discount_rate_pct !== null && parsed.project?.discount_rate_pct !== undefined
      ? String(parsed.project.discount_rate_pct)
      : "",
    sponsorAuthority: parsed.sponsor?.authority_label ?? DEFAULT_AUTHORITY_PREFIX,
    sponsorRate: parsed.sponsor?.discount_rate_pct !== null && parsed.sponsor?.discount_rate_pct !== undefined
      ? String(parsed.sponsor.discount_rate_pct)
      : "",
    coverageAuthority: cov?.authority_label ?? DEFAULT_AUTHORITY_PREFIX,
    coverageRate: cov?.discount_rate_pct !== null && cov?.discount_rate_pct !== undefined
      ? String(cov.discount_rate_pct)
      : "",
    coverageCfadsCase: cov?.cfads_case === "BASE" || cov?.cfads_case === "BANK" ? cov.cfads_case : "",
    coverageConvention: cov?.discount_convention === "PERIODIC_COMPOUNDING" ? "PERIODIC_COMPOUNDING" : "ACT_365_FIXED",
    coverageRollingLoanLife: cov?.rolling_loan_life === "ACTUAL_REPAYMENT" ? "ACTUAL_REPAYMENT" : "CONTRACTUAL_MATURITY",
  };
}

export function samePolicyDraft(a: ShlPolicyDraft, b: ShlPolicyDraft): boolean {
  return (
    a.basis === b.basis
    && a.projectAuthority === b.projectAuthority
    && a.projectRate === b.projectRate
    && a.sponsorAuthority === b.sponsorAuthority
    && a.sponsorRate === b.sponsorRate
    && a.coverageAuthority === b.coverageAuthority
    && a.coverageRate === b.coverageRate
    && a.coverageCfadsCase === b.coverageCfadsCase
    && a.coverageConvention === b.coverageConvention
    && a.coverageRollingLoanLife === b.coverageRollingLoanLife
  );
}

function cloneJson<T>(v: T): T {
  return JSON.parse(JSON.stringify(v)) as T;
}

function parseRateText(rawText: string, label: string): { ok: true; value: number | null } | { ok: false; error: string } {
  const t = rawText.trim();
  if (t === "") return { ok: true, value: null };
  const n = Number(t);
  if (!Number.isFinite(n) || n <= -100 || n > 1000) {
    return { ok: false, error: `${label} must be a finite percentage strictly above -100 and at most 1000.` };
  }
  return { ok: true, value: n };
}

export function buildNextPolicyDoc(
  baseline: FinV23PolicyDoc | null,
  draft: ShlPolicyDraft,
): { ok: true; doc: FinV23PolicyDoc } | { ok: false; error: string } {
  const baseDraft = draftFromPolicy(baseline);

  const projectRateParsed = parseRateText(draft.projectRate, "Project valuation rate");
  if (!projectRateParsed.ok) return projectRateParsed;
  const sponsorRateParsed = parseRateText(draft.sponsorRate, "Sponsor valuation rate");
  if (!sponsorRateParsed.ok) return sponsorRateParsed;
  const coverageRateParsed = parseRateText(draft.coverageRate, "Coverage valuation rate");
  if (!coverageRateParsed.ok) return coverageRateParsed;

  const projectChanged = !baseline?.project
    ? (projectRateParsed.value !== null || draft.projectAuthority.trim() !== baseDraft.projectAuthority.trim())
    : (draft.projectAuthority.trim() !== baseDraft.projectAuthority || draft.projectRate.trim() !== baseDraft.projectRate);

  const sponsorChanged = !baseline?.sponsor
    ? (sponsorRateParsed.value !== null || draft.sponsorAuthority.trim() !== baseDraft.sponsorAuthority.trim())
    : (draft.sponsorAuthority.trim() !== baseDraft.sponsorAuthority || draft.sponsorRate.trim() !== baseDraft.sponsorRate);

  const coverageChanged = !baseline?.coverage
    ? (
        coverageRateParsed.value !== null
        || draft.coverageCfadsCase !== ""
        || draft.coverageAuthority.trim() !== baseDraft.coverageAuthority.trim()
        || draft.coverageConvention !== baseDraft.coverageConvention
        || draft.coverageRollingLoanLife !== baseDraft.coverageRollingLoanLife
      )
    : (
        draft.coverageAuthority.trim() !== baseDraft.coverageAuthority
        || draft.coverageRate.trim() !== baseDraft.coverageRate
        || draft.coverageCfadsCase !== baseDraft.coverageCfadsCase
        || draft.coverageConvention !== baseDraft.coverageConvention
        || draft.coverageRollingLoanLife !== baseDraft.coverageRollingLoanLife
      );

  let nextProject: FinV23DatedSection | null = baseline?.project ? cloneJson(baseline.project) : null;
  if (projectChanged) {
    const auth = normalizeAuthorityInput(draft.projectAuthority);
    if (!isValidAuthorityLabel(auth)) {
      return { ok: false, error: "Project authority label must identify the financial owner after FINANCIAL_OWNER:." };
    }
    nextProject = baseline?.project
      ? {
          ...cloneJson(baseline.project),
          authority_label: auth,
          discount_rate_pct: projectRateParsed.value,
        }
      : {
          authority_label: auth,
          discount_convention: "ACT_365_FIXED",
          discount_rate_pct: projectRateParsed.value,
          valuation_date_policy: "FIRST_PROJECT_CASHFLOW_DATE",
          explicit_valuation_date: null,
        };
  }

  let nextSponsor: FinV23DatedSection | null = baseline?.sponsor ? cloneJson(baseline.sponsor) : null;
  if (sponsorChanged) {
    const auth = normalizeAuthorityInput(draft.sponsorAuthority);
    if (!isValidAuthorityLabel(auth)) {
      return { ok: false, error: "Sponsor authority label must identify the financial owner after FINANCIAL_OWNER:." };
    }
    nextSponsor = baseline?.sponsor
      ? {
          ...cloneJson(baseline.sponsor),
          authority_label: auth,
          discount_rate_pct: sponsorRateParsed.value,
        }
      : {
          authority_label: auth,
          discount_convention: "ACT_365_FIXED",
          discount_rate_pct: sponsorRateParsed.value,
          valuation_date_policy: "FINANCIAL_CLOSE",
          explicit_valuation_date: null,
        };
  }

  let nextCoverage: FinV23CoverageSection | null = baseline?.coverage ? cloneJson(baseline.coverage) : null;
  if (coverageChanged) {
    if (draft.coverageCfadsCase === "" && coverageRateParsed.value === null && draft.coverageAuthority.trim() === DEFAULT_AUTHORITY_PREFIX) {
      nextCoverage = null;
    } else {
      const auth = normalizeAuthorityInput(draft.coverageAuthority);
      if (!isValidAuthorityLabel(auth)) {
        return { ok: false, error: "Coverage authority label must identify the financial owner after FINANCIAL_OWNER:." };
      }
      const cfadsCase = draft.coverageCfadsCase === "" ? null : draft.coverageCfadsCase;
      const baseCov = baseline?.coverage ? cloneJson(baseline.coverage) : null;
      const periodicExtra = draft.coverageConvention === "PERIODIC_COMPOUNDING"
        ? {
            periodic_rate_conversion: "AS_QUOTED_PER_MODEL_PERIOD",
            periods_per_year: baseCov?.periods_per_year ?? 2,
            first_cashflow_timing: "END_OF_FIRST_PERIOD",
          }
        : {};
      nextCoverage = {
        authority_label: auth,
        discount_convention: draft.coverageConvention,
        discount_rate_pct: coverageRateParsed.value,
        cfads_case: cfadsCase,
        calculation_date_policy: "FIRST_SENIOR_PERIOD_OPENING",
        llcr_cashflow_basis: baseCov?.llcr_cashflow_basis ?? "RAW_SELECTED_CFADS",
        plcr_cashflow_basis: baseCov?.plcr_cashflow_basis ?? "RAW_SELECTED_CFADS",
        denominator_basis: baseCov?.denominator_basis ?? "SENIOR_OPENING_BALANCE",
        rolling_loan_life: draft.coverageRollingLoanLife,
        ...periodicExtra,
      };
    }
  }

  const candidate: FinV23PolicyDoc = {
    schema_version: "FIN_V2_3_POLICY_V1",
    rate_unit: "human_percent_v1",
    shl_timing_basis: draft.basis,
    project: nextProject,
    coverage: nextCoverage,
    sponsor: nextSponsor,
  };

  const validated = parseFinV23Policy(JSON.stringify(candidate));
  if (!validated) {
    return { ok: false, error: "Valuation & coverage policy does not satisfy the canonical contract." };
  }
  return { ok: true, doc: validated };
}

function canonicalSort(value: unknown): unknown {
  if (value === null || typeof value !== "object") {
    return typeof value === "number" && Object.is(value, -0) ? 0 : value;
  }
  if (Array.isArray(value)) return value.map(canonicalSort);
  const rec = value as Record<string, unknown>;
  const out: Record<string, unknown> = {};
  for (const k of Object.keys(rec).sort()) {
    out[k] = canonicalSort(rec[k]);
  }
  return out;
}

export function canonicalJsonEqual(a: FinV23PolicyDoc, b: FinV23PolicyDoc): boolean {
  return JSON.stringify(canonicalSort(a)) === JSON.stringify(canonicalSort(b));
}

export function verifyCommittedPolicy(
  fields: SheetFieldsPayload["fields"],
  expected: FinV23PolicyDoc | null,
): boolean {
  const field = fields.find((f) => f.field_id === "debt.valuation.configuration");
  if (!field) return false;
  if (expected === null) {
    return field.value === "" || field.value === null;
  }
  if (typeof field.value !== "string" || field.value.trim() === "") return false;
  const actualDoc = parseFinV23Policy(field.value);
  if (!actualDoc) return false;
  return canonicalJsonEqual(actualDoc, expected);
}
