import { useFramed } from "../frame/layout";
import { WhoPays } from "../frame/WhoPays";
import type { OwnersRead, OwnersView } from "../frame/FundingSources";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { reportAmount } from "../reportFormatting";
import { useReportPrecision } from "../ReportPrecision";
import { friendlyMessage } from "../productLanguage";
import { useOptionalChanges } from "../editing/ChangesProvider";
import { useReportDirty } from "../workflow/workflowShared";
import {
  fetchEquityShl,
  type EquityShlGetPayload,
  type ShlConstructionInterestMethod,
  type ShlDayCountConvention,
  type ShlRepaymentMethod,
  type ShlTimingAuthority,
  type ShlTimingBasis,
  type SponsorFundingMode,
  type SponsorFundingTimingPolicy,
} from "./equityShlApi";
import {
  draftFromEdits, draftFromProjection, EQUITY_FIELDS, EQUITY_SECTION, equityStageInputs, fieldApplies, fieldError, shlDiscardSummary,
  stagedDocument, type EquityAction, type EquityShlDraft, type StagedDocument,
} from "./equityShlDoc";

const SCOPE_LABELS: Record<string, string> = {
  CONFIGURED_BASE: "Configured · Base Case",
  CONFIGURED_SCENARIO: "Configured · Scenario Override",
  INHERITED_FROM_BASE: "Inherited from Base Case",
  LEGACY_DEFAULT: "Model Default",
};

export { draftFromProjection, shlDiscardSummary, buildConfigDoc } from "./equityShlDoc";

export function EquityShlEditor({
  project,
  reloadKey,
  historical,
  onDirtyChange,
  discardNonce = 0,
  onApplicable,
  onShlTimingAuthority,
  onFundingMode,
  onOwners,
}: {
  project: string;
  reloadKey: number;
  historical: boolean;
  /** Kept for callers; B1 never saves here (the one Save changes does), so nothing is reported as saved by this editor. */
  onSaved?: () => void;
  onDirtyChange?: (dirty: boolean) => void;
  discardNonce?: number;
  /** Whether editable Equity & SHL terms apply to this project (null while unknown). */
  onApplicable?: (applicable: boolean | null) => void;
  /** F-13/F-17: the saved document the Run's SHL timing basis comes from (null while unknown). */
  onShlTimingAuthority?: (authority: ShlTimingAuthority | null) => void;
  /** Working sponsor choice only, never a funded amount. Null while its scope cannot be verified. */
  onFundingMode?: (mode: SponsorFundingMode | null) => void;
  /** New workspace: the terms as entered now, for the table of sources. Null while unknown. */
  onOwners?: (view: OwnersView | null, read: OwnersRead) => void;
}) {
  const framed = useFramed();
  const { precision } = useReportPrecision();
  const money = (v: number | null | undefined) => (v == null ? "—" : reportAmount(v, precision));
  const store = useOptionalChanges();
  const [payload, setPayload] = useState<EquityShlGetPayload | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const abortRef = useRef<AbortController | null>(null);
  const loadSeqRef = useRef(0);

  const projData = payload?.equity_shl ?? null;
  const baselineDraft = useMemo(() => draftFromProjection(projData), [projData]);
  const discard = useMemo(() => shlDiscardSummary(projData), [projData]);
  // B1: the store is the ONE draft authority. The form shows the saved terms overlaid with the staged edits of this section.
  const mine = useMemo(() => store?.edits.filter((e) => e.section === EQUITY_SECTION) ?? [], [store?.edits]);
  const stagedDoc = useMemo<StagedDocument | null>(() => {
    const raw = store?.state.documents.equity_shl;
    try { return raw ? JSON.parse(raw) as StagedDocument : null; } catch { return null; }
  }, [store?.state.documents.equity_shl]);
  // Staged edits are read against the baseline they were authored on (never re-applied to a different saved document).
  const authoredOn = stagedDoc?.baseline ?? baselineDraft;
  const { draft, confirmed, action } = useMemo(() => draftFromEdits(authoredOn, mine), [authoredOn, mine]);
  const dirty = mine.length > 0;
  const baseToken = payload?.save.base_token ?? "";
  const sourceToken = store?.state.documentSources.equity_shl?.baseToken;
  const movedUnderneath = dirty && (!!stagedDoc && JSON.stringify(stagedDoc.baseline) !== JSON.stringify(baselineDraft)
    || (sourceToken !== undefined && sourceToken !== baseToken));

  useReportDirty("sheet-debt-equity-shl", !historical ? mine.length : 0);
  useEffect(() => { onApplicable?.(projData ? Boolean(projData.applicable) : null); }, [projData, onApplicable]);
  useEffect(() => {
    // F-17: a not-applicable project type (e.g. Storage) also carries the server's statement that its Run has no SHL.
    onShlTimingAuthority?.(projData?.shl_timing_authority ?? null);
  }, [projData, onShlTimingAuthority]);
  useEffect(() => { onDirtyChange?.(!historical && dirty); }, [dirty, historical, onDirtyChange]);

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

  useEffect(() => { loadSeqRef.current += 1; setPayload(null); setLoadError(null); }, [project]);
  useEffect(() => {
    if (historical) return;
    void loadData();
    return () => { abortRef.current?.abort(); };
  }, [loadData, reloadKey, historical]);

  const identity = store?.identity ?? null;
  const sameVersion = !!payload && !!identity && identity.projectId === project && payload.save.content_hash === identity.contentHash;
  const visibleMode = !historical && !loading && sameVersion && projData?.applicable && !projData.parse_error
    && !movedUnderneath && !mine.some(e => e.conflict) && action === "save" ? draft.sponsorFundingMode : null;
  useEffect(() => {
    onFundingMode?.(visibleMode);
  }, [onFundingMode, visibleMode]);
  const lastRunTerms = projData?.last_run;
  const ownersRead: OwnersRead = loading ? "LOADING" : loadError || !projData ? "FAILED" : !projData.applicable ? "NOT_APPLICABLE" : projData.parse_error ? "INVALID" : "READY";
  useEffect(() => {
    if (historical) return;                              // looking at a past run changes nothing about the last run and the saved terms
    onOwners?.(projData?.applicable && !projData.parse_error ? { draft, lastRun: lastRunTerms,
      canBeAlone: projData.capabilities?.solar_wind_zero_senior_supported === true } : null, ownersRead);
  }, [onOwners, draft, historical, projData, lastRunTerms, ownersRead]);
  /** Re-stage the whole section for this draft, bound to the identity and server token it was authored against. */
  const restage = useCallback((next: EquityShlDraft, ctx: { confirmed: boolean; action: EquityAction }) => {
    if (!store || !identity || !payload) return;
    const inputs = equityStageInputs(authoredOn, next, { discard: stagedDoc?.discard ?? discard, confirmed: ctx.confirmed, action: ctx.action });
    store.replaceSection(EQUITY_SECTION, inputs);
    store.setDocument(EQUITY_SECTION, inputs.length ? stagedDocument(authoredOn, stagedDoc?.discard ?? discard) : null,
      inputs.length ? { projectId: identity.projectId, activeScenario: identity.activeScenario, contentHash: identity.contentHash,
        baseToken: sourceToken ?? baseToken } : undefined);
  }, [store, identity, payload, authoredOn, stagedDoc, discard, sourceToken, baseToken]);

  // A reload of the SAME saved document under a newer workbook version (another section was saved) re-binds the staged terms to it;
  // a different saved document is never re-bound: the staged edits stay flagged until the user undoes or re-enters them.
  useEffect(() => {
    if (!store || !identity || !payload || !dirty || movedUnderneath || !sameVersion) return;
    const src = store.state.documentSources.equity_shl;
    if (src && src.contentHash === identity.contentHash && src.activeScenario === identity.activeScenario) return;
    restage(draft, { confirmed, action });
  }, [payload, identity?.contentHash]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { if (discardNonce !== 0) store?.revertSection(EQUITY_SECTION); }, [discardNonce]); // eslint-disable-line react-hooks/exhaustive-deps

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
  const scopeChanged = mine.some((e) => e.conflict?.code === "SCOPE_CHANGED");
  const disabled = protectedRef || parseError || !store || !sameVersion || scopeChanged || action !== "save";
  const lastRun = projData.last_run;
  const cal = projData.calendar;
  const opPeriods = cal?.operating_periods ?? [];
  const scope = projData.scope;
  const authBadge = SCOPE_LABELS[projData.authority_state ?? "LEGACY_DEFAULT"] ?? "Model Default";
  const errorOf = (key: keyof EquityShlDraft) => {
    const meta = EQUITY_FIELDS.find((m) => m.key === key);
    return meta && fieldApplies(meta, draft) && (dirty || draft.sponsorFundingMode !== baselineDraft.sponsorFundingMode) ? fieldError(meta, draft) : null;
  };

  const updateDraft = (patch: Partial<EquityShlDraft>) => {
    if (disabled) return;
    const next: EquityShlDraft = { ...draft, ...patch };
    if (patch.timingBasis === "ABSOLUTE_INDEX") {
      if (!next.principalEligibilityStartPeriod && opPeriods.length > 0) {
        next.principalEligibilityStartPeriod = String(cal?.default_cod_relative_start_index ?? opPeriods[0].period_index);
      }
      if (!next.maturityPeriodIndex && opPeriods.length > 0) {
        next.maturityPeriodIndex = String(cal?.default_cod_relative_maturity_index ?? opPeriods[opPeriods.length - 1].period_index);
      }
    }
    restage(next, { confirmed: next.sponsorFundingMode === "EQUITY_ONLY" ? confirmed : false, action: "save" });
  };
  const stageAction = (next: EquityAction) => {
    if (protectedRef || !store || !sameVersion) return;
    restage(authoredOn, { confirmed: false, action: next });
  };

  if (framed) {
    const problems = EQUITY_FIELDS.map((m) => errorOf(m.key)).filter((x): x is string => !!x);
    const scenario = scope && !scope.is_base_case;
    return <div data-equity-shl-panel="ready" data-equity-shl-state={projData.authority_state}>
      {scenario && <p>Terms of scenario <strong>{scope.label}</strong>{scope.overridden_in_scenario ? "" : ", the same as base until you change them"}.</p>}
      {!sameVersion && !protectedRef && <p className="wsf-alert" role="status" data-eqshl-version="true">The project was saved in the meantime. Reload the page before you change these terms.</p>}
      {movedUnderneath && <p className="wsf-alert" role="alert" data-eqshl-moved="true">These terms were changed elsewhere after you typed yours. Undo your changes and enter them again.</p>}
      {action !== "save" && <p className="wsf-alert" role="status" data-eqshl-action-staged={action}>{action === "clear" ? "The template's terms will be used after you save." : "The base terms will be used after you save."}</p>}
      {parseError && <p className="wsf-alert" role="alert">The stored terms cannot be read. Use the template's terms, save, and enter them again.</p>}
      {projData.run_note && !dirty && <p className="wsf-alert" role="alert" data-eqshl-run-note="true">{projData.run_note}</p>}
      <div data-equity-shl-editor="true">
        <WhoPays draft={draft} saved={authoredOn} disabled={disabled} update={updateDraft} periods={opPeriods}
          canBeAlone={projData.capabilities?.solar_wind_zero_senior_supported === true} />
        {problems.length > 0 && <ul className="wsf-problems" role="alert" data-eqshl-problems="true">{problems.map((p) => <li key={p}>{p}</li>)}</ul>}
        <div className="wsf-actions">
          {dirty && <button type="button" className="fm-btn" data-eqshl-discard="true" onClick={() => store?.revertSection(EQUITY_SECTION)}>Undo these changes</button>}
          {Boolean(projData.raw_json || parseError) && <button type="button" className="fm-btn" disabled={protectedRef || !store || !sameVersion || action === "clear"} data-eqshl-clear="true" onClick={() => stageAction("clear")}>Use the template&apos;s terms</button>}
          {Boolean(scenario && scope.overridden_in_scenario) && <button type="button" className="fm-btn" disabled={protectedRef || !store || !sameVersion || action === "inherit"} data-eqshl-inherit="true" onClick={() => stageAction("inherit")}>Same as base</button>}
        </div>
      </div>
    </div>;
  }

  return (
    <div className="ux-eq-shl-top" data-equity-shl-panel="ready" data-equity-shl-state={projData.authority_state}>
      <p className="fin-authority">
        <span data-eqshl-scope-badge="true">{scope?.label || "Base"} · {authBadge}</span>
      </p>

      {!sameVersion && !protectedRef && (
        <p className="rx-status rx-status-conflict" role="status" data-eqshl-version="true">
          These terms were read from a different saved version of the project. Reload the page before editing them.
        </p>
      )}
      {movedUnderneath && (
        <p className="rx-status rx-status-conflict" role="alert" data-eqshl-moved="true">
          The saved Equity &amp; SHL terms changed after you staged edits. Your staged terms are kept but cannot be saved over the new ones:
          undo them (below or in the review) and re-enter them.
        </p>
      )}
      {action !== "save" && (
        <p className="rx-status rx-status-conflict" role="status" data-eqshl-action-staged={action}>
          {action === "clear" ? "Reset to model defaults" : "Inherit from Base Case"} is staged. Save changes to apply it, or undo it.
        </p>
      )}
      {parseError && (
        <p className="rx-status rx-status-conflict" role="alert">
          Stored Equity &amp; SHL configuration could not be validated ({projData.parse_error}). Use Reset to default before saving new values.
        </p>
      )}

      {projData.run_note && !dirty && <p className="rx-status rx-status-conflict" role="alert" data-eqshl-run-note="true">{projData.run_note}</p>}

      <fieldset className="rcm-fieldset fin-sponsor-editor" data-equity-shl-editor="true" disabled={disabled}>
        <legend>Sponsor terms</legend>
        <div className="rcm-grid3">
          <label className="rcm-field fin-sponsor-choice">
            Sponsor funding method
            <select
              value={draft.sponsorFundingMode}
              disabled={disabled}
              data-eqshl-field="sponsor_funding_mode"
              onChange={(e) => updateDraft({ sponsorFundingMode: e.target.value as SponsorFundingMode })}
            >
              <option value="SHARE_CAPITAL_THEN_SHL">Equity + shareholder loan for the remainder</option>
              <option value="EQUITY_ONLY">Sponsor equity only (no shareholder loan)</option>
            </select>
          </label>
          <p className="rx-note fin-sponsor-choice" data-sponsor-residual-policy={draft.sponsorFundingMode}>
            {draft.sponsorFundingMode === "EQUITY_ONLY" && draft.nobodyPays
              ? "Nobody is chosen to fund the remainder: a Run is refused while an amount is missing."
              : draft.sponsorFundingMode === "EQUITY_ONLY"
              ? "The model calculates the remaining sponsor funding as equity. No shareholder loan is drawn; Senior debt is unchanged."
              : "The model allocates the remaining sponsor funding to a shareholder loan after the equity below. That loan is not legal equity or an entered commitment."}
          </p>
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
            Other committed equity (kEUR)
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

        {projData.capabilities?.solar_wind_zero_senior_note && draft.sponsorFundingMode === "EQUITY_ONLY" && (
          <p className="rx-note">Changing the sponsor choice does not make the project debt-free.</p>
        )}

        {draft.sponsorFundingMode === "EQUITY_ONLY" && discard && !draft.keepShlTerms && (
          <label className="rx-note" style={{ display: "block", marginTop: "0.4rem" }} data-eqshl-discard-confirm="true">
            <input type="checkbox" checked={confirmed} disabled={disabled}
                   onChange={(e) => restage(draft, { confirmed: e.target.checked, action: "save" })} data-eqshl-field="confirm_discard_shl_terms" />{" "}
            Saving equity only removes these saved shareholder-loan terms; they cannot be restored automatically:{" "}
            {discard.join("; ")}. Note them before you save if you may switch back. Save changes stays blocked until this is ticked.
          </label>
        )}

        {draft.sponsorFundingMode === "SHARE_CAPITAL_THEN_SHL" && projData.config?.sponsor_funding_mode === "EQUITY_ONLY" && !projData.config.kept_shl && (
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
              Repayment Method
              <select
                value={draft.repaymentMethod}
                disabled={disabled}
                data-eqshl-field="repayment_method"
                onChange={(e) => updateDraft({ repaymentMethod: e.target.value as ShlRepaymentMethod })}
              >
                <option value="CASH_SWEEP">Cash sweep after Senior and reserves</option>
                <option value="BULLET">Bullet at SHL Maturity</option>
              </select>
            </label>
          </div>
        )}

        {draft.sponsorFundingMode === "SHARE_CAPITAL_THEN_SHL" && (
          <details className="rcm-advanced fin-shl-detail" data-fin-target="shl-detail">
            <summary>SHL dates, day count &amp; construction interest <small>
              · {draft.timingBasis === "COD_RELATIVE" ? "COD-relative" : "saved period dates"}
              {" · "}{draft.constructionPikEnabled ? "construction interest capitalized" : "construction interest off"}
            </small></summary>
            <div className="rcm-grid3">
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
            </div>
            <p className="rx-note">Cash-pay interest during construction is not supported. With capitalization off,
              accrual starts from COD. The shareholder loan ranks after Senior debt and reserves.</p>
          </details>
        )}

        {(() => {
          const problems = (EQUITY_FIELDS.map((m) => m.key)).map((k) => errorOf(k)).filter((x): x is string => !!x);
          return problems.length ? <ul className="rx-status rx-status-error" role="alert" data-eqshl-problems="true">{problems.map((p) => <li key={p}>{p}</li>)}</ul> : null;
        })()}
        <div className="rcm-actions-row">
          <button
            type="button"
            className="rx-button rx-button-secondary"
            disabled={!dirty || !store}
            data-eqshl-discard="true"
            onClick={() => store?.revertSection(EQUITY_SECTION)}
          >
            Undo equity &amp; SHL changes
          </button>
          {Boolean(projData.raw_json || parseError) && (
            <button
              type="button"
              className="rx-button rx-button-secondary"
              disabled={protectedRef || !store || !sameVersion || action === "clear"}
              data-eqshl-clear="true"
              onClick={() => stageAction("clear")}
            >
              Reset to default…
            </button>
          )}
          {Boolean(scope && !scope.is_base_case && scope.overridden_in_scenario) && (
            <button
              type="button"
              className="rx-button rx-button-secondary"
              disabled={protectedRef || !store || !sameVersion || action === "inherit"}
              data-eqshl-inherit="true"
              onClick={() => stageAction("inherit")}
            >
              Inherit from Base
            </button>
          )}
        </div>
      </fieldset>
      {lastRun?.available && (
        <details style={{ marginBottom: "0.75rem" }} data-eqshl-lastrun-details="true">
          <summary className="rcm-h5">Committed sponsor detail <small>· Last Run, read-only</small></summary>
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
        </details>
      )}
    </div>
  );
}
