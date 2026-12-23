// R02 — compact guided Revenue / PPA contract editor (successor of the WF-React-2 editor in PPAEditorView.tsx, which stays byte-identical because
// two historical cohort maps pin it exactly).  One `PPA type` dropdown, numbers-first collapsible contract summaries, `+ Add PPA`, notes last.
//
// Replaces the raw-JSON textarea.  The canonical contract payload
// (`contracts.raw`) is parsed into typed drafts; only fields the Revenue V1/V2
// authority defines as plain scalars are edited here.  Contractual index
// series, indexation timing, price rounding and CfD references are preserved
// byte-for-byte and shown read-only.  The editor never prices, indexes or
// rounds: the canonical writer validates and its verdict is displayed verbatim.

import { EditTable, type CellChange, type TableRow } from "../frame/EditTable";
import { useFramed } from "../frame/layout";
import type { PasteCheck } from "../frame/paste";
import type { StepResult } from "../frame/saveInOrder";
import { SAVE_TRIED, rememberOwnSave, useSeparateWriter, WRITER_ORDER, type CheckResult } from "../frame/writers";
import { contractCells, contractChange, contractColumns, contractsFromPaste, renameContract, type RenameMemory } from "../frame/contractTable";
import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { saveRevenueContracts } from "../api";
import { PercentInput } from "../editing/PercentInput";
import { useOptionalChanges } from "../editing/ChangesProvider";
import { sameSource, type DocumentSource } from "../editing/pendingEdits";
import { ppaBaselines, ppaStageInputs } from "../editing/ppaStaging";
import { plain } from "../productLanguage";
import { calendarFrom, dateGuidance, type DateGuidance } from "./contractDates";
import { RevenueCoveragePanel } from "./RevenueCoveragePanel";
import { CommissioningPreview } from "./CommissioningPreview";
import { operatingContractWindow, type coverageProjectBasis } from "./contractCoverage";
import { R04CapReview, useRevenuePhysicalReview } from "./R04CapReview";
import {
  applyPpaType, buildContractPayload, contractClass, countContractEdits, duplicatePpa, newRevenueStream, parseContractModel,
  ppaTypeState, PPA_TYPE_UNAVAILABLE, streamSummary, validateContractModel, type ContractModel, type PpaTypeValue, type StreamDraft,
} from "./ModelWorkflowValidation";
import {
  Field, StatusNote, WorkflowDialog, useReportDirty, useReportPending, useSingleFlight, useUnresolvedLock,
  type StatusMessage,
} from "./workflowShared";

type RevenueSave = { url: string; csrf_token: string; content_hash: string; workbook_version: string };

interface Props {
  project: string;
  protectedReference: boolean;
  contracts: Record<string, unknown>;
  save: RevenueSave;
  coverageBasis?: ReturnType<typeof coverageProjectBasis>;
  /** True while the project changed after this projection was read: its CAS identity is older than the project, so Save waits for the refresh. */
  refreshing?: boolean;
  onSaved?: () => void;
}

/** Order-independent structural equality of two JSON texts (the canonical
 *  writer re-serialises with sorted keys). */
function sameJson(a: string, b: string): boolean {
  const norm = (value: unknown): unknown => Array.isArray(value) ? value.map(norm)
    : value && typeof value === "object"
      ? Object.fromEntries(Object.keys(value as object).sort().map((k) => [k, norm((value as Record<string, unknown>)[k])]))
      : value;
  try {
    return JSON.stringify(norm(JSON.parse(a))) === JSON.stringify(norm(JSON.parse(b)));
  } catch {
    return false;
  }
}

type FreshRevenue = { ok?: boolean; contracts?: { raw?: string }; save?: RevenueSave } | null;

async function readFreshRevenue(project: string): Promise<FreshRevenue> {
  try {
    const response = await fetch(`/v2/model-react/revenue?project=${encodeURIComponent(project)}`,
      { credentials: "same-origin", headers: { Accept: "application/json" } });
    return (await response.json()) as FreshRevenue;
  } catch {
    return null;
  }
}

/** Why a contract date is not an operating-period boundary and the nearest accepted dates, one click each (the date is never rounded for the user). */
function DateHelp({ guidance, readOnly, onUse }: { guidance: DateGuidance | null; readOnly: boolean; onUse: (date: string) => void }) {
  if (!guidance) return null;
  return (
    <div className="wf-date-help" role="status" data-date-guidance="true">
      <small>{guidance.message}</small>
      {!readOnly && guidance.suggestions.map((sug, k) => (
        <button key={sug.value} type="button" className="fm-btn" data-date-suggestion={sug.value} data-date-suggestion-rank={k} onClick={() => onUse(sug.value)}>{sug.label}</button>
      ))}
    </div>
  );
}

/** A NEW contract left without a source reference records that it was entered here (never an invented external citation). */
function withSourceDefaults(model: ContractModel): ContractModel {
  return { ...model, streams: model.streams.map((st) => (st.isNew && st.source_ref.trim() === "" ? { ...st, source_ref: "Entered in FINCO workspace" } : st)) };
}

const isAnnual = (s: StreamDraft) => s.annual_amount.trim() !== "" || s.annual_unit !== "";

type EditorSnapshot = { draft: ContractModel; pctErrors: Record<string,string>; pctTexts: Record<string,string>; indexedIntent: Record<number,boolean> };
function cloneModel(model: ContractModel): ContractModel {
  return JSON.parse(JSON.stringify(model)) as ContractModel;
}

export function PpaContractsEditor({ project, protectedReference, contracts, save, coverageBasis = null, refreshing = false, onSaved }: Props) {
  const raw = typeof contracts.raw === "string" ? (contracts.raw as string) : "";
  const hasContract = contracts.active === true && raw.trim() !== "";
  const technology = String(contracts.technology ?? "");
  const projectCod = String(contracts.project_cod ?? "");
  const canPreviewCommissioning = (technology === "solar" || technology === "wind") && !protectedReference;
  const commissioning = canPreviewCommissioning ? <CommissioningPreview project={project} cod={projectCod}
    months={coverageBasis?.cod === projectCod ? coverageBasis.constructionMonths : null} savedHash={refreshing ? "" : save.content_hash} /> : null;
  const scope = plain(String(contracts.scope ?? "Project / Base case"));
  // Exact-date contracts on OD-TIME-01 may switch inside a reporting period. Only legacy mode requires row boundaries.
  const datedCalendar = String(contracts.date_authority_version ?? "") === "OD-TIME-01/v1";
  const operatingWindow = operatingContractWindow(contracts.operating_window, datedCalendar);
  const calendar = useMemo(() => datedCalendar ? null : calendarFrom(contracts), [contracts, datedCalendar]);
  // FINCO46: per-row price curves are a legacy-calendar feature; the server says so (with its typed reason) before Save.
  const curveUnsupported = contracts.price_curve_supported === false
    ? String(contracts.price_curve_unsupported_reason || "Scheduled price curves are not available on this project's calendar.").replace(/^[A-Z0-9_]+:\s*/, "")
    : null;

  const parsed = useMemo(() => (hasContract ? parseContractModel(raw) : null), [hasContract, raw]);
  const savedModel = parsed && parsed.ok ? parsed.model : null;

  // WS-2: staged contract edits live in the shell's pending-change store, so they survive moving between sections.
  const store = useOptionalChanges();
  const renames = useRef<RenameMemory>(new Map());
  const framed = useFramed();
  const storeRef = useRef(store);
  storeRef.current = store;
  // The identity this editor's draft was authored against: the staged document keeps its own binding across remounts.
  const baseToken = typeof contracts.base_token === "string" && contracts.base_token ? (contracts.base_token as string) : undefined;
  const currentSource = (): DocumentSource => ({ projectId: project, activeScenario: store?.identity?.activeScenario ?? null, contentHash: save.content_hash, ...(baseToken ? { baseToken } : {}) });
  const draftSource = useRef<DocumentSource>(store?.state.documentSources.ppa ?? currentSource());
  const [restored] = useState<EditorSnapshot|null>(() => {
    const source=store?.state.documentSources.ppa;
    if (!source || !store?.state.documents.ppa || source.projectId!==project || source.activeScenario!==(store.identity?.activeScenario ?? null)
        || !store.edits.some(e=>e.section==="ppa")) return null;
    const metadata=store.state.editorDrafts.ppa;
    if (!metadata) return null;
    try { return JSON.parse(metadata) as EditorSnapshot; } catch { return null; }
  });
  const [draft, setDraft] = useState<ContractModel | null>(() => {
    if (restored) return restored.draft;
    const source=store?.state.documentSources.ppa;
    const staged=source?.projectId===project && source.activeScenario===(store?.identity?.activeScenario ?? null) ? store?.state.documents.ppa : undefined;
    if (staged && savedModel) {
      const restored = parseContractModel(staged);
      if (restored.ok) return restored.model;
    }
    return savedModel ? cloneModel(savedModel) : null;
  });
  // True when the saved contract moved after the draft was authored: the draft is kept for review but can never be saved over the new contract.
  const [staleDraft, setStaleDraft] = useState<boolean>(() => !!store?.state.documents.ppa && !sameSource(draftSource.current, currentSource()));
  const previousRaw = useRef(raw);
  const [showErrors, setShowErrors] = useState(false);
  const [status, setStatus] = useState<StatusMessage | null>(null);
  const [inFlight, setInFlight] = useState(false);
  // A verified POST may precede the shell's fresh read. Do not let a second edit acquire the old document binding.
  const [awaitingFromHash, setAwaitingFromHash] = useState<string|null>(null);
  const waitingForReadback = awaitingFromHash!==null && awaitingFromHash===save.content_hash;
  useEffect(()=>{ if (awaitingFromHash!==null && awaitingFromHash!==save.content_hash) setAwaitingFromHash(null); },[awaitingFromHash,save.content_hash]);
  const [removeIndex, setRemoveIndex] = useState<number | null>(null);
  const [lockedByUnknown, setLockedByUnknown] = useUnresolvedLock("revenue-ppa");
  const [creating, setCreating] = useState(false);
  // Entry errors and typed text survive in-app navigation; invalid fields have no canonical ratio; keyed `${stream}.${field}`.
  const [pctErrors, setPctErrors] = useState<Record<string, string>>(restored?.pctErrors ?? {});
  const [pctTexts,setPctTexts] = useState<Record<string,string>>(restored?.pctTexts ?? {});
  // Presentation state only (never serialised): a contract the user switched to "Indexed PPA" and has not given a rate yet, collapsed summaries, notes.
  const [indexedIntent, setIndexedIntent] = useState<Record<number, boolean>>(restored?.indexedIntent ?? {});
  const [collapsed, setCollapsed] = useState<Record<number, boolean>>({});
  const [showNotes, setShowNotes] = useState(false);
  const reviewErrors = () => ({ ...pctErrors, ...Object.fromEntries((draft?.streams ?? []).flatMap((stream,i) =>
    indexedIntent[i] && !(Number(stream.indexation_rate)>0) ? [[i+".indexation_rate","Enter an index above zero or choose Fixed."]] : [])) });
  const editorSnapshot = () => JSON.stringify({draft,pctErrors,pctTexts,indexedIntent});

  /** The draft this editor last put into the shared store. */
  const published = useRef<string | null>(store?.state.editorDrafts.ppa ?? null);
  // New workspace: this editor stays open while other pages are saved. The contracts did not change then, so the next edit (and an open
  // one) belongs to the version now shown; a changed contract is handled below (this
  // runs first, while `previousRaw` is still the contract the draft started from) and stays a conflict.
  const sourceHash = useRef(save.content_hash);
  useEffect(() => {
    if (!framed || sourceHash.current === save.content_hash) return;
    sourceHash.current = save.content_hash;
    const live = storeRef.current;
    if (staleDraft || !savedModel || !draft || !live || !sameJson(previousRaw.current, raw)) return;
    draftSource.current = currentSource();
    if (!live.edits.some((e) => e.section === "ppa")) return;
    const filled = withSourceDefaults(draft);
    const inputs = ppaStageInputs(savedModel, filled, reviewErrors());
    const snapshot = editorSnapshot();
    live.replaceSection("ppa", inputs);
    published.current = inputs.length ? snapshot : null;
    live.setDocument("ppa", inputs.length ? buildContractPayload(raw, filled) : null, draftSource.current, snapshot);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [framed, save.content_hash]);

  // A new persisted payload (after a Save, a scenario switch or a reload) resets
  // the editor to the server-authoritative state.
  const mounted = useRef(false);
  useEffect(() => {
    const live = storeRef.current;
    const staged = live ? live.edits.filter((e) => e.section === "ppa") : [];
    if (!mounted.current) {
      // First mount keeps a draft restored from the store; otherwise it starts from the saved contract.
      mounted.current = true;
      setLockedByUnknown(false);
      return;
    }
    if (live && live.identity && staged.length > 0 && savedModel && draft) {
      if (sameJson(previousRaw.current, raw)) {
        // Only the identity moved (another section was saved): the contract itself is unchanged, so the staged document is re-bound to the new version.
        previousRaw.current = raw;
        draftSource.current = currentSource();
        setStaleDraft(false);
        const inputs = ppaStageInputs(savedModel, withSourceDefaults(draft), reviewErrors());
        live.replaceSection("ppa", inputs);
        const snapshot = editorSnapshot();
        published.current = inputs.length ? snapshot : null;
        live.setDocument("ppa", inputs.length ? buildContractPayload(raw, withSourceDefaults(draft)) : null, draftSource.current, snapshot);
        return;
      }
      // The saved contract moved while edits were staged: keep the draft, flag the edits (never a silent rebase), and never save it over the new contract.
      previousRaw.current = raw;
      setStaleDraft(true);
      live.rebase(live.identity, ppaBaselines(savedModel, staged));
      return;
    }
    previousRaw.current = raw;
    draftSource.current = currentSource();
    setStaleDraft(false);
    setDraft(savedModel ? cloneModel(savedModel) : null);
    setShowErrors(false);
    setLockedByUnknown(false);
    setCreating(false);
    setPctErrors({}); setPctTexts({});
    setIndexedIntent({});
    setCollapsed({});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [raw]);

  // The header's Save was refused because a value is missing or wrong: show every one of them.
  useEffect(() => {
    if (!framed) return undefined;
    const show = () => setShowErrors(true);
    window.addEventListener(SAVE_TRIED, show);
    return () => window.removeEventListener(SAVE_TRIED, show);
  }, [framed]);

  // New workspace: Undo, Redo and the list of changes act on the shared store. When its contracts are no longer the ones this editor
  // published, the editor shows what the store holds.
  const storedDraft = store?.state.editorDrafts.ppa ?? null;
  useEffect(() => {
    if (!framed || !mounted.current || storedDraft === published.current || creating || staleDraft || !savedModel) return;
    if (storeRef.current?.identity?.contentHash !== save.content_hash) return;     // just saved: the read of the new version follows
    published.current = storedDraft;
    let back: EditorSnapshot = { draft: cloneModel(savedModel), pctErrors: {}, pctTexts: {}, indexedIntent: {} };
    if (storedDraft !== null) { try { back = JSON.parse(storedDraft) as EditorSnapshot; } catch { return; } }
    setDraft(back.draft); setPctErrors(back.pctErrors); setPctTexts(back.pctTexts); setIndexedIntent(back.indexedIntent);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storedDraft]);

  // Mirror the draft into the pending-change store: the field list for review and the exact contract document for Save All.
  useEffect(() => {
    const live = storeRef.current;
    if (!live || !savedModel || !draft || creating || staleDraft) return;      // a stale draft is never re-serialised onto the new contract
    const filled = withSourceDefaults(draft);
    const inputs = ppaStageInputs(savedModel, filled, reviewErrors());
    live.replaceSection("ppa", inputs);
    const snapshot = editorSnapshot();
    published.current = inputs.length ? snapshot : null;
    live.setDocument("ppa", inputs.length ? buildContractPayload(raw, filled) : null, draftSource.current, snapshot);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft, pctErrors, pctTexts, indexedIntent]);

  // The shell learned a newer project identity (for example after a refused Save All) than this projection: read the saved contract again.
  const identityHash = store?.identity?.contentHash ?? null;
  const refetchedFor = useRef<string | null>(null);
  useEffect(() => {
    if (!identityHash || identityHash === save.content_hash || refetchedFor.current === identityHash || !store?.edits.some((e) => e.section === "ppa")) return;
    refetchedFor.current = identityHash;
    onSaved?.();
  }, [identityHash, save.content_hash]);   // eslint-disable-line react-hooks/exhaustive-deps

  const discardStale = () => {
    storeRef.current?.revertSection("ppa");
    previousRaw.current = raw;
    draftSource.current = currentSource();
    setDraft(savedModel ? cloneModel(savedModel) : null);
    setStaleDraft(false);
    setPctErrors({}); setPctTexts({});
    setIndexedIntent({});
    setShowErrors(false);
  };

  const errors = useMemo(() => (draft ? validateContractModel(withSourceDefaults(draft)) : {}), [draft]);
  const editCount = savedModel && draft ? countContractEdits(savedModel, draft) : creating && draft ? 1 : 0;
  useReportDirty("revenue-ppa", editCount);
  useReportPending("revenue-ppa", inFlight || lockedByUnknown);
  const singleFlight = useSingleFlight();
  const readOnly = protectedReference || inFlight || lockedByUnknown || staleDraft || waitingForReadback;
  const physicalReviewJson = useMemo(() => {
    if (protectedReference || refreshing || staleDraft || lockedByUnknown || waitingForReadback || !draft?.streams.some(isAnnual) ||
        Object.keys(pctErrors).length || Object.keys(validateContractModel(withSourceDefaults(draft))).length ||
        draft.streams.some((s,i)=>indexedIntent[i] && !(Number(s.indexation_rate)>0))) return null;
    const source=creating ? JSON.stringify({version:2,technology,indexation_basis:"OPERATING_YEAR",streams:[]}) : raw;
    return buildContractPayload(source,withSourceDefaults(draft));
  },[draft,raw,creating,technology,protectedReference,refreshing,staleDraft,lockedByUnknown,waitingForReadback,pctErrors,indexedIntent]);
  const physicalReview=useRevenuePhysicalReview({project,csrfToken:save.csrf_token,contentHash:save.content_hash,contractsJson:physicalReviewJson});
  const proof=physicalReview.result?.kind==="ok" && physicalReview.result.applicable && !physicalReview.result.stale
    ? physicalReview.result.review : null;

  /** "Indexed PPA" chosen but no rate above 0 yet: a presentation-level refusal (the canonical parser still validates every saved value). */
  const intentErrors = (model: ContractModel): Record<string, string> => Object.fromEntries(
    model.streams.flatMap((st, i) => (indexedIntent[i] && !(Number(st.indexation_rate) > 0) ? [[`streams.${i}.indexation_rate`, "An Indexed PPA needs an indexation rate above 0 (or choose Fixed tariff)."]] : [])));

  const update = (index: number, patch: Partial<StreamDraft>) => {
    setDraft((prev) => prev ? { ...prev, streams: prev.streams.map((s, i) => (i === index ? { ...s, ...patch } : s)) } : prev);
    setStatus(null);
  };

  const notNow: StepResult = { kind: "refused", message: "The contracts are being read again. Try again in a moment." };
  const submit = async (model: ContractModel, originalRaw: string): Promise<StepResult> => await singleFlight(() => runSubmit(model, originalRaw)) ?? notNow;
  const submitted = useRef<string | null>(null);

  const runSubmit = async (model: ContractModel, originalRaw: string): Promise<StepResult> => {
    if (lockedByUnknown || refreshing || staleDraft || waitingForReadback) return notNow;      // never submit an identity older than the project, nor a draft authored against an older contract; the typed draft stays untouched
    setShowErrors(true);
    // A NEW contract left without a source reference records that it was entered here (never an invented external citation).
    const filled = withSourceDefaults(model);
    const problems = { ...validateContractModel(filled), ...intentErrors(filled), ...Object.fromEntries(Object.entries(pctErrors).map(([k, v]) => [`streams.${k}`, v])) };
    if (Object.keys(problems).length) {
      setStatus({ tone: "error", text: (problems.coverage ? problems.coverage + " " : "") + `Fix ${Object.keys(problems).length} highlighted field(s) before saving. Nothing was saved.` });
      return { kind: "refused", message: problems.coverage ?? `${Object.keys(problems).length} contract value(s) to fix.` };
    }
    const payload = buildContractPayload(originalRaw, filled);
    if (payload === null) {
      setStatus({ tone: "error", text: "The saved contract data could not be read; reload and try again." });
      return { kind: "refused", message: "The saved contracts could not be read." };
    }
    submitted.current = payload;
    setInFlight(true);
    setStatus(null);
    const result = await saveRevenueContracts({
      saveUrl: save.url, project, csrfToken: save.csrf_token, contentHash: save.content_hash, contractsJson: payload,
      baseToken: draftSource.current.baseToken ?? baseToken,
    });
    if ("kind" in result) {
      setLockedByUnknown(true);
      setStatus({ tone: "conflict", text: result.message });
      setInFlight(false);
      return { kind: "unknown", message: result.message };
    }
    if (!result.ok) {
      // A refusal changed nothing; the typed draft stays on screen.
      submitted.current = null;
      setStatus({ tone: "error", text: result.message });
      setInFlight(false);
      return { kind: "refused", message: result.message };
    }
    // A clean redirect alone is not proof: reconcile against the fresh projection.
    const fresh = await readFreshRevenue(project);
    const freshRaw = fresh?.ok === true && typeof fresh.contracts?.raw === "string" ? fresh.contracts.raw : null;
    setInFlight(false);
    if (freshRaw !== null && fresh?.save && fresh.save.content_hash !== save.content_hash) { setAwaitingFromHash(save.content_hash); storeRef.current?.revertSection("ppa"); }   // saved by this editor's own writer: the staged copy is no longer pending
    const newHash = fresh?.save?.content_hash;
    if (freshRaw !== null && fresh?.save && fresh.save.content_hash !== save.content_hash) rememberOwnSave(newHash);
    if (freshRaw !== null && fresh?.save && fresh.save.content_hash !== save.content_hash && sameJson(freshRaw, payload)) {
      setStatus({ tone: "ok", text: "Contracts saved atomically and verified in the fresh projection. The project is now newer than the Last Run (results outdated); the model was not run." });
      submitted.current = null;
      onSaved?.();
      return { kind: "saved", hash: newHash };
    } else if (freshRaw !== null && fresh?.save && fresh.save.content_hash !== save.content_hash) {
      setStatus({ tone: "conflict", text: "Contracts were saved, but the saved data differs from what was submitted (the server normalised it). Review the reloaded values before continuing; the model was not run." });
      submitted.current = null;
      onSaved?.();
      return { kind: "saved", hash: newHash };
    } else {
      setLockedByUnknown(true);
      setStatus({ tone: "conflict", text: "The save outcome is UNKNOWN: the server answered but the saved project could not confirm it. Reload to reconcile - your edits are preserved and nothing was re-submitted." });
      return { kind: "unknown", message: "The saved contracts could not be read back." };
    }
  };

  // Saved contracts travel with the shared changes. A first contract table is a new document with its own writer.
  const firstBook = JSON.stringify({ version: 2, technology, indexation_basis: "OPERATING_YEAR", streams: [] });
  const checkFirst = async (): Promise<CheckResult> => {
    const fresh = await readFreshRevenue(project);
    if (fresh?.ok !== true || !fresh.save) return { kind: "unknown", message: "The saved contracts could not be read." };
    setLockedByUnknown(false); setStatus(null);
    if (submitted.current !== null && typeof fresh.contracts?.raw === "string" && sameJson(fresh.contracts.raw, submitted.current)) {
      submitted.current = null;
      rememberOwnSave(fresh.save.content_hash); onSaved?.();
      return { kind: "saved", hash: fresh.save.content_hash };
    }
    submitted.current = null;
    return { kind: "not_saved", message: hasContract ? "The Revenue page shows the contracts that are saved now." : undefined };
  };
  // The project can be read again before the lost answer was checked. The table then exists already, and the check still has to find this part.
  useSeparateWriter(framed && (!hasContract || submitted.current !== null) && !protectedReference ? {
    key: "revenue-ppa", label: "Revenue", order: WRITER_ORDER.contracts, dirty: creating && draft !== null, hash: refreshing ? null : save.content_hash,
    save: () => draft ? submit(draft, firstBook) : Promise.resolve(notNow), check: checkFirst,
  } : null);

  // ── no contract book yet ──
  if (!hasContract) {
    const canCreate = (technology === "solar" || technology === "wind") && !protectedReference;
    const seed = (kind:"ppa"|"merchant"): ContractModel => ({
      version: 2, technology,
      streams: [newRevenueStream([], operatingWindow, kind)],
      preservedKeys: [[]],
    });
    return (
      <section className="fm-card fm-section wf-section" aria-label="Revenue and PPA contracts" data-ppa-editor="empty">
        <div className="fm-card-title">{framed ? <h2>Contracts</h2> : <h3>Revenue &amp; PPA contracts</h3>}<span>{scope}</span></div>
        {framed && canCreate ? !creating && <p className="wsf-empty">No contracts yet. The project uses one price until you add one.</p>
        : <div className="fm-banner" role="note">
          <span className="fm-demo-label">NO CONTRACT BOOK</span>
          <span className="fm-banner-copy">{technology === "solar" || technology === "wind" ?
            "Without an explicit contract book, this project uses its single-price PPA inputs. Creating a book replaces that pricing on the next Run." :
            technology === "storage" || technology === "bess" ? "The Solar/Wind contract writer does not apply to Storage. Discharge receipts alone are not the net margin; charging energy and operating costs must be considered separately." :
            "Guided energy contracts do not apply to this technology."}</span>
        </div>}
        {canCreate && !creating && (
          <button type="button" className="fm-btn fm-btn-primary" onClick={() => { setDraft(seed("ppa")); setCreating(true); setShowErrors(false); }}>
            {framed ? "Add contract" : "Define a PPA contract"}
          </button>
        )}
        {canCreate && !creating && <button type="button" className="fm-btn" data-define-merchant="true"
          onClick={() => {setDraft(seed("merchant")); setCreating(true); setShowErrors(false);}}>{framed ? "Add market sale" : "Define a Merchant sale"}</button>}
        {!canCreate && <p className="fm-info-note">{protectedReference
          ? "Templates are read-only. Start a project from this template to define contracts."
          : "Guided contract creation is available for Solar and Wind projects."}</p>}
        {creating && draft && renderEditor(draft, true)}
        {commissioning}
        <p className="fm-info-note" data-ppa-release-limits="true" hidden={framed}>
          Solar and Wind support physical PPAs, explicit Merchant sales and two-way CfDs backed by a Merchant reference. Period revenue appears in Statements after a Run; this editor does not price the draft.
        </p>
      </section>
    );
  }

  if (parsed && !parsed.ok) {
    return (
      <section className="fm-card fm-section wf-section" aria-label="Revenue and PPA contracts" data-ppa-editor="readonly">
        <div className="fm-card-title">{framed ? <h2>Contracts</h2> : <h3>Revenue &amp; PPA contracts</h3>}<span>{scope}</span></div>
        <div className="fm-banner" role="note">
          <span className="fm-demo-label">READ ONLY</span>
          <span className="fm-banner-copy">{parsed.message} Nothing was changed; correct the stored contract data before editing.</span>
        </div>
        <details><summary>Show the stored contract payload</summary>
          <pre className="fm-mono wf-table-wrap">{JSON.stringify(JSON.parse(raw), null, 2)}</pre></details>
      </section>
    );
  }

  function renderEditor(model: ContractModel, isCreate: boolean) {
    const intent = intentErrors(model);
    const err = (i: number, field: string) => (showErrors ? (pctErrors[`${i}.${field}`] ?? intent[`streams.${i}.${field}`] ?? errors[`streams.${i}.${field}`]) : undefined);
    // PPA contracts first, then the preserved non-PPA streams (Merchant / CfD) under their own heading; indices always address model.streams.
    const order = [...model.streams.keys()].sort((a, b) => Number(model.streams[a].type !== "ppa") - Number(model.streams[b].type !== "ppa") || a - b);
    const add = (kind:"ppa"|"merchant"|"cfd") => setDraft(prev => prev ? { ...prev, streams:[...prev.streams,newRevenueStream(prev.streams,operatingWindow,kind)],preservedKeys:[...prev.preservedKeys,[]]}:prev);
    const firstOther = order.find((k) => model.streams[k].type !== "ppa");
    const setPct = (i: number, field: "volume_share" | "indexation_rate") => (r: { canonical?: string; error?: string }, typed:string) => {
      setPctTexts(prev=>{const out={...prev}; if(r.error) out[i+"."+field]=typed; else delete out[i+"."+field]; return out;});
      setPctErrors((prev) => { const next = { ...prev }; if (r.error) next[`${i}.${field}`] = r.error; else delete next[`${i}.${field}`]; return next; });
      // Never retain an old accepted ratio as a submit candidate after an invalid edit.
      update(i, { [field]: r.canonical ?? "" } as Partial<StreamDraft>);
    };
    const clearPercent = (i:number, field:"volume_share"|"indexation_rate") => {
      const omit=(prev:Record<string,string>)=>{const next={...prev}; delete next[i+"."+field]; return next;};
      setPctErrors(omit); setPctTexts(omit);
    };
    const baseRaw = isCreate ? firstBook : raw;
    const chooseType = (i: number) => (choice: PpaTypeValue) => {
      const s = model.streams[i];
      const patch = applyPpaType(s, model.preservedKeys[i] ?? [], model.version, choice, curveUnsupported);
      if (patch === null) return;
      if (choice==="fixed" || choice==="scheduled") clearPercent(i,"indexation_rate");
      setIndexedIntent((prev) => ({ ...prev, [i]: choice === "indexed" }));
      update(i, patch);
    };
    /** The terms of one contract. In the new workspace the table holds the main ones, so they are not repeated here. */
    const contractBody = (i: number) => {
      const s = model.streams[i];
      const preserved = model.preservedKeys[i] ?? [];
      const pid = `ppa-${i}`;
      const typeState = ppaTypeState(s, preserved, model.version, indexedIntent[i] === true, curveUnsupported);
      const choose = chooseType(i);
      return (
        <>
              {typeState.value !== null && (
                <div className="wf-ppa-type" data-ppa-type-block="true">
                  <Field id={`${pid}-type`} label="PPA type" error={undefined}>
                    {(p) => (
                      <select {...p} className="fm-input" value={typeState.value ?? "fixed"} disabled={readOnly || !typeState.editable} data-ppa-type-select="true"
                              onChange={(e) => choose(e.target.value as PpaTypeValue)}>
                        <option value="fixed" disabled={!typeState.allowed.fixed.ok && typeState.value !== "fixed"}>Fixed tariff</option>
                        <option value="indexed" disabled={!typeState.allowed.indexed.ok && typeState.value !== "indexed"}>Indexed PPA</option>
                        <option value="scheduled" disabled={!typeState.allowed.scheduled.ok && typeState.value !== "scheduled"}>Scheduled / price curve</option>
                        {PPA_TYPE_UNAVAILABLE.map((u) => <option key={u.label} value={`unavailable:${u.label}`} disabled>{`${u.label} (not active)`}</option>)}
                      </select>
                    )}
                  </Field>
                  {(typeState.reason ?? typeState.allowed.scheduled.reason) && (
                    <small className="wf-hint" data-ppa-type-reason="true">{typeState.reason ?? typeState.allowed.scheduled.reason}</small>
                  )}
                </div>
              )}
              {framed && !isAnnual(s) && (["start_date", "end_date"] as const).map((field) => <DateHelp key={field} readOnly={readOnly}
                guidance={dateGuidance(field, s.start_date, s.end_date, calendar)} onUse={(d) => update(i, { [field]: d })} />)}
              <div className="wf-grid ws2-ppa-basic">
                {!framed && <>
                <Field id={`${pid}-start`} label="Start date" unit="YYYY-MM-DD" error={err(i, "start_date")}>
                  {(p) => <><input {...p} className="fm-input" inputMode="numeric" placeholder="YYYY-MM-DD" value={s.start_date} disabled={readOnly} onChange={(e) => update(i, { start_date: e.target.value })} />
                    <DateHelp guidance={isAnnual(s) ? null : dateGuidance("start_date", s.start_date, s.end_date, calendar)} readOnly={readOnly} onUse={(d) => update(i, { start_date: d })} /></>}
                </Field>
                <Field id={`${pid}-end`} label="End date" unit="YYYY-MM-DD, exclusive" error={err(i, "end_date")}>
                  {(p) => <><input {...p} className="fm-input" inputMode="numeric" placeholder="YYYY-MM-DD" value={s.end_date} disabled={readOnly} onChange={(e) => update(i, { end_date: e.target.value })} />
                    <DateHelp guidance={isAnnual(s) ? null : dateGuidance("end_date", s.start_date, s.end_date, calendar)} readOnly={readOnly} onUse={(d) => update(i, { end_date: d })} /></>}
                </Field>
                {s.type === "ppa" && !s.curve && (technology === "solar" || technology === "wind") && (
                  <Field id={`${pid}-qmode`} label="Contract volume basis" error={undefined}>
                    {(p) => (
                      <select {...p} className="fm-input" value={s.annual_amount.trim() !== "" || s.annual_unit !== "" ? "annual" : "share"} disabled={readOnly} data-ppa-quantity-mode="true"
                              onChange={(e) => {clearPercent(i,"volume_share"); update(i, e.target.value === "annual"
                                ? { volume_share: "", annual_amount: "", annual_unit: "MWh" }
                                : { annual_amount: "", annual_unit: "", volume_share: "" });}}>
                        <option value="share">Share of generation (%)</option>
                        <option value="annual" disabled={model.version!==2}>Fixed annual quantity (MWh / GWh)</option>
                      </select>
                    )}
                  </Field>
                )}
                {s.type==="merchant" && <Field id={`${pid}-allocation`} label="Merchant allocation" error={undefined}>
                  {p=><select {...p} className="fm-input" disabled={readOnly} value={s.merchantVolume ?? (s.volume_share===""?"residual":"share")} onChange={e=>{clearPercent(i,"volume_share");update(i,{merchantVolume:e.target.value==="residual"?"residual":"share",volume_share:""});}}>
                    <option value="share">Explicit share of generation</option><option value="residual">Remaining physical generation only</option></select>}</Field>}
                </>}
                {s.type==="cfd" && <Field id={`${pid}-reference`} label="Physical Merchant reference" error={err(i,"reference_stream_id")} hint="Financial settlement only. This hedge does not sell more electricity.">
                  {p=><select {...p} className="fm-input" value={s.reference_stream_id ?? ""} disabled={readOnly || (!s.isNew && preserved.includes("reference_stream_id"))} onChange={e=>update(i,{reference_stream_id:e.target.value})}>
                    <option value="">Choose Merchant sale</option>{model.streams.filter(r=>r.type==="merchant").map((r,j)=><option key={j} value={r.id}>{r.id}</option>)}</select>}</Field>}
                {!framed && <>
                {isAnnual(s) ? (
                  <>
                    <Field id={`${pid}-qty`} label="Annual quantity" unit="per contract year, exact decimal" error={err(i, "annual_amount")}>
                      {(p) => <input {...p} className="fm-input" inputMode="decimal" value={s.annual_amount} disabled={readOnly} data-ppa-annual-amount="true"
                                     onChange={(e) => update(i, { annual_amount: e.target.value })} />}
                    </Field>
                    <Field id={`${pid}-unit`} label="Quantity unit" error={err(i, "annual_unit")}>
                      {(p) => (
                        <select {...p} className="fm-input" value={s.annual_unit} disabled={readOnly} data-ppa-annual-unit="true" onChange={(e) => update(i, { annual_unit: e.target.value })}>
                          <option value="MWh">MWh / year</option><option value="GWh">GWh / year</option>
                        </select>
                      )}
                    </Field>
                  </>
                ) : (
                <Field id={`${pid}-share`} label={s.type==="cfd"?"Hedge notional share":"Contracted volume share"} unit="%, 0–100" error={err(i, "volume_share")} hint={s.type==="merchant" && s.merchantVolume==="residual" ? "Only what remains after explicit physical sales." : undefined}>
                  {(p) => <PercentInput id={p.id} canonical={s.volume_share} invalidText={pctTexts[i+".volume_share"]} allowEmpty={s.type === "merchant" && s.merchantVolume==="residual"} disabled={readOnly || (s.type==="merchant" && s.merchantVolume==="residual")}
                                        describedBy={p["aria-describedby"]} invalid={p["aria-invalid"]} onChange={setPct(i, "volume_share")} />}
                </Field>
                )}
                <Field id={`${pid}-price`} label={s.type==="cfd"?"Fixed strike":s.type==="merchant"?"Merchant reference price":s.curve ? "Base tariff (reference)" : "Tariff"} unit="€/MWh" error={err(i, "price_eur_mwh")}>
                  {(p) => <input {...p} className="fm-input" inputMode="decimal" value={s.price_eur_mwh} disabled={readOnly} onChange={(e) => update(i, { price_eur_mwh: e.target.value })} />}
                </Field>
                <Field id={`${pid}-idx`} label="Indexation rate" unit="% per operating year, e.g. 2" error={err(i, "indexation_rate")}>
                  {(p) => <PercentInput id={p.id} canonical={s.indexation_rate} invalidText={pctTexts[i+".indexation_rate"]} disabled={readOnly || s.curve !== null || s.type==="cfd"}
                                        describedBy={p["aria-describedby"]} invalid={p["aria-invalid"]} onChange={setPct(i, "indexation_rate")} />}
                </Field>
                </>}
                {s.type === "merchant" && (
                  <Field id={`${pid}-capture`} label="Capture rate" unit="0–1, blank uses 1" error={err(i, "capture_rate")}>
                    {(p) => <input {...p} className="fm-input" inputMode="decimal" value={s.capture_rate} disabled={readOnly} onChange={(e) => update(i, { capture_rate: e.target.value })} />}
                  </Field>
                )}
              </div>
              {s.type==="ppa" && (Number(s.indexation_rate)>0 || preserved.includes("indexation_timing") || preserved.includes("index_series")) &&
                <p className="wf-hint">{preserved.includes("indexation_timing") ? "This contract uses its saved date-specific review rules. A new operating year does not by itself establish the review date." :
                    "Operating-year indexation is relative to the project, not the first year of this PPA. A later PPA can therefore open above its base tariff."}</p>}
              {s.type==="cfd" && <p className="wf-hint">Two-way settlement against the referenced market price: a price above the strike can create a payment, not a second power sale.</p>}
              <details className="ws2-ppa-advanced" data-ppa-advanced="true">
                <summary>{framed ? "Source" : "Advanced: contract identity and source reference"}</summary>
                <div className="wf-grid">
                  {!framed && <Field id={`${pid}-id`} label="Contract identity" error={err(i, "id")} hint={s.isNew ? "Generated automatically; change it only if you need a specific reference." : "The identity is a fixed reference; change it only if nothing else depends on it."}>
                    {(p) => <input {...p} className="fm-input" value={s.id} disabled={readOnly} onChange={(e) => update(i, { id: e.target.value })} />}
                  </Field>}
                  <Field id={`${pid}-ref`} label="Source reference" error={err(i, "source_ref")} hint="Optional for a new contract.">
                    {(p) => <input {...p} className="fm-input" value={s.source_ref} disabled={readOnly} onChange={(e) => update(i, { source_ref: e.target.value })} />}
                  </Field>
                </div>
              </details>
              {preserved.length > 0 && (
                <p className="wf-readonly-keys" data-preserved-keys={preserved.join(",")}>
                  Preserved read-only: {preserved.map((k) => k.replace(/_/g, " ")).join(", ")}. These terms are carried over unchanged;
                  they cannot be edited in this view.
                </p>
              )}
              {s.curve && renderCurve(i, s)}
              {!s.curve && !curveUnsupported && model.version === 2 && s.type === "ppa" && preserved.length === 0 && !model.streams.some(isAnnual) && (
                <button type="button" className="fm-btn" disabled={readOnly} onClick={() => choose("scheduled")}>
                  Switch to a scheduled price curve
                </button>
              )}
        </>
      );
    };
    return (
      <>
        <StatusNote status={status} />
        {protectedReference && <div className="fm-banner" role="note"><span className="fm-demo-label">READ-ONLY TEMPLATE</span><span className="fm-banner-copy">Read-only. Start a project from this template to edit contracts.</span></div>}
        {lockedByUnknown && <div className="fm-banner" role="alert"><span className="fm-demo-label">RECONCILE</span><span className="fm-banner-copy">The last save outcome is unknown. Reload the workspace before editing again.</span></div>}
        <details className="wf-ppa-unavailable" data-ppa-unavailable="true" hidden={framed}>
          <summary>PPA types not active yet</summary>
          <ul>{PPA_TYPE_UNAVAILABLE.map((u) => <li key={u.label}><strong>{u.label}</strong>: {u.reason}</li>)}</ul>
        </details>
        {!framed && <div className="wf-ppa-toolbar">
          <button type="button" className="fm-btn fm-btn-primary" disabled={readOnly || model.streams.length >= 24} data-ppa-add="true"
                  onClick={() => add("ppa")}>
            + Add PPA
          </button>
          <button type="button" className="fm-btn" disabled={readOnly || model.streams.length >= 24} data-add-merchant="true" onClick={()=>add("merchant")}>+ Add Merchant</button>
          <button type="button" className="fm-btn" disabled={readOnly || model.streams.length >= 24 || model.streams.some(isAnnual) || !model.streams.some(s=>s.type==="merchant")} data-add-cfd="true" onClick={()=>add("cfd")}>+ Add two-way CfD</button>
          {model.streams.some(isAnnual) ? <small>Fixed annual quantities do not support CfD overlays.</small> : !model.streams.some(s=>s.type==="merchant") && <small>Add a physical Merchant sale before a CfD.</small>}
        </div>}
        {framed && renderTable(model, order, add, contractBody, err)}
        <RevenueCoveragePanel streams={model.streams} horizon={operatingWindow} projectCod={projectCod}
          grossAnnualBasis={refreshing || staleDraft ? null : coverageBasis?.grossAnnualMWh ?? null} physicalReview={proof} />
        {!framed && order.map((i) => {
          const s = model.streams[i];
          const preserved = model.preservedKeys[i] ?? [];
          const klass = contractClass(s, preserved);
          const isCollapsed = collapsed[i] === true;
          return (
            <Fragment key={s.uiKey ?? s.id}>
            {i === firstOther && <p className="wf-group-head" data-ppa-other-streams="true">Market sales and financial overlays</p>}
            <div className="wf-stream" data-ppa-stream={s.id} data-contract-class={klass}>
              <div className="wf-stream-head">
                <strong>{s.id || "New contract"} <span className="wf-class" data-contract-class-label={klass}>{klass}</span>
                  {s.isNew && <span className="wf-class" data-ppa-new="true"> New</span>}</strong>
                <span className="wf-stream-actions">
                  <button type="button" className="fm-btn" aria-expanded={!isCollapsed} aria-label={`${isCollapsed ? "Expand" : "Collapse"} contract ${s.id || i + 1}`}
                          onClick={() => setCollapsed((prev) => ({ ...prev, [i]: !isCollapsed }))}>{isCollapsed ? "Expand" : "Collapse"}</button>
                  {duplicatePpa(model.streams, s, preserved) && (
                    <button type="button" className="fm-btn" disabled={readOnly || model.streams.length >= 24} aria-label={`Duplicate contract ${s.id || i + 1}`} data-ppa-duplicate="true"
                            onClick={() => { const copy = duplicatePpa(model.streams, s, preserved); if (copy) setDraft((prev) => prev ? { ...prev, streams: [...prev.streams, copy], preservedKeys: [...prev.preservedKeys, []] } : prev); }}>Duplicate</button>
                  )}
                  <button type="button" className="fm-btn" disabled={readOnly || model.streams.length <= 1}
                          aria-label={`Remove contract ${s.id || i + 1}`} onClick={() => setRemoveIndex(i)}>Remove</button>
                </span>
              </div>
              <p className="wf-stream-summary" data-ppa-summary="true">{streamSummary(s, klass)}</p>
              <div className="wf-stream-body" hidden={isCollapsed}>
              {contractBody(i)}
              </div>
            </div>
            </Fragment>
          );
        })}
        {model.streams.some(isAnnual) && !protectedReference && (
          <R04CapReview contractsJson={physicalReviewJson} result={physicalReview.result} pending={physicalReview.pending} />
        )}
        <div className="fm-toolbar wf-toolbar" style={{ flexWrap: "wrap" }}>
          {!framed && <button type="button" className="fm-btn fm-btn-primary" disabled={readOnly || refreshing || (!isCreate && editCount === 0)}
                  data-ppa-save="true" onClick={() => void submit(model, baseRaw)}>
            Save contracts{editCount ? ` (${editCount} edit${editCount === 1 ? "" : "s"})` : ""}
          </button>}
          {(!framed || isCreate) && <button type="button" className="fm-btn" disabled={inFlight || (!isCreate && editCount === 0)}
                  onClick={() => { if (isCreate) { setCreating(false); setDraft(null); } else if (savedModel) setDraft(cloneModel(savedModel)); setPctErrors({}); setPctTexts({}); setShowErrors(false); setStatus(null); setIndexedIntent({}); }}>
            {framed ? "Cancel the new contracts" : "Cancel edits"}
          </button>}
          {(refreshing || waitingForReadback) && <small role="status" data-ppa-refreshing="true">Refreshing the latest project data; Save is available as soon as it is current. Your entries are kept.</small>}
        </div>
        {removeIndex !== null && (
          <WorkflowDialog
            title="Remove this contract?"
            description={`Contract "${model.streams[removeIndex]?.id}" is removed from the draft. Nothing is saved until you press Save contracts; the server then validates the remaining contracts.`}
            confirmLabel="Remove from draft" danger
            onCancel={() => setRemoveIndex(null)}
            onConfirm={() => {
              const index = removeIndex;
              setDraft((prev) => prev ? { ...prev, streams: prev.streams.filter((_, i) => i !== index), preservedKeys: prev.preservedKeys.filter((_, i) => i !== index) } : prev);
              const reindex = <T,>(state: Record<string,T>): Record<string,T> => Object.fromEntries(
                Object.entries(state).flatMap(([key,value]) => {
                  const [row,...field]=key.split("."); const n=Number(row);
                  return n===index ? [] : [[[String(n>index?n-1:n),...field].join("."),value]];
                }));
              setPctErrors(reindex); setPctTexts(reindex); setIndexedIntent(reindex); setCollapsed(reindex);
              setRemoveIndex(null);
            }} />
        )}
        {!framed && <div className="wf-ppa-notes" data-ppa-notes="true">
          <button type="button" className="fm-btn" aria-expanded={showNotes} onClick={() => setShowNotes((v) => !v)}>{showNotes ? "Hide notes" : "Show notes"}</button>
          {showNotes && (
            <>
              <p className="fm-info-note" data-ppa-release-limits="true">
                Solar and Wind support physical PPAs, explicit Merchant sales and two-way CfDs backed by a Merchant reference. Period revenue appears in Statements after a Run; this editor does not price the draft.
              </p>
              <p className="fm-info-note">
                Contracts are checked when you save. If a contract is rejected, nothing is saved and the message names the problem. Saving never
                runs the model; changed contracts mark the Last Run STALE until you run again.
              </p>
            </>
          )}
        </div>}
      </>
    );
  }

  /** New workspace: the contracts as one table; the other terms of a contract open beside it. */
  function renderTable(model: ContractModel, order: number[], add: (kind: "ppa" | "merchant" | "cfd") => void, body: (i: number) => ReactNode,
                       err: (i: number, field: string) => string | undefined) {
    const keyOf = (i: number) => model.streams[i].uiKey ?? model.streams[i].id;
    const at = new Map(model.streams.map((_, i) => [keyOf(i), i]));
    const annual = model.streams.some(isAnnual);
    // A value that can never be saved is shown at once; an empty new row only after a Save was tried.
    const rows: TableRow[] = order.map((i) => {
      const s = model.streams[i];
      return { id: keyOf(i), name: s.id, isNew: s.isNew, cells: contractCells(model, i, (field) => {
        const key = `${i}.${field}`;
        const typed = pctErrors[key];
        if (typed) return { error: typed, text: pctTexts[key] };
        const text = String(s[field as keyof StreamDraft] ?? "").trim();
        return { error: err(i, field) ?? (text !== "" ? errors[`streams.${key}`] : undefined) };
      }) };
    });
    const omit = (prev: Record<string, string>, keys: string[]) => Object.fromEntries(Object.entries(prev).filter(([k]) => !keys.includes(k)));
    const change = (list: CellChange[]) => {
      setStatus(null);
      const good: string[] = [], bad: Array<[string, string, string]> = [];
      let next = model;
      for (const c of list) {
        const i = at.get(c.rowId);
        if (i === undefined) continue;
        const { patch, field, error } = contractChange(next.streams[i], c.columnId, c.error ? "" : c.value, c.typed);
        const key = `${i}.${field}`;
        const wrong = c.error ?? error;
        if (wrong) bad.push([key, wrong, c.typed ?? c.value]); else good.push(key);
        if (c.columnId === "quantity") good.push(`${i}.volume_share`, `${i}.annual_amount`);
        next = c.columnId === "name" ? renameContract(next, i, c.error ? next.streams[i].id : c.value, renames.current)
          : { ...next, streams: next.streams.map((s, k) => (k === i ? { ...s, ...patch } : s)) };
      }
      setPctErrors((prev) => ({ ...omit(prev, good), ...Object.fromEntries(bad.map(([k, e]) => [k, e])) }));
      setPctTexts((prev) => ({ ...omit(prev, good), ...Object.fromEntries(bad.map(([k, , t]) => [k, t])) }));
      setDraft(next);
    };
    const onPaste = (check: PasteCheck, from: number | null): string | null => {
      const result = contractsFromPaste(model, order, check, from, operatingWindow);
      if ("problem" in result) return result.problem;
      setStatus(null);
      setPctErrors((prev) => omit(prev, result.touched)); setPctTexts((prev) => omit(prev, result.touched));
      setDraft(result.model);
      return null;
    };
    const remove = (ids: string[]) => {
      const gone = new Set(ids.map((id) => at.get(id)));
      const moved = new Map<number, number>();
      model.streams.forEach((_, i) => { if (!gone.has(i)) moved.set(i, moved.size); });
      const shift = <T,>(state: Record<string, T>): Record<string, T> => Object.fromEntries(Object.entries(state).flatMap(([key, value]) => {
        const [row, ...field] = key.split(".");
        const to = moved.get(Number(row));
        return to === undefined ? [] : [[[String(to), ...field].join("."), value]];
      }));
      setPctErrors(shift); setPctTexts(shift); setIndexedIntent(shift);
      setDraft({ ...model, streams: model.streams.filter((_, i) => !gone.has(i)), preservedKeys: model.preservedKeys.filter((_, i) => !gone.has(i)) });
    };
    const copy = (ids: string[]): string | null => {
      let next = model;
      for (const id of ids) {
        const i = at.get(id);
        if (i === undefined) continue;
        const twin = duplicatePpa(next.streams, next.streams[i], next.preservedKeys[i] ?? []);
        if (!twin) return `${next.streams[i].id} has terms that cannot be copied. Nothing was copied.`;
        next = { ...next, streams: [...next.streams, twin], preservedKeys: [...next.preservedKeys, []] };
      }
      if (next.streams.length > 24) return "A project can have at most 24 contracts.";
      store?.checkpoint(); setDraft(next); store?.checkpoint();
      return null;
    };
    const full = model.streams.length >= 24;
    const step = (kind: "ppa" | "merchant" | "cfd") => () => { store?.checkpoint(); add(kind); };
    return <EditTable label="Contracts" noun="contract" columns={contractColumns} rows={rows} readOnly={protectedReference}
      locked={inFlight || lockedByUnknown || staleDraft || waitingForReadback || refreshing} onChange={change} onPaste={onPaste} onLeave={() => store?.checkpoint()}
      onUndo={() => store?.undo()} onRedo={() => store?.redo()} onDelete={remove} onCopy={copy}
      canDelete={(ids) => ids.length >= model.streams.length ? "The last contract cannot be deleted. A project needs at least one." : null}
      details={(id) => { const i = at.get(id); return i === undefined ? null : <div className="wsf-terms" data-ppa-stream={model.streams[i].id}>{body(i)}</div>; }}
      add={<>
        <button type="button" className="fm-btn fm-btn-primary" disabled={readOnly || refreshing || full} data-ppa-add="true" onClick={step("ppa")}>Add contract</button>
        <button type="button" className="fm-btn" disabled={readOnly || refreshing || full} data-add-merchant="true" onClick={step("merchant")}>Add market sale</button>
        <button type="button" className="fm-btn" disabled={readOnly || refreshing || full || annual || !model.streams.some((s) => s.type === "merchant")} data-add-cfd="true"
          title={annual ? "Not with a fixed yearly quantity." : "Needs a market sale."} onClick={step("cfd")}>Add two-way CfD</button></>} />;
  }

  function renderCurve(i: number, s: StreamDraft) {
    const points = s.curve ?? [];
    const pointErr = (p: number, field: string) => (showErrors ? errors[`streams.${i}.curve.${p}.${field}`] : undefined);
    const setPoints = (next: typeof points) => update(i, { curve: next });
    return (
      <div className="wf-curve" data-ppa-curve={s.id}>
        <p className="wf-group-head">Scheduled tariff points (effective from each period start, ascending)</p>
        {showErrors && errors[`streams.${i}.curve`] && <small className="wf-error" role="alert">{errors[`streams.${i}.curve`]}</small>}
        <table className="fm-table">
          <thead><tr><th scope="col">Effective from</th><th scope="col">Tariff (€/MWh)</th><th scope="col"><span className="fm-sr-only">Actions</span></th></tr></thead>
          <tbody>
            {points.map((point, p) => (
              <tr key={p}>
                <td>
                  <Field id={`ppa-${i}-pt-${p}-d`} label={`Point ${p + 1} effective date`} error={pointErr(p, "period_start")}>
                    {(a) => <input {...a} className="fm-input" placeholder="YYYY-MM-DD" value={point.period_start} disabled={readOnly}
                                   onChange={(e) => setPoints(points.map((x, k) => (k === p ? { ...x, period_start: e.target.value } : x)))} />}
                  </Field>
                </td>
                <td>
                  <Field id={`ppa-${i}-pt-${p}-v`} label={`Point ${p + 1} tariff`} error={pointErr(p, "price_eur_mwh")}>
                    {(a) => <input {...a} className="fm-input" inputMode="decimal" value={point.price_eur_mwh} disabled={readOnly}
                                   onChange={(e) => setPoints(points.map((x, k) => (k === p ? { ...x, price_eur_mwh: e.target.value } : x)))} />}
                  </Field>
                </td>
                <td><button type="button" className="fm-btn" disabled={readOnly || points.length <= 1} aria-label={`Remove point ${p + 1} of ${s.id}`}
                            onClick={() => setPoints(points.filter((_, k) => k !== p))}>Remove</button></td>
              </tr>
            ))}
          </tbody>
        </table>
        <button type="button" className="fm-btn" disabled={readOnly || points.length >= 600}
                onClick={() => setPoints([...points, { period_start: "", price_eur_mwh: "" }])}>Add point</button>
        <small className="wf-hint"> The server checks that the curve covers every operating period; gaps or overlaps are refused with its own message.</small>
      </div>
    );
  }

  return (
    <section className="fm-card fm-section wf-section" aria-label="Revenue and PPA contract editor" data-ppa-editor="guided">
      <div className="fm-card-title">{framed ? <h2>Contracts</h2> : <h3>Revenue &amp; PPA contracts</h3>}
        <span>{scope}{contracts.overridden ? " · scenario-overridden" : ""} · {technology || "technology unknown"}</span></div>
      {staleDraft && (
        <div className="fm-info-note" role="alert" data-ppa-stale="true">
          <strong>The saved contract changed after you started editing.</strong> Your PPA changes are kept below and listed under Changes as a conflict, but they will not
          be saved over the newer contract. Load the saved contract, then enter your changes again.
          <div><button type="button" className="fm-btn" data-ppa-stale-discard="true" onClick={discardStale}>Discard my PPA changes and load the saved contract</button></div>
        </div>
      )}
      {draft && renderEditor(draft, false)}
      {commissioning}
    </section>
  );
}
