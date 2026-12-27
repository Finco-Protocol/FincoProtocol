import { RunWord, SaveWord } from "../../frame/Words";
import { useFramed } from "../../frame/layout";
import { FundingSources, type OwnersRead, type OwnersView } from "../../frame/FundingSources";
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchSheetFields, fetchWorkspace } from "../../api";
import { useOptionalChanges } from "../../editing/ChangesProvider";
import { SOLAR_FINANCING_DRAFT_KEY } from "../../editing/saveAll";
import type { SheetFieldPayload, SheetFieldsPayload } from "../../types";
import { useDirtyTotal, useReportDirty } from "../../workflow/workflowShared";
import { validateSheetField } from "../../workflow/SheetFieldsEditor";
import { BankabilityEditor } from "../BankabilityEditor";
import { CapitalStructureSummary } from "../CapitalStructureSummary";
import type { SponsorFundingMode } from "../equityShlApi";
import { FinancingFundingSummary } from "../FinancingFundingSummary";
import { CapitalStackView } from "../FinancingViews";
import { fetchFinancingStudio } from "../financingApi";
import { InvestorsPanel } from "../InvestorsPanel";
import { SolarLayeredReview } from "../SolarLayeredReview";
import type { FinancingStudioPayload } from "../types";
import { BLOCKS, blockOf, canEdit, structured, type EditingWorkspace } from "./blockContract";
import "./financingEditing.css";
import "./financingWorkflow.css";

type SavedRead = { reloadKey: number; workspace: EditingWorkspace; fields: SheetFieldsPayload; studio: FinancingStudioPayload };
export const FINANCING_GROUP_ID = { senior: "wf-fin-senior", equity: "wf-fin-equity" } as const;

const BASIC_SENIOR = new Set([
  "debt.senior.gearing_pct",
  "debt.senior.interest_rate_pct",
  "debt.senior.tenor_years",
  "debt.senior.target_dscr",
]);
const SPONSOR_SELECTION: Record<SponsorFundingMode, string> = {
  EQUITY_ONLY: "Equity only; equity funds the remainder",
  SHARE_CAPITAL_THEN_SHL: "Equity plus shareholder loan for the remainder",
};

function seniorSizing(studio: FinancingStudioPayload): string {
  if (studio.multisenior?.active) return "Saved explicit Senior commitments";
  switch (studio.bankability.config?.sizing_mode || studio.bankability.mode) {
    case "flat_dscr_sculpted": return "DSCR sculpting, subject to the gearing cap";
    case "gearing_cap": return "Gearing-cap sizing with level principal";
    case "minimum_dscr_sculpted":
    case "frozen_excel_schedule": return "Stored reference method; not executable here";
    default: return "Existing project sizing method";
  }
}

/**
 * One Financing Inputs read fence and one shared pending store. Basic has no
 * independent mutation or writer; owned scalar and typed sponsor changes go
 * through the already-released header Review/Save transaction.
 */
export function FinancingEditing({ project, scenarioId, reloadKey, onSaved }: {
  project: string; scenarioId: string | null; reloadKey: number; onSaved: () => void;
}) {
  const store = useOptionalChanges();
  const dirtyTotal = useDirtyTotal().total;
  const [read, setRead] = useState<SavedRead | null>(null);
  const framed = useFramed();
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState("");
  const [sponsorReload, setSponsorReload] = useState(0);
  const [sponsorSelection, setSponsorSelection] = useState<{ project: string; scenarioId: string | null; mode: SponsorFundingMode | null } | null>(null);
  const reportSponsor = useCallback((mode: SponsorFundingMode | null) => setSponsorSelection({ project, scenarioId, mode }), [project, scenarioId]);
  const [owners, setOwners] = useState<{ project: string; scenarioId: string | null; view: OwnersView | null; read: OwnersRead } | null>(null);
  const reportOwners = useCallback((view: OwnersView | null, read: OwnersRead) => setOwners({ project, scenarioId, view, read }), [project, scenarioId]);
  const generation = useRef(0), live = useRef(true);
  const storeRef = useRef(store); storeRef.current = store;
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; generation.current++; };
  }, []);

  const load = useCallback(async () => {
    const mine = ++generation.current;
    setLoading(true);
    setNotice("");
    try {
      const w = await fetchWorkspace(project);
      const [fields, studio] = await Promise.all([fetchSheetFields(project, "debt"), fetchFinancingStudio(project)]);
      const fence = await fetchWorkspace(project);
      if (!w.ok || !fence.ok || !fields.ok || !studio.ok || w.project.code !== project || fence.project.code !== project
        || fields.project.code !== project || studio.project.code !== project || w.workbook.scenario_id !== scenarioId
        || fence.workbook.scenario_id !== scenarioId || studio.identity.scenario_id !== scenarioId
        || w.workbook.composite_hash !== fence.workbook.composite_hash || fields.save.content_hash !== fence.workbook.composite_hash
        || studio.identity.content_hash !== fence.workbook.composite_hash
        || fields.save.workbook_version !== fence.workbook.version || studio.identity.workbook_version !== fence.workbook.version) {
        throw new Error("Saved inputs changed or are unavailable. Reload to refresh.");
      }
      if (!live.current || mine !== generation.current) return;
      setRead({ reloadKey, workspace: fence as EditingWorkspace, fields, studio });
      const st = storeRef.current;
      // Preserve the saved value each stage was authored against; a moved
      // value is a conflict, not a silently rebased edit.
      if (st) st.rebase({ projectId: project, activeScenario: scenarioId, workbookVersion: fence.workbook.version,
        contentHash: fence.workbook.composite_hash, lastRunSnapshotId: fence.identity?.snapshot_id ?? null },
      Object.fromEntries(st.edits.filter(e => e.section === "financing").flatMap(e => {
        if (e.key === SOLAR_FINANCING_DRAFT_KEY) {
          const saved = studio.solar_review?.saved_draft?.stored;
          return typeof saved === "string" ? [[e.id, { value: saved }]] : [];
        }
        const f = fields.fields.find(x => x.field_id === e.key);
        return f ? [[e.id, { value: String(f.value ?? "") }]] : [];
      })));
    } catch (e) {
      if (live.current && mine === generation.current) setNotice(e instanceof Error ? e.message : "Read unavailable.");
    } finally { if (live.current && mine === generation.current) setLoading(false); }
  }, [project, scenarioId, reloadKey]);
  useEffect(() => { void load(); }, [load]);

  // Refresh canonical reads without resetting the shared pending changes.
  // This is the recovery step after a stale Save, not the global discard/reload.
  function reloadSavedValues() {
    setSponsorReload(n => n + 1);
    void load();
  }

  // Do not display another project's or scenario's cached financing as the
  // selected case while its canonical inputs are loading.
  const scoped = read?.studio.project.code === project && read.studio.identity.scenario_id === scenarioId ? read : null;
  const edits = store?.edits.filter(e => e.section === "financing" &&
    (scoped?.fields.fields.some(f => f.field_id === e.key) ||
      (e.key === SOLAR_FINANCING_DRAFT_KEY && scoped?.studio.solar_review?.saved_draft))) ?? [];
  useReportDirty("sheet-debt-inline", edits.length);
  if (!scoped) return <section aria-label="Financing inputs">
    <p role={notice ? "alert" : "status"}>{notice || "Loading saved financing inputs…"}</p>
    {notice && <button type="button" disabled={loading} onClick={reloadSavedValues}>Reload saved values</button>}
  </section>;

  const { workspace: w, fields, studio } = scoped;
  const refreshing = loading || scoped.reloadKey !== reloadKey || !!notice;
  const activePair = studio.multisenior?.active === true;
  const canWrite = Boolean(store && !refreshing && w.save_all?.available && studio.editable && !fields.project.protected_reference);
  const doc = fields.fields.find(f => f.field_id === "debt.bankability.configuration");
  const bankEditable = canWrite && doc?.binding_label === "bound" && !(w.save_all?.excluded ?? []).includes("debt.bankability.configuration");
  const stage = (f: SheetFieldPayload, value: string) => {
    if (!canWrite || !canEdit(f, w, fields)) return;
    store?.stage({ section: "financing", key: f.field_id, label: f.label, unit: f.unit ?? "",
      baseline: String(f.value ?? ""), value, error: validateSheetField(f, value) ?? undefined }, { coalesce: true });
  };

  const draftBaseline = studio.solar_review?.saved_draft?.stored;
  const draftEdit = store?.get("financing", SOLAR_FINANCING_DRAFT_KEY);
  const canStageSolar = canWrite && w.save_all?.sections?.includes("cells") === true
    && typeof draftBaseline === "string" && !draftEdit?.conflict;
  const stageSolar = (value: string) => {
    if (!canStageSolar || typeof draftBaseline !== "string") return;
    store?.stage({ section: "financing", key: SOLAR_FINANCING_DRAFT_KEY, label: "Fixed Solar financing draft",
      unit: "", baseline: draftBaseline, value,
      meta: { displayBaseline: draftBaseline ? "Saved draft · Run not released" : "Not set",
        displayValue: value ? "Senior → Mezzanine → SHL draft · Run not released" : "Remove draft; use existing financing" } });
  };
  const financingEdits = (store?.edits ?? []).filter(e => e.section === "financing" || e.section === "equity_shl");
  const hasSavedDraft = studio.solar_review?.saved_draft?.status === "SAVED_DRAFT" || studio.solar_review?.saved_draft?.status === "INVALID_DRAFT";
  const safeSponsorLabel = !refreshing && sponsorSelection?.project === project && sponsorSelection.scenarioId === scenarioId
    && sponsorSelection.mode ? SPONSOR_SELECTION[sponsorSelection.mode] : undefined;
  const sizing = seniorSizing(studio);
  const bankStaged = store?.get("financing", "debt.bankability.configuration");
  const amortization = studio.senior_detail_rows.find(([label]) => label === "Amortization")?.[1];
  const advancedScalars = fields.fields.filter(f => !structured(f.field_id) && !BASIC_SENIOR.has(f.field_id));

  const renderBlocks = (candidates: SheetFieldPayload[], advanced = false) => BLOCKS.map(block => {
    const fs = candidates.filter(f => blockOf(f) === block.id);
    if (!fs.length) return null;
    const pending = edits.filter(e => fs.some(f => f.field_id === e.key));
    return <fieldset key={block.id} data-financing-block={advanced ? undefined : block.id} data-financing-advanced-block={advanced ? block.id : undefined}
      data-state={pending.some(e => e.conflict || e.error) ? "error" : pending.length ? "dirty" : "clean"} disabled={refreshing || !store}>
      <legend>{framed && !advanced ? (block.id === "terms" ? "Size and interest" : "Years and cover") : block.id === "repayment" ? (advanced ? "Covenants & credit tests" : "Tenor & sizing target") : block.label}
        {pending.length ? <small role="status"> {pending.length} staged</small> : null}</legend>
      <div className="pr3b2-rows" role="group">{fs.map(f => {
        const e = store?.get("financing", f.field_id), persisted = String(f.value ?? "");
        const editable = canEdit(f, w, fields) && !!store;
        const foreign = Boolean(e && (e.conflict?.code === "SCOPE_CHANGED" || store?.identity?.projectId !== project || store.identity.activeScenario !== scenarioId));
        const value = foreign ? persisted : e?.value ?? persisted;
        const help = `pr3b2-unit-${f.field_id}`;
        return <div className="pr3b2-row" key={f.field_id} data-row-state={e?.conflict ? "conflict" : e?.error ? "invalid" : e ? "staged" : persisted === "" ? "missing" : "saved"}>
          <label className="pr3b2-label" htmlFor={`pr3b2-${f.field_id}`}>{f.label}</label>
          <span className="pr3b2-value">{editable ? <>
            {f.field_type === "select" && f.options?.length
              ? <select id={`pr3b2-${f.field_id}`} disabled={foreign} data-field-id={f.field_id} aria-describedby={help} aria-invalid={!!e?.error} value={value}
                  onChange={ev => stage(f, ev.target.value)}>
                {!f.options.includes(value) && <option value={value}>{value || "—"}</option>}
                {f.options.map(o => <option key={o} value={o}>{f.option_labels?.[o] ?? o}</option>)}</select>
              : <input id={`pr3b2-${f.field_id}`} disabled={foreign} data-field-id={f.field_id} aria-describedby={help} aria-invalid={!!e?.error}
                  autoComplete="off" inputMode="decimal" placeholder="not set" value={value} onChange={ev => stage(f, ev.target.value)} />}
            </> : <output id={`pr3b2-${f.field_id}`} data-field-id={f.field_id} data-locked-value={f.field_id}>{f.display_value ?? (persisted || "—")}</output>}</span>
          <span className="pr3b2-unit" id={help}>{f.unit}
            {!editable ? <small> · read-only: {w.save_all?.reason || f.binding_label}</small>
              : persisted === "" && !e ? <small> · not set</small> : e ? <small> · staged</small> : null}</span>
          {e?.conflict && <small className="pr3b2-msg" role="alert">{e.conflict.message}</small>}
          {e?.error && <small className="pr3b2-msg" role="alert">{e.error}</small>}
        </div>;
      })}</div>
      {pending.length > 0 && <div className="pr3b2-actions" data-block-actions={block.id}>
        <button type="button" onClick={() => { pending.forEach(e => store?.revert(e.id)); }}>Reset {block.label}</button>
        {pending.some(e => e.conflict) && !pending.some(e => e.conflict?.code === "SCOPE_CHANGED")
          && <button type="button" onClick={() => { pending.forEach(e => {
            const f = fs.find(f => f.field_id === e.key)!;
            store?.revert(e.id);
            stage(f, e.value);
          }); }}>Keep my draft against these saved values</button>}
      </div>}
    </fieldset>;
  });

  function showSolarDraft() {
    const target = document.querySelector<HTMLDetailsElement>("[data-solar-stack-review]");
    if (!target) return;
    const parent = target.closest<HTMLDetailsElement>("[data-financing-advanced]");
    if (parent) parent.open = true;
    target.open = true;
    target.querySelector<HTMLElement>("summary")?.focus();
  }

  const typed = (id: string) => String(store?.get("financing", id)?.value ?? fields.fields.find(f => f.field_id === id)?.value ?? "");
  const storage = String(w.project.project_type ?? "").toLowerCase() === "storage";
  const known = owners?.project === project && owners.scenarioId === scenarioId ? owners : null, view = known?.view ?? null;
  const noLoan = view?.draft.noSenior || storage && Number(typed("debt.senior.gearing_pct") || "1") === 0;
  return <section className="fin-workflow" aria-label="Financing inputs" data-financing-editing="true" aria-busy={loading}>
    {framed && <FundingSources studio={studio} storage={storage} loading={refreshing && !notice} changed={refreshing || dirtyTotal > 0 || Boolean(store?.edits.length)}
      owners={view} read={notice ? "FAILED" : known?.read ?? "LOADING"} onRetry={reloadSavedValues} unread={!!notice} pair={activePair}
      senior={{ none: noLoan, share: typed("debt.senior.gearing_pct"), cover: typed("debt.senior.target_dscr"),
        method: activePair ? "Two loans with fixed amounts" : (studio.bankability.config?.sizing_mode || studio.bankability.mode) === "gearing_cap" ? `The loan share: at most ${typed("debt.senior.gearing_pct") || "—"} % of the building costs` : "" }} />}
    {!framed && <FinancingFundingSummary sourcesUses={studio.sources_uses}
      workingChanges={refreshing || dirtyTotal > 0 || Boolean(store?.edits.length)}
      sizingAssumption={bankStaged ? "A lender change is staged; saved policy shown below" : sizing}
      sponsorAssumption={safeSponsorLabel} />}
    {framed && notice && <p className="wsf-alert" role="alert">{notice}</p>}
    {!framed && <div className="fin-workflow-status" data-financing-save-hint="true">
      <p role="status"><strong>{financingEdits.length ? `${financingEdits.length} staged for review`
        : studio.freshness === "STALE" ? "Saved inputs · Run to update results" : "Saved inputs"}</strong>
        <span>Use <strong><SaveWord /></strong> in the top bar to review and save both cards together. <strong><RunWord /></strong> is separate.</span></p>
      <button type="button" className="fm-btn" data-fin-reload-saved="true" disabled={loading}
        title="Read the latest saved terms without discarding staged edits." onClick={reloadSavedValues}>Reload saved values</button>
      {notice && <p className="fin-workflow-read-error" role="alert">{notice}</p>}
    </div>}
    {hasSavedDraft && <div className="fin-draft-warning" data-financing-run-blocked="true" role="status">
      <strong>Draft only · Run is blocked for this Solar Base case</strong>
      <p>The existing lenders have not been replaced. Remove the saved draft and save to run the existing financing.</p>
      <button type="button" className="fm-btn" onClick={showSolarDraft}>Review or remove Solar draft</button>
    </div>}
    <div className="fin-basic-grid" data-financing-basic="true">
      <section id={FINANCING_GROUP_ID.senior} tabIndex={-1} className="fin-group fin-basic-card pr3b2" data-fin-group="senior" aria-label="Senior loan">
        {!framed && <p className="fin-eyebrow">01 / Lender</p>}
        <h3>Senior loan</h3>
        {framed && view?.draft.noSenior ? <p className="fin-card-lead" data-loan-unused="true">Not used: the owners pay this project alone. The terms stay here for later.</p>
          : framed ? <p className="fin-card-lead">The loan share is a limit, not the amount borrowed.</p>
          : <p className="fin-card-lead">Gearing is a limit, not the amount borrowed. The sizing target is not the achieved debt-service coverage or a covenant.</p>}
        <p className="fin-authority" data-fin-senior-sizing="true" hidden={framed}><strong>{sizing}</strong>
          {amortization && !activePair && <span> · Repayment: {amortization.replace(/_/g, " ")}</span>}</p>
        {renderBlocks(fields.fields.filter(f => BASIC_SENIOR.has(f.field_id)))}
        {activePair && <p className="rcm-callout" data-multisenior-active-notice="true">
          <strong>Two saved Senior facilities are active.</strong> Their terms own rates, fees, repayment and maturity. An unchanged commitment is not proof of an unchanged service schedule.</p>}
      </section>
      <section id={FINANCING_GROUP_ID.equity} tabIndex={-1} className="fin-group fin-basic-card" data-fin-group="equity" aria-label={framed ? "Owners" : "Sponsor funding"}>
        {framed && activePair && <p className="wsf-soft" data-pair-owners="true">With two senior loans, share capital pays the rest. The choice below is kept for a project with one loan.</p>}
        <InvestorsPanel key={JSON.stringify([project, scenarioId])} project={project} reloadKey={reloadKey} termsReloadKey={reloadKey + sponsorReload} onSaved={onSaved}
          onFundingMode={reportSponsor} onOwners={framed ? reportOwners : undefined} />
      </section>
    </div>
    <details className="fin-advanced pr3b2" data-financing-advanced="true">
      <summary>{framed ? "Loan details" : "Advanced lender settings and facility availability"}</summary>
      <p className="pr3b2-note">Existing saved settings remain in force when this section is closed. Editable lender settings use the same <SaveWord />.</p>
      {renderBlocks(advancedScalars, true)}
      {!activePair && <details className="pr3b2-bank" data-fin-target="bankability" data-fin-advanced="true">
        <summary>Advanced lender terms <small>· sizing method, lender case, rates, fees and reserves</small></summary>
        <p className="pr3b2-note">Where this configuration sets a value, it takes precedence over the matching row above.</p>
        <BankabilityEditor project={project} view={studio.bankability} editable={bankEditable} rawBaseline={String(doc?.value ?? "")} />
      </details>}
      <details className="pr3b2-facilities" data-fin-target="facilities" data-fin-advanced="true">
        <summary>Senior facilities <small>· saved structure and eligibility, read-only</small></summary>
        <CapitalStructureSummary studio={studio} />
        <CapitalStackView studio={studio} />
      </details>
      {studio.solar_review && <SolarLayeredReview key={JSON.stringify([project, scenarioId, reloadKey, studio.identity.content_hash, studio.identity.workbook_version])}
        studio={studio} onStage={canStageSolar ? stageSolar : undefined}
        stagedDraft={draftEdit?.conflict ? undefined : draftEdit?.value} stageConflict={draftEdit?.conflict?.message}
        onRevert={draftEdit ? () => { store?.revert(draftEdit.id); } : undefined}
        stale={refreshing || (store?.identity != null &&
          (store.identity.projectId !== project || store.identity.activeScenario !== scenarioId ||
           store.identity.contentHash !== studio.identity.content_hash))} />}
    </details>
  </section>;
}
