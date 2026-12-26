import { sendSave } from "../frame/oneSave";
import { Say } from "../frame/SayText";
import { useFramed } from "../frame/layout";
import type { StepResult } from "../frame/saveInOrder";
import { rememberOwnSave, useSeparateWriter, WRITER_ORDER } from "../frame/writers";
import { useReportPrecision } from "../ReportPrecision";
import { reportAmount, reportEvidence } from "../reportFormatting";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import "../../styles/rcm-financing.css";
import { fetchSheetFields } from "../api";
import type { SheetFieldsPayload } from "../types";
import { useOptionalChanges } from "../editing/ChangesProvider";
import { editId } from "../editing/pendingEdits";
import { StatusNote, useDirtyTotal, useRegisterDiscard, useReportDirty, useReportPending, useSingleFlight, useUnresolvedLock, type StatusMessage } from "../workflow/workflowShared";
import { EquityShlEditor } from "./EquityShlEditor";
import type { ShlTimingAuthority } from "./equityShlApi";
import { draftFromTerms, friendlyAgreementError, identityProblems, isSame, resolveNextVersion, serializeAgreement, type AgreementDraft } from "./serializeAgreement";
import {
  buildNextPolicyDoc,
  draftFromPolicy,
  EMPTY_POLICY_DRAFT,
  parseFinV23Policy,
  samePolicyDraft,
  type ShlPolicyDraft,
  type ShlTimingBasis,
} from "./shlPolicy";
import type { InvestorPayload, SponsorMetric } from "./types";

type Read = { ok: true; data: InvestorPayload } | { ok: false; code: string; message?: string };

const EMPTY_DRAFT: AgreementDraft = { agreementId: "", investors: [], contributions: [] };

async function fetchInvestors(project: string, historyId: string | null = null, signal?: AbortSignal): Promise<Read> {
  try {
    const query = new URLSearchParams({ project });
    if (historyId) query.set("history_id", historyId);
    const response = await fetch(`/v2/model-react/investors/agreement?${query.toString()}`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
      signal,
    });
    const body = await response.json().catch(() => null) as (InvestorPayload | { code?: string; message?: string }) | null;
    if (response.ok && body && (body as { ok?: boolean }).ok) return { ok: true, data: body as InvestorPayload };
    const failed = (body ?? {}) as { code?: string; message?: string };
    return { ok: false, code: failed.code || `HTTP_${response.status}`, message: failed.message };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      return { ok: false, code: "ABORTED" };
    }
    return { ok: false, code: "SERVER_UNREACHABLE", message: "The FINCO Model server is unreachable." };
  }
}

const pct = (v: number | null, digits = 2) => (v === null ? null : `${(v * 100).toFixed(digits)}%`);

function Metric({ m }: { m: SponsorMetric }) {
  const { precision } = useReportPrecision();
  return <div data-sponsor-metric={m.label}><dt>{m.label}</dt><dd>{reportEvidence(m.value, m.display, m.label, precision)}{m.value === null && m.reason && <span className="rcm-reason">{m.reason}</span>}</dd></div>;
}

/** Investor & sponsor agreement: typed common-equity holders and actual paid-in capital, saved through the canonical F4 route
 *  (session CSRF, composite-hash CAS, agreement-version CAS); Run-bound evidence and historical Runs are read-only. */
export function InvestorsPanel({ project, reloadKey, termsReloadKey = reloadKey, onSaved, onFundingMode, onOwners }: {
  project: string; reloadKey: number; onSaved: () => void;
  /** A local terms read must not refresh (and possibly overwrite) the separate agreement draft. */
  termsReloadKey?: number;
  onFundingMode?: (mode: import("./equityShlApi").SponsorFundingMode | null) => void;
  onOwners?: (view: import("../frame/FundingSources").OwnersView | null, read: import("../frame/FundingSources").OwnersRead) => void;
}) {
  const { precision } = useReportPrecision();
  const money = (value: number | null) => reportAmount(value, precision);
  const [read, setRead] = useState<Read | null>(null);
  const [selectedHistoryId, setSelectedHistoryId] = useState<string | null>(null);
  const [pendingHistoryTarget, setPendingHistoryTarget] = useState<string | null | undefined>(undefined);
  const [loadingSelection, setLoadingSelection] = useState(false);
  const [workingBaseline, setWorkingBaseline] = useState<AgreementDraft>(EMPTY_DRAFT);
  const [draft, setDraft] = useState<AgreementDraft>(EMPTY_DRAFT);
  const [status, setStatus] = useState<StatusMessage | null>(null);
  const [inFlight, setInFlight] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  /** The co-investor section stays open once opened (by the user, a draft or a status): finishing its own Save never hides the result. */
  const [coInvestorsOpen, setCoInvestorsOpen] = useState(false);
  const [locked, setLocked] = useUnresolvedLock("sheet-debt-investors");
  const [shlLocked, setShlLocked] = useUnresolvedLock("sheet-debt-shl-policy");
  const { getLiveState, isUnresolved } = useDirtyTotal();
  const [shlDirty, setShlDirty] = useState(false);
  const shlDirtyRef = useRef(false);
  const onShlDirtyChange = useCallback((d: boolean) => {
    shlDirtyRef.current = d;
    setShlDirty(d);
  }, []);
  const [eqShlApplicable, setEqShlApplicable] = useState<boolean | null>(null);
  const [shlTimingAuthority, setShlTimingAuthority] = useState<ShlTimingAuthority | null>(null);
  const [eqShlDirty, setEqShlDirty] = useState(false);
  const eqShlDirtyRef = useRef(false);
  const onEqShlDirtyChange = useCallback((d: boolean) => {
    eqShlDirtyRef.current = d;
    setEqShlDirty(d);
  }, []);
  const [shlInFlight, setShlInFlight] = useState(false);
  const [shlDiscardNonce, setShlDiscardNonce] = useState(0);
  const [eqShlDiscardNonce, setEqShlDiscardNonce] = useState(0);
  const [shlPolicy, setShlPolicy] = useState<{
    state: "loading" | "ready" | "unavailable";
    raw: string;
    /** B1: the exact stored field text (the staged edit's baseline; the store compares baselines with this text). */
    stored?: string;
    save: SheetFieldsPayload["save"] | null;
    protectedRef: boolean;
  }>({ state: "loading", raw: "", save: null, protectedRef: true });
  const framed = useFramed();
  const singleFlight = useSingleFlight();
  const shown = useRef("");
  const requestSeq = useRef(0);
  const activeTarget = useRef<{ project: string; historyId: string | null }>({ project, historyId: null });
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    abortRef.current?.abort();
    requestSeq.current += 1;
    activeTarget.current = { project, historyId: null };
    shown.current = "";
    setSelectedHistoryId(null);
    setPendingHistoryTarget(undefined);
    setConfirmRemove(false);
    setWorkingBaseline(EMPTY_DRAFT);
    setDraft(EMPTY_DRAFT);
    setStatus(null);
    setRead(null);
    setShlPolicy({ state: "loading", raw: "", save: null, protectedRef: true });
  }, [project]);

  const load = useCallback(async (historyId: string | null = selectedHistoryId): Promise<Read> => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const seq = ++requestSeq.current;
    activeTarget.current = { project, historyId };
    setLoadingSelection(true);
    try {
      const result = await fetchInvestors(project, historyId, controller.signal);
      if (seq !== requestSeq.current || activeTarget.current.project !== project || activeTarget.current.historyId !== historyId) {
        return { ok: false, code: "STALE_RESPONSE" };
      }
      if (!result.ok && result.code === "ABORTED") {
        return result;
      }
      setRead(result);
      return result;
    } finally {
      if (seq === requestSeq.current) {
        setLoadingSelection(false);
      }
    }
  }, [project, selectedHistoryId]);

  useEffect(() => {
    void load(selectedHistoryId);
    return () => {
      abortRef.current?.abort();
    };
  }, [load, reloadKey, selectedHistoryId]);

  useEffect(() => {
    if (selectedHistoryId !== null) return;
    let live = true;
    setShlPolicy((prev) => (prev.state === "ready" ? prev : { state: "loading", raw: "", save: null, protectedRef: true }));
    void fetchSheetFields(project, "project_setup").then((res) => {
      if (!live) return;
      if (res.ok !== true) { setShlPolicy({ state: "unavailable", raw: "", save: null, protectedRef: true }); return; }
      const field = res.fields.find((f) => f.field_id === "debt.valuation.configuration");
      setShlPolicy({
        state: "ready",
        raw: String(field?.value ?? "").trim(),
        stored: String(field?.value ?? ""),
        save: res.save,
        protectedRef: Boolean(res.project.protected_reference),
      });
    }).catch(() => {
      if (live) setShlPolicy({ state: "unavailable", raw: "", save: null, protectedRef: true });
    });
    return () => { live = false; };
  }, [project, termsReloadKey, selectedHistoryId]);

  const data = read && read.ok ? read.data : null;
  const isHistorical = Boolean(data && (data.selected_history_id || data.state === "HISTORICAL"));

  const dirtyNow = useRef(false), draftNow = useRef(draft), unseen = useRef(false);
  dirtyNow.current = !isSame(draft, workingBaseline); draftNow.current = draft;
  // Only non-historical working responses establish the editable baseline; inspecting history never clobbers a dirty draft.
  useEffect(() => {
    if (!data || data.selected_history_id || data.state === "HISTORICAL") return;
    const nextBaseline = draftFromTerms(data.terms ?? null);
    setWorkingBaseline(nextBaseline);
    const key = JSON.stringify(nextBaseline);
    if (shown.current !== key) {
      const first = shown.current === "";
      shown.current = key;
      // New workspace: typed terms stay. Terms saved by someone else are named before a Save replaces them.
      if (framed && !first && dirtyNow.current && !isSame(draftNow.current, nextBaseline)) { unseen.current = true; return; }
      setDraft(nextBaseline);
    }
  }, [data]);

  const dirty = !isSame(draft, workingBaseline);
  useEffect(() => { if (dirty || status) setCoInvestorsOpen(true); }, [dirty, status]);
  useReportDirty("sheet-debt-investors", dirty ? 1 : 0);
  useReportPending("sheet-debt-investors", inFlight || locked);

  const edit = (next: AgreementDraft) => {
    if (isHistorical || loadingSelection) return;
    setDraft(next);
    setStatus(null);
  };
  const ownershipTotal = draft.investors.reduce((sum, r) => sum + (r.ownershipPct.trim() === "" ? 0 : Number(r.ownershipPct) || 0), 0);

  const requestHistorySelection = (targetHistoryId: string | null) => {
    const live = getLiveState();
    if (
      inFlight || shlInFlight || locked || shlLocked
      || isUnresolved("sheet-debt-investors")
      || isUnresolved("sheet-debt-shl-policy")
      || isUnresolved("sheet-debt-equity-shl")
      || live.pendingKeys.includes("sheet-debt-shl-policy")
      || live.pendingKeys.includes("sheet-debt-equity-shl")
    ) return;
    setConfirmRemove(false);
    const hasShlDirty = shlDirty || shlDirtyRef.current || (live.breakdown["sheet-debt-shl-policy"] ?? 0) > 0;
    const hasEqShlDirty = eqShlDirty || eqShlDirtyRef.current || (live.breakdown["sheet-debt-equity-shl"] ?? 0) > 0;
    if (targetHistoryId !== null && !isHistorical && (dirty || hasShlDirty || hasEqShlDirty)) {
      setPendingHistoryTarget(targetHistoryId);
      return;
    }
    setPendingHistoryTarget(undefined);
    setStatus(null);
    setSelectedHistoryId(targetHistoryId);
  };

  const submitted = useRef<{ agreementId: string; version: number } | null>(null);
  const submit = useCallback(async (action: "save" | "remove"): Promise<StepResult> => {
    if (!data || isHistorical || !data.save || loadingSelection) return { kind: "refused", message: "The co-investor terms cannot be saved while a past Run is shown." };
    const saveMeta = {
      agreementId: data.save.saved_agreement_id,
      nextVersion: data.save.next_version,
      ledgerNextVersions: data.save.ledger_next_versions,
    };
    const saveUrl = data.save.url;
    const csrfToken = data.save.csrf_token;
    const otherTerms = `Someone else saved other co-investor terms${data.terms ? ` (${data.terms.agreement_id}, version ${data.terms.version})` : ""}. Yours are kept. Save again to use yours.`;
    if (framed && action === "save" && unseen.current) {
      unseen.current = false;
      setStatus({ tone: "conflict", text: otherTerms });
      return { kind: "refused", message: otherTerms };
    }
    if (action === "save") {
      const problems = identityProblems(draft);
      if (problems.length) { setStatus({ tone: "error", text: `${problems.join(" ")} Nothing was changed.` }); return { kind: "refused", message: problems.join(" ") }; }
    }
    return await singleFlight(async (): Promise<StepResult> => {
      setInFlight(true); setStatus(null);
      try {
        const expectedVersion = resolveNextVersion(draft.agreementId, saveMeta);
        submitted.current = { agreementId: draft.agreementId, version: expectedVersion };
        const body = new URLSearchParams({
          project, csrf_token: csrfToken, content_hash: data.identity.content_hash,
          agreement: action === "save" ? serializeAgreement(draft, saveMeta) : "",
          action,
        });
        let response: Response;
        try {
          response = await sendSave({ key: "sheet-debt-investors", hash: data.identity.content_hash, url: saveUrl,
            fields: { workspace_document: { key: "investors", value: JSON.stringify({ action, agreement: body.get("agreement") }) } },
            init: { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/x-www-form-urlencoded", "HX-Request": "true" }, body: body.toString() } });
        } catch {
          setLocked(true);
          setStatus({ tone: "conflict", text: "Result UNKNOWN — the connection failed before a definitive response. Reload the workspace to see whether the agreement was saved; do not submit again blindly." });
          return { kind: "unknown", message: "The server did not answer." };
        }
        if (response.status >= 500) {
          setLocked(true);
          setStatus({ tone: "conflict", text: "Result UNKNOWN — the server failed while saving. Reload the workspace to reconcile before saving again." });
          return { kind: "unknown", message: "The server failed while saving." };
        }
        if (!response.ok) {
          const failure = await response.json().catch(() => null) as { error?: string } | null;
          setStatus({ tone: response.status === 409 ? "conflict" : "error", text: `${friendlyAgreementError(failure?.error)} Nothing was changed.` });
          if (response.status === 409 && framed) {
            await load(null);
            const message = "The project was changed by someone else. Your co-investor terms are kept. Save again.";
            setStatus({ tone: "conflict", text: message });
            return { kind: "refused", message };
          }
          if (response.status === 409) void load(null);
          return { kind: "refused", message: friendlyAgreementError(failure?.error) };
        }
        const fresh = await load(null);
        const confirmed = fresh.ok && (action === "remove" ? fresh.data.terms === null
          : fresh.data.terms !== null && fresh.data.terms.agreement_id === draft.agreementId && fresh.data.terms.version === expectedVersion);
        if (!confirmed) { setLocked(true); setStatus({ tone: "conflict", text: "Result UNKNOWN — the server accepted the request but the fresh read could not confirm it. Reload to reconcile." }); return { kind: "unknown", message: "The saved agreement could not be confirmed." }; }
        setStatus({ tone: "ok", text: action === "save" ? "Agreement saved and read back. It is NOT in any Run yet — press Run to produce investor evidence." : "Working agreement removed." });
        const hash = fresh.ok ? fresh.data.identity.content_hash : undefined;
        rememberOwnSave(hash);
        onSaved();
        return { kind: "saved", hash };
      } finally { setInFlight(false); setConfirmRemove(false); }
    }) ?? { kind: "refused", message: "A save of the co-investor terms is already in progress." };
  }, [data, isHistorical, loadingSelection, draft, project, load, singleFlight, setLocked, onSaved, framed]);
  useSeparateWriter(framed ? {
    key: "sheet-debt-investors", label: "Funding", order: WRITER_ORDER.investors, dirty, hash: data && !loadingSelection ? data.identity.content_hash : null,
    save: () => submit("save"),
    check: async () => {
      const fresh = await load(null);
      if (!fresh.ok) return { kind: "unknown", message: "The saved agreement could not be read." };
      setLocked(false); setStatus(null);
      const sent = submitted.current;
      if (sent && fresh.data.terms?.agreement_id === sent.agreementId && fresh.data.terms.version === sent.version) {
        rememberOwnSave(fresh.data.identity.content_hash); onSaved();
        return { kind: "saved", hash: fresh.data.identity.content_hash };
      }
      return { kind: "not_saved" };
    },
  } : null);

  // Without the agreement the owners' terms below are not read at all: say so to the page, or it waits for ever.
  const unread = !!read && (!read.ok || !data);
  useEffect(() => { if (unread && selectedHistoryId === null) onOwners?.(null, "FAILED"); }, [unread, selectedHistoryId, onOwners]);
  const askedAgain = useRef(termsReloadKey);
  useEffect(() => {
    if (askedAgain.current === termsReloadKey) return;
    askedAgain.current = termsReloadKey;
    if (unread) void load(selectedHistoryId);             // "Load again" also asks for the agreement when that is what failed
  }, [termsReloadKey, unread, load, selectedHistoryId]);

  // One element for both views below: the page keeps the owners' terms also when a past run cannot be read.
  const ownersTerms = (
    <EquityShlEditor
      project={project}
      reloadKey={termsReloadKey}
      historical={selectedHistoryId !== null || isHistorical}
      onSaved={() => { void load(null); onSaved(); }}
      onDirtyChange={onEqShlDirtyChange}
      discardNonce={eqShlDiscardNonce}
      onApplicable={setEqShlApplicable}
      onShlTimingAuthority={setShlTimingAuthority}
      onFundingMode={onFundingMode}
      onOwners={onOwners}
    />
  );

  if (!read) return <section className="rx-card"><p className="rx-boot-loading" role="status">Loading the investor agreement…</p></section>;
  if (!read.ok || !data) return <section className="rx-card" data-investors-state="error"><h3 className="rcm-h3">Investors &amp; sponsor</h3><p className="rx-empty" role="alert">{(read as { message?: string }).message || "The investor view is unavailable right now. Nothing was changed."}</p>
    {selectedHistoryId !== null && <button type="button" className="fm-btn" onClick={() => setSelectedHistoryId(null)}>Back to the last run</button>}
    {selectedHistoryId !== null && ownersTerms}</section>;

  const disabled = !data.editable || isHistorical || !data.save || locked || inFlight || loadingSelection;
  const sponsor = data.sponsor;
  const histRunLabel = `${data.identity.snapshot_id || data.evidence?.snapshot_id || data.selected_history_id || ""} (${data.identity.scenario_name || "Base"})`.trim();
  const nextVersionPreview = !isHistorical && data.save
    ? resolveNextVersion(draft.agreementId, {
        agreementId: data.save.saved_agreement_id,
        nextVersion: data.save.next_version,
        ledgerNextVersions: data.save.ledger_next_versions,
      })
    : null;

  return (
    <section
      className="rcm-fin fin-sponsor-panel"
      data-investors-panel="true"
      data-investor-workflow={data.workflow.state}
      data-investor-scope={data.identity.scope || (isHistorical ? "HISTORICAL" : "CURRENT")}
      aria-labelledby="rcm-inv-title"
    >
      {!framed && <p className="fin-eyebrow">02 / Sponsor</p>}
      <h3 id="rcm-inv-title" className="rcm-h3">{framed ? "Money from the owners" : "Sponsor funding"}</h3>
      {!framed && <p className="fin-card-lead">Enter equity separately from shareholder lending. This does not change the Senior loan settings.</p>}
      {isHistorical && <p className="rx-note" role="status" data-investor-workflow-text="true">{data.workflow.text}</p>}
      {loadingSelection && (
        <p className="rx-note" role="status" data-investor-loading="true">Loading selected Run view…</p>
      )}
      {(!data.editable || isHistorical) && (
        <div className="rx-status rx-status-conflict" data-investors-readonly="true">
          <p>
            {isHistorical
              ? `Read-only historical Run ${data.identity.snapshot_id || data.selected_history_id} · scenario ${data.identity.scenario_name || "Base"}${data.identity.ran_at ? ` · ran ${data.identity.ran_at}` : ""}${data.identity.content_hash ? ` · hash ${data.identity.content_hash.slice(0, 12)}` : ""}.`
              : "Read-only: templates cannot be edited. Start a project from this template to define an agreement."}
          </p>
          {isHistorical && (dirty || shlDirty || eqShlDirty) && (
            <p className="rx-note" data-investor-draft-parked="true">
              Unsaved changes in your working draft remain preserved locally until you return to Last Run / Working agreement.
            </p>
          )}
          {isHistorical && (
            <button
              type="button"
              className="rx-button rx-button-secondary"
              data-inv-history-current-banner="true"
              disabled={loadingSelection}
              onClick={() => requestHistorySelection(null)}
            >
              Return to Last Run / Working agreement
            </button>
          )}
        </div>
      )}
      {locked && <p className="rx-status rx-status-conflict" role="alert" data-investors-locked="true">A previous save has an unknown outcome. Reload the workspace to reconcile before editing again.</p>}

      {ownersTerms}

      {/* Keep the staged policy's dirty registration mounted during a historical peek. */}
      <details className="rcm-advanced" data-fin-target="valuation-policy" data-fin-advanced="true" hidden={isHistorical}>
        <summary>{framed ? "Discount rates" : <>Advanced sponsor valuation &amp; timing</>}</summary>
      <ShlPolicyReadOnly
        project={project}
        historical={isHistorical}
        policy={shlPolicy}
        timingAuthority={isHistorical ? null : shlTimingAuthority}
        locked={shlLocked}
        setLocked={setShlLocked}
        saving={shlInFlight}
        setSaving={setShlInFlight}
        onDirtyChange={onShlDirtyChange}
        discardNonce={shlDiscardNonce}
        onSaved={() => { void load(null); onSaved(); }}
      />
      </details>

      {/* F-17: the derived SHL summary is shown only where editable Equity & SHL terms apply (never a phantom SHL summary for Storage). */}
      {!isHistorical && !framed && eqShlApplicable === true && (
        <details className="ux-eq-shl-top rcm-advanced" data-sponsor-summary="true">
          <summary className="rcm-h4">Effective sponsor funding summary <span className="rcm-badge rcm-badge-derived">DERIVED · READ ONLY</span></summary>
          <p className="rx-note" data-shl-readonly="true">Effective sponsor structure and shareholder-loan terms for the current inputs and last Run. Edit capital stack and SHL parameters in the editor above.</p>
          <dl className="rcm-facts" data-sponsor-facts="true">
            <div><dt>Funding mode</dt><dd>{sponsor.mode}</dd></div>
            {[...sponsor.equity, ...sponsor.other, ...sponsor.shl].map((m) => <Metric key={m.label} m={m} />)}
            <div><dt>SHL repayment</dt><dd>{sponsor.repayment}</dd></div>
            <div><dt>SHL day count</dt><dd>{sponsor.day_count}</dd></div>
            <div><dt>Principal eligibility starts (period)</dt><dd>{sponsor.eligibility ?? "—"}</dd></div>
            <div><dt>SHL maturity (period)</dt><dd>{sponsor.maturity ?? "—"}</dd></div>
          </dl>
        </details>
      )}

      {isHistorical && (
        <>
          <h4 className="rcm-h4">Historical financing assumptions <span className="rcm-badge rcm-badge-derived">UNAVAILABLE IN HISTORY</span></h4>
          <p className="rx-empty" role="status" data-sponsor-inputs-unavailable="true">
            {sponsor.inputs_unavailable_reason || "Historical financing input assumptions are not persisted in Run History; current working inputs are omitted."}
          </p>
        </>
      )}

      {!isHistorical && (
        <>
          <details className="rcm-advanced" data-fin-advanced="true" data-fin-target="investors" open={coInvestorsOpen || undefined}
            onToggle={(e) => setCoInvestorsOpen(e.currentTarget.open)}>
          <summary className="rcm-h4">{framed ? "Co-investors and their shares" : <>Co-investors &amp; ownership allocation <small>— advanced · versioned agreement, saved with its own Save</small> <span className="rcm-badge rcm-badge-input">DRAFT</span></>}</summary>
          <p className="rx-status rx-status-conflict" role="status" data-investor-workflow-text="true">{data.workflow.text}</p>
          <span className="rcm-badge" data-investor-state={data.state}>{data.state}</span>
      {!isHistorical && data.draft_warning?.incomplete_draft && (
        <p className="rx-status rx-status-conflict" role="alert" data-investor-draft-warning={data.draft_warning.code}>
          {data.draft_warning.message}
        </p>
      )}
      {!isHistorical && data.draft_warning?.advisory_message && (
        <p className="rx-status rx-status-conflict" role="status" data-investor-funding-advisory={data.draft_warning.funding_reference_state || data.draft_warning.code}>
          {data.draft_warning.advisory_message}
        </p>
      )}
          <p className="rx-note" data-investors-separate-save="true" hidden={framed}>The investor agreement is versioned per scenario and keeps its own Save (and its own version check); it is listed under “Saved separately” in the review and is not written by Save changes.</p>
          <p className="rx-note"><strong>Ownership %</strong> allocates results between investors without changing Sources &amp; Uses; <strong>commitments and paid-in capital</strong> <Say>describe funding and must reconcile with legal equity before Run.</Say></p>
          <fieldset className="rcm-fieldset" disabled={disabled}>
            <legend>Agreement &amp; holders</legend>
            <label className="rcm-field">Agreement ID
              <input data-inv="agreement_id" maxLength={128} value={draft.agreementId} onChange={(e) => edit({ ...draft, agreementId: e.target.value })} /></label>
            <p className="rx-note">Saved version {data.terms ? data.terms.version : "— (none)"} · working scenario {data.identity.scenario_name || "Base"} · next Save writes version {nextVersionPreview ?? 1}.</p>
            <div className="rcm-scroll" tabIndex={0} role="region" aria-label="Investors (scrolls horizontally)">
              <table className="rcm-table" data-inv-holders="true">
                <thead><tr><th scope="col" className="rcm-left">Investor ID</th><th scope="col">Legal ownership %</th><th scope="col">Commitment kEUR</th><th scope="col"><span className="rx-sr-only">Remove</span></th></tr></thead>
                <tbody>
                  {draft.investors.map((r, i) => (
                    <tr key={i} data-inv-holder={i}>
                      <td><input aria-label="Investor ID" value={r.investorId} onChange={(e) => edit({ ...draft, investors: draft.investors.map((x, j) => (j === i ? { ...x, investorId: e.target.value } : x)) })} /></td>
                      <td><input aria-label="Legal ownership percent" inputMode="decimal" value={r.ownershipPct} onChange={(e) => edit({ ...draft, investors: draft.investors.map((x, j) => (j === i ? { ...x, ownershipPct: e.target.value } : x)) })} /></td>
                      <td><input aria-label="Commitment kEUR" inputMode="decimal" value={r.commitment} onChange={(e) => edit({ ...draft, investors: draft.investors.map((x, j) => (j === i ? { ...x, commitment: e.target.value } : x)) })} /></td>
                      <td><button type="button" className="rx-button rx-button-secondary" aria-label={`Remove investor ${r.investorId || i + 1}`} data-inv-remove-holder={i} onClick={() => edit({ ...draft, investors: draft.investors.filter((_, j) => j !== i) })}>×</button></td>
                    </tr>
                  ))}
                  {draft.investors.length === 0 && <tr><td colSpan={4} className="rcm-na">No investors yet.</td></tr>}
                </tbody>
              </table>
            </div>
            <p className="rx-note" data-inv-ownership-total={ownershipTotal.toFixed(4)}>Ownership entered: {ownershipTotal.toFixed(2)}% — the server requires exactly 100%.</p>
            <button type="button" className="rx-button rx-button-secondary" data-inv-add="holder" onClick={() => edit({ ...draft, investors: [...draft.investors, { investorId: "", ownershipPct: "", commitment: "" }] })}>Add investor</button>
          </fieldset>

          <fieldset className="rcm-fieldset" disabled={disabled}>
            <legend>Actual paid-in capital</legend>
            <p className="rx-note">Commitments stay separate from actual paid-in cash. Run requires exact-date agreement with the legal-equity funding below; a commitment never manufactures a paid-in event.</p>
            <div className="rcm-scroll" tabIndex={0} role="region" aria-label="Paid-in contributions (scrolls horizontally)">
              <table className="rcm-table" data-inv-contributions="true">
                <thead><tr><th scope="col" className="rcm-left">Investor ID</th><th scope="col" className="rcm-left">Cash date</th><th scope="col">Paid-in kEUR</th><th scope="col"><span className="rx-sr-only">Remove</span></th></tr></thead>
                <tbody>
                  {draft.contributions.map((r, i) => (
                    <tr key={i} data-inv-contribution={i}>
                      <td><input aria-label="Contribution investor ID" value={r.investorId} onChange={(e) => edit({ ...draft, contributions: draft.contributions.map((x, j) => (j === i ? { ...x, investorId: e.target.value } : x)) })} /></td>
                      <td><input aria-label="Contribution date" type="date" value={r.cashDate} onChange={(e) => edit({ ...draft, contributions: draft.contributions.map((x, j) => (j === i ? { ...x, cashDate: e.target.value } : x)) })} /></td>
                      <td><input aria-label="Paid-in kEUR" inputMode="decimal" value={r.amount} onChange={(e) => edit({ ...draft, contributions: draft.contributions.map((x, j) => (j === i ? { ...x, amount: e.target.value } : x)) })} /></td>
                      <td><button type="button" className="rx-button rx-button-secondary" aria-label={`Remove contribution ${i + 1}`} onClick={() => edit({ ...draft, contributions: draft.contributions.filter((_, j) => j !== i) })}>×</button></td>
                    </tr>
                  ))}
                  {draft.contributions.length === 0 && <tr><td colSpan={4} className="rcm-na">No contributions yet.</td></tr>}
                </tbody>
              </table>
            </div>
            <button type="button" className="rx-button rx-button-secondary" data-inv-add="contribution" onClick={() => edit({ ...draft, contributions: [...draft.contributions, { investorId: "", cashDate: "", amount: "" }] })}>Add contribution</button>
            {data.funding.length > 0 && (
              <details className="rcm-details"><summary>Last Run actual equity funding (reference)</summary>
                <table className="rcm-table rcm-draws" data-inv-funding="true"><thead><tr><th scope="col" className="rcm-left">Exact cash date</th><th scope="col">Paid-in kEUR</th></tr></thead>
                  <tbody>{data.funding.map((f) => <tr key={f.date}><td className="rcm-left">{f.date}</td><td>{money(f.paid_in_keur)}</td></tr>)}</tbody></table></details>
            )}
          </fieldset>

          <div className="rcm-actions-row">
            {!framed && <button type="button" className="rx-button" data-inv-save="true" disabled={disabled || !dirty} aria-busy={inFlight} onClick={() => void submit("save")}>{inFlight ? "Saving…" : "Save agreement"}</button>}
            <button type="button" className="rx-button rx-button-secondary" data-inv-discard="true" disabled={disabled || !dirty} onClick={() => { setDraft(workingBaseline); setStatus(null); }}>Discard changes</button>
            {data.terms && (!confirmRemove
              ? <button type="button" className="rx-button rx-button-secondary" data-inv-remove="true" disabled={disabled} onClick={() => setConfirmRemove(true)}>Remove working agreement…</button>
              : <span role="group" aria-label="Confirm removal">Remove the working agreement? <button type="button" className="rx-button" data-inv-remove-yes="true" disabled={inFlight} onClick={() => void submit("remove")}>Remove</button>{" "}
                <button type="button" className="rx-button rx-button-secondary" onClick={() => setConfirmRemove(false)}>Keep</button></span>)}
          </div>
          <StatusNote status={status} />
          </details>
        </>
      )}

      {isHistorical && data.funding.length > 0 && (
        <details className="rcm-details"><summary>Historical Run actual equity funding (reference)</summary>
          <table className="rcm-table rcm-draws" data-inv-funding="true"><thead><tr><th scope="col" className="rcm-left">Exact cash date</th><th scope="col">Paid-in kEUR</th></tr></thead>
            <tbody>{data.funding.map((f) => <tr key={f.date}><td className="rcm-left">{f.date}</td><td>{money(f.paid_in_keur)}</td></tr>)}</tbody></table></details>
      )}

      <details className="rcm-advanced" data-fin-lastrun="true" open={isHistorical || undefined}>
      <summary className="rcm-h4">{framed && !isHistorical ? "What the owners put in and get back, last run" : <>{isHistorical ? "Historical Run evidence" : "Last Run investor evidence & sponsor returns"} <small>— LAST RUN · READ ONLY · full results on Debt overview</small></>}</summary>
      <h4 className="rcm-h4" data-investor-evidence-heading="true">
        {isHistorical
          ? `Historical investor evidence — Run ${histRunLabel}`
          : framed ? (data.state === "CURRENT" ? "Owners in the last run" : "Owners in the last run. The inputs changed after it") : `Investor evidence from the ${data.state === "CURRENT" ? "last Run" : "last Run (not the current inputs)"}`}{" "}
        <span className="rcm-badge rcm-badge-derived">DERIVED · READ ONLY</span>
      </h4>
      {data.evidence ? (
        <>
          <p className="rx-note" data-investor-binding="true">Run {data.evidence.snapshot_id} · agreement {data.evidence.agreement.agreement_id} v{data.evidence.agreement.version} · EUR / kEUR · <a href={data.export_url}>Export {isHistorical ? "historical" : "Run-bound"} investor workbook</a></p>
          <div className="rcm-scroll" tabIndex={0} role="region" aria-label="Investor capital accounts (scrolls horizontally)">
            <table className="rcm-table" data-investor-evidence="true">
              <thead><tr><th scope="col" className="rcm-left rcm-sticky">Investor</th><th scope="col">Ownership</th><th scope="col">Paid-in kEUR</th><th scope="col">Uncalled kEUR</th><th scope="col">Returned capital kEUR</th><th scope="col">Residual cash kEUR</th><th scope="col">Unreturned paid-in kEUR</th><th scope="col">DPI / realized MOIC</th><th scope="col">XIRR</th></tr></thead>
              <tbody>{data.evidence.investors.map((i) => (
                <tr key={i.investor_id} data-evidence-row={i.investor_id}>
                  <th scope="row" className="rcm-left rcm-sticky">{i.investor_id}</th><td>{pct(i.ownership_fraction)}</td><td>{money(i.total_paid_in_keur)}</td><td>{money(i.uncalled_capital_keur)}</td>
                  <td>{money(i.returned_capital_keur)}</td><td>{money(i.residual_distributions_keur)}</td><td>{money(i.unreturned_paid_in_keur)}</td>
                  <td>{i.dpi === null ? "UNAVAILABLE" : `${i.dpi.toFixed(3)}x`}</td><td>{i.xirr === null ? i.xirr_status : pct(i.xirr)}</td>
                </tr>))}</tbody>
            </table>
          </div>
          <p className="rx-note">Realized MOIC = cumulative net cash distributions ÷ actual paid-in capital; no NAV or total-value multiple. Return of capital is zero under residual-only terms.</p>
        </>
      ) : <p className="rx-empty" role="status" data-investor-evidence-unavailable="true"><Say>{data.unavailable}</Say></p>}


      <h4 className="rcm-h4" data-sponsor-returns-heading="true">
        {isHistorical
          ? `Historical Run sponsor returns — ${histRunLabel}`
          : "Returns — Project IRR is not Pure Equity IRR is not Total Sponsor IRR"}
      </h4>
      <dl className="rcm-facts" data-sponsor-returns="true">{sponsor.returns.map((m) => <Metric key={m.label} m={m} />)}</dl>
      {sponsor.valuation && sponsor.valuation.length > 0 && (
        <dl className="rcm-facts" data-sponsor-valuation="true">{sponsor.valuation.map((m) => <Metric key={m.label} m={m} />)}</dl>
      )}
      <h4 className="rcm-h4">Not released</h4>
      <ul className="rcm-closed" data-investors-closed="true">{data.not_released.map((n) => <li key={n}><Say>{n}</Say></li>)}</ul>
      </details>

      {/* The Run History selector is navigation (it switches the panel to a read-only historical Run): it stays at panel level,
          outside the collapsed last-Run evidence. */}
      {data.history && data.history.length > 0 && (
        <details className="rcm-details" data-investor-history="true">
          <summary>{framed ? "Owners in earlier runs" : "Immutable investor Run History"} ({data.history.length})</summary>
          {pendingHistoryTarget !== undefined && (
            <div className="rx-status rx-status-conflict" role="alertdialog" aria-label="Unsaved working draft confirmation" data-inv-history-dirty-prompt="true">
              <p>You have unsaved working agreement edits. Switching to a historical Run enters read-only mode.</p>
              <div className="rcm-actions-row">
                <button
                  type="button"
                  className="rx-button rx-button-secondary"
                  data-inv-history-keep-draft="true"
                  onClick={() => {
                    const target = pendingHistoryTarget;
                    setPendingHistoryTarget(undefined);
                    setStatus(null);
                    setSelectedHistoryId(target ?? null);
                  }}
                >
                  View history (keep unsaved draft)
                </button>
                <button
                  type="button"
                  className="rx-button"
                  data-inv-history-discard-draft="true"
                  onClick={() => {
                    const target = pendingHistoryTarget;
                    setPendingHistoryTarget(undefined);
                    setDraft(workingBaseline);
                    setShlDiscardNonce((n) => n + 1);
                    setEqShlDiscardNonce((n) => n + 1);
                    setStatus(null);
                    setSelectedHistoryId(target ?? null);
                  }}
                >
                  Discard draft &amp; view history
                </button>
                <button
                  type="button"
                  className="rx-button rx-button-secondary"
                  data-inv-history-cancel="true"
                  onClick={() => setPendingHistoryTarget(undefined)}
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
          <ul>
            <li>
              <button type="button" className="rx-button rx-button-secondary" data-inv-history-current="true"
                disabled={!data.selected_history_id && selectedHistoryId === null}
                onClick={() => requestHistorySelection(null)}>
                Last Run / Working agreement
              </button>
            </li>
            {data.history.map((run) => (
              <li key={run.history_id}>
                <button type="button" className="rx-button rx-button-secondary" data-inv-history-id={run.history_id}
                  disabled={data.selected_history_id === run.history_id}
                  onClick={() => requestHistorySelection(run.history_id)}>
                  {run.ran_at} · {run.scenario_name} · {run.has_investor_evidence ? "Investor evidence" : "No F4 agreement"}
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

const POLICY_FIELD = "debt.valuation.configuration";

/** The form values of a staged policy document: a complete document maps back through the parser; an incomplete draft was staged
 *  verbatim (marked ``invalid_draft``) so the user's values survive a remount. A staged clear (empty) has no form values. */
function draftFromStaged(value: string): ShlPolicyDraft | null {
  if (!value) return null;
  try {
    const obj = JSON.parse(value) as Record<string, unknown>;
    if (obj && obj.invalid_draft === true) {
      const { invalid_draft: _marker, ...rest } = obj;
      return { ...EMPTY_POLICY_DRAFT, ...(rest as Partial<ShlPolicyDraft>) };
    }
    const parsed = parseFinV23Policy(value);
    return parsed ? draftFromPolicy(parsed) : null;
  } catch { return null; }
}

const SHL_TIMING_PLAIN: Record<ShlTimingBasis, string> = {
  COD_RELATIVE: "COD-relative",
  ABSOLUTE_INDEX: "explicit period schedule",
};

/** Run has no shareholder loan, so no SHL timing basis has any effect (F-13 equity-only terms; F-17 project type without SHL). */
function noShl(authority: ShlTimingAuthority | null | undefined): boolean {
  return authority?.source === "NO_SHL" || authority?.source === "NO_SHL_FOR_PROJECT_TYPE";
}

/** F-13: the valuation policy's SHL timing basis is not used by the Run while saved Equity & SHL terms with an SHL set it
 *  (the input adapter applies those terms last). F-17: nor when the Run has no shareholder loan at all (equity-only terms, or a
 *  project type such as Storage that offers none). Read-only disclosure from the server projection; nothing is changed or saved. */
function ShlTimingNotEffective({ authority, policyBasis }: { authority: ShlTimingAuthority | null; policyBasis: ShlTimingBasis | null }) {
  if (authority && noShl(authority)) {
    const projectType = authority.source === "NO_SHL_FOR_PROJECT_TYPE";
    return (
      <p className="rx-note" role="note" data-shl-timing-not-effective="true" data-shl-timing-no-shl={authority.source}>
        This SHL timing basis is not used by the Run: {projectType
          ? "this project type has no shareholder loan (Equity & SHL terms apply to Solar and Wind only)."
          : "the saved Equity & SHL terms above are equity only, with no shareholder loan."}
      </p>
    );
  }
  if (!authority || authority.source !== "EQUITY_SHL_TERMS") return null;
  const effective = authority.effective_basis ? SHL_TIMING_PLAIN[authority.effective_basis] : "the saved terms";
  const differs = policyBasis !== null && authority.effective_basis !== null && policyBasis !== authority.effective_basis;
  return (
    <p className="rx-note" role="note" data-shl-timing-not-effective="true" data-shl-timing-effective={authority.effective_basis ?? ""}
       data-shl-timing-differs={differs ? "true" : undefined}>
      This SHL timing basis is not used by the Run: the saved Equity &amp; SHL terms above set the shareholder-loan timing ({effective}).
      {differs ? " The policy's SHL timing basis differs from it and has no effect." : ""} Change SHL timing in the Equity &amp; SHL terms.
    </p>
  );
}

function ShlPolicyReadOnly({
  project,
  historical,
  policy,
  timingAuthority = null,
  locked,
  saving,
  onDirtyChange,
  discardNonce,
}: {
  project: string;
  historical: boolean;
  policy: { state: "loading" | "ready" | "unavailable"; raw: string; stored?: string; save: SheetFieldsPayload["save"] | null; protectedRef: boolean };
  /** F-13: where the Run's SHL timing basis comes from (null: unknown, historical or not applicable). */
  timingAuthority?: ShlTimingAuthority | null;
  locked: boolean;
  /** Kept for callers; B1 stages instead of saving here. */
  setLocked?: (locked: boolean) => void;
  saving: boolean;
  setSaving?: (saving: boolean) => void;
  onDirtyChange: (dirty: boolean) => void;
  discardNonce: number;
  onSaved?: () => void;
}) {
  const { register } = useDirtyTotal();
  const [draft, setDraft] = useState<ShlPolicyDraft>({ ...EMPTY_POLICY_DRAFT });
  const draftRef = useRef<ShlPolicyDraft>({ ...EMPTY_POLICY_DRAFT });
  const userTouchedRef = useRef(false);
  const [status, setStatus] = useState<StatusMessage | null>(null);
  const registerDiscard = useRegisterDiscard();
  const seenRaw = useRef<string | null>(null);

  const store = useOptionalChanges();
  const staged = store?.get("financing", POLICY_FIELD);
  const parsed = useMemo(
    () => (policy.state === "ready" && policy.raw ? parseFinV23Policy(policy.raw) : null),
    [policy.state, policy.raw],
  );
  const invalid = policy.state === "ready" && policy.raw !== "" && parsed === null;
  const baselineDraft = useMemo(() => draftFromPolicy(parsed), [parsed]);
  // B1: the shared store is the authority: the policy is dirty exactly while a policy change (edit or clear) is staged there.
  const dirty = policy.state === "ready" && Boolean(staged);

  useReportDirty("sheet-debt-shl-policy", dirty ? 1 : 0);
  useReportPending("sheet-debt-shl-policy", saving || locked);

  useEffect(() => {
    onDirtyChange(dirty);
  }, [dirty, onDirtyChange]);

  // A project switch starts from an empty form. Declared BEFORE the sync below: effects run in order, so on mount (or a project
  // switch) the saved / staged policy read afterwards always wins over this reset.
  useEffect(() => {
    seenRaw.current = null;
    userTouchedRef.current = false;
    const empty = { ...EMPTY_POLICY_DRAFT };
    draftRef.current = empty;
    register("sheet-debt-shl-policy", 0);
    onDirtyChange(false);
    setDraft(empty);
    setStatus(null);
  }, [project, register, onDirtyChange]);

  // B1: with nothing staged (never edited, undone, or committed by the one Save) the form shows the saved policy, including a policy
  // read again after a Save. While a change is staged the form keeps the user's values; a moved saved policy is flagged, never adopted.
  useEffect(() => {
    if (policy.state !== "ready" || locked || !store) return;
    if (staged) {
      if (seenRaw.current === null && !userTouchedRef.current) {
        // First read after (re)mounting while a policy change is staged: the form shows the STAGED values, never an empty or saved
        // draft that the next keystroke would silently re-stage over the user's change.
        const restored = draftFromStaged(staged.value) ?? baselineDraft;
        draftRef.current = restored;
        setDraft(restored);
      }
      if (seenRaw.current !== null && seenRaw.current !== policy.raw) {
        setStatus({ tone: "conflict", text: "Saved Valuation & SHL timing policy changed. Your staged change is kept and cannot be saved over it; undo it to see the saved policy." });
      }
      seenRaw.current = policy.raw;
      return;
    }
    seenRaw.current = policy.raw;
    userTouchedRef.current = false;
    draftRef.current = baselineDraft;
    setDraft(baselineDraft);
  }, [policy.state, policy.raw, baselineDraft, staged, locked]); // eslint-disable-line react-hooks/exhaustive-deps

  // B1: the staged policy carries the stored text it was edited against. Every fresh read re-bases it in the shared store:
  // a policy saved elsewhere meanwhile is FLAGGED as a conflict there (Save blocked), never overwritten by the one Save.
  const storeRef = useRef(store); storeRef.current = store;
  useEffect(() => {
    const st = storeRef.current;
    if (policy.state !== "ready" || !st || !st.identity) return;
    const edit = st.get("financing", POLICY_FIELD);
    if (!edit) return;
    st.rebase(st.identity, { [editId("financing", POLICY_FIELD)]: { value: policy.stored ?? policy.raw } });
  }, [policy.state, policy.stored, policy.raw]);

  useEffect(() => {
    if (discardNonce === 0) return;
    if (store?.get("financing", POLICY_FIELD)) store.revert(editId("financing", POLICY_FIELD));
    userTouchedRef.current = false;
    draftRef.current = baselineDraft;
    register("sheet-debt-shl-policy", 0);
    onDirtyChange(false);
    setDraft(baselineDraft);
    setStatus(null);
  }, [discardNonce]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => registerDiscard((keys) => {
    if (!keys.includes("sheet-debt-shl-policy")) return;
    userTouchedRef.current = false;
    draftRef.current = baselineDraft;
    register("sheet-debt-shl-policy", 0);
    onDirtyChange(false);
    setDraft(baselineDraft);
    setStatus(null);
  }), [registerDiscard, baselineDraft, register, onDirtyChange]);


  if (historical) return null;
  if (policy.state === "loading") return <p className="rx-note" data-shl-policy-panel="loading">Loading Valuation &amp; SHL timing policy…</p>;
  if (policy.state === "unavailable") {
    return (
      <dl className="rcm-facts" data-shl-policy-panel="unavailable">
        <div><dt>Valuation &amp; SHL timing policy</dt><dd>Unavailable — could not read saved policy</dd></div>
      </dl>
    );
  }

  const canEdit = !policy.protectedRef && Boolean(policy.save);
  const fieldsDisabled = saving || locked || invalid || Boolean(staged?.conflict);

  const updateDraft = (patch: Partial<ShlPolicyDraft>) => {
    if (fieldsDisabled) return;
    userTouchedRef.current = true;
    const next = { ...draftRef.current, ...patch };
    draftRef.current = next;
    const nextDirty = policy.state === "ready" && !invalid && !samePolicyDraft(next, baselineDraft);
    register("sheet-debt-shl-policy", nextDirty ? 1 : 0);
    onDirtyChange(nextDirty);
    setDraft(next);
    setStatus(null);
    stagePolicy(nextDirty ? next : null);
  };

  /** B1: stage the policy document (or its removal) as ONE Financing edit; the one Save changes writes it. Nothing is sent here. */
  function stagePolicy(next: ShlPolicyDraft | null, clear = false) {
    if (!store) return;
    if (!clear && next === null) { if (staged) store.revert(editId("financing", POLICY_FIELD)); return; }
    let value = "", error: string | undefined;
    if (!clear && next) {
      const built = buildNextPolicyDoc(parsed, next);
      value = built.ok ? JSON.stringify(built.doc) : JSON.stringify({ invalid_draft: true, ...next });
      error = built.ok ? undefined : built.error;
    }
    store.stage({ section: "financing", key: POLICY_FIELD, label: "Valuation, coverage & SHL timing policy", unit: "",
      baseline: staged?.baseline ?? policy.stored ?? policy.raw, value, error,
      meta: { displayBaseline: policy.raw ? "Saved policy" : "Not configured", displayValue: clear ? "Cleared — default model SHL timing applies" : "Changed policy" } },
    { coalesce: true });
  }

  return (
    <div data-shl-policy-wrapper="true">
      {locked && (
        <p className="rx-status rx-status-conflict" role="alert" data-shl-policy-locked="true">
          A previous Valuation &amp; SHL timing policy Save has an unknown outcome. Reload the workspace to reconcile before saving or clearing again.
        </p>
      )}
      {invalid ? (
        <div data-shl-policy-panel="invalid">
          <dl className="rcm-facts">
            <div><dt>Valuation &amp; SHL timing policy</dt><dd>Invalid stored policy JSON</dd></div>
          </dl>
          <details className="rx-tech"><summary>Stored raw value (invalid)</summary><pre className="fm-mono" style={{ fontSize: "11px", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{policy.raw}</pre></details>
        </div>
      ) : !policy.raw || !parsed ? (
        <dl className="rcm-facts" data-shl-policy-panel="unconfigured">
          <div><dt>Valuation &amp; SHL timing policy</dt><dd>{timingAuthority?.source === "EQUITY_SHL_TERMS"
            ? "Not configured — SHL timing follows the saved Equity & SHL terms"
            : noShl(timingAuthority)
              ? "Not configured — no shareholder loan, so SHL timing has no effect"
              : "Not configured — default model SHL timing applies"}</dd></div>
        </dl>
      ) : (
        <div data-shl-policy-panel="configured">
          <dl className="rcm-facts">
            <div><dt>Valuation &amp; SHL timing policy</dt><dd>{parsed.shl_timing_basis}{timingAuthority?.source === "EQUITY_SHL_TERMS" ? " (not used: Equity & SHL terms set SHL timing)"
              : noShl(timingAuthority) ? " (not used: no shareholder loan)" : ""}</dd></div>
            {parsed.project && (
              <div>
                <dt>Project valuation rate</dt>
                <dd>{parsed.project.discount_rate_pct !== null && parsed.project.discount_rate_pct !== undefined ? `${parsed.project.discount_rate_pct}%` : "Not set"} · {parsed.project.discount_convention} · {parsed.project.authority_label}</dd>
              </div>
            )}
            {parsed.sponsor && (
              <div>
                <dt>Sponsor valuation rate</dt>
                <dd>{parsed.sponsor.discount_rate_pct !== null && parsed.sponsor.discount_rate_pct !== undefined ? `${parsed.sponsor.discount_rate_pct}%` : "Not set"} · {parsed.sponsor.discount_convention} · {parsed.sponsor.authority_label}</dd>
              </div>
            )}
            {parsed.coverage && (
              <div>
                <dt>Credit coverage policy (LLCR / PLCR)</dt>
                <dd>{parsed.coverage.discount_rate_pct !== null && parsed.coverage.discount_rate_pct !== undefined ? `${parsed.coverage.discount_rate_pct}%` : "Not set"} · {parsed.coverage.cfads_case ?? "None"} · {parsed.coverage.discount_convention} · {parsed.coverage.rolling_loan_life}</dd>
              </div>
            )}
          </dl>
          <details className="rx-tech"><summary>Technical policy details (read-only)</summary><pre className="fm-mono" style={{ fontSize: "11px", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{policy.raw}</pre></details>
        </div>
      )}
      {canEdit && (
        <section className="rcm-fieldset" data-shl-policy-editor="true" aria-label="Edit Valuation, Coverage and SHL timing policy" style={{ marginTop: "0.5rem" }}>
          <h4 className="rcm-h4" style={{ marginTop: 0 }}>Valuation, Coverage &amp; SHL Timing Policy <span className="rcm-badge rcm-badge-input">EDITABLE</span></h4>
          {invalid && (
            <p className="rx-note" role="alert">
              Stored policy does not satisfy the canonical valuation policy contract. Clear policy to reset before editing.
            </p>
          )}
          <div className="rcm-controls" style={{ marginTop: "0.35rem" }}>
            <label className="rcm-field">SHL timing basis
              <select value={draft.basis} disabled={fieldsDisabled} data-shl-timing-basis="true" onChange={(e) => updateDraft({ basis: e.target.value as ShlTimingBasis })}>
                <option value="ABSOLUTE_INDEX">Explicit period schedule</option>
                <option value="COD_RELATIVE">COD-relative</option>
              </select>
            </label>
            <ShlTimingNotEffective authority={timingAuthority} policyBasis={draft.basis} />
            <label className="rcm-field"><Say>Project authority label</Say>
              <input type="text" value={draft.projectAuthority} disabled={fieldsDisabled} data-shl-authority="true" data-shl-project-authority="true" placeholder="FINANCIAL_OWNER:..."
                onChange={(e) => updateDraft({ projectAuthority: e.target.value })} />
            </label>
            <label className="rcm-field">Project discount rate (%)
              <input type="text" inputMode="decimal" value={draft.projectRate} disabled={fieldsDisabled} data-shl-project-rate="true" placeholder="Not set"
                onChange={(e) => updateDraft({ projectRate: e.target.value })} />
            </label>
            <label className="rcm-field"><Say>Sponsor authority label</Say>
              <input type="text" value={draft.sponsorAuthority} disabled={fieldsDisabled} data-shl-sponsor-authority="true" placeholder="FINANCIAL_OWNER:..."
                onChange={(e) => updateDraft({ sponsorAuthority: e.target.value })} />
            </label>
            <label className="rcm-field">Sponsor discount rate (%)
              <input type="text" inputMode="decimal" value={draft.sponsorRate} disabled={fieldsDisabled} data-shl-sponsor-rate="true" placeholder="Not set"
                onChange={(e) => updateDraft({ sponsorRate: e.target.value })} />
            </label>
            <label className="rcm-field">Credit coverage CFADS case (LLCR / PLCR)
              <select value={draft.coverageCfadsCase} disabled={fieldsDisabled} data-shl-coverage-case="true"
                onChange={(e) => updateDraft({ coverageCfadsCase: e.target.value as "" | "BASE" | "BANK" })}>
                <option value="">Not configured</option>
                <option value="BASE">Base Case CFADS</option>
                <option value="BANK">Bank Case CFADS</option>
              </select>
            </label>
            <label className="rcm-field">Credit coverage discount rate (%)
              <input type="text" inputMode="decimal" value={draft.coverageRate} disabled={fieldsDisabled} data-shl-coverage-rate="true" placeholder="Not set"
                onChange={(e) => updateDraft({ coverageRate: e.target.value })} />
            </label>
            <label className="rcm-field">Credit coverage discount convention
              <select value={draft.coverageConvention} disabled={fieldsDisabled} data-shl-coverage-convention="true"
                onChange={(e) => updateDraft({ coverageConvention: e.target.value as "ACT_365_FIXED" | "PERIODIC_COMPOUNDING" })}>
                <option value="ACT_365_FIXED">ACT/365 Fixed</option>
                <option value="PERIODIC_COMPOUNDING">Periodic Compounding</option>
              </select>
            </label>
            <label className="rcm-field">Credit coverage loan-life horizon
              <select value={draft.coverageRollingLoanLife} disabled={fieldsDisabled} data-shl-coverage-loan-life="true"
                onChange={(e) => updateDraft({ coverageRollingLoanLife: e.target.value as "CONTRACTUAL_MATURITY" | "ACTUAL_REPAYMENT" })}>
                <option value="CONTRACTUAL_MATURITY">Contractual Senior Maturity</option>
                <option value="ACTUAL_REPAYMENT">Actual Repayment Profile</option>
              </select>
            </label>
            <label className="rcm-field"><Say>Credit coverage authority label</Say>
              <input type="text" value={draft.coverageAuthority} disabled={fieldsDisabled} data-shl-coverage-authority="true" placeholder="FINANCIAL_OWNER:..."
                onChange={(e) => updateDraft({ coverageAuthority: e.target.value })} />
            </label>
          </div>
          <div className="rcm-controls-actions" style={{ marginTop: "0.5rem", display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
            <button
              type="button"
              className="rx-button rx-button-secondary"
              disabled={!staged}
              data-shl-policy-discard="true"
              onClick={() => {
                if (staged) store?.revert(editId("financing", POLICY_FIELD));
                userTouchedRef.current = false;
                draftRef.current = baselineDraft;
                register("sheet-debt-shl-policy", 0);
                onDirtyChange(false);
                setDraft(baselineDraft);
                setStatus(null);
              }}
            >
              Undo policy changes
            </button>
            {(Boolean(parsed) || invalid) && (
              <button type="button" className="rx-button rx-button-secondary" disabled={!store || (staged?.value === "")} data-shl-policy-clear="true" onClick={() => { userTouchedRef.current = true; stagePolicy(null, true); }}>
                Clear policy…
              </button>
            )}
          </div>
          {status && (
            <p className={`fm-info-note wf-status`} role={status.tone === "ok" ? "status" : "alert"} data-shl-policy-status={status.tone}>
              {status.text}
            </p>
          )}
        </section>
      )}
    </div>
  );
}
