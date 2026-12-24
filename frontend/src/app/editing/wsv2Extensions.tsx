// WS-2 / M-008, M-009 — the ONE mount of the pending-change store into the WS-1 shell.
//
// WS-1 exposes `WorkspaceExtensions.wrapWorkspace` (provider boundary) and `renderChanges` (drawer slot).
// This module supplies both and nothing else: no shell edit beyond passing `extensions={ws2Extensions}`.
//  * ONE ChangesProvider, keyed by project, identity taken from the shell's read-only context;
//  * pending/invalid/conflicted edits are bridged into the existing DirtyProvider so navigation and Run
//    keep a single leave guard (sections that already report their own staged count are not double counted);
//  * Save All is offered only when the server publishes the capability, sends ONE request, reconciles an
//    UNKNOWN outcome by re-sending the identical request (idempotent), and never runs the model.

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { fetchInputs, fetchSheetFields, fetchWorkspace } from "../api";
import type { InputsPayload } from "../types";
import { publishSaveAll } from "../saveAllBridge";
import type { WorkspaceExtensionContext, WorkspaceExtensions } from "../workspaceExtensions";
import { describeDirtyKey, useDirtyTotal, useRegisterDiscard, useReportDirty, useReportPending } from "../workflow/workflowShared";
import { ReviewChangesModal, type ReviewIssue, type SeparateEditor } from "./ReviewChangesModal";
import {
  BALANCING_CHOOSE_ONE, BALANCING_PCT_FIELD, balancingResolutions, isDualBasisMessage, readBalancing, type BalancingResolution, type SavedLookup,
} from "./balancingBasis";
import { ChangesProvider, useChanges } from "./ChangesProvider";
import { EDIT_SECTIONS, type EditIdentity, type EditSection } from "./pendingEdits";
import type { JointRequest, JointResult } from "../frame/oneSave";
import { DOCUMENT_CELL_KEYS, buildSaveAllRequest, saveAllAvailability, type BuildResult, type SaveAllCapability, type SaveAllOutcome } from "./saveAll";
import { createSaveAllSession } from "./saveAllSession";
import { SINGLE_FIELDS, SingleFieldWriter, isSingleField, sameStored } from "./SingleFieldWriter";
import { askOutcome, postSaveAll } from "./saveAllApi";
import { capabilityOf, offeredBy, readSupport, type SaveSupport } from "../frame/capability";
import { missingFromSections } from "../frame/count";
import { useFramed } from "../frame/layout";
import type { StepResult } from "../frame/saveInOrder";
import { publishCombinedSave, rememberOwnSave, separateWriter, useHeaderSave, WRITER_ORDER, type CheckResult } from "../frame/writers";
import { sameDecimalText } from "../costLinePayload";
import type { SaveAllRequest } from "./saveAll";

const toIdentity = (c: WorkspaceExtensionContext): EditIdentity => ({
  projectId: c.projectId, workbookVersion: c.workbookVersion, contentHash: c.contentHash,
  activeScenario: c.activeScenario, lastRunSnapshotId: c.lastRunSnapshotId,
});

/** Editors keep reporting their own unsaved counts to the existing leave guard (Run, section navigation, My Projects, external links all
 *  still ask, exactly as before).  The store only adds: an explicit "Discard changes and continue" also clears the staged drafts, so nothing
 *  discarded can reappear later, and an unresolved conflict is reported as pending. */
/** Scalar fields are shared between the assumption grid and the sheet editors (one field = one pending edit), so discarding any of those
 *  editors clears the scalar sections; the other sections map one-to-one. */
const sectionsOfDirtyKey = (key: string): EditSection[] =>
  key === "sheet-debt-equity-shl" ? ["equity_shl"]
  : key === "input-grid" || key.startsWith("sheet-project_setup") || key.startsWith("sheet-debt") ? ["inputs", "financing"]
    : key === "revenue-ppa" ? ["ppa"]
      : key === "cost-lines-capex" ? ["capex"]
        : key === "cost-lines-opex" ? ["opex"]
          : key === "opex-base" ? ["inputs"]          // the six OPEX base amounts are canonical cells staged in the "inputs" section
          : key === "workspace-drafts" ? [...EDIT_SECTIONS]   // new workspace: staged changes of an editor that is not on screen
            : [];

function DirtyBridge() {
  const changes = useChanges();
  const framed = useFramed();
  const { breakdown } = useDirtyTotal();
  // New workspace: moving between pages keeps staged changes, so the Run gate and the leave guard count the ones no open editor reports.
  useReportDirty("workspace-drafts", framed ? missingFromSections(changes.total, breakdown) : 0);
  const registerDiscard = useRegisterDiscard();
  const revert = useRef(changes.revertSection);
  revert.current = changes.revertSection;
  useEffect(() => registerDiscard((keys) => {
    const sections = new Set(keys.flatMap(sectionsOfDirtyKey));
    sections.forEach((section) => revert.current(section));
  }), [registerDiscard]);
  useReportPending("changes-store-conflict", changes.conflictCount > 0);
  return null;
}

/** Re-reads how the server saves whenever the project, its saved version or its scenario changes (read-only GET, the endpoint the shell uses).
 *  `support` speaks only for what is on the screen: an answer for another project, version or scenario is "loading". `last` is the last
 *  answer for the same project, which the older layout keeps showing while it reads. */
function useSaveAllCapability(project: string, contentHash: string, scenario: string | null): { support: SaveSupport; last: SaveAllCapability | null; ask: () => void } {
  const [heard, setHeard] = useState<{ key: string; project: string; support: SaveSupport } | null>(null);
  const [asked, setAsked] = useState(0);
  const key = JSON.stringify([project, contentHash, scenario, asked]);
  useEffect(() => {
    let live = true;
    void fetchWorkspace(project).then((result) => readSupport(result, project), (): SaveSupport => ({ state: "failed" }))
      .then((support) => { if (live) setHeard({ key, project, support }); });
    return () => { live = false; };
  }, [project, key]);
  const ask = useCallback(() => setAsked((n) => n + 1), []);
  const support = useMemo((): SaveSupport => (heard?.key === key ? heard.support : { state: "loading" }), [heard, key]);
  return { support, last: heard?.project === project ? capabilityOf(heard.support) : null, ask };
}

/** Editors whose staged documents are written by their OWN typed writers.  They are never part of the one atomic Save All request.
 *  B1: the Valuation & SHL timing policy is staged into the store (a Financing document cell), so none is excluded today. */
const STORE_COVERED_KEYS_EXCLUDED = new Set<string>([]);
const isStoreCovered = (key: string) => sectionsOfDirtyKey(key).length > 0 && !STORE_COVERED_KEYS_EXCLUDED.has(key);
const isBlockingSeparate = (key: string) => key === "bess-contract" || key.startsWith("cost-contingency-");
const NOT_AN_EDITOR = new Set(["run", "changes-store-conflict"]);
const SEPARATE_HINT = "Open this editor on its page and use its own Save or Cancel. It is not saved by this review.";

function separateEditors(breakdown: Record<string, number>, pendingKeys: readonly string[]): SeparateEditor[] {
  const keys = new Set<string>([...Object.keys(breakdown), ...pendingKeys]);
  return Array.from(keys)
    .filter((key) => !NOT_AN_EDITOR.has(key) && !isStoreCovered(key) && ((breakdown[key] ?? 0) > 0 || pendingKeys.includes(key)))
    .map((key) => ({ key, name: describeDirtyKey(key), count: breakdown[key] ?? 0, blocking: isBlockingSeparate(key) || pendingKeys.includes(key), hint: SEPARATE_HINT }));
}

function savedLookupFrom(payload: InputsPayload | null): SavedLookup | null {
  if (!payload) return null;
  const values = new Map<string, string>();
  for (const section of payload.grid.sections) for (const category of section.categories) for (const row of category.rows) values.set(row.field_id || row.code, row.value ?? "");
  return (fieldId) => values.get(fieldId);
}

/** Does the saved value still say what this edit started from? Numbers and choices may be written another way; the project name may not. */
const unmoved = (key: string, saved: string, baseline: string) => isSingleField(key) ? sameStored(key, saved, baseline)
  : saved.trim().toLowerCase() === baseline.trim().toLowerCase() || sameDecimalText(saved, baseline);
const FIELD_LISTS = new Set(["project_setup", "debt", "revenue", "tax"]);
/** One typed value in one field. Whole documents, contracts and cost lines carry their own version, which the server checks. */
const isScalar = (e: { section: EditSection; key: string }) => (e.section === "inputs" || e.section === "financing") && !DOCUMENT_CELL_KEYS.includes(e.key);

function focusField(fieldId: string, goTo: () => void) {
  const find = () => document.querySelector<HTMLElement>(`[data-field-id="${fieldId}"]`);
  const hit = find();
  if (hit) { hit.scrollIntoView({ block: "center" }); hit.focus(); return; }
  goTo();
  let tries = 0;
  const timer = window.setInterval(() => {
    const el = find();
    tries += 1;
    if (el) { window.clearInterval(timer); el.scrollIntoView({ block: "center" }); el.focus(); }
    else if (tries > 40) window.clearInterval(timer);
  }, 100);
}

function Ws2Drawer({ context }: { context: WorkspaceExtensionContext }) {
  const changes = useChanges();
  const dirtyTotal = useDirtyTotal();
  const framed = useFramed();
  const headerSave = useHeaderSave();
  /** The last request without a usable answer; `Check now` settles exactly this one. */
  const unanswered = useRef<{ request: SaveAllRequest; outcomeUrl?: string; url: string; ids: string[]; id: EditIdentity } | null>(null);
  const { support, last, ask } = useSaveAllCapability(context.projectId, context.contentHash, context.activeScenario);
  const capability = framed ? capabilityOf(support) : last;
  const session = useRef(createSaveAllSession());
  const [saving, setSaving] = useState(false);
  const [open, setOpen] = useState(false);
  const [issue, setIssue] = useState<ReviewIssue | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [savedInputs, setSavedInputs] = useState<InputsPayload | null>(null);
  const [serverDual, setServerDual] = useState(false);
  const inFlight = useRef(false);
  const availability = saveAllAvailability(capability);

  // The review never outlives the scope it was opened on: another scenario is another saved version.
  const scopeKey = `${context.projectId}|${context.activeScenario}`;
  const scopeRef = useRef(scopeKey);
  useEffect(() => { if (scopeRef.current !== scopeKey) { scopeRef.current = scopeKey; setOpen(false); setIssue(null); setServerDual(false); } }, [scopeKey]);

  // Read-only canonical read of the saved scalar values (used only to show the staged balancing combination before the request).
  useEffect(() => {
    if (!open) return undefined;
    let live = true;
    void fetchInputs(context.projectId).then((result) => { if (live && "ok" in result && result.ok === true) setSavedInputs(result); });
    return () => { live = false; };
  }, [open, context.projectId, context.contentHash]);

  const openReview = useCallback(() => { setIssue(null); setOpen(true); }, []);
  const close = useCallback(() => { if (!inFlight.current) setOpen(false); }, []);

  const separate = useMemo(() => {
    const listed = separateEditors(dirtyTotal.breakdown, dirtyTotal.pendingKeys);
    // New workspace: the one Save writes these too, right after the changes above.
    return framed ? listed.filter((e) => e.key !== "sheet-revenue" && e.key !== "workspace-drafts").map((e) => ({ ...e, blocking: false,
      hint: separateWriter(e.key) || e.key === "revenue-curves" ? "Saved by the same Save, after the changes above." : "Finish or cancel this on its page. Save does not include it." })) : listed;
  }, [dirtyTotal.breakdown, dirtyTotal.pendingKeys, framed]);
  const balancing = useMemo(() => readBalancing(changes.edits, savedLookupFrom(savedInputs), serverDual), [changes.edits, savedInputs, serverDual]);
  // A server refusal about the balancing basis is only "current" while one of its two inputs is still in the staged set or still conflicting.
  useEffect(() => { if (serverDual && balancing.state === "server" && !balancing.pct.staged && !balancing.perMwh.staged) setServerDual(false); }, [serverDual, balancing]);
  const resolutions = useMemo(() => balancingResolutions(balancing), [balancing]);

  const blockingSeparate = separate.find((e) => e.blocking);
  const blockedReason: string | null =
    context.refreshing === true ? "Updating to the latest saved version… Save is available again in a moment; your edits are kept."
    : blockingSeparate ? (blockingSeparate.key === "bess-contract"
        ? "The Storage battery and dispatch inputs have unsaved or unresolved changes. Save or discard them in the Storage panel first."
        : blockingSeparate.key.startsWith("cost-contingency-")
          ? "Cost contingency percentage has unsaved or unresolved changes. Save, discard, or reconcile it first."
          : `${blockingSeparate.name} has an unsaved or unresolved change in its own editor. Save or discard it first.`)
    : availability.state === "blocked" ? availability.reason
    : changes.edits.some((e) => e.section === "equity_shl") && !capability?.documents?.includes("equity_shl")
      ? "Equity & SHL terms cannot be saved together with other changes on this server. Undo them in this review or reload the page."
    : changes.blocking
    ?? (balancing.state === "proven" ? BALANCING_CHOOSE_ONE : null);

  const latest = useRef(changes); latest.current = changes;
  /** After a refusal for an older version: mark every changed field that someone else changed too, so it is never replaced unseen. */
  const unchecked = useRef(false);
  const markMoved = useCallback(async () => {
    unchecked.current = true;
    // Fields outside the assumption grid (financing terms, choices, project name) are read from their own lists, by the first part of the id.
    const sheets = Array.from(new Set(latest.current.edits.filter(isScalar).map((e) => e.key.split(".")[0]))).filter((s) => FIELD_LISTS.has(s));
    const [read, lists] = await Promise.all([fetchInputs(context.projectId), Promise.all(sheets.map((s) => fetchSheetFields(context.projectId, s))), context.onRefetch()]);
    const now = latest.current;
    if (!now.identity || !("ok" in read) || read.ok !== true) return;
    const fields = new Map<string, string>();
    for (const list of lists) if ("ok" in list && list.ok === true) for (const f of list.fields) fields.set(f.field_id, String(f.value ?? ""));
    const grid = savedLookupFrom(read);
    const saved = (key: string) => fields.get(key) ?? grid?.(key);
    // Every such value must have been read; one that was not keeps the Save closed.
    unchecked.current = now.edits.some((e) => isScalar(e) && saved(e.key) === undefined);
    now.rebase(now.identity, Object.fromEntries(now.edits.flatMap((e) => {
      const value = isScalar(e) ? saved(e.key) : undefined;
      return value === undefined ? [] : [[e.id, { value: unmoved(e.key, value, e.baseline) ? e.baseline : value }]];
    })));
  }, [context]);

  /** Applies a definitive or missing answer. The one place that decides what a combined save did. */
  const settle = useCallback((outcome: SaveAllOutcome, ids: string[], id: EditIdentity): StepResult => {
    if (outcome.kind !== "unknown") { session.current.settle(); unanswered.current = null; }
    if (outcome.kind === "saved") {
      const hash = outcome.contentHash || id.contentHash;
      rememberOwnSave(hash);
      changes.committed(ids, { ...id, contentHash: hash });
      setServerDual(false);
      setIssue(null);
      setOpen(false);
      if (!framed) setToast("Saved. Run model to update results.");
      context.onCommitted();
      return { kind: "saved", hash };
    }
    if (outcome.kind === "stale") {
      setIssue({ kind: "stale", message: `${outcome.message} Your changes are kept; reload the saved version and review them.` });
      if (!framed) void context.onRefetch();         // the new workspace reads and marks before the Save ends, see `answered`
      return { kind: "refused", message: `${outcome.message} Your changes are kept.` };
    }
    if (outcome.kind === "rejected") {
      changes.markRejected(Object.fromEntries(Object.entries(outcome.conflicts).map(([rowId, c]) => [rowId, { code: "SERVER_REJECTED" as const, message: c.message }])));
      const dual = isDualBasisMessage(outcome.message) || isDualBasisMessage(outcome.code);
      setServerDual(dual);
      setIssue({ kind: dual ? "balancing" : "rejected", message: outcome.message, code: outcome.code });
      return { kind: "refused", message: outcome.message };
    }
    setIssue({ kind: "unknown", message: outcome.message });     // the attempt is kept: confirming again re-sends the identical request
    return { kind: "unknown", message: outcome.message };
  }, [changes, context, framed]);

  /** Ends a save. After a refusal for an older version it ends only when every value changed on both sides is marked. */
  const answered = useCallback(async (outcome: SaveAllOutcome, ids: string[], id: EditIdentity): Promise<JointResult> => {
    const result: JointResult = settle(outcome, ids, id);
    if (outcome.kind === "stale" || outcome.kind === "rejected") { result.problems = outcome.problems; result.reload = outcome.kind === "stale"; }
    if (framed && outcome.kind === "stale") await markMoved();
    return result;
  }, [settle, framed, markMoved]);

  const save = useCallback(async (joint?: JointRequest, instead?: (request: object) => Promise<JointResult>): Promise<JointResult> => {
    if (framed && unchecked.current) {
      await markMoved();
      return { kind: "refused", message: unchecked.current ? "The saved values could not be read. Your changes are kept." : "The saved values were read again. Look at your changes, then save." };
    }
    const listed = changes.edits.filter((e) => !framed || !isSingleField(e.key));
    // Only documents of other editors: "nothing staged" is then no reason to stop.
    const stop = joint && changes.edits.length === 0 && blockedReason === changes.blocking ? null : blockedReason;
    if (availability.state !== "available" || inFlight.current || !changes.identity || context.refreshing || stop !== null) {
      return { kind: "refused", message: stop ?? "The project is being read again. Try again in a moment." };
    }
    // Live guard (same turn as a keystroke in a separately-saved editor, before React re-rendered the disabled button).
    const live = dirtyTotal.getLiveState();
    if (!framed && separateEditors(live.breakdown, live.pendingKeys).some((e) => e.blocking)) {
      setIssue({ kind: "rejected", message: "A separately saved editor has unsaved or unresolved changes. Save or discard it first." });
      return { kind: "refused", message: "A separately saved editor has unsaved or unresolved changes." };
    }
    // The documents were collected for what this server offers; a server that no longer lists one of them gets nothing.
    if (joint && (support.state !== "together" || !(joint.workspace_documents ?? []).every((d) => offeredBy(support).includes(d.key)))) {
      return { kind: "refused", message: "The project is being read again. Try again in a moment." };
    }
    const id = changes.identity;
    if (id.projectId !== context.projectId || id.contentHash !== context.contentHash || id.activeScenario !== context.activeScenario) {
      setIssue({ kind: "stale", message: "The staged changes belong to a different saved version of the project. Reload and review them." });
      return { kind: "refused", message: "The changes belong to a different saved version of the project. Review them." };
    }
    // Only documents of other editors: the same request, without staged changes.
    const built: BuildResult = joint && listed.length === 0 ? { ok: true, request: { project: id.projectId, csrf_token: availability.csrfToken, workbook_version: id.workbookVersion,
      content_hash: id.contentHash, scenario_id: id.activeScenario, request_id: "pending", cells: [], contracts_json: null, cost_lines: [] } } : buildSaveAllRequest(framed ? { ...changes.state, edits: Object.fromEntries(Object.entries(changes.state.edits).filter(([, e]) => !isSingleField(e.key))) }
      : changes.state, id, availability.csrfToken, "pending");
    if (!built.ok) { setIssue({ kind: "rejected", message: built.reason }); return { kind: "refused", message: built.reason }; }
    if (instead) {
      inFlight.current = true; setSaving(true);
      try { return await instead({ ...built.request, ...joint, request_id: `try-${crypto.randomUUID()}` }); } finally { inFlight.current = false; setSaving(false); }
    }
    const request = session.current.next({ ...built.request, ...joint }, () => `sa-${crypto.randomUUID()}`);
    inFlight.current = true; setSaving(true); setIssue(null);
    const ids = listed.map((e) => e.id);
    const repeated = unanswered.current?.request.request_id === request.request_id;
    unanswered.current = { request, url: availability.url, outcomeUrl: capability?.outcome_url, ids, id };
    let outcome: SaveAllOutcome;
    try { outcome = await postSaveAll(availability.url, request, fetch, repeated); } finally { inFlight.current = false; setSaving(false); }
    return await answered(outcome, ids, id);
  }, [availability, changes, context, blockedReason, dirtyTotal, framed, answered, markMoved, support, capability]);

  /** After a missing answer: ask the server what its record says about this very request. An unchanged project version proves nothing,
   *  because a scenario that is not in use can be changed without it. */
  const check = useCallback(async (): Promise<CheckResult> => {
    const sent = unanswered.current;
    if (!sent) return { kind: "not_saved" };
    if (sent.outcomeUrl) {
      const outcome = await askOutcome(sent.outcomeUrl, sent.request);
      if (outcome.kind === "not_stored") {
        unanswered.current = null; setIssue(null);
        if (outcome.contentHash !== sent.id.contentHash) await markMoved();      // someone else saved: show both values before the next Save
        return { kind: "not_saved" };
      }
      const result = await answered(outcome, sent.ids, sent.id);
      if (result.kind !== "saved") return { kind: "unknown", message: result.message };
      return outcome.kind === "saved" && outcome.changedSince
        ? { kind: "settled", message: "The changes were saved. After that, the project was changed again.", hash: result.hash, recorded: true }
        : { kind: "saved", hash: result.hash, recorded: true };
    }
    // An older server has no such answer, and it knows only requests that change the project version.
    if (sent.request.workspace_documents?.length) return { kind: "unknown", message: "The server cannot say what became of the save. Reload the project and look at the values." };
    const read = await fetchWorkspace(sent.id.projectId);
    if (!("ok" in read) || read.ok !== true) return { kind: "unknown", message: "The saved project could not be read." };
    if (read.workbook.composite_hash === sent.id.contentHash) {
      unanswered.current = null; setIssue(null);
      return { kind: "not_saved" };
    }
    const result = await answered(await postSaveAll(sent.url, sent.request, fetch, true), sent.ids, sent.id);
    return result.kind === "refused" ? { kind: "not_saved", message: result.message } : result;
  }, [answered, markMoved]);

  useEffect(() => {
    if (!framed) return undefined;
    publishCombinedSave({ support, ask, blocked: changes.total === 0 ? null : blockedReason, save, check, review: openReview });
    return () => publishCombinedSave(null);
  }, [framed, support, ask, changes.total, blockedReason, save, check, openReview]);

  const resolve = useCallback((r: BalancingResolution) => {
    const staged = changes.edits.find((e) => e.key === r.zeroField);
    const savedText = savedLookupFrom(savedInputs)?.(r.zeroField);
    const side = r.zeroField === BALANCING_PCT_FIELD ? balancing.pct : balancing.perMwh;
    changes.stage({ section: "inputs", key: r.zeroField, label: side.label, unit: side.unit, baseline: staged ? staged.baseline : savedText ?? "", value: "0" });
    setIssue(null);
  }, [changes, savedInputs, balancing]);

  const goToField = useCallback((fieldId: string) => {
    setOpen(false);
    // The review returns focus to its opener when it unmounts; move focus to the field only after that has happened.
    window.setTimeout(() => focusField(fieldId, () => { window.location.hash = "inputs/revenue"; }), 0);
  }, []);

  // One Save entry: the header button opens this review; nothing is requested until the single confirmation.
  useEffect(() => {
    publishSaveAll({ total: changes.total, disabled: saving, reason: blockedReason ?? "", saving, run: openReview });
  }, [changes.total, saving, blockedReason, openReview]);
  useEffect(() => () => publishSaveAll(null), []);

  // Nothing left to review (for example after Undo / Discard of the last edit): the review closes.
  useEffect(() => { if (open && changes.total === 0 && separate.length === 0 && !issue && !saving) setOpen(false); }, [open, changes.total, separate.length, issue, saving]);

  const confirmLabel = framed ? "Save" : issue?.kind === "unknown" ? `Retry save (${changes.total})` : `Save ${changes.total} change${changes.total === 1 ? "" : "s"}`;
  return (
    <>
      {framed && SINGLE_FIELDS.map((fieldId, i) => <SingleFieldWriter key={fieldId} context={context} fieldId={fieldId} order={WRITER_ORDER.singleFields + i} onMoved={markMoved} />)}
      {open && (
        <ReviewChangesModal edits={changes.edits} total={changes.total} canUndo={changes.canUndo} canRedo={changes.canRedo} saving={saving}
          blockedReason={blockedReason} separate={separate} issue={issue} balancing={balancing} resolutions={resolutions} confirmLabel={confirmLabel}
          onConfirm={() => { if (framed && headerSave) { setOpen(false); headerSave(); } else void save(); }} onCancel={close} onRevert={changes.revert} onRevertSection={changes.revertSection}
          onUndo={changes.undo} onRedo={changes.redo} onDiscardAll={() => { changes.discardAll(); setIssue(null); setServerDual(false); }}
          onResolve={resolve} onFocusField={goToField} />
      )}
      {toast && (
        <div className="ws2-toast" role="status" data-save-all-message="ok">
          <span>{toast}</span>
          <button type="button" className="fm-btn" onClick={() => setToast(null)} aria-label="Dismiss">×</button>
        </div>
      )}
    </>
  );
}

export const ws2Extensions: WorkspaceExtensions = {
  wrapWorkspace: (context: WorkspaceExtensionContext, content: ReactNode) => (
    <ChangesProvider key={context.projectId} identity={toIdentity(context)} shell><DirtyBridge />{content}</ChangesProvider>
  ),
  renderChanges: (context: WorkspaceExtensionContext) => <Ws2Drawer context={context} />,
};
