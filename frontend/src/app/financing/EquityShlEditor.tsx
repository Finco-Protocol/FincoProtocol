import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { reportAmount } from "../reportFormatting";
import { useReportPrecision } from "../ReportPrecision";
import { friendlyMessage } from "../productLanguage";
import {
  StatusNote,
  useDirtyTotal,
  useRegisterDiscard,
  useReportDirty,
  useReportPending,
  useSingleFlight,
  useUnresolvedLock,
  type StatusMessage,
} from "../workflow/workflowShared";
import {
  fetchEquityShl,
  saveEquityShl,
  type EquityShlConfigDoc,
  type EquityShlGetPayload,
  type EquityShlProjection,
  type ShlConstructionInterestMethod,
  type ShlDayCountConvention,
  type ShlRepaymentMethod,
  type ShlTimingBasis,
  type SponsorFundingMode,
  type SponsorFundingTimingPolicy,
} from "./equityShlApi";

interface EquityShlDraft {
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
}

const EMPTY_DRAFT: EquityShlDraft = {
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
};

const SCOPE_LABELS: Record<string, string> = {
  CONFIGURED_BASE: "Configured · Base Case",
  CONFIGURED_SCENARIO: "Configured · Scenario Override",
  INHERITED_FROM_BASE: "Inherited from Base Case",
  LEGACY_DEFAULT: "Model Default",
};

export function draftFromProjection(proj: EquityShlProjection | null): EquityShlDraft {
  const cfg = proj?.config;
  if (!cfg) return { ...EMPTY_DRAFT };
  const shl = cfg.shl;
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

function sameDraft(a: EquityShlDraft, b: EquityShlDraft): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

function parseNonNegNumber(raw: string, label: string): { ok: true; value: number } | { ok: false; error: string } {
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

function parseIntPeriod(raw: string, label: string): { ok: true; value: number } | { ok: false; error: string } {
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

  if (draft.sponsorFundingMode === "EQUITY_ONLY") {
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

  return {
    ok: true,
    doc: {
      schema_version: "EQUITY_SHL_CONFIG_V1",
      amount_unit: "kEUR",
      rate_unit: "human_percent_v1",
      sponsor_funding_mode: "SHARE_CAPITAL_THEN_SHL",
      share_capital_keur: sc.value,
      share_premium_keur: sp.value,
      other_equity_before_shl_keur: otherEq.value,
      sponsor_funding_timing_policy: draft.sponsorFundingTimingPolicy,
      shl: {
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
      },
    },
  };
}

export function EquityShlEditor({
  project,
  reloadKey,
  historical,
  onSaved,
  onDirtyChange,
  discardNonce = 0,
}: {
  project: string;
  reloadKey: number;
  historical: boolean;
  onSaved: () => void;
  onDirtyChange?: (dirty: boolean) => void;
  discardNonce?: number;
}) {
  const { precision } = useReportPrecision();
  const money = (v: number | null | undefined) => (v == null ? "—" : reportAmount(v, precision));
  const { register } = useDirtyTotal();
  const registerDiscard = useRegisterDiscard();
  const singleFlight = useSingleFlight();
  const [locked, setLocked] = useUnresolvedLock("sheet-debt-equity-shl");

  const [payload, setPayload] = useState<EquityShlGetPayload | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState<StatusMessage | null>(null);
  const [draft, setDraft] = useState<EquityShlDraft>(EMPTY_DRAFT);
  const [confirmDiscard, setConfirmDiscard] = useState(false);

  const draftRef = useRef<EquityShlDraft>(EMPTY_DRAFT);
  const userTouchedRef = useRef(false);
  const ownCommitRef = useRef(false);
  const seenTokenRef = useRef<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const loadSeqRef = useRef(0);

  const projData = payload?.equity_shl ?? null;
  const baselineDraft = useMemo(() => draftFromProjection(projData), [projData]);
  const dirty = Boolean(projData?.applicable && !projData.parse_error && !sameDraft(draft, baselineDraft));

  useReportDirty("sheet-debt-equity-shl", !historical && dirty ? 1 : 0);
  useReportPending("sheet-debt-equity-shl", saving || locked);

  useEffect(() => {
    onDirtyChange?.(!historical && dirty);
  }, [dirty, historical, onDirtyChange]);

  const loadData = useCallback(async () => {
    if (historical) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const seq = ++loadSeqRef.current;
    setLoading(true);
    const res = await fetchEquityShl(project, controller.signal);
    if (seq !== loadSeqRef.current) return;
    if (!res.ok) {
      if (res.code === "ABORTED") return;
      setLoadError(friendlyMessage(res.code, res.message, "Equity & SHL settings are unavailable right now."));
      setLoading(false);
      return;
    }
    setLoadError(null);
    setPayload(res);
    setLoading(false);
  }, [project, historical]);

  useEffect(() => {
    loadSeqRef.current += 1;
    seenTokenRef.current = null;
    ownCommitRef.current = false;
    userTouchedRef.current = false;
    draftRef.current = EMPTY_DRAFT;
    setDraft(EMPTY_DRAFT);
    setPayload(null);
    setLoadError(null);
    setStatus(null);
    register("sheet-debt-equity-shl", 0);
  }, [project, register]);

  useEffect(() => {
    if (historical) return;
    void loadData();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadData, reloadKey, historical]);

  useEffect(() => {
    if (!projData || !projData.applicable) return;
    const token = `${projData.base_token ?? ""}:${projData.authority_state ?? ""}:${projData.raw_json ?? ""}:${JSON.stringify(baselineDraft)}`;
    if (ownCommitRef.current) {
      ownCommitRef.current = false;
      seenTokenRef.current = token;
      userTouchedRef.current = false;
      draftRef.current = baselineDraft;
      register("sheet-debt-equity-shl", 0);
      setDraft(baselineDraft);
      return;
    }
    if (seenTokenRef.current === null) {
      seenTokenRef.current = token;
      if (!userTouchedRef.current) {
        draftRef.current = baselineDraft;
        setDraft(baselineDraft);
      }
      return;
    }
    if (seenTokenRef.current === token) return;
    seenTokenRef.current = token;
    if (!userTouchedRef.current && !locked) {
      draftRef.current = baselineDraft;
      setDraft(baselineDraft);
    } else if (userTouchedRef.current && !locked) {
      setStatus({
        tone: "conflict",
        text: "Saved Equity & SHL terms changed outside this editor. Your edits remain visible; review or reload before saving.",
      });
    }
  }, [projData, baselineDraft, locked, register]);

  useEffect(() => {
    if (discardNonce === 0) return;
    userTouchedRef.current = false;
    draftRef.current = baselineDraft;
    register("sheet-debt-equity-shl", 0);
    setDraft(baselineDraft);
    setStatus(null);
  }, [discardNonce]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(
    () =>
      registerDiscard((keys) => {
        if (!keys.includes("sheet-debt-equity-shl")) return;
        userTouchedRef.current = false;
        draftRef.current = baselineDraft;
        register("sheet-debt-equity-shl", 0);
        setDraft(baselineDraft);
        setStatus(null);
      }),
    [registerDiscard, baselineDraft, register],
  );

  if (historical) return null;

  if (loading && !payload) {
    return (
      <div className="ux-eq-shl-top" data-equity-shl-panel="loading">
        <p className="rx-note" role="status">Loading Equity &amp; Shareholder Loan terms…</p>
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="ux-eq-shl-top" data-equity-shl-panel="error">
        <p className="rx-status rx-status-conflict" role="alert">{loadError}</p>
      </div>
    );
  }

  if (!payload || !projData) return null;

  if (!projData.applicable) {
    return (
      <div className="ux-eq-shl-top" data-equity-shl-panel="not-applicable">
        <h4 className="rcm-h4">Equity &amp; Shareholder Loan Terms</h4>
        <p className="rx-note">{projData.reason || "Editable Equity & SHL terms apply to Solar and Wind projects only."}</p>
      </div>
    );
  }

  const protectedRef = Boolean(projData.protected_reference);
  const parseError = Boolean(projData.parse_error);
  const disabled = protectedRef || saving || locked || parseError;
  const lastRun = projData.last_run;
  const cal = projData.calendar;
  const opPeriods = cal?.operating_periods ?? [];
  const scope = projData.scope;
  const authBadge = SCOPE_LABELS[projData.authority_state ?? "LEGACY_DEFAULT"] ?? "Model Default";

  const updateDraft = (patch: Partial<EquityShlDraft>) => {
    if (disabled) return;
    userTouchedRef.current = true;
    const next: EquityShlDraft = { ...draftRef.current, ...patch };
    if (patch.timingBasis === "ABSOLUTE_INDEX") {
      if (!next.principalEligibilityStartPeriod && opPeriods.length > 0) {
        next.principalEligibilityStartPeriod = String(
          cal?.default_cod_relative_start_index ?? opPeriods[0].period_index,
        );
      }
      if (!next.maturityPeriodIndex && opPeriods.length > 0) {
        next.maturityPeriodIndex = String(
          cal?.default_cod_relative_maturity_index ?? opPeriods[opPeriods.length - 1].period_index,
        );
      }
    }
    draftRef.current = next;
    setConfirmDiscard(false);
    const nextDirty = !sameDraft(next, baselineDraft);
    register("sheet-debt-equity-shl", nextDirty ? 1 : 0);
    setDraft(next);
    setStatus(null);
  };

  async function submitAction(action: "save" | "clear" | "inherit") {
    if (!payload || saving || locked || protectedRef) return;
    let doc: EquityShlConfigDoc | undefined;
    if (action === "save") {
      if (parseError) {
        setStatus({ tone: "error", text: "Stored configuration is invalid. Reset to default before saving new terms." });
        return;
      }
      const discarded = shlDiscardSummary(projData);
      if (draftRef.current.sponsorFundingMode === "EQUITY_ONLY" && discarded && !confirmDiscard) {
        setStatus({ tone: "error", text: "Saving equity only removes the saved shareholder-loan terms. Tick the confirmation below to proceed. Nothing was saved." });
        return;
      }
      const built = buildConfigDoc(draftRef.current);
      if (!built.ok) {
        setStatus({ tone: "error", text: built.error });
        return;
      }
      doc = built.doc;
    }

    await singleFlight(async () => {
      setSaving(true);
      setStatus(null);
      try {
        const res = await saveEquityShl({
          saveUrl: payload.save.url,
          project,
          csrfToken: payload.save.csrf_token,
          contentHash: payload.save.content_hash,
          workbookVersion: payload.save.workbook_version,
          baseToken: payload.save.base_token,
          scenarioId: scope?.scenario_id ?? null,
          action,
          config: doc,
        });
        if (!res.ok) {
          if (res.kind === "unknown") {
            setLocked(true);
            setStatus({ tone: "conflict", text: res.message });
            return;
          }
          setStatus({
            tone: res.status === 409 ? "conflict" : "error",
            text: friendlyMessage(res.code, res.message, "Could not save Equity & SHL terms. Nothing was changed."),
          });
          if (res.reload || res.status === 409) {
            void loadData();
          }
          return;
        }
        ownCommitRef.current = true;
        userTouchedRef.current = false;
        register("sheet-debt-equity-shl", 0);
        await loadData();
        setStatus({
          tone: "ok",
          text:
            action === "save"
              ? "Equity & SHL terms saved. Results are now out of date until you press Run."
              : action === "inherit"
                ? "Scenario override cleared — inheriting Base Case Equity & SHL terms. Press Run to update results."
                : "Equity & SHL terms reset to model defaults. Press Run to update results.",
        });
        onSaved();
      } finally {
        setSaving(false);
      }
    });
  }

  return (
    <div className="ux-eq-shl-top" data-equity-shl-panel="ready" data-equity-shl-state={projData.authority_state}>
      <h4 className="rcm-h4">
        Equity &amp; Shareholder Loan (SHL) Structure{" "}
        <span className="rcm-badge rcm-badge-input" data-eqshl-scope-badge="true">
          {scope?.label || "Base"} · {authBadge}
        </span>
      </h4>
      <p className="rx-note">
        Configure paid-in equity (Share Capital, Share Premium), residual SHL funding, coupon rate, construction PIK, and repayment terms. Saving updates working inputs only — press <strong>Run</strong> to compute new schedules and returns.
      </p>

      {locked && (
        <p className="rx-status rx-status-conflict" role="alert" data-eqshl-locked="true">
          A previous Equity &amp; SHL Save has an unknown outcome. Reload the workspace to reconcile before editing again.
        </p>
      )}
      {parseError && (
        <p className="rx-status rx-status-conflict" role="alert">
          Stored Equity &amp; SHL configuration could not be validated ({projData.parse_error}). Use Reset to default before saving new values.
        </p>
      )}

      {lastRun?.available && (
        <div style={{ marginBottom: "0.75rem" }}>
          <h5 className="rcm-h5">Last Run Funding &amp; Valuation Summary (Read-only)</h5>
          <dl className="rcm-facts" data-eqshl-lastrun="true">
            <div><dt>Senior Debt</dt><dd>{money(lastRun.senior_debt_keur)} kEUR</dd></div>
            <div><dt>Total Uses</dt><dd>{money(lastRun.total_uses_keur)} kEUR</dd></div>
            <div><dt>Total Sponsor Commitment</dt><dd>{money(lastRun.total_sponsor_commitment_keur)} kEUR</dd></div>
            <div><dt>Pure Equity Paid-In</dt><dd>{money(lastRun.pure_equity_keur)} kEUR</dd></div>
            <div><dt>Derived SHL Cash Draw</dt><dd>{money(lastRun.derived_shl_cash_keur)} kEUR</dd></div>
            <div><dt>Construction SHL PIK</dt><dd>{money(lastRun.shl_construction_pik_keur)} kEUR</dd></div>
            <div><dt>Opening Operating SHL</dt><dd>{money(lastRun.opening_operating_shl_keur)} kEUR</dd></div>
            <div><dt>Pure Equity NPV</dt><dd>{money(lastRun.pure_equity_npv_keur)} kEUR</dd></div>
            <div><dt>Total Sponsor NPV</dt><dd>{money(lastRun.sponsor_npv_keur)} kEUR</dd></div>
          </dl>
        </div>
      )}

      <fieldset className="rcm-fieldset" data-equity-shl-editor="true" disabled={protectedRef || saving || locked}>
        <legend>Sponsor Capital Stack &amp; SHL Terms</legend>
        <div className="rcm-grid3">
          <label className="rcm-field">
            Sponsor funding (equity and shareholder loan; Senior debt is set separately)
            <select
              value={draft.sponsorFundingMode}
              disabled={disabled}
              data-eqshl-field="sponsor_funding_mode"
              onChange={(e) => updateDraft({ sponsorFundingMode: e.target.value as SponsorFundingMode })}
            >
              <option value="SHARE_CAPITAL_THEN_SHL">Share capital, then shareholder loan (SHL) for the rest</option>
              <option value="EQUITY_ONLY">Sponsor equity only, no shareholder loan (Senior debt unchanged)</option>
            </select>
          </label>
          <label className="rcm-field">
            Share Capital (kEUR)
            <input
              type="text"
              inputMode="decimal"
              value={draft.shareCapitalKeur}
              disabled={disabled}
              data-eqshl-field="share_capital_keur"
              onChange={(e) => updateDraft({ shareCapitalKeur: e.target.value })}
            />
          </label>
          <label className="rcm-field">
            Share Premium (kEUR)
            <input
              type="text"
              inputMode="decimal"
              value={draft.sharePremiumKeur}
              disabled={disabled}
              data-eqshl-field="share_premium_keur"
              onChange={(e) => updateDraft({ sharePremiumKeur: e.target.value })}
            />
          </label>
          <label className="rcm-field">
            Other Committed Equity before SHL (kEUR)
            <input
              type="text"
              inputMode="decimal"
              value={draft.otherEquityBeforeShlKeur}
              disabled={disabled}
              data-eqshl-field="other_equity_before_shl_keur"
              onChange={(e) => updateDraft({ otherEquityBeforeShlKeur: e.target.value })}
            />
          </label>
          <label className="rcm-field">
            Sponsor construction funding timing
            <select
              value={draft.sponsorFundingTimingPolicy}
              disabled={disabled}
              data-eqshl-field="sponsor_funding_timing_policy"
              onChange={(e) =>
                updateDraft({ sponsorFundingTimingPolicy: e.target.value as SponsorFundingTimingPolicy })
              }
            >
              <option value="PRO_RATA_CONSTRUCTION">Pro-rata during construction</option>
              <option value="ALL_AT_FC">All at Financial Close (upfront)</option>
            </select>
          </label>
        </div>

        {projData.capabilities?.solar_wind_zero_senior_note && (
          <p className="rx-note" style={{ marginTop: "0.4rem" }}>
            {projData.capabilities.solar_wind_zero_senior_note}
          </p>
        )}

        {draft.sponsorFundingMode === "EQUITY_ONLY" && shlDiscardSummary(projData) && (
          <label className="rx-note" style={{ display: "block", marginTop: "0.4rem" }} data-eqshl-discard-confirm="true">
            <input type="checkbox" checked={confirmDiscard} disabled={disabled}
                   onChange={(e) => setConfirmDiscard(e.target.checked)} data-eqshl-field="confirm_discard_shl_terms" />{" "}
            Saving equity only removes these saved shareholder-loan terms; they cannot be restored automatically:{" "}
            {(shlDiscardSummary(projData) ?? []).join("; ")}. Note them before you save if you may switch back.
          </label>
        )}

        {draft.sponsorFundingMode === "SHARE_CAPITAL_THEN_SHL" && projData.config?.sponsor_funding_mode === "EQUITY_ONLY" && (
          <p className="rx-note" style={{ marginTop: "0.4rem" }} data-eqshl-shl-terms-not-saved="true">
            No shareholder-loan terms are saved for this scope (equity only was saved). Enter and check every SHL term below;
            nothing is restored from earlier settings and the coupon has no default.
          </p>
        )}

        {draft.sponsorFundingMode === "SHARE_CAPITAL_THEN_SHL" && (
          <div className="rcm-grid3" style={{ marginTop: "0.65rem" }} data-eqshl-shl-fields="true">
            <label className="rcm-field">
              SHL Annual Coupon (%)
              <input
                type="text"
                inputMode="decimal"
                value={draft.annualCouponPct}
                disabled={disabled}
                data-eqshl-field="annual_coupon_pct"
                onChange={(e) => updateDraft({ annualCouponPct: e.target.value })}
              />
            </label>
            <label className="rcm-field">
              Day-Count Basis
              <select
                value={draft.dayCountConvention}
                disabled={disabled}
                data-eqshl-field="day_count_convention"
                onChange={(e) => updateDraft({ dayCountConvention: e.target.value as ShlDayCountConvention })}
              >
                <option value="PERIOD_AXIS_ACTUAL_YEAR">Model Period Axis (Actual / Actual Year)</option>
                <option value="ACT_365_FIXED">ACT/365 Fixed</option>
                <option value="ACT_360">ACT/360</option>
              </select>
            </label>
            <label className="rcm-field">
              Repayment Method
              <select
                value={draft.repaymentMethod}
                disabled={disabled}
                data-eqshl-field="repayment_method"
                onChange={(e) => updateDraft({ repaymentMethod: e.target.value as ShlRepaymentMethod })}
              >
                <option value="CASH_SWEEP">Cash Sweep (after senior debt &amp; reserves)</option>
                <option value="BULLET">Bullet at SHL Maturity</option>
              </select>
            </label>
            <label className="rcm-field">
              Construction PIK
              <select
                value={draft.constructionPikEnabled ? "ON" : "OFF"}
                disabled={disabled}
                data-eqshl-field="construction_pik_enabled"
                onChange={(e) => updateDraft({ constructionPikEnabled: e.target.value === "ON" })}
              >
                <option value="OFF">Off — COD-only accrual (no construction PIK)</option>
                <option value="ON">On — Capitalize construction SHL interest (PIK)</option>
              </select>
            </label>
            <label className="rcm-field">
              Construction PIK Method
              <select
                value={draft.constructionInterestMethod}
                disabled={disabled || !draft.constructionPikEnabled}
                data-eqshl-field="construction_interest_method"
                onChange={(e) =>
                  updateDraft({ constructionInterestMethod: e.target.value as ShlConstructionInterestMethod })
                }
              >
                <option value="SIMPLE">Simple construction accrual</option>
                <option value="COMPOUND_PERIODIC">Periodic compounding</option>
              </select>
            </label>
            <label className="rcm-field">
              Repayment Schedule Timing
              <select
                value={draft.timingBasis}
                disabled={disabled}
                data-eqshl-field="timing_basis"
                onChange={(e) => updateDraft({ timingBasis: e.target.value as ShlTimingBasis })}
              >
                <option value="COD_RELATIVE">COD-relative (automatic operating grid)</option>
                <option value="ABSOLUTE_INDEX">Explicit operating period dates</option>
              </select>
            </label>
            {draft.timingBasis === "ABSOLUTE_INDEX" && (
              <>
                <label className="rcm-field">
                  Principal Eligibility Start Period
                  <select
                    value={draft.principalEligibilityStartPeriod}
                    disabled={disabled}
                    data-eqshl-field="principal_eligibility_start_period"
                    onChange={(e) => updateDraft({ principalEligibilityStartPeriod: e.target.value })}
                  >
                    <option value="">Select operating period…</option>
                    {opPeriods.map((p) => (
                      <option key={p.period_index} value={String(p.period_index)}>
                        {p.label}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="rcm-field">
                  SHL Maturity Period
                  <select
                    value={draft.maturityPeriodIndex}
                    disabled={disabled}
                    data-eqshl-field="maturity_period_index"
                    onChange={(e) => updateDraft({ maturityPeriodIndex: e.target.value })}
                  >
                    <option value="">Select operating period…</option>
                    {opPeriods.map((p) => (
                      <option key={p.period_index} value={String(p.period_index)}>
                        {p.label}
                      </option>
                    ))}
                  </select>
                </label>
              </>
            )}
            <div className="rcm-metric" style={{ display: "flex", flexDirection: "column", justifyContent: "center" }}>
              <span style={{ fontSize: "10px", textTransform: "uppercase", fontWeight: 700, color: "var(--muted, #5d6470)" }}>Priority</span>
              <strong style={{ margin: "2px 0 0", fontWeight: 600 }}>Subordinated after senior debt &amp; reserves</strong>
            </div>
          </div>
        )}

        {draft.sponsorFundingMode === "SHARE_CAPITAL_THEN_SHL" && (
          <p className="rx-note" style={{ marginTop: "0.4rem" }}>
            Construction cash-pay SHL interest is not supported; disabling Construction PIK means SHL interest accrues from COD only. Senior debt priority and reserve requirements are always preserved.
          </p>
        )}

        <div className="rcm-actions-row">
          <button
            type="button"
            className="rx-button"
            disabled={protectedRef || saving || locked || parseError || !dirty}
            data-eqshl-save="true"
            onClick={() => void submitAction("save")}
          >
            {saving ? "Saving…" : "Save terms"}
          </button>
          <button
            type="button"
            className="rx-button rx-button-secondary"
            disabled={protectedRef || saving || locked || !dirty}
            data-eqshl-discard="true"
            onClick={() => {
              userTouchedRef.current = false;
              draftRef.current = baselineDraft;
              register("sheet-debt-equity-shl", 0);
              setDraft(baselineDraft);
              setStatus(null);
            }}
          >
            Discard edits
          </button>
          {Boolean(projData.raw_json || parseError) && (
            <button
              type="button"
              className="rx-button rx-button-secondary"
              disabled={protectedRef || saving || locked}
              data-eqshl-clear="true"
              onClick={() => void submitAction("clear")}
            >
              Reset to default
            </button>
          )}
          {Boolean(scope && !scope.is_base_case && scope.overridden_in_scenario) && (
            <button
              type="button"
              className="rx-button rx-button-secondary"
              disabled={protectedRef || saving || locked}
              data-eqshl-inherit="true"
              onClick={() => void submitAction("inherit")}
            >
              Inherit from Base
            </button>
          )}
        </div>
        <StatusNote status={status} />
      </fieldset>
    </div>
  );
}
