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
import { fetchInputs, fetchWorkspace } from "../api";
import type { InputsPayload } from "../types";
import { publishSaveAll } from "../saveAllBridge";
import type { WorkspaceExtensionContext, WorkspaceExtensions } from "../workspaceExtensions";
import { describeDirtyKey, useDirtyTotal, useRegisterDiscard, useReportPending } from "../workflow/workflowShared";
import { ReviewChangesModal, type ReviewIssue, type SeparateEditor } from "./ReviewChangesModal";
import {
  BALANCING_CHOOSE_ONE, BALANCING_PCT_FIELD, balancingResolutions, isDualBasisMessage, readBalancing, type BalancingResolution, type SavedLookup,
} from "./balancingBasis";
import { ChangesProvider, useChanges } from "./ChangesProvider";
import type { EditIdentity, EditSection } from "./pendingEdits";
import { buildSaveAllRequest, saveAllAvailability, type SaveAllCapability, type SaveAllOutcome } from "./saveAll";
import { createSaveAllSession } from "./saveAllSession";
import { postSaveAll } from "./saveAllApi";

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
            : [];

function DirtyBridge() {
  const changes = useChanges();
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

/** Re-reads the server-published capability whenever the saved version changes (read-only GET, same endpoint the shell uses). */
function useSaveAllCapability(project: string, contentHash: string): SaveAllCapability | null {
  const [capability, setCapability] = useState<SaveAllCapability | null>(null);
  useEffect(() => {
    let live = true;
    void fetchWorkspace(project).then((result) => {
      if (!live) return;
      const published = (result as { save_all?: SaveAllCapability } | null)?.save_all;
      setCapability(published ?? null);
    });
    return () => { live = false; };
  }, [project, contentHash]);
  return capability;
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
  const capability = useSaveAllCapability(context.projectId, context.contentHash);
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

  const separate = useMemo(() => separateEditors(dirtyTotal.breakdown, dirtyTotal.pendingKeys), [dirtyTotal.breakdown, dirtyTotal.pendingKeys]);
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

  const save = useCallback(async () => {
    if (availability.state !== "available" || inFlight.current || !changes.identity || context.refreshing || blockedReason !== null) return;
    // Live guard (same turn as a keystroke in a separately-saved editor, before React re-rendered the disabled button).
    const live = dirtyTotal.getLiveState();
    if (separateEditors(live.breakdown, live.pendingKeys).some((e) => e.blocking)) {
      setIssue({ kind: "rejected", message: "A separately saved editor has unsaved or unresolved changes. Save or discard it first." });
      return;
    }
    const id = changes.identity;
    if (id.projectId !== context.projectId || id.contentHash !== context.contentHash || id.activeScenario !== context.activeScenario) {
      setIssue({ kind: "stale", message: "The staged changes belong to a different saved version of the project. Reload and review them." });
      return;
    }
    const built = buildSaveAllRequest(changes.state, id, availability.csrfToken, "pending");
    if (!built.ok) { setIssue({ kind: "rejected", message: built.reason }); return; }
    const request = session.current.next(built.request, () => `sa-${crypto.randomUUID()}`);
    inFlight.current = true; setSaving(true); setIssue(null);
    const ids = changes.edits.map((e) => e.id);
    let outcome: SaveAllOutcome;
    try { outcome = await postSaveAll(availability.url, request); } finally { inFlight.current = false; setSaving(false); }
    if (outcome.kind === "saved") {
      session.current.settle();
      changes.committed(ids, { ...id, contentHash: outcome.contentHash || id.contentHash });
      setServerDual(false);
      setOpen(false);
      setToast("Saved. Run model to update results.");
      context.onCommitted();
    } else if (outcome.kind === "stale") {
      session.current.settle();
      setIssue({ kind: "stale", message: `${outcome.message} Your changes are kept; reload the saved version and review them.` });
      void context.onRefetch();
    } else if (outcome.kind === "rejected") {
      session.current.settle();
      changes.markRejected(Object.fromEntries(Object.entries(outcome.conflicts).map(([rowId, c]) => [rowId, { code: "SERVER_REJECTED" as const, message: c.message }])));
      const dual = isDualBasisMessage(outcome.message) || isDualBasisMessage(outcome.code);
      setServerDual(dual);
      setIssue({ kind: dual ? "balancing" : "rejected", message: outcome.message, code: outcome.code });
    } else {
      setIssue({ kind: "unknown", message: outcome.message });     // the attempt is kept: confirming again re-sends the identical request
    }
  }, [availability, changes, context, blockedReason, dirtyTotal]);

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

  const confirmLabel = issue?.kind === "unknown" ? `Retry save (${changes.total})` : `Save ${changes.total} change${changes.total === 1 ? "" : "s"}`;
  return (
    <>
      {open && (
        <ReviewChangesModal edits={changes.edits} total={changes.total} canUndo={changes.canUndo} canRedo={changes.canRedo} saving={saving}
          blockedReason={blockedReason} separate={separate} issue={issue} balancing={balancing} resolutions={resolutions} confirmLabel={confirmLabel}
          onConfirm={() => void save()} onCancel={close} onRevert={changes.revert} onRevertSection={changes.revertSection}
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
