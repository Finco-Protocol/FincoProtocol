// B1 — Equity & SHL: the pure draft / document / staging model (no React, no I/O).
//
// The structured Equity & SHL document has ONE writer (`app/v2/react_equity_shl.apply_equity_shl_in_tx`). On the Financing page its draft
// lives in the shell's ONE pending-change store (section `equity_shl`): one readable edit per changed term (per-field Undo in the review),
// plus the baseline it was authored against as the section document. The document sent with the single Save All is derived here, from
// that baseline and those edits only, so a review Undo made on any page can never send terms the user no longer sees.
//
// Batch A / PR B (#518) is preserved: an equity-only document that would discard saved SHL terms is refused unless the explicit
// confirmation edit is present, and switching back to an SHL structure never invents a coupon (blank stays blank and blocks Save).
import type { StageInput, PendingEdit } from "../editing/pendingEdits";
import type {
  EquityShlConfigDoc,
  EquityShlShlDoc,
  EquityShlProjection,
  ShlConstructionInterestMethod,
  ShlDayCountConvention,
  ShlRepaymentMethod,
  ShlTimingBasis,
  SponsorFundingMode,
  SponsorFundingTimingPolicy,
} from "./equityShlApi";

export interface EquityShlDraft {
  sponsorFundingMode: SponsorFundingMode;
  shareCapitalKeur: string;
  sharePremiumKeur: string;
  otherEquityBeforeShlKeur: string;
  sponsorFundingTimingPolicy: SponsorFundingTimingPolicy;
  annualCouponPct: string;
  dayCountConvention: ShlDayCountConvention;
  constructionPikEnabled: boolean;
  constructionInterestMethod: ShlConstructionInterestMethod;
  repaymentMethod: ShlRepaymentMethod;
  timingBasis: ShlTimingBasis;
  principalEligibilityStartPeriod: string;
  maturityPeriodIndex: string;
  /** Without a shareholder loan: keep its terms in the document (B1c). */
  keepShlTerms: boolean;
  /** Without a shareholder loan: nobody pays the rest (B1c). */
  nobodyPays: boolean;
  /** Solar and wind: no senior loan. The owners then state the most they will pay beyond the fixed capital. */
  noSenior: boolean;
  ownerLimitKeur: string;
}

export const EMPTY_DRAFT: EquityShlDraft = {
  sponsorFundingMode: "SHARE_CAPITAL_THEN_SHL",
  shareCapitalKeur: "0",
  sharePremiumKeur: "0",
  otherEquityBeforeShlKeur: "0",
  sponsorFundingTimingPolicy: "PRO_RATA_CONSTRUCTION",
  annualCouponPct: "0",
  dayCountConvention: "PERIOD_AXIS_ACTUAL_YEAR",
  constructionPikEnabled: false,
  constructionInterestMethod: "SIMPLE",
  repaymentMethod: "CASH_SWEEP",
  timingBasis: "COD_RELATIVE",
  principalEligibilityStartPeriod: "",
  maturityPeriodIndex: "",
  keepShlTerms: false,
  nobodyPays: false,
  noSenior: false,
  ownerLimitKeur: "",
};

export function draftFromProjection(proj: EquityShlProjection | null): EquityShlDraft {
  const cfg = proj?.config;
  if (!cfg) return { ...EMPTY_DRAFT };
  const shl = cfg.shl ?? cfg.kept_shl;
  const cal = proj?.calendar;
  const startPeriod =
    shl?.principal_eligibility_start_period ?? cal?.default_cod_relative_start_index ?? null;
  const matPeriod =
    shl?.maturity_period_index ?? cal?.default_cod_relative_maturity_index ?? null;
  return {
    sponsorFundingMode: cfg.sponsor_funding_mode,
    shareCapitalKeur: String(cfg.share_capital_keur ?? 0),
    sharePremiumKeur: String(cfg.share_premium_keur ?? 0),
    otherEquityBeforeShlKeur: String(cfg.other_equity_before_shl_keur ?? 0),
    sponsorFundingTimingPolicy: cfg.sponsor_funding_timing_policy,
    // Batch A / PR B: no saved SHL terms -> the coupon stays blank and must be entered explicitly (missing != zero, never 0 %).
    annualCouponPct: shl ? String(shl.annual_coupon_pct) : "",
    dayCountConvention: shl?.day_count_convention ?? "PERIOD_AXIS_ACTUAL_YEAR",
    constructionPikEnabled: Boolean(shl?.construction_pik_enabled),
    constructionInterestMethod: shl?.construction_interest_method ?? "SIMPLE",
    repaymentMethod: shl?.repayment_method ?? "CASH_SWEEP",
    timingBasis: shl?.timing_basis ?? "COD_RELATIVE",
    principalEligibilityStartPeriod: startPeriod !== null ? String(startPeriod) : "",
    maturityPeriodIndex: matPeriod !== null ? String(matPeriod) : "",
    keepShlTerms: Boolean(cfg.kept_shl),
    nobodyPays: cfg.remainder_payer === "NOBODY",
    noSenior: cfg.senior_facility === "NONE",
    ownerLimitKeur: cfg.owner_limit_keur === undefined ? "" : String(cfg.owner_limit_keur),
  };
}

/** Batch A / PR B: the saved SHL terms an equity-only Save would discard (the V1 contract stores no dormant SHL terms), else null. */
export function shlDiscardSummary(proj: EquityShlProjection | null): string[] | null {
  const shl = proj?.config?.shl;
  if (!shl || proj?.config?.sponsor_funding_mode !== "SHARE_CAPITAL_THEN_SHL") return null;
  return [
    `annual coupon ${shl.annual_coupon_pct} %`,
    `day count ${shl.day_count_convention}`,
    `construction PIK ${shl.construction_pik_enabled ? `on (${shl.construction_interest_method})` : "off"}`,
    `repayment ${shl.repayment_method}`,
    `timing ${shl.timing_basis}${shl.timing_basis === "ABSOLUTE_INDEX" ? ` (periods ${shl.principal_eligibility_start_period}–${shl.maturity_period_index})` : ""}`,
  ];
}

export function sameDraft(a: EquityShlDraft, b: EquityShlDraft): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function parseNonNegNumber(raw: string, label: string): { ok: true; value: number } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (trimmed === "") {
    return { ok: false, error: `${label} is required. Enter 0 explicitly if zero.` };
  }
  const n = Number(trimmed);
  if (!Number.isFinite(n) || n < 0) {
    return { ok: false, error: `${label} must be a finite number of zero or more.` };
  }
  return { ok: true, value: n };
}

export function parseIntPeriod(raw: string, label: string): { ok: true; value: number } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (trimmed === "" || !/^-?\d+$/.test(trimmed)) {
    return { ok: false, error: `${label} must be selected from the operating period schedule.` };
  }
  return { ok: true, value: Number.parseInt(trimmed, 10) };
}

export function buildConfigDoc(
  draft: EquityShlDraft,
): { ok: true; doc: EquityShlConfigDoc } | { ok: false; error: string } {
  const sc = parseNonNegNumber(draft.shareCapitalKeur, "Share Capital (kEUR)");
  if (!sc.ok) return sc;
  const sp = parseNonNegNumber(draft.sharePremiumKeur, "Share Premium (kEUR)");
  if (!sp.ok) return sp;
  const otherEq = parseNonNegNumber(draft.otherEquityBeforeShlKeur, "Other Committed Equity (kEUR)");
  if (!otherEq.ok) return otherEq;

  const limit = draft.noSenior ? parseNonNegNumber(draft.ownerLimitKeur, "The most the owners pay (kEUR)") : null;
  if (limit && !limit.ok) return limit;
  const alone = limit ? { senior_facility: "NONE" as const, owner_limit_keur: limit.value } : {};

  if (draft.sponsorFundingMode === "EQUITY_ONLY" && !draft.keepShlTerms) {
    return {
      ok: true,
      doc: {
        schema_version: "EQUITY_SHL_CONFIG_V1",
        amount_unit: "kEUR",
        rate_unit: "human_percent_v1",
        sponsor_funding_mode: "EQUITY_ONLY",
        share_capital_keur: sc.value,
        share_premium_keur: sp.value,
        other_equity_before_shl_keur: otherEq.value,
        sponsor_funding_timing_policy: draft.sponsorFundingTimingPolicy,
        shl: null,
        ...(draft.nobodyPays && !draft.noSenior ? { remainder_payer: "NOBODY" as const } : {}), ...alone,
      },
    };
  }

  const coupon = parseNonNegNumber(draft.annualCouponPct, "SHL Annual Coupon (%)");
  if (!coupon.ok) return coupon;
  if (coupon.value > 100) {
    return { ok: false, error: "SHL Annual Coupon (%) must be between 0% and 100%." };
  }

  let startIdx: number | null = null;
  let matIdx: number | null = null;
  if (draft.timingBasis === "ABSOLUTE_INDEX") {
    const startParsed = parseIntPeriod(draft.principalEligibilityStartPeriod, "Principal eligibility start period");
    if (!startParsed.ok) return startParsed;
    const matParsed = parseIntPeriod(draft.maturityPeriodIndex, "SHL maturity period");
    if (!matParsed.ok) return matParsed;
    if (matParsed.value < startParsed.value) {
      return { ok: false, error: "SHL maturity period cannot precede principal eligibility start period." };
    }
    startIdx = startParsed.value;
    matIdx = matParsed.value;
  }

  const terms: EquityShlShlDoc = {
    annual_coupon_pct: coupon.value,
    day_count_convention: draft.dayCountConvention,
    construction_pik_enabled: draft.constructionPikEnabled,
    construction_interest_method: draft.constructionPikEnabled
      ? draft.constructionInterestMethod
      : "SIMPLE",
    repayment_method: draft.repaymentMethod,
    priority: "SUBORDINATED_AFTER_SENIOR",
    timing_basis: draft.timingBasis,
    principal_eligibility_start_period: startIdx,
    maturity_period_index: matIdx,
  };
  const live = draft.sponsorFundingMode === "SHARE_CAPITAL_THEN_SHL";
  return {
    ok: true,
    doc: {
      schema_version: "EQUITY_SHL_CONFIG_V1",
      amount_unit: "kEUR",
      rate_unit: "human_percent_v1",
      sponsor_funding_mode: draft.sponsorFundingMode,
      share_capital_keur: sc.value,
      share_premium_keur: sp.value,
      other_equity_before_shl_keur: otherEq.value,
      sponsor_funding_timing_policy: draft.sponsorFundingTimingPolicy,
      shl: live ? terms : null,
      ...(live ? {} : { kept_shl: terms }),
      ...(!live && draft.nobodyPays && !draft.noSenior ? { remainder_payer: "NOBODY" as const } : {}), ...alone,
    },
  };
}


// ───────────────────────────── staging (B1) ─────────────────────────────

export const EQUITY_SECTION = "equity_shl" as const;
export const DOC_SCHEMA = "B1_EQUITY_SHL_STAGE_V1";
export const ACTION_KEY = "__action";
export const CONFIRM_KEY = "__confirm_discard_shl_terms";
export type EquityAction = "save" | "clear" | "inherit";

type DraftKey = keyof EquityShlDraft;
interface FieldMeta { key: DraftKey; label: string; unit: string; options?: Record<string, string>; shl?: boolean; absolute?: boolean; pik?: boolean; alone?: boolean }

export const EQUITY_FIELDS: readonly FieldMeta[] = [
  { key: "sponsorFundingMode", label: "Sponsor funding", unit: "", options: {
    SHARE_CAPITAL_THEN_SHL: "Share capital, then shareholder loan (SHL) for the rest",
    EQUITY_ONLY: "Sponsor equity only, no shareholder loan (Senior debt unchanged)" } },
  { key: "noSenior", label: "Senior loan", unit: "", options: { false: "Yes", true: "No: the owners pay alone" } },
  { key: "ownerLimitKeur", label: "The most the owners pay beyond the fixed capital", unit: "kEUR", alone: true },
  { key: "nobodyPays", label: "Who pays the rest", unit: "", options: { false: "The owners", true: "Nobody: the run shows the gap and stops" } },
  { key: "keepShlTerms", label: "Shareholder loan terms", unit: "", options: { false: "Not kept", true: "Kept for later" } },
  { key: "shareCapitalKeur", label: "Share capital", unit: "kEUR" },
  { key: "sharePremiumKeur", label: "Share premium", unit: "kEUR" },
  { key: "otherEquityBeforeShlKeur", label: "Other committed equity before SHL", unit: "kEUR" },
  { key: "sponsorFundingTimingPolicy", label: "Sponsor construction funding timing", unit: "", options: {
    PRO_RATA_CONSTRUCTION: "Pro-rata during construction", ALL_AT_FC: "All at Financial Close (upfront)" } },
  { key: "annualCouponPct", label: "SHL annual coupon", unit: "%", shl: true },
  { key: "dayCountConvention", label: "SHL day-count basis", unit: "", shl: true, options: {
    PERIOD_AXIS_ACTUAL_YEAR: "Model period axis (Actual / Actual year)", ACT_365_FIXED: "ACT/365 Fixed", ACT_360: "ACT/360" } },
  { key: "repaymentMethod", label: "SHL repayment method", unit: "", shl: true, options: {
    CASH_SWEEP: "Cash sweep (after senior debt & reserves)", BULLET: "Bullet at SHL maturity" } },
  { key: "constructionPikEnabled", label: "SHL construction PIK", unit: "", shl: true, options: {
    false: "Off — COD-only accrual", true: "On — capitalise construction SHL interest" } },
  { key: "constructionInterestMethod", label: "SHL construction PIK method", unit: "", shl: true, pik: true, options: {
    SIMPLE: "Simple construction accrual", COMPOUND_PERIODIC: "Periodic compounding" } },
  { key: "timingBasis", label: "SHL repayment schedule timing", unit: "", shl: true, options: {
    COD_RELATIVE: "COD-relative (automatic operating grid)", ABSOLUTE_INDEX: "Explicit operating period (index-anchored)" } },
  { key: "principalEligibilityStartPeriod", label: "SHL principal eligibility start period", unit: "period", shl: true, absolute: true },
  { key: "maturityPeriodIndex", label: "SHL maturity period", unit: "period", shl: true, absolute: true },
];

const enc = (draft: EquityShlDraft, key: DraftKey): string => String(draft[key] ?? "");
const display = (meta: FieldMeta, code: string): string => (meta.options ? meta.options[code] ?? code : code);

/** Whether a term is part of the document for this draft (inactive SHL terms are never staged or sent). */
export function fieldApplies(meta: FieldMeta, draft: EquityShlDraft): boolean {
  if ((meta.key === "nobodyPays" || meta.key === "keepShlTerms") && draft.sponsorFundingMode !== "EQUITY_ONLY") return false;
  if (meta.alone && !draft.noSenior || meta.key === "nobodyPays" && draft.noSenior) return false;
  if (meta.shl && draft.sponsorFundingMode !== "SHARE_CAPITAL_THEN_SHL" && !draft.keepShlTerms) return false;
  if (meta.absolute && draft.timingBasis !== "ABSOLUTE_INDEX") return false;
  if (meta.pik && !draft.constructionPikEnabled) return false;
  return true;
}

/** Per-term validation (advisory; the server writer stays the only authority). `null` = no problem. */
export function fieldError(meta: FieldMeta, draft: EquityShlDraft): string | null {
  const v = enc(draft, meta.key).trim();
  if (meta.unit === "kEUR") {
    const r = parseNonNegNumber(v, `${meta.label} (kEUR)`);
    return r.ok ? null : r.error;
  }
  if (meta.key === "annualCouponPct") {
    const r = parseNonNegNumber(v, "SHL annual coupon (%)");
    if (!r.ok) return r.error;
    return r.value > 100 ? "SHL annual coupon (%) must be between 0% and 100%." : null;
  }
  if (meta.absolute) {
    const r = parseIntPeriod(v, meta.label);
    if (!r.ok) return r.error;
    if (meta.key === "maturityPeriodIndex") {
      const start = parseIntPeriod(draft.principalEligibilityStartPeriod, "start");
      if (start.ok && r.value < start.value) return "SHL maturity period cannot precede principal eligibility start period.";
    }
  }
  return null;
}

export interface StageContext {
  /** Saved SHL terms an equity-only document would discard (`shlDiscardSummary`), or null. */
  discard: string[] | null;
  /** The explicit #518 acknowledgment. */
  confirmed: boolean;
  action: EquityAction;
}

/** The edit set of the `equity_shl` section for this draft (replaces the whole section; inactive terms are dropped). */
export function equityStageInputs(baseline: EquityShlDraft, draft: EquityShlDraft, ctx: StageContext): StageInput[] {
  if (ctx.action !== "save") {
    return [{ section: EQUITY_SECTION, key: ACTION_KEY, label: "Equity & SHL terms", unit: "", baseline: "Saved terms",
      value: ctx.action === "clear" ? "Reset to model default" : "Inherit from Base Case", canonical: ctx.action }];
  }
  const out: StageInput[] = [];
  for (const meta of EQUITY_FIELDS) {
    if (!fieldApplies(meta, draft)) continue;
    const now = enc(draft, meta.key), was = enc(baseline, meta.key);
    const error = fieldError(meta, draft) ?? undefined;
    // Missing is not zero: an empty required term is staged WITH its error even when it equals the (empty) saved value.
    if (now === was && !error) continue;
    out.push({ section: EQUITY_SECTION, key: meta.key, label: meta.label, unit: meta.unit,
      baseline: was === "" ? "" : display(meta, was), value: now === "" ? "" : display(meta, now), canonical: now, error });
  }
  if (draft.sponsorFundingMode === "EQUITY_ONLY" && !draft.keepShlTerms && ctx.discard) {
    out.push({ section: EQUITY_SECTION, key: CONFIRM_KEY, label: "Remove the saved shareholder-loan terms", unit: "", baseline: "",
      value: ctx.confirmed ? "Confirmed" : "Not confirmed", canonical: ctx.confirmed ? "true" : "false",
      error: ctx.confirmed ? undefined
        : `Saving equity only removes the saved shareholder-loan terms (${ctx.discard.join("; ")}). Tick the confirmation on the Financing page.` });
  }
  return out;
}

/** The draft, confirmation and action the staged edits describe (terms without an edit keep their baseline). */
export function draftFromEdits(baseline: EquityShlDraft, edits: readonly PendingEdit[]): { draft: EquityShlDraft; confirmed: boolean; action: EquityAction } {
  const draft: EquityShlDraft = { ...baseline };
  let confirmed = false, action: EquityAction = "save";
  for (const e of edits) {
    if (e.section !== EQUITY_SECTION) continue;
    const v = e.canonical ?? e.value;
    if (e.key === ACTION_KEY) { action = v === "clear" || v === "inherit" ? v : "save"; continue; }
    if (e.key === CONFIRM_KEY) { confirmed = v === "true"; continue; }
    if (!(e.key in draft)) continue;
    const key = e.key as DraftKey;
    (draft as unknown as Record<string, unknown>)[key] = ["constructionPikEnabled", "keepShlTerms", "nobodyPays", "noSenior"].includes(key) ? v === "true" : v;
  }
  return { draft, confirmed, action };
}

export interface StagedDocument { schema: typeof DOC_SCHEMA; baseline: EquityShlDraft; discard: string[] | null }
export const stagedDocument = (baseline: EquityShlDraft, discard: string[] | null): string =>
  JSON.stringify({ schema: DOC_SCHEMA, baseline, discard } satisfies StagedDocument);

export type EquitySection = { action: EquityAction; config_json: string | null };

/** The typed `equity_shl` section of the ONE Save All request, or why it cannot be sent (nothing is ever partially built). */
export function buildEquityShlSection(documentJson: string | undefined, edits: readonly PendingEdit[]): { ok: true; section: EquitySection } | { ok: false; reason: string } {
  if (!documentJson) return { ok: false, reason: "The Equity & SHL changes were not prepared; reopen the Financing page." };
  let doc: StagedDocument;
  try { doc = JSON.parse(documentJson) as StagedDocument; } catch { return { ok: false, reason: "The Equity & SHL changes are unreadable; reopen the Financing page." }; }
  if (doc?.schema !== DOC_SCHEMA || !doc.baseline) return { ok: false, reason: "The Equity & SHL changes are unreadable; reopen the Financing page." };
  const mine = edits.filter((e) => e.section === EQUITY_SECTION);
  if (mine.some((e) => e.error)) return { ok: false, reason: "Fix the highlighted Equity & SHL values first." };
  const { draft, confirmed, action } = draftFromEdits(doc.baseline, mine);
  if (action !== "save") return { ok: true, section: { action, config_json: null } };
  if (draft.sponsorFundingMode === "EQUITY_ONLY" && !draft.keepShlTerms && doc.discard && !confirmed) {
    return { ok: false, reason: "Saving equity only removes the saved shareholder-loan terms. Tick the confirmation on the Financing page first. Nothing was saved." };
  }
  const built = buildConfigDoc(draft);
  if (!built.ok) return { ok: false, reason: built.error };
  return { ok: true, section: { action: "save", config_json: JSON.stringify(built.doc) } };
}
