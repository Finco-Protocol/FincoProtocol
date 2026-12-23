// WS-2 / M-007, M-010 — CAPEX / OPEX line items as a compact, keyboard-first grid.
//
// Replaces the former table that repeated `State` / `Notes` columns on every row.  Behaviour:
//   * Enter / ArrowDown / ArrowUp / Tab / Shift+Tab / Escape and TSV paste (see grid.ts);
//   * staged edits live in the shared pending-change store (ChangesProvider), so the Changes
//     drawer, undo/redo and navigation between sections see the same drafts;
//   * "Save" here is this sheet's existing all-or-none line writer
//     (POST /v2/workbook/grid/cost-lines/save).  It is NOT Save All: a cross-section
//     transaction needs the gated endpoint (see saveAll.ts).  The model is never run.
// Row notes stay available behind a disclosure; derived/committed status text is gone.

import { inJointSave } from "../frame/oneSave";
import { CostTotals } from "../frame/CostTotals";
import { Fragment, useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import "../../styles/ws2-editing.css";
import { contingencyMatchesAttempt, fetchCostLines, saveCostContingency, saveCostLinesBatch } from "../api";
import { buildCostLineEdits, classifyBatchAttempt, sameDecimalText, type CostLineEditWire } from "../costLinePayload";
import { friendlyMessage } from "../productLanguage";
import { divideDecimalText, perMwLabel, showKeur, showPerMwKeur } from "../costAmounts";
import { sectionOfField } from "./fieldSection";
import { useSaveAllBridge } from "../saveAllBridge";
import { CostUnitSelect, useCostUnit } from "../CostUnit";
import { useReportPrecision } from "../ReportPrecision";
import type { CostLineContingencyInfo, CostLineGroupBase, CostLinePayload, CostLinesPayload } from "../types";
import { CostLineManager, costGroupLabel } from "../workflow/CostLineManager";
import { useDirtyTotal, useLeaveGuard, useRegisterDiscard, useReportDirty, useReportPending, useSingleFlight, useUnresolvedLock } from "../workflow/workflowShared";
import { EnsureChangesProvider, useChanges } from "./ChangesProvider";
import { CostPastePanel } from "./CostPastePanel";
import { StandardLinesPanel } from "./StandardLinesPanel";
import type { PasteTarget, PreviewRow } from "./costPaste";
import { sumDecimals } from "./decimal";
import { useDensity } from "../uiDensity";
import { numberValidator, type CellValidator, type GridModel, type PasteAssignment } from "./grid";
import type { EditSection, StageInput } from "./pendingEdits";
import { useGridKeys } from "./useGridKeys";
import { requestProfileFocus } from "../capex/profileFocus";
import { useOptionalCapexProfileDraft } from "../capex/ProfileDraftProvider";
import { ProfileDraftActions, ProfileDraftNotice, ProfileRowEditor, ProfileShapeSelect } from "../capex/ProfileRowEditor";
import { useCapexSavedTimeline } from "../capex/savedTimeline";
import { useOpexLineTimeline } from "../projection/opexLineTimeline";
import { useFramed } from "../frame/layout";
import type { StepResult } from "../frame/saveInOrder";
import { type CheckResult, isOwnSave, rememberOwnSave, useSeparateWriter, WRITER_ORDER } from "../frame/writers";

type Sheet = "capex" | "opex";
const MAPPING_NOTE: Record<string, string> = {
  UNRESOLVED: "This group is still to be confirmed. Active saved lines here are still used by the model exactly as before.",
  DERIVED: "Calculated by the model when it runs — not an editable cost line.",
};
/** What the CAPEX spending-profile document (the existing Studio's saved data) says for each item; absent item = no profile saved for it. */
type ProfileView = { rows: Record<string, { shape?: string; milestone?: string }>; broken: boolean };
const GENERIC_SEED_NOTE = "Public generic detail; edit to override.";
const SHAPE_TEXT: Record<string, string> = { UNIFORM: "Even (monthly)", FRONT_LOADED: "Front-loaded", BACK_LOADED: "Back-loaded", EXPLICIT: "Custom monthly %" };
function profileText(view: ProfileView, code: string): string {
  if (view.broken) return "Profile error";
  const row = view.rows[code];
  if (!row) return "Default (category timing)";
  if (row.shape === "MILESTONE") return row.milestone ? `Month ${row.milestone} (100%)` : "One payment";
  return SHAPE_TEXT[row.shape ?? ""] ?? "Saved profile";
}
/** PR-U2a: the profile cell opens the ONE profile editor (CAPEX · Monthly schedule) focused on this item. The old Studios tab it used to look
 *  for is no longer rendered (PR-U1), so the previous handler did nothing. */
const openProfileEditor = (itemKey: string, onOpenProfile?: (key: string) => void) => {
  requestProfileFocus(itemKey);
  onOpenProfile?.(itemKey);
};

type Status = { tone: "ok" | "error" | "conflict"; text: string } | null;

const COLUMNS_CAPEX = ["label", "amount"] as const;
const COLUMNS_OPEX = ["label", "amount", "inflation"] as const;

const textOf = (value: number | string | null | undefined) => (value === null || value === undefined ? "" : String(value));
const labelValidator: CellValidator = (text) => (text.trim() ? { ok: true, value: text } : { ok: false, message: "Description is required." });
const amountValidator = numberValidator({ allowNegative: false });
const inflationValidator = numberValidator({ allowNegative: true });

export interface CostLinesGridProps {
  project: string; sheet: Sheet; reloadKey?: number; onMutated?: () => void; query?: string; scenarioName?: string;
  /** Switching CAPEX / OPEX is a route change owned by the workbench (it asks before leaving unsaved cost edits). */
  onSheet?: (next: Sheet) => void;
  /** PR-U2a: open CAPEX · Monthly schedule (owned by the workbench); the item to focus is handed over in memory. */
  onOpenProfile?: (itemKey: string) => void;
  /** Dense workspace presentation only; isolated/legacy consumers keep their existing layout. */
  denseWorkbench?: boolean;
  /** Where the inline add-line form of the clicked group is drawn (a table cell this grid owns). */
}
export function CostLinesGridView(props: CostLinesGridProps) {
  return <EnsureChangesProvider identity={null}><CostLinesGrid {...props} /></EnsureChangesProvider>;
}

function useNarrow(query = "(max-width: 900px)") {
  const get = () => (typeof window !== "undefined" && typeof window.matchMedia === "function" ? window.matchMedia(query).matches : false);
  const [narrow, setNarrow] = useState(get);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return undefined;
    const mq = window.matchMedia(query);
    const on = () => setNarrow(mq.matches);
    mq.addEventListener("change", on);
    window.addEventListener("resize", on);
    on();
    return () => {
      mq.removeEventListener("change", on);
      window.removeEventListener("resize", on);
    };
  }, [query]);
  return narrow;
}

type ColId = "line" | "amount" | "perMw" | "infl" | "profile" | "status" | "menu" | "notes" | "sigma" | `tl:${number}`;
type LineFilter = "all" | "nonzero" | "changed" | "inactive";
const FILTERS: ReadonlyArray<{ id: LineFilter; label: string }> = [
  { id: "all", label: "All" }, { id: "nonzero", label: "Non-zero" }, { id: "changed", label: "Changed" }, { id: "inactive", label: "Calculated / unsupported" },
];

function CostLinesGrid({ project, sheet, reloadKey = 0, onMutated, query = "", scenarioName = "Base Case", onSheet, onOpenProfile, denseWorkbench = false }: CostLinesGridProps) {
  const [data, setData] = useState<CostLinesPayload | null>(null);
  const [loadError, setLoadError] = useState("");
  const [status, setStatus] = useState<Status>(null);
  const [inFlight, setInFlight] = useState(false);
  const [density, toggleDensity] = useDensity();
  const narrow = useNarrow();
  const profileDraft = useOptionalCapexProfileDraft();
  const [profileEditing, setProfileEditing] = useState(false);
  const [profileLine, setProfileLine] = useState<string | null>(null);
  const [profileInspector, setProfileInspector] = useState(false);
  const activateProfiles = profileDraft?.activate;
  useEffect(() => { if (profileEditing) activateProfiles?.(); }, [profileEditing, activateProfiles]);
  const [showComments, setShowComments] = useState(true);
  const [inspector, setInspector] = useState<{ project: string; sheet: Sheet; line: string } | null>(null);
  const commentDialog = useRef<HTMLDialogElement>(null);
  const [loadedKey, setLoadedKey] = useState(-1);
  const [groupPreset, setGroupPreset] = useState<{ code: string; nonce: number } | null>(null);
  const [rowAction, setRowAction] = useState<{ lineId: string; active: boolean; nonce: number } | null>(null);
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const [addGroup, setAddGroup] = useState<string | null>(null);
  const [pasteOpen, setPasteOpen] = useState(false);
  const pasteButton = useRef<HTMLButtonElement>(null);
  const closePaste = () => { setPasteOpen(false); window.setTimeout(() => pasteButton.current?.focus(), 0); };   // the focused control unmounts: focus goes back to its opener
  const [stdOpen, setStdOpen] = useState(false);
  const stdButton = useRef<HTMLButtonElement>(null);
  const closeStd = () => { setStdOpen(false); window.setTimeout(() => stdButton.current?.focus(), 0); };
  const [cmdLocked, setCmdLocked] = useState(false);       // a line command left an unresolved outcome: every add / retire control stays locked
  // An amount cell holds the exact decimal text (what is staged, saved and read back); while it is at rest and unedited a read-only overlay shows the
  // value at the chosen report precision (default 0 decimals). Display precision never touches the stored value.
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  const saveAll = useSaveAllBridge();
  const [unit] = useCostUnit();
  const { precision } = useReportPrecision();
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [filter, setFilter] = useState<LineFilter>("all");
  const [localQuery, setLocalQuery] = useState("");
  const [profiles, setProfiles] = useState<ProfileView | null>(null);
  // UX-PR2a: optional inline timeline (CAPEX M1..Mn / OPEX Y1..Yn). Read-only server numbers; off by default so PR1's compact grid is unchanged.
  const [timelineOn, setTimelineOn] = useState(false);
  const capexTl = useCapexSavedTimeline(project, denseWorkbench && timelineOn && sheet === "capex", reloadKey);
  const opexTl = useOpexLineTimeline(project, denseWorkbench && timelineOn && sheet === "opex", reloadKey);
  // C2 addendum: a wide CAPEX timeline keeps its native horizontal scroll; the sticky Line/Amount columns (ux-pr1) keep row identity while the
  // month window indicator and the Previous/Next controls move M1..Mn without ever re-rendering a second grid from different data.
  const [tlWindow, setTlWindow] = useState({ first: 1, last: 0 });
  const capexMonths = capexTl.kind === "ready" ? capexTl.months : 0;
  const tlNavVisible = denseWorkbench && !narrow && timelineOn && sheet === "capex" && capexMonths > 0;
  useEffect(() => {
    if (!tlNavVisible) return;
    updateTlWindow();
    const wrap = container.current;
    if (!wrap) return;
    const onScroll = () => updateTlWindow();
    wrap.addEventListener("scroll", onScroll, { passive: true });
    const onResize = () => updateTlWindow();
    window.addEventListener("resize", onResize);
    return () => { wrap.removeEventListener("scroll", onScroll); window.removeEventListener("resize", onResize); };
  }, [tlNavVisible, capexMonths, timelineOn, narrow, reloadKey]);
  const [unknownBatch, setUnknownBatch] = useState<CostLineEditWire[] | null>(null);
  const changes = useChanges();
  const dirtyTotal = useDirtyTotal();
  const confirmIfDirty = useLeaveGuard();
  const registerDiscard = useRegisterDiscard();
  const singleFlight = useSingleFlight();
  const live = useRef(0);

  type ContBase = {
    project: string;
    sheet: Sheet;
    scenarioId: string | null;
    contentHash: string;
    workbookVersion: string;
    pct: number | null;
    source: CostLineContingencyInfo["source"];
  };
  type ContAttempt = {
    base: ContBase;
    clear: boolean;
    pct: number | null;
    message: string;
  };
  const contKey = `cost-contingency-${project}-${sheet}`;
  const [contLocked, setContLocked] = useUnresolvedLock(contKey);
  const [contBase, setContBase] = useState<ContBase | null>(null);
  const [contInput, setContInput] = useState("");
  const [contBusy, setContBusy] = useState(false);
  const [contUnchanged, setContUnchanged] = useState(false);
  const [contStatus, setContStatus] = useState<Status>(null);
  const contAttemptRef = useRef<ContAttempt | null>(null);
  const contBaseRef = useRef<ContBase | null>(null); contBaseRef.current = contBase;
  const contLockedRef = useRef(false); contLockedRef.current = contLocked;

  const contBaselineText = contBase?.source === "project" && contBase.pct !== null ? String(contBase.pct) : "";
  const contDirty = Boolean(contBase && contBase.project === project && contBase.sheet === sheet && contInput.trim() !== contBaselineText);
  const contDirtyRef = useRef(false); contDirtyRef.current = contDirty;

  const isSameScope = (b: ContBase | null, proj: string, sh: Sheet): b is ContBase =>
    b !== null && proj === b.project && sh === b.sheet;
  const snapshotContBase = (p: CostLinesPayload, proj: string, sh: Sheet): ContBase | null => {
    if (!p.contingency) return null;
    return {
      project: proj,
      sheet: sh,
      scenarioId: p.contingency.scenario_id ?? null,
      contentHash: p.save.content_hash,
      workbookVersion: p.save.workbook_version,
      pct: p.contingency.pct,
      source: p.contingency.source,
    };
  };
  const adoptContingency = useCallback((p: CostLinesPayload, proj: string, sh: Sheet) => {
    const nextBase = snapshotContBase(p, proj, sh);
    contBaseRef.current = nextBase;
    setContBase(nextBase);
    setContInput(nextBase && nextBase.source === "project" && nextBase.pct !== null ? String(nextBase.pct) : "");
  }, []);

  const wantedKey = useRef(reloadKey);
  wantedKey.current = reloadKey;
  const load = useCallback(async (forceAdopt = false): Promise<"ok" | "stale" | "error"> => {
    const mineReq = ++live.current;
    const asked = wantedKey.current;
    const result = await fetchCostLines(project, sheet);
    if (mineReq !== live.current) return "stale";
    if (!result || (result as { ok?: unknown }).ok !== true) {
      setLoadError(friendlyMessage((result as { code?: string })?.code, (result as { message?: string })?.message, "This could not be loaded right now. Nothing was changed."));
      return "error";
    }
    const fresh = result as CostLinesPayload;
    setLoadError("");
    setData(fresh);
    setLoadedKey(asked);
    const sameIdentity = contBaseRef.current?.project === project && contBaseRef.current?.sheet === sheet;
    if (forceAdopt || !(contDirtyRef.current || contLockedRef.current) || !sameIdentity) {
      adoptContingency(fresh, project, sheet);
    } else if (!contLockedRef.current && isOwnSave(fresh.save.content_hash) && contBaseRef.current) {
      // A save made on this page that left the contingency alone: the open entry continues on the new version.
      const next = snapshotContBase(fresh, project, sheet), was = contBaseRef.current;
      if (next && next.scenarioId === was.scenarioId && next.pct === was.pct && next.source === was.source) {
        contBaseRef.current = next;
        setContBase(next);
      }
    }
    return "ok";
  }, [project, sheet, adoptContingency]);

  useEffect(() => {
    contBaseRef.current = null;
    contDirtyRef.current = false;
    contAttemptRef.current = null;
    setContBase(null);
    setContInput("");
    setContUnchanged(false);
    setContStatus(null);
    setData(null);
    setLoadedKey(-1);
    setStatus(null);
    setUnknownBatch(null);
    void load(true);
  }, [load]);
  useEffect(() => { if (reloadKey > 0) void load(false); }, [reloadKey, load]);

  const contingency = data?.contingency ?? null;
  const contCmd = data?.save.contingency ?? null;
  const contMoved = Boolean(
    (contDirty || contLocked) &&
    contBase &&
    contBase.project === project &&
    contBase.sheet === sheet &&
    contingency &&
    data &&
    (data.save.content_hash !== contBase.contentHash
      || data.save.workbook_version !== contBase.workbookVersion
      || (contingency.scenario_id ?? null) !== contBase.scenarioId
      || contingency.pct !== contBase.pct
      || contingency.source !== contBase.source),
  );

  useReportDirty(contKey, contDirty ? 1 : 0);
  useReportPending(contKey, contBusy || contLocked);
  useEffect(() => registerDiscard((keys) => {
    if (!keys.includes(contKey)) return;
    contAttemptRef.current = null;
    contDirtyRef.current = false;
    contLockedRef.current = false;
    setContUnchanged(false);
    setContLocked(false);
    setContStatus(null);
    if (data && data.project.code === project && data.sheet === sheet) adoptContingency(data, project, sheet);
    else void load(true);
  }), [registerDiscard, contKey, data, project, sheet, adoptContingency, load, setContLocked]);

  /** New workspace: what the last read-back found; the header says the same sentence, because Costs may not be the page on screen. */
  const contMovedText = useRef("");
  function classifyContingencyReadback(back: CostLinesPayload | null): "saved" | "same" | "unread" | "other" {
    const attempt = contAttemptRef.current;
    if (!attempt) return "other";
    const { base, clear, pct, message } = attempt;
    const backCont = back?.contingency ?? null;
    if (back && backCont && back.project.code === base.project && back.sheet === base.sheet && (backCont.scenario_id ?? null) === base.scenarioId) {
      if (back.save.content_hash !== base.contentHash && contingencyMatchesAttempt(backCont, { clear, pct })) {
        contAttemptRef.current = null;
        contDirtyRef.current = false;
        contLockedRef.current = false;
        setContUnchanged(false);
        setContLocked(false);
        setData(back);
        adoptContingency(back, project, sheet);
        rememberOwnSave(back.save.content_hash);
        onMutated?.();
        setContStatus({
          tone: "ok",
          text: clear
            ? `Verified on server: ${sheet === "capex" ? "CAPEX" : "OPEX"} percentage contingency was cleared. The model was not run.`
            : `Verified on server: ${sheet === "capex" ? "CAPEX" : "OPEX"} contingency ${backCont.pct}% is saved. The model was not run.`,
        });
        return "saved";
      }
      if (back.save.content_hash === base.contentHash && backCont.pct === base.pct && backCont.source === base.source) {
        setData(back);
        setContUnchanged(true);
        setContStatus({
          tone: "conflict",
          text: "No change has been observed on the server yet, but the earlier Save may still complete (a slow or interrupted request cannot be ruled out). Contingency editing stays locked. Check again, unlock to retry (CAS refuses stale duplicates), or discard.",
        });
        return "same";
      }
    }
    if (!back || !backCont) {
      setContUnchanged(true);
      setContStatus({
        tone: "conflict",
        text: `${message} The server could not be read to verify the outcome, so your change may or may not have been committed. Editing stays locked. Check again, unlock to retry, or discard.`,
      });
      return "unread";
    }
    setContUnchanged(false);
    setData(back);
    if (framed) {
      // The project moved on without this change, so a late copy of the request is refused by its version. The typed value goes on from here.
      const clash = continueContingency(back, base);
      contAttemptRef.current = null; contLockedRef.current = false; setContLocked(false);
      const said = clash ?? "The project was changed by someone else. Your contingency is kept. Save again.";
      contMovedText.current = said;
      setContStatus({ tone: "conflict", text: said });
      return "other";
    }
    setContStatus({
      tone: "conflict",
      text: `${message} The server now holds different state than this draft started from. Discard to reload the current state (your typed value stays visible for reference).`,
    });
    return "other";
  }

  const recheckContingency = () => singleFlight(async () => {
    if (contBusy || !contAttemptRef.current) return undefined;
    setContBusy(true);
    const res = await fetchCostLines(project, sheet);
    setContBusy(false);
    const okBack = res && (res as { ok?: unknown }).ok === true ? (res as CostLinesPayload) : null;
    return classifyContingencyReadback(okBack);
  });

  const unlockContingency = () => { if (!contBusy && contUnchanged && !contMoved) unlockContingencyNow(); };
  const unlockContingencyNow = () => {
    contAttemptRef.current = null;
    contLockedRef.current = false;
    setContUnchanged(false);
    setContLocked(false);
    setContStatus({ tone: "conflict", text: "Unlocked for CAS-protected retry. If the earlier request already landed, the server will refuse a duplicate." });
  };

  const discardContingency = () => {
    if (contBusy) return;
    contAttemptRef.current = null;
    contDirtyRef.current = false;
    contLockedRef.current = false;
    setContUnchanged(false);
    setContLocked(false);
    setContStatus(null);
    void load(true);
  };

  /** New workspace: the project moved on. The typed percentage goes on from the version now read; a percentage changed by someone else is
   *  named first. Returns that sentence, or null when nothing about the contingency changed. */
  const continueContingency = (now: CostLinesPayload, was: ContBase): string | null => {
    const next = snapshotContBase(now, project, sheet);
    if (!next) return "The contingency can no longer be changed here.";
    contBaseRef.current = next; setContBase(next);
    return next.pct === was.pct && next.source === was.source && next.scenarioId === was.scenarioId ? null
      : `Someone else changed the contingency. Saved now: ${next.pct === null ? "none" : `${next.pct} %`}. Yours is kept. Save again to use yours.`;
  };
  const contRefused = (text: string, tone: "error" | "conflict" = "error"): StepResult => { setContStatus({ tone, text }); return { kind: "refused", message: text }; };
  const saveContingency = async (clear: boolean): Promise<StepResult> => await singleFlight(async (): Promise<StepResult> => {
    const c = data?.contingency;
    const cmd = data?.save.contingency;
    if (framed && contMoved && !contLockedRef.current && data && contBaseRef.current && loadedKey === reloadKey) {
      const clash = continueContingency(data, contBaseRef.current);
      if (clash) return contRefused(clash, "conflict");
    }
    const base = contBaseRef.current;
    const liveState = dirtyTotal.getLiveState();
    const otherPending = liveState.pendingKeys.some((k) => k !== contKey);
    const hasMixedLines = mine.length > 0 || baseStaged.length > 0;
    if (hasMixedLines && !inJointSave(contKey)) {        // one joint request: the lines and the percentage are checked together
      return contRefused("Save or discard your staged cost-line edits first before changing contingency so stale CAS tokens are never mixed. Nothing was changed.", "conflict");
    }
    if (!c || !cmd || !isSameScope(base, project, sheet) || readOnlyProject || !c.editable || loadedKey !== reloadKey || inFlight || unknownBatch !== null || contBusy || contLockedRef.current || (contMoved && !framed) || otherPending) {
      return { kind: "refused", message: "The contingency cannot be saved now." };
    }
    const raw = contInput.trim();
    if (!clear) {
      if (raw === "" || !/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(raw)) {
        return contRefused(raw === "" ? "Enter a percentage between 0 and 100 (enter 0 explicitly for 0%), or click Clear." : "Contingency percentage must be a finite number between 0 and 100.");
      }
      const parsed = Number(raw);
      if (!Number.isFinite(parsed) || parsed < 0 || parsed > 100) {
        return contRefused("Contingency percentage must be a finite number between 0 and 100.");
      }
    }
    const pctToSave = clear ? null : Number(raw);
    setContBusy(true);
    setContStatus(null);
    const res = await saveCostContingency({
      url: cmd.url,
      project,
      kind: c.kind,
      contingencyPct: pctToSave,
      clear,
      csrfToken: cmd.csrf_token,
      contentHash: base.contentHash,
      workbookVersion: base.workbookVersion,
    });
    if (res.kind === "saved") {
      let refreshed = await load(true);
      if (refreshed !== "ok") refreshed = await load(true);
      setContBusy(false);
      if (refreshed !== "ok") {
        contAttemptRef.current = framed ? { base, clear, pct: pctToSave, message: "The contingency was saved." } : null;
        contLockedRef.current = true;
        setContLocked(true);
        setContUnchanged(framed);
        setContStatus({ tone: "conflict", text: "The contingency Save was committed, but the refreshed state could not be read. Editing stays locked so stale tokens are never reused. Reload to continue. The model was not run." });
        onMutated?.();
        return { kind: "unknown", message: "The contingency was saved, but the new state could not be read." };
      }
      setContStatus({
        tone: "ok",
        text: res.contingency.pct === null
          ? `Cleared ${sheet === "capex" ? "CAPEX" : "OPEX"} percentage contingency (reference rule). The model was not run.`
          : `Saved ${sheet === "capex" ? "CAPEX" : "OPEX"} contingency ${res.contingency.pct}%. The model was not run.`,
      });
      const hash = contBaseRef.current?.contentHash;
      rememberOwnSave(hash);
      onMutated?.();
      return { kind: "saved", hash };
    }
    if (res.kind === "refused") {
      setContStatus({ tone: "error", text: res.message });
      const back = await fetchCostLines(project, sheet);
      if (back && (back as { ok?: unknown }).ok === true) {
        setData(back as CostLinesPayload);
        if (framed && (back as CostLinesPayload).save.content_hash !== base.contentHash) {
          setContBusy(false);
          return contRefused(continueContingency(back as CostLinesPayload, base) ?? "The project was changed by someone else. Your contingency is kept. Save again.", "conflict");
        }
      }
      setContBusy(false);
      return { kind: "refused", message: res.message };
    }
    contLockedRef.current = true;
    setContLocked(true);
    contAttemptRef.current = { base, clear, pct: pctToSave, message: res.message };
    const backRes = await fetchCostLines(project, sheet);
    setContBusy(false);
    const okBack = backRes && (backRes as { ok?: unknown }).ok === true ? (backRes as CostLinesPayload) : null;
    const seen = classifyContingencyReadback(okBack);
    if (framed && seen === "other") return { kind: "refused", message: contMovedText.current };
    return seen === "saved" ? { kind: "saved", hash: contBaseRef.current?.contentHash }
      : { kind: "unknown", message: "We could not confirm the contingency." };
  }) ?? { kind: "refused", message: "A cost save is already in progress." };

  const framed = useFramed();
  useSeparateWriter(framed ? {
    key: contKey, label: "Costs", order: WRITER_ORDER.contingency, dirty: contDirty,
    hash: loadedKey === reloadKey ? data?.save.content_hash ?? null : null,
    save: () => saveContingency(false),
    check: async (): Promise<CheckResult> => {
      if (!contAttemptRef.current) {
        // The sent value was discarded meanwhile: only the saved state is left to show.
        const now = await fetchCostLines(project, sheet);
        if (!now || (now as { ok?: unknown }).ok !== true) return { kind: "unknown", message: "The saved contingency could not be read." };
        contLockedRef.current = false; setContLocked(false); setContStatus(null);
        await load(false);
        onMutated?.();
        const pct = (now as CostLinesPayload).contingency?.pct ?? null;
        return { kind: "settled", message: `The saved contingency is ${pct === null ? "not set" : `${pct} %`}.` };
      }
      const seen = await recheckContingency();
      if (seen === "saved") return { kind: "saved", hash: contBaseRef.current?.contentHash };
      if (seen === undefined || seen === "unread") return { kind: "unknown", message: "The saved contingency could not be read." };
      if (seen === "same") unlockContingencyNow();
      return { kind: "not_saved", message: seen === "other" ? contMovedText.current : undefined };
    },
  } : null);

  useEffect(() => {
    setProfiles(null);
    if (sheet !== "capex") return undefined;
    const controller = new AbortController();
    void (async () => {
      try {
        const r = await fetch(`/v2/model-react/capex/profiles?project=${encodeURIComponent(project)}`, { credentials: "same-origin", cache: "no-store", signal: controller.signal, headers: { Accept: "application/json" } });
        const body = await r.json() as { ok?: boolean; saved?: { rows?: Record<string, { shape?: string; milestone?: string }>; error?: string | null; binding?: { saved?: boolean; bound?: boolean } } };
        if (!controller.signal.aborted && r.ok && body.ok) {
          const binding = body.saved?.binding;
          setProfiles({ rows: body.saved?.rows ?? {}, broken: Boolean(body.saved?.error) || Boolean(binding?.saved && !binding.bound) });
        }
      } catch { /* the column then shows a dash: it is optional context */ }
    })();
    return () => controller.abort();
  }, [project, sheet, reloadKey]);

  const section: EditSection = sheet;
  const mine = changes.edits.filter((e) => e.section === section);
  // One dirty count per staged LINE so the shell's leave guard reads the same number the old editor reported.
  const stagedLines = new Set(mine.map((e) => e.key.split("#")[0])).size;
  useReportDirty(`cost-lines-${sheet}`, stagedLines);
  useReportPending(`cost-lines-${sheet}`, inFlight);
  // OPEX base amounts are canonical cells (same field ids and writer as the Assumptions grid) staged in the same store.
  const bases: ReadonlyArray<CostLineGroupBase> = sheet === "opex" ? (data?.projection?.bases ?? []) : [];
  const baseIds = new Set(bases.map((b) => b.field_id));
  const baseStaged = changes.edits.filter((e) => baseIds.has(e.key) && e.section === sectionOfField(e.key));
  useReportDirty("opex-base", baseStaged.length);
  const hasStagedLines = mine.length > 0 || baseStaged.length > 0;

  const columns = sheet === "opex" ? COLUMNS_OPEX : COLUMNS_CAPEX;
  const baselineOf = (line: CostLinePayload, col: string) =>
    col === "label" ? line.label : col === "amount" ? textOf(line.amount_keur) : textOf(line.inflation_pct);

  const valueOf = (line: CostLinePayload, col: string) =>
    changes.get(section, `${line.sub_line_id}#${col}`)?.value ?? baselineOf(line, col);

  const allLines = data?.lines ?? [];
  // A project switch cannot show the preceding project's comment, even before effects settle.
  const inspected = inspector?.project === project && inspector.sheet === sheet && narrow
    ? allLines.find((line) => line.sub_line_id === inspector.line) : undefined;
  useEffect(() => {
    const dialog = commentDialog.current;
    if (inspected && dialog && !dialog.open) dialog.showModal();
    else if (!inspected && dialog?.open) dialog.close();
  }, [inspected]);
  const projection = data?.projection ?? null;
  const groupInfo = new Map((projection?.groups ?? []).map((g) => [g.code, g]));
  const lineInfo = new Map((projection?.lines ?? []).map((l) => [l.sub_line_id, l]));
  const profileKey = (line: CostLinePayload) => lineInfo.get(line.sub_line_id)?.finco_display_code ?? "";
  const profileEligible = (line: CostLinePayload) => line.active && Boolean(profileDraft?.data?.items.some(i => i.item_key === profileKey(line)));
  const openInlineProfile = (line: CostLinePayload) => {
    setProfileLine(line.sub_line_id);
    if (narrow) { setProfileInspector(true); setInspector({ project, sheet, line: line.sub_line_id }); }
  };
  const toggleProfileEditing = () => {
    setProfileEditing(v => !v);
    if (narrow && !profileEditing) {
      const first = allLines.find(profileEligible) ?? allLines.find(l => l.active);
      if (first) openInlineProfile(first);
    }
  };
  const needle = (localQuery || query).trim().toLowerCase();
  const isChanged = (line: CostLinePayload) => mine.some((e) => e.key.split("#")[0] === line.sub_line_id);
  const filtered = allLines.filter((line) => {
    if (needle) {
      const hay = `${line.label} ${costGroupLabel(line.category, data?.line_management?.eligible_groups ?? [])}`.toLowerCase();
      if (!hay.includes(needle) && !isChanged(line)) return false;
    }
    if (filter === "nonzero") return Number(valueOf(line, "amount")) !== 0;
    if (filter === "changed") return isChanged(line);
    if (filter === "inactive") return !line.active || lineInfo.get(line.sub_line_id)?.mapping_status === "UNRESOLVED";
    return true;
  });
  const lines = filtered.filter((l) => !collapsed.has(l.category));
  const readOnlyReason = data?.project.read_only_reason;
  const readOnlyProject = Boolean(readOnlyReason) || (data?.project.protected_reference ?? true);
  // The grid is "refreshing" from the moment the workspace announces newer saved data until the read for it has landed: the composite
  // identity held in `data` belongs to the older state, so no line command may use it (a stale token would only be refused).
  const refreshing = loadedKey !== reloadKey;
  const locked = inFlight || unknownBatch !== null;
  const editableLine = (line: CostLinePayload) => line.active && !readOnlyProject && !locked;

  const model = useMemo<GridModel>(() => ({
    columns,
    rows: lines.map((line) => ({ id: line.sub_line_id, editable: Object.fromEntries(columns.map((c) => [c, editableLine(line)])) })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [lines, columns, readOnlyProject, locked]);

  const validators: Record<string, CellValidator> = { label: labelValidator, amount: amountValidator, inflation: inflationValidator };

  const stageInput = (line: CostLinePayload, col: string, typed: string): StageInput => {
    const verdict = validators[col](typed);
    const baseline = baselineOf(line, col);
    const equal = col === "label" ? typed === baseline : sameDecimalText(typed.trim(), baseline);
    return {
      section, key: `${line.sub_line_id}#${col}`,
      label: `${line.label} — ${col === "label" ? "description" : col === "amount" ? "amount" : "inflation"}`,
      unit: col === "amount" ? "kEUR" : col === "inflation" ? "%" : "",
      baseline, value: equal ? baseline : typed, rowVersion: line.row_version,
      canonical: verdict.ok && !equal ? verdict.value : undefined,
      error: verdict.ok || equal ? undefined : verdict.message,
      meta: { label: line.label, amount_keur: textOf(line.amount_keur), notes: line.notes ?? "" },
    };
  };

  const container = useRef<HTMLDivElement>(null);
  const [pasteNote, setPasteNote] = useState("");
  const keys = useGridKeys(container, {
    model, validators,
    restore: (rowId, colId, value) => {
      const line = lines.find((l) => l.sub_line_id === rowId);
      if (line) changes.stage(stageInput(line, colId, value));
    },
    applyPaste: (assignments: PasteAssignment[]) => {
      changes.stageMany(assignments.flatMap((a) => {
        const line = lines.find((l) => l.sub_line_id === a.rowId);
        return line ? [stageInput(line, a.colId, a.value)] : [];
      }));
      setPasteNote(`Pasted ${assignments.length} cell${assignments.length === 1 ? "" : "s"}. Nothing is saved yet.`);
    },
    rejectPaste: (plan) => setPasteNote(`Paste rejected, nothing was changed: ${plan.errors[0].message}${plan.errors.length > 1 ? ` (+${plan.errors.length - 1} more)` : ""}`),
    undo: changes.undo, redo: changes.redo,
  });

  const stagedPatch = () => {
    const patch: Record<string, { label?: string; amount_keur?: string; inflation_pct?: string; notes?: string }> = {};
    for (const edit of mine) {
      const [id, col] = edit.key.split("#");
      const entry = patch[id] ?? (patch[id] = {});
      const submit = edit.canonical ?? edit.value;
      if (col === "label") entry.label = edit.value;
      else if (col === "amount") entry.amount_keur = submit;
      else if (col === "inflation") entry.inflation_pct = submit;
      else if (col === "notes") entry.notes = edit.value;
    }
    return patch;
  };

  const save = () => singleFlight(async () => {
    if (contDirty || contLocked || contBusy) {
      setStatus({ tone: "conflict", text: "Save, discard, or reconcile your contingency edit before saving staged lines so CAS tokens are never mixed. Nothing was changed." });
      return;
    }
    if (!data || inFlight || mine.length === 0) return;
    if (changes.invalidCount > 0) { setStatus({ tone: "error", text: "Fix the highlighted values first. Nothing was saved." }); return; }
    const built = buildCostLineEdits(sheet, stagedPatch(), data.lines);
    if (!built.ok) { setStatus({ tone: "error", text: built.message }); return; }
    setInFlight(true); setStatus(null);
    const result = await saveCostLinesBatch({ saveUrl: data.save.url, project, csrfToken: data.save.csrf_token, workbookVersion: data.save.workbook_version, contentHash: data.save.content_hash, sheet, edits: built.edits });
    if ("kind" in result) {
      if (result.kind === "unknown") setUnknownBatch(built.edits);
      setStatus({ tone: "conflict", text: result.message });
    } else if (result.ok) {
      setStatus({ tone: "ok", text: `${result.savedCount} line(s) saved atomically. The model was not run; results are outdated until the next Run.` });
      await load();                                                  // read the saved lines first: the cells then change straight from the typed text to the saved text
      for (const edit of mine) changes.revert(edit.id);
      onMutated?.();
    } else setStatus({ tone: "error", text: result.message });
    setInFlight(false);
  });

  const reconcile = async () => {
    if (!unknownBatch) return;
    setInFlight(true);
    setStatus({ tone: "conflict", text: "Checking the saved lines on the server…" });
    const fresh = await fetchCostLines(project, sheet);
    if (!fresh || (fresh as { ok?: unknown }).ok !== true) {
      setInFlight(false);
      setStatus({ tone: "error", text: "The saved lines could not be read. Nothing was changed; check the connection and try again." });
      return;
    }
    const verdict = classifyBatchAttempt(unknownBatch, (fresh as CostLinesPayload).lines);
    setUnknownBatch(null);
    await load(); onMutated?.();
    if (verdict === "committed") {
      for (const edit of mine) changes.revert(edit.id);
      setStatus({ tone: "ok", text: "Reconciled: this batch had been committed on the server. It was not sent twice and the model was not run." });
    } else if (verdict === "not_committed") setStatus({ tone: "ok", text: "Reconciled: the batch did not reach the server, so nothing changed. Your edits are kept — press Save to retry." });
    else setStatus({ tone: "conflict", text: "Reconciled: some lines changed elsewhere. Your edits are kept; review them, then Save against the latest version." });
    setInFlight(false);
  };

  const switchSheet = (next: Sheet) => { if (next !== sheet) confirmIfDirty(() => onSheet?.(next), { ignore: (key) => !key.startsWith("cost-") }); };
  const headingId = useId();

  if (!data) return loadError
    ? <div className="fm-banner" role="alert"><span className="fm-demo-label">UNAVAILABLE</span><span className="fm-banner-copy">{loadError}</span><button type="button" className="fm-btn" onClick={() => void load()}>Retry</button></div>
    : <p className="fm-info-note" role="status">Loading…</p>;

  const capacity = projection?.capacity ?? null;
  const perYear = sheet === "opex";
  // Timeline columns exist only on the dense desktop grid, only while the server answers for THIS project, and only as read-only cells.
  const tlCapex = capexTl.project === project && capexTl.kind === "ready" ? capexTl : null;
  const tlOpex = opexTl.project === project && opexTl.kind === "ready" ? opexTl.data : null;
  const timelineCols: ColId[] = !timelineOn || narrow ? [] : sheet === "capex"
    ? (tlCapex ? ["sigma", ...Array.from({ length: tlCapex.months }, (_, i) => `tl:${i + 1}` as ColId)] : [])
    : (tlOpex ? tlOpex.years.map((_, i) => `tl:${i + 1}` as ColId) : []);
  const cols: ColId[] = denseWorkbench
    ? narrow ? (sheet === "capex" ? ["line", "amount"] : ["line", "amount", "infl"])
      : ["line", "amount", "perMw", sheet === "capex" ? "profile" : "infl", ...timelineCols, "menu", ...(showComments ? ["notes" as const] : [])]
    : narrow
    ? (sheet === "capex" ? ["line", "amount"] : ["line", "amount", "infl"])
    : sheet === "capex"
      ? ["line", "amount", "perMw", "profile", "status", "menu"]
      : ["line", "amount", "perMw", "infl", "status", "menu"];
  const amountAt = cols.indexOf("amount");
  const total = sumDecimals(allLines.filter((l) => l.active).map((l) => valueOf(l, "amount")));
  const fmtKeur = (n: number | string | null) => showKeur(n, unit, precision);
  const fmtPerMw = (n: number | string | null) => denseWorkbench ? showPerMwKeur(n, unit, precision) : fmtKeur(n);
  // C2: which month columns are on screen right now (measured from the header cells themselves, so the indicator always
  // matches what the user sees). The sticky Line/Amount columns cover the scrolled-under months, hence the content offset.
  const updateTlWindow = () => {
    const wrap = container.current;
    if (!wrap) return;
    const ths = Array.from(wrap.querySelectorAll<HTMLTableCellElement>("thead th.ci-h-tl"));
    if (!ths.length) { setTlWindow({ first: 1, last: 0 }); return; }
    const wrapR = wrap.getBoundingClientRect();
    const contentLeft = denseWorkbench ? wrapR.left + 422 : wrapR.left;      // sticky Line (310) + Amount (112) columns
    let first = 0, last = 0;
    ths.forEach((th, i) => {
      const r = th.getBoundingClientRect();
      if (r.right > contentLeft + 1 && r.left < wrapR.right - 1) { if (!first) first = i + 1; last = i + 1; }
    });
    setTlWindow({ first, last });
  };
  const scrollTl = (dir: number) => container.current?.scrollBy({ left: dir * 6 * 88, behavior: "smooth" });
  const jumpTl = (edge: "start" | "end") => {
    const wrap = container.current;
    if (!wrap) return;
    wrap.scrollTo({ left: edge === "start" ? 0 : wrap.scrollWidth, behavior: "smooth" });
  };
  // Totals follow the chosen unit; the amount inputs are always kEUR. Whenever the unit is not kEUR the totals say which unit they are in.
  const unitTag = unit === "kEUR" ? null : <small className="ci-preview"> {unit}</small>;
  const title = sheet === "capex" ? "CAPEX" : "OPEX";
  // Every canonical group is shown (an empty group offers "+ Add line"); calculated groups are explained, never editable.
  const eligibleCodes = new Set((data.line_management?.eligible_groups ?? []).map((g) => g.code));
  const showEmpty = filter === "all" && !needle;
  const groupOrder = (() => {
    const fromLines = Array.from(new Set(filtered.map((l) => l.category)));
    if (!projection) return fromLines;
    const withLines = new Set(fromLines);
    const out = projection.groups.map((g) => g.code).filter((c) => withLines.has(c) || (showEmpty && (eligibleCodes.has(c) || groupInfo.get(c)?.mapping_status === "DERIVED")));
    for (const c of fromLines) if (!out.includes(c)) out.push(c);
    return out;
  })();
  const openAdd = (cat: string | undefined) => {
    if (!cat) return;
    setCollapsed((prev) => { if (!prev.has(cat)) return prev; const next = new Set(prev); next.delete(cat); return next; });
    setAddGroup(cat);
    setGroupPreset({ code: cat, nonce: Date.now() });
  };
  const baseRowFor = (cat: string) => bases.find((b) => b.group === cat);
  const stageBase = (row: CostLineGroupBase, name: string, typed: string) => {
    const id = row.field_id;
    const verdict = amountValidator(typed);
    const baseline = row.value;
    const equal = sameDecimalText(typed.trim(), baseline);
    changes.stage({ section: sectionOfField(id), key: id, label: `${name} — base amount`, unit: "kEUR/yr", baseline, value: equal ? baseline : typed,
                    canonical: verdict.ok && !equal ? verdict.value : undefined,
                    error: verdict.ok || equal ? undefined : verdict.message }, { coalesce: true });
  };
  const editedAmount = (line: CostLinePayload) => {
    const edit = changes.get(section, `${line.sub_line_id}#amount`);
    return edit ? (edit.canonical ?? (edit.error ? null : edit.value)) : undefined;
  };

  const notesField = (line: CostLinePayload) => {
    const rawNote = line.notes ?? "";
    const isSeedBoilerplate = rawNote.trim() === GENERIC_SEED_NOTE;
    const staged = changes.get(section, `${line.sub_line_id}#notes`);
    const displayValue = staged !== undefined ? staged.value : (isSeedBoilerplate ? "" : rawNote);
    return (
      <input className="fm-input ux-comment-input" aria-label={`Notes for ${line.label}`}
        placeholder="Add note…" data-cost-notes-for={line.sub_line_id} disabled={!editableLine(line)}
        value={displayValue}
        onChange={(event) => changes.stage({
          section, key: `${line.sub_line_id}#notes`, label: `${line.label} — notes`, unit: "", baseline: rawNote,
          value: event.target.value, rowVersion: line.row_version, meta: { label: line.label, amount_keur: textOf(line.amount_keur) },
        }, { coalesce: true })} />
    );
  };
  const openComment = (line: CostLinePayload) => {
    setProfileInspector(false);
    setShowComments(true);
    if (narrow) setInspector({ project, sheet, line: line.sub_line_id });
    else window.requestAnimationFrame(() => container.current?.querySelector<HTMLInputElement>(`[data-cost-notes-for="${CSS.escape(line.sub_line_id)}"]`)?.focus());
  };
  const closeInspector = () => { setInspector(null); setShowComments(true); commentDialog.current?.close(); };
  const infoState = (line: CostLinePayload) => lineInfo.get(line.sub_line_id)?.mapping_status === "UNRESOLVED"
    ? "To be confirmed" : !editableLine(line) ? "Locked" : "";
  const inputTd = (line: CostLinePayload, col: "label" | "amount" | "inflation", r: number, c: number) => {
    const rowEditable = editableLine(line);
    const edit = changes.get(section, `${line.sub_line_id}#${col}`);
    const raw = valueOf(line, col);
    const value = raw;
    const errorId = `${headingId}-${r}-${c}-err`;
    const label = `${col === "label" ? "Label" : col === "amount" ? "Amount" : "Inflation"} for ${line.label}`;   // the original editor's accessible names
    const field = (
      <input className={`fm-input ws2-cell ${col === "label" ? "ws2-cell-text" : ""}`} type="text"
        inputMode={col === "label" ? "text" : "decimal"} autoComplete="off" spellCheck={false}
        aria-label={label} aria-invalid={edit?.error ? true : undefined} aria-describedby={edit?.error ? errorId : undefined}
        data-r={r} data-c={c} data-changed={edit ? "true" : undefined}
        value={value} disabled={!rowEditable} data-exact={col === "amount" ? raw : undefined}
        onFocus={keys.onFocus} onKeyDown={keys.onKeyDown} onPaste={keys.onPaste}
        onChange={(event) => { setStatus(null); setPasteNote(""); changes.stage(stageInput(line, col, event.target.value), { coalesce: true }); }} />
    );
    const notesBlock = col === "label" && !denseWorkbench ? (
      <details className="ws2-row-notes">
        <summary>{line.active ? "Notes" : "Notes · inactive line"}</summary>
        {notesField(line)}
      </details>
    ) : null;
    return (
      <td key={col} className={col === "label" ? "ci-col-line" : col === "amount" ? "ci-col-amount" : undefined}>
        {col === "label"
          ? <div className="ws2-label-wrap">{field}{notesBlock}
              {denseWorkbench && <>
                {(!line.active || isChanged(line) || infoState(line)) && <span className="ux-line-state" title={infoState(line) || undefined}>
                  {!line.active ? "Inactive" : isChanged(line) ? "Staged" : infoState(line)}</span>}
                {narrow && (
                  <button type="button" className="ux-comment-presence" data-comment-presence={Boolean(line.notes) && (line.notes ?? "").trim() !== GENERIC_SEED_NOTE ? "saved" : "none"}
                    aria-label={`Details and notes for ${line.label}`} title="Line details and notes"
                    onClick={() => openComment(line)}>⋯</button>
                )}
              </>}
            </div>
          : col === "amount" ? <span className="ci-amt">{field}<span className="ci-amt-shown" aria-hidden="true" data-amt-shown="true">{showKeur(raw, "kEUR", precision)}</span></span>
          : field}
        {edit?.error && <small id={errorId} className="ws2-cell-error" role="alert">{edit.error}</small>}
      </td>
    );
  };

  const staticTd = (id: ColId, line: CostLinePayload) => {
    const info = lineInfo.get(line.sub_line_id);
    switch (id) {
      case "perMw": {
        const preview = editedAmount(line);
        const saved = info?.per_mw_keur ?? null;
        const text = preview !== undefined ? (preview && capacity?.available ? divideDecimalText(preview, capacity.mw) : null) : saved;
        const live = line.active && capacity?.available && text !== null;
        return (
          <td key={id} className="ci-num ci-col-permw" data-per-mw={line.sub_line_id} data-per-mw-state={!live ? "unavailable" : preview !== undefined ? "preview" : "saved"}
              title={!live ? (capacity?.note ?? "Per-MW is shown for active lines when the installed capacity is known.") : preview !== undefined ? "Unsaved preview — not saved" : undefined}>
            {live ? <>{fmtPerMw(text)}{preview !== undefined && <small className="ci-preview"> unsaved preview</small>}</> : "—"}
          </td>);
      }
      case "sigma": {
        const key = info?.finco_display_code ?? "";
        const row = line.active && tlCapex ? tlCapex.rows[key] : undefined;
        return <td key={id} className="ci-num ci-col-sigma" data-timeline-sigma={line.sub_line_id} data-timeline-state={row ? row.status : "none"}
                   title={row ? (row.status === "invalid" ? `The server rejects this saved profile: ${row.detail ?? "invalid"}` : "Total of the saved profile; the server enforces 100%") : undefined}>{row ? row.sigma : "—"}</td>;
      }
      case "profile": return (
        <td key={id} className="ci-col-profile" data-cost-profile={line.sub_line_id}>
          {profileEditing && profileDraft ? <div className="pr2b-profile-cell">
            {profileEligible(line) ? <><ProfileShapeSelect itemKey={profileKey(line)} label={line.label} />
              <button type="button" className="ci-link" data-pr2b-open={line.sub_line_id} aria-label={`Edit profile percentages or milestone for ${line.label}`}
                aria-expanded={profileLine === line.sub_line_id} onClick={() => profileLine === line.sub_line_id && !narrow ? setProfileLine(null) : openInlineProfile(line)}>Edit % / month</button></>
              : <span data-pr2b-unavailable={line.sub_line_id}>{!profileDraft.data ? profileDraft.loadError ? "Not available — profile eligibility could not be loaded" : "Loading profile eligibility…" : "Not available — inactive or unsupported line"}</span>}
          </div> : profiles === null ? "—" : (() => {
            const pKey = info?.finco_display_code ?? "";
            const hasOverride = Boolean(profiles.rows[pKey]);
            return (
              <button type="button" className="ci-link ci-profile"
                      title={hasOverride ? "Custom saved monthly profile — click to edit in Monthly schedule." : "Default — per-category construction timing (no profile override). Click to customize."}
                      data-profile-link={line.sub_line_id}
                      onClick={() => openProfileEditor(pKey, onOpenProfile)}>
                {profileText(profiles, pKey)} ▸
              </button>
            );
          })()}
        </td>);
      case "status": return (
        <td key={id} className="ci-col-status" data-cost-status={line.sub_line_id}>
          {!line.active ? <span className="ws2-chip">Inactive</span>
            : isChanged(line) ? <span className="ws2-chip ws2-chip-changed">Changed</span>
            : info?.mapping_status === "UNRESOLVED" ? <span className="ws2-chip" data-mapping-status="UNRESOLVED" title={MAPPING_NOTE.UNRESOLVED}>To be confirmed</span>
            : editableLine(line) ? <span className="ws2-chip ws2-chip-ok">Editable</span> : <span className="ws2-chip">Locked</span>}
        </td>);
      case "menu": return (
        <td key={id} className="ci-col-menu">
          <RowMenu line={line} open={menuFor === line.sub_line_id} disabled={readOnlyProject || refreshing || locked || cmdLocked}
                   profileNote={sheet === "capex" && line.active && profiles?.rows[info?.finco_display_code ?? ""]
                     ? "This line has a saved monthly profile. Deactivating keeps it, but the next Run is refused until you reactivate the line or remove its profile in Monthly schedule." : undefined}
                   onToggle={() => setMenuFor(menuFor === line.sub_line_id ? null : line.sub_line_id)}
                   onAction={(active) => { setMenuFor(null); setRowAction({ lineId: line.sub_line_id, active, nonce: Date.now() }); }} />
        </td>);
      case "notes": return <td key={id} className="ux-col-notes">{notesField(line)}</td>;
      default: {
        if (id.startsWith("tl:")) return timelineTd(id, line);
        return <td key={id} />;
      }
    }
  };
  // One read-only timeline cell: M<n> (CAPEX, server preview of the SAVED profile) or Y<n> (OPEX, server saved-line projection). Unavailable is a dash, never 0.
  const timelineTd = (id: ColId, line: CostLinePayload) => {
    const n = Number(id.slice(3));
    if (sheet === "capex") {
      const key = lineInfo.get(line.sub_line_id)?.finco_display_code ?? "";
      const row = line.active && tlCapex ? tlCapex.rows[key] : undefined;
      const reason = !line.active ? "Inactive line"
        : !row ? "Model default timing — monthly values unavailable in this view" : row.status !== "valid" ? (row.detail ?? "Server preview unavailable") : "";
      const value = row?.status === "valid" ? row.cells?.[n - 1] : undefined;
      return <td key={id} className="ci-num ci-col-tl" data-timeline-cell={`${line.sub_line_id}:M${n}`} data-timeline-state={value !== undefined ? "server" : "unavailable"} title={value !== undefined ? undefined : reason}>{value !== undefined ? value : "—"}</td>;
    }
    const entry = line.active ? tlOpex?.byLine[line.sub_line_id] : undefined;
    const raw = entry?.values[n - 1];
    const known = raw !== undefined && raw !== null && !Number.isNaN(raw);
    return <td key={id} className="ci-num ci-col-tl" data-timeline-cell={`${line.sub_line_id}:Y${n}`} data-timeline-state={known ? "server" : "unavailable"}
               title={known ? undefined : line.active ? "Not in the saved projection yet (save the line, then reload)" : "Inactive line"}>{known ? fmtKeur(raw as number) : "—"}</td>;
  };

  const HEAD: Record<Exclude<ColId, `tl:${number}`>, string> = { line: "Line", amount: "Amount (kEUR)", perMw: perMwLabel(unit, perYear), infl: framed ? "Rise, % a year" : "Inflation (%)", profile: "Payment profile", status: "Status", menu: "", notes: "Notes", sigma: "Σ %" };
  const headOf = (id: ColId) => id.startsWith("tl:") ? `${sheet === "capex" ? "M" : "Y"}${id.slice(3)}` : HEAD[id as Exclude<ColId, `tl:${number}`>];
  const baseTr = (cat: string, row: CostLineGroupBase) => {
    const id = row.field_id;
    const name = costGroupLabel(cat, data.line_management?.eligible_groups ?? []);
    const edit = changes.get(sectionOfField(id), id);
    const rawBase = edit?.value ?? row.value;
    const value = rawBase;
    const live = edit ? (edit.error ? null : edit.value) : row.value;
    const perMwText = capacity?.available && live !== null ? divideDecimalText(live, capacity.mw) : null;
    const editable = row.editable && !readOnlyProject && !locked && !saveAll.saving;
    const errorId = `${headingId}-base-${id}`;
    return (
      <tr key={`base-${id}`} data-base-row={id} data-line-kind="base">
        {cols.map((col) => col === "line" ? (
          <td key={col} className="ci-col-line"><div className="ws2-label-wrap"><span className="ws2-base-label">Group base amount</span>
            <small className="ci-preview" title="The saved yearly base amount of this group. It is saved with the other cells (Save changes) and adds to the lines below.">{!row.used_by_run && row.note ? `not used by the Run — ${row.note.replace(/ — edit on the OPEX sheet$/, "")}` : readOnlyProject ? "read-only project" : "saved with Save changes"}</small></div></td>
        ) : col === "amount" ? (
          <td key={col} className="ci-col-amount">
            <span className="ci-amt"><input className="fm-input ws2-cell" type="text" inputMode="decimal" autoComplete="off" spellCheck={false} data-base-input={id}
              aria-label={`Base amount for ${name}`} aria-invalid={edit?.error ? true : undefined} aria-describedby={edit?.error ? errorId : undefined}
              data-changed={edit ? "true" : undefined} value={value} data-exact={rawBase} disabled={!editable}
              onChange={(event) => { setStatus(null); stageBase(row, name, event.target.value); }} />
            <span className="ci-amt-shown" aria-hidden="true" data-amt-shown="true">{showKeur(rawBase, "kEUR", precision)}</span></span>
            {edit?.error && <small id={errorId} className="ws2-cell-error" role="alert">{edit.error}</small>}
          </td>
        ) : col === "perMw" ? (
          <td key={col} className="ci-num ci-col-permw" data-per-mw-state={perMwText === null ? "unavailable" : edit ? "preview" : "saved"}
              title={perMwText === null ? (capacity?.note ?? "Per-MW is shown when the installed capacity is known.") : edit ? "Unsaved preview — not saved" : undefined}>
            {perMwText === null ? "—" : <>{fmtPerMw(perMwText)}{edit && <small className="ci-preview"> unsaved preview</small>}</>}
          </td>
        ) : col === "status" ? (
          <td key={col} className="ci-col-status">{edit ? <span className="ws2-chip ws2-chip-changed">Changed</span> : editable ? <span className="ws2-chip ws2-chip-ok">Editable</span> : <span className="ws2-chip">Locked</span>}</td>
        ) : col === "infl" ? (
          <td key={col} className="ci-num" title="No project-wide OPEX escalation input exists. Each base amount escalates at its factory item's own yearly rate (for example 2% on solar and wind items; driver-derived rows at their driver rate); the projection lists each row's rate.">—</td>
        ) : <td key={col} className={col === "notes" ? "ux-col-notes" : col === "menu" ? "ci-col-menu" : col.startsWith("tl:") ? "ci-col-tl" : col === "sigma" ? "ci-col-sigma" : col === "profile" ? "ci-col-profile" : undefined} />)}
      </tr>
    );
  };
  let rowIndex = 0;

  return (
    <section className="fm-card fm-section" aria-label={`${title} line items`} data-cost-grid={sheet} data-density={density} data-dense-workbench={denseWorkbench || undefined}>
      <div className="fm-card-title ci-detail-head" hidden={denseWorkbench}>
        <h2 id={headingId}>{title} — all lines</h2>
        <span className="ci-detail-sub" data-cost-subtitle="true">{allLines.length} lines · scenario {scenarioName}</span>
        <span className="fm-toolbar">
          {!denseWorkbench && <><button type="button" className={`fm-btn ${sheet === "capex" ? "fm-btn-primary" : ""}`} aria-pressed={sheet === "capex"} onClick={() => switchSheet("capex")}>CAPEX</button>
          <button type="button" className={`fm-btn ${sheet === "opex" ? "fm-btn-primary" : ""}`} aria-pressed={sheet === "opex"} onClick={() => switchSheet("opex")}>OPEX</button></>}
          {!denseWorkbench && <button type="button" className="fm-btn" aria-pressed={density === "compact"} data-density-toggle="true" onClick={toggleDensity}>Compact rows</button>}
        </span>
      </div>
      {refreshing && (
        <div className="fm-info-note" role="status" data-cost-refreshing="true">
          {loadError ? <>{loadError} <button type="button" className="fm-btn" onClick={() => void load()}>Retry</button></> : "Updating to the latest saved state… adding or retiring lines is available again in a moment."}
        </div>)}
      {readOnlyReason && <p className="fm-info-note">{readOnlyReason}</p>}
      {data.project.protected_reference && <div className="fm-banner" role="note"><span className="fm-demo-label">READ-ONLY TEMPLATE</span><span className="fm-banner-copy">Read-only. Line items of a reference are immutable.</span></div>}
      {sheet === "opex" && data?.projection && !data.projection.bases && (
        <div className="fm-info-note" role="status" data-opex-bases-unavailable="true">The six group base amounts could not be loaded, so they are not listed here. Reload to try again; saved base amounts are not changed.</div>)}
      {status && <div className="fm-info-note" role={status.tone === "ok" ? "status" : "alert"} data-tone={status.tone}>{status.text}</div>}
      {pasteNote && <div className="fm-info-note" role="status" data-paste-note="true">{pasteNote}</div>}
      {denseWorkbench && !narrow && timelineOn && (() => {
        const tl = sheet === "capex" ? capexTl : opexTl;
        if (tl.project !== project || tl.kind === "idle" || tl.kind === "loading") return <div className="fm-info-note" role="status" data-timeline-note="loading">Loading the saved timeline from the server…</div>;
        if (tl.kind === "error") return <div className="fm-info-note" role="alert" data-timeline-note="error">{tl.message} Line amounts are unaffected.</div>;
        return <div className="fm-info-note" role="status" data-timeline-note="ready">
          {sheet === "capex"
            ? <>Monthly cash outflow in <strong>kEUR</strong> — months M1…M{(tl as { months: number }).months}, exact server text that the browser never re-rounds — are the server preview of the <strong>saved</strong> payment profile (read-only; edit it in Monthly schedule, which has its own Save). Lines without a saved profile use the model default timing and show —.
                {!(tl as { bound: boolean }).bound && (tl as { bindingCode: string }).bindingCode ? <> Saved profile is not Run-compatible: {(tl as { bindingCode: string }).bindingCode}.</> : null}</>
            : <span data-opex-years-edit="canonical-writer-missing">Yearly amounts in <strong>{unit}</strong> — years Y1…Yn — are the server projection of the <strong>saved</strong> lines (full-year basis, read-only): the Year-1 amount carried forward with the line's own escalation. This is not Last Run all-in OPEX. Individual years cannot be edited here because a saved line holds only a Year-1 amount and one escalation rate; change those to change the series.</span>}
          {stagedLines > 0 ? <> Unsaved changes on {stagedLines} line(s) are <strong>not</strong> reflected here until you save.</> : null}
        </div>;
      })()}
      <div className="ci-linebar" data-ci-linebar="true">
        <input type="search" className="fm-input ci-linesearch" data-cost-search="true" value={localQuery} placeholder="Search line or group…"
               aria-label={`Search ${title} lines`} onChange={(e) => setLocalQuery(e.target.value)} />
        <span className="ci-filters" role="group" aria-label="Show lines">
          {FILTERS.map((f) => (
            <button key={f.id} type="button" className="fm-btn ci-filter" aria-pressed={filter === f.id} data-cost-filter={f.id} onClick={() => setFilter(f.id)}>{f.label}</button>
          ))}
        </span>
        <CostUnitSelect />
        {denseWorkbench && narrow && sheet === "capex" && profileDraft && <button type="button" className="fm-btn" data-pr2b-toggle="mobile" aria-pressed={profileEditing} onClick={toggleProfileEditing}>Edit profiles</button>}
        {denseWorkbench && !narrow && <button type="button" className="fm-btn" data-cost-timeline-toggle={sheet} aria-pressed={timelineOn}
          title={sheet === "capex" ? "Show the saved payment profile as months M1..Mn next to each line (read-only server preview)" : "Show the saved-line projection as years Y1..Yn next to each line (read-only server numbers)"}
          aria-label={sheet === "capex" ? "Months M1 to Mn timeline" : "Years Y1 to Yn timeline"} onClick={() => setTimelineOn((v) => !v)}>{sheet === "capex" ? "Months" : "Years"}</button>}
        <button type="button" className="fm-btn ci-addline" data-cost-addline="true" disabled={readOnlyProject || refreshing || cmdLocked}
                onClick={() => openAdd(addGroup ?? groupOrder.find((c) => eligibleCodes.has(c)))}>
          + Add line
        </button>
        <button type="button" ref={pasteButton} className="fm-btn" data-cost-paste-open={sheet} aria-expanded={pasteOpen} disabled={readOnlyProject}
                onClick={() => setPasteOpen((v) => !v)}>Paste rows</button>
        <button type="button" ref={stdButton} className="fm-btn" data-cost-standard-open={sheet} aria-expanded={stdOpen} disabled={readOnlyProject}
                title="Preview the standard catalogue lines this project does not carry yet; adding is a separate, confirmed, immediately saved action"
                onClick={() => setStdOpen((v) => !v)}>Standard lines</button>
        <button type="button" className="fm-btn" data-cost-expand="true" onClick={() => setCollapsed(collapsed.size ? new Set() : new Set(groupOrder))}>{collapsed.size ? "Expand all" : "Collapse all"}</button>
        <span className="ci-shown" data-cost-shown="true" role="status">{filtered.length} of {allLines.length} lines shown</span>
      </div>
      {pasteOpen && !readOnlyProject && (
        <CostPastePanel sheet={sheet} onClose={closePaste}
          targets={allLines.map((l): PasteTarget => ({ id: l.sub_line_id, label: l.label, group: l.category, amount: baselineOf(l, "amount"), editable: editableLine(l), staged: changes.get(section, `${l.sub_line_id}#amount`)?.value }))}
          knownGroups={Array.from(new Set([...eligibleCodes, ...allLines.map((l) => l.category)]))}
          timingOf={sheet === "capex" ? (id) => { const l = allLines.find((x) => x.sub_line_id === id); return l && profiles ? profileText(profiles, profileKey(l)) : "—"; } : undefined}
          disabledReason={refreshing ? "Updating to the latest saved state… paste is available again in a moment." : cmdLocked || locked ? "A line command or save is unresolved or running. Reload or wait; nothing can be staged now." : undefined}
          onStage={(rows: PreviewRow[], needCreation: number) => {
            setStatus(null);
            setPasteNote(`${rows.length} pasted amount${rows.length === 1 ? "" : "s"} staged. Nothing is saved yet: review the changes, then Save changes.${needCreation ? ` ${needCreation} pasted row${needCreation === 1 ? "" : "s"} matched no saved line and still need${needCreation === 1 ? "s" : ""} an explicit Add line.` : ""}`);
            closePaste();
            changes.stageMany(rows.flatMap((r) => { const l = allLines.find((x) => x.sub_line_id === r.targetId); return l && r.newKeur !== undefined ? [stageInput(l, "amount", r.newKeur)] : []; }));
          }} />)}
      {stdOpen && !readOnlyProject && (
        <StandardLinesPanel project={project} sheet={sheet} onClose={closeStd} refreshKey={data.save.content_hash}
          groupLabel={(code) => costGroupLabel(code, data.line_management.eligible_groups)}
          disabledReason={refreshing ? "Updating to the latest saved state… adding is available again in a moment." : cmdLocked || locked ? "A line command or save is unresolved or running. Reload or wait; nothing can be added now." : undefined}
          onUnknown={() => setCmdLocked(true)}
          onAdded={(count) => {
            setStatus(null);
            setPasteNote(`${count} standard line${count === 1 ? "" : "s"} added at 0 and verified in the saved lines. This was saved immediately and is separate from your staged changes; the model was not run, so results are outdated until the next Run.`);
            closeStd();
            void load(); onMutated?.();
          }} />)}
      {denseWorkbench && <dialog ref={commentDialog} className="ux-line-inspector" aria-label="Line details and notes"
        onCancel={(event) => { event.preventDefault(); closeInspector(); }} onClose={() => { setInspector(null); setShowComments(true); }}>
        {inspected && <>
          <header><h2>{inspected.label}</h2><button type="button" className="fm-btn" aria-label="Close line details" onClick={closeInspector}>Close</button></header>
          <p>{valueOf(inspected, "amount")} kEUR{perYear ? " / year" : ""} · {editableLine(inspected) ? "Editable" : "Read-only"}</p>
          {profileInspector && sheet === "capex" && profileDraft ? <>
            <label>Line profile <select aria-label="Choose line profile" value={inspected.sub_line_id} onChange={e => { const line = allLines.find(l => l.sub_line_id === e.target.value); if (line) openInlineProfile(line); }}>
              {allLines.filter(l => l.active).map(l => <option key={l.sub_line_id} value={l.sub_line_id}>{l.label}</option>)}
            </select></label>
            <ProfileRowEditor key={profileKey(inspected)} itemKey={profileKey(inspected)} label={inspected.label} inline />
            <ProfileDraftNotice /><ProfileDraftActions />
          </> : <><label>Notes{notesField(inspected)}</label>
          <p>Note edits stay staged until you save the line changes. Closing this view does not discard them.</p>
          {sheet === "capex" && <div>{staticTd("profile", inspected).props.children}</div>}
          </>}
          <p className="rx-note" data-inspector-timeline-hint="true">{sheet === "capex" ? "Monthly amounts" : "Yearly amounts"} are shown on wider screens (Show {sheet === "capex" ? "months" : "years"}); they are read-only server numbers.</p>
          <button type="button" className="fm-btn" disabled={readOnlyProject || refreshing || cmdLocked || locked}
            onClick={() => { setRowAction({ lineId: inspected.sub_line_id, active: !inspected.active, nonce: Date.now() }); closeInspector(); }}>
            {inspected.active ? "Deactivate line…" : "Reactivate line…"}
          </button>
        </>}
      </dialog>}
      {tlNavVisible && (
        <div className="ci-tl-nav" data-tl-nav="true" role="group" aria-label="Month columns navigation">
          <button type="button" className="fm-btn" data-tl-start="true" aria-label="Show the first months" onClick={() => jumpTl("start")}>⇤ First</button>
          <button type="button" className="fm-btn" data-tl-prev="true" aria-label="Previous months" onClick={() => scrollTl(-1)}>‹ Previous months</button>
          <span className="ci-tl-range" data-tl-range="true" aria-live="polite">
            {tlWindow.last ? `M${tlWindow.first}–M${tlWindow.last} of M${capexMonths}` : `M1 of M${capexMonths}`}
          </span>
          <button type="button" className="fm-btn" data-tl-next="true" aria-label="Next months" onClick={() => scrollTl(1)}>Next months ›</button>
          <button type="button" className="fm-btn" data-tl-end="true" aria-label="Show the last months" onClick={() => jumpTl("end")}>Last ⇥</button>
        </div>)}
      <div ref={container} className="fm-table-wrap rx-lines-scroll" role="region" tabIndex={0} aria-label={`${title} line items, scrollable`} data-lines-scroll={sheet}>
        <table className="fm-table ws2-grid" data-pr2b-editing={profileEditing && sheet === "capex" || undefined}>
          {denseWorkbench && !narrow && <colgroup>{cols.map(id => <col key={id} style={{width: ({line: 310, amount:112, perMw:104, menu:32, notes:240, infl:92, sigma:72, ...(profileEditing ? {profile:280} : {profile:136})} as Partial<Record<ColId,number>>)[id] ?? (id.startsWith("tl:") ? 88 : undefined)}} />)}</colgroup>}
          <caption className="fm-sr-only">{title} line items. Amounts are entered in kEUR; totals and per-MW figures are shown in {unit}.</caption>
          <thead><tr>{cols.map((id) => (
            <th key={id} scope="col" className={`ci-h-${id.startsWith("tl:") ? "tl" : id}${id === "amount" || id === "perMw" || id === "sigma" || id.startsWith("tl:") ? " ci-num" : ""}`}
                title={id === "perMw" ? "Read-only: amount divided by the saved installed capacity"
                  : id.startsWith("tl:") ? (sheet === "capex" ? `Month ${id.slice(3)} cash outflow — exact server value in kEUR` : `Year ${id.slice(3)} amount in ${unit}`)
                  : undefined}>{id === "menu" ? <span className="fm-sr-only">Row actions</span> : id === "profile" && denseWorkbench && profileDraft ? null : headOf(id)}{id === "profile" && denseWorkbench && profileDraft && <button type="button" className="ci-link pr2b-edit-toggle" data-pr2b-toggle="desktop" aria-label="Edit payment profiles" aria-pressed={profileEditing} onClick={toggleProfileEditing}>{profileEditing ? "Close profiles" : "Payment profile · edit"}</button>}</th>))}</tr></thead>
          <tbody>
            {groupOrder.map((cat) => {
              const g = groupInfo.get(cat);
              const isCollapsed = collapsed.has(cat);
              const members = filtered.filter((l) => l.category === cat);
              return (
                <Fragment key={cat}>
                  <tr className="ws2-group-row" data-group-row={cat}>
                    <th scope="colgroup" className={denseWorkbench ? "ci-col-line" : undefined} colSpan={Math.max(amountAt, 1)}>
                      <button type="button" className="ci-twisty" aria-expanded={!isCollapsed} aria-label={`${isCollapsed ? "Expand" : "Collapse"} ${costGroupLabel(cat, data.line_management?.eligible_groups ?? [])}`} data-cost-twisty={cat}
                              onClick={() => { const next = new Set(collapsed); if (isCollapsed) next.delete(cat); else next.add(cat); setCollapsed(next); }} />
                      <span className="ws2-group-name" title={costGroupLabel(cat, data.line_management?.eligible_groups ?? [])}>{costGroupLabel(cat, data.line_management?.eligible_groups ?? [])}</span>
                      <span className="ws2-group-meta" data-group-meta={cat}>
                        <span className="ci-n">{members.length} line{members.length === 1 ? "" : "s"}</span>
                        {g && g.mapping_status !== "PROVEN" && <span className="ws2-chip" data-mapping-status={g.mapping_status} title={MAPPING_NOTE[g.mapping_status]}>{g.mapping_status === "DERIVED" ? "Calculated" : "To be confirmed"}</span>}
                      </span>
                    </th>
                    <td className={`ci-num ci-gtotal${denseWorkbench ? " ci-col-amount" : ""}`} data-group-saved-total={g && g.saved_total_keur !== null ? cat : undefined}>{g && g.saved_total_keur !== null ? <>{fmtKeur(g.saved_total_keur)}{unitTag}</> : ""}</td>
                    {cols.length - amountAt - 1 > 0 && (
                      <td colSpan={cols.length - amountAt - 1} className="ci-gaction">
                        <button type="button" className="ci-link" disabled={readOnlyProject || refreshing || cmdLocked || !data.line_management.eligible_groups.some((eg) => eg.code === cat)} data-cost-group-add={cat}
                                onClick={() => openAdd(cat)}>+ Add line</button>
                      </td>)}
                  </tr>
                  {!isCollapsed && (() => { const b = baseRowFor(cat); return b ? baseTr(cat, b) : null; })()}
                  {!isCollapsed && members.map((line) => {
                    const r = rowIndex++;
                    return (
                      <Fragment key={line.sub_line_id}><tr data-inactive={!line.active || undefined} data-stale={!line.active || undefined} data-line={line.sub_line_id}>
                        {cols.map((id) => id === "line" ? inputTd(line, "label", r, 0)
                          : id === "amount" ? inputTd(line, "amount", r, 1)
                          : id === "infl" ? inputTd(line, "inflation", r, 2)
                          : staticTd(id, line))}
                      </tr>
                      {sheet === "capex" && profileEditing && profileDraft && !narrow && profileLine === line.sub_line_id && <tr className="pr2b-detail-row" data-pr2b-detail={line.sub_line_id}><td colSpan={cols.length}>
                        <h3>{line.label} · Monthly % draft</h3><ProfileRowEditor itemKey={profileKey(line)} label={line.label} showShape={false} inline />
                      </td></tr>}</Fragment>
                    );
                  })}
                  {addGroup === cat && <tr data-add-row={cat}><td colSpan={cols.length}><div ref={setSlot} className="ci-addslot" /></td></tr>}
                  {!isCollapsed && !members.length && !baseRowFor(cat) && g?.mapping_status !== "DERIVED" && addGroup !== cat && (
                    <tr data-empty-group={cat}><td colSpan={cols.length} className="ci-empty-group">No lines in this group yet.</td></tr>)}
                </Fragment>
              );
            })}
            {!lines.length && !groupOrder.length && <tr><td colSpan={cols.length}><span role="status">{allLines.length ? "No lines match this search or filter." : "No line items were projected for this sheet."}</span></td></tr>}
          </tbody>
          {!framed && allLines.length > 0 && total !== null && (
            <tfoot>
              <tr className="ws2-grid-total"><th scope="row" className={denseWorkbench ? "ci-col-line" : undefined} colSpan={Math.max(amountAt, 1)}>{sheet === "opex" ? "Sum of added line amounts" : "Sum of line amounts"} ({unit}, as shown — not a model result)</th><td data-lines-sum="true" data-exact={total} className={`ci-num${denseWorkbench ? " ci-col-amount" : ""}`}>{fmtKeur(total)}{unitTag}</td>{cols.length - amountAt - 1 > 0 && <td colSpan={cols.length - amountAt - 1} />}</tr>
              {projection && <tr className="ws2-grid-total" data-saved-total-row="true"><th scope="row" className={denseWorkbench ? "ci-col-line" : undefined} colSpan={Math.max(amountAt, 1)}>Saved on the server ({unit}, sum of active saved {sheet === "opex" ? "added lines — excludes the group base amounts" : "lines"} — not a model result)</th><td data-saved-total="true" data-exact={String(projection.saved_total_keur)} className={`ci-num${denseWorkbench ? " ci-col-amount" : ""}`}>{fmtKeur(projection.saved_total_keur)}{unitTag}</td>{cols.length - amountAt - 1 > 0 && <td colSpan={cols.length - amountAt - 1} />}</tr>}
            </tfoot>
          )}
        </table>
      </div>
      {(data.advisories ?? []).map((a) => <div key={a.code} className="fm-info-note" role="note" data-cost-advisory={a.code}>{a.message}</div>)}
      {sheet === "capex" && profileEditing && profileDraft && !narrow && <section className="pr2b-footer" aria-label="Shared CAPEX profile draft"><ProfileDraftNotice /><ProfileDraftActions />
        <p>Saved monthly amount cells continue to show the saved document. The editor above contains unsaved percentage inputs; Preview is separate from Saved / Last Run.</p></section>}
      {contingency && (() => {
        const contWriteDisabled = readOnlyProject || !contingency.editable || !contCmd || refreshing || locked || contBusy || contLocked || (contMoved && !framed) || hasStagedLines;
        return (
          <div className="ci-contingency-bar" data-contingency-editor={sheet} data-contingency-target={contingency.target} data-contingency-source={contingency.source} data-contingency-dirty={contDirty ? "true" : undefined}>
            <span className="ci-contingency-title">
              <strong>{framed ? "Reserve for the unexpected" : sheet === "capex" ? "CAPEX contingency" : "OPEX contingency"}</strong>{" "}
              <span className="rx-note">
                {framed ? (contingency.pct !== null ? `${contingency.pct} % of the lines above${contingency.source === "scenario_override" ? ", set in this scenario" : ""}. It is not counted in itself.`
                  : !contingency.page_total ? "Not entered." : contingency.page_total.reserve_keur === 0 ? "Not entered. The run adds no reserve."
                    : `Not entered. The run uses ${contingency.page_total.reserve_pct !== null ? `${Number(contingency.page_total.reserve_pct.toFixed(4))} %` : "the amount"} from the template.`) :
                contingency.source === "project" && contingency.pct !== null
                  ? `Project authority: ${contingency.pct}% (${sheet === "capex" ? "eligible CAPEX categories" : "same-period OPEX"})`
                  : contingency.source === "scenario_override" && contingency.pct !== null
                    ? `Scenario override: ${contingency.pct}% (${sheet === "capex" ? "eligible CAPEX categories" : "same-period OPEX"})`
                    : contingency.reference_pct !== null
                      ? `Unset (reference rule: ${contingency.reference_pct}%)`
                      : "Unset (reference amount)"}
              </span>
              {!framed && contingency.derived?.mode === "percentage" && contingency.derived.amount_keur !== null && (
                <span className="rx-note" data-contingency-derived={sheet} data-derived-amount={String(contingency.derived.amount_keur)}>
                  {" "}= {fmtKeur(contingency.derived.amount_keur)} {unit} on {fmtKeur(contingency.derived.basis_keur)} {unit} of eligible saved CAPEX
                  {contingency.derived.all_in_total_keur !== null ? `; all-in saved CAPEX ${fmtKeur(contingency.derived.all_in_total_keur)} ${unit}` : ""}.
                  {" "}Derived by the model, not a line; unsaved line edits are not included.
                </span>)}
            </span>
            <span className="ci-contingency-controls">
              <input
                type="text"
                inputMode="decimal"
                autoComplete="off"
                className="fm-input ci-contingency-input"
                data-contingency-input={sheet}
                aria-label={`${contingency.target} contingency percentage`}
                placeholder={contingency.reference_pct !== null ? String(contingency.reference_pct) : ""}
                value={contInput}
                disabled={readOnlyProject || !contingency.editable || !contCmd || contBusy || contLocked || (contMoved && !framed)}
                onChange={(e) => { setContStatus(null); setContInput(e.target.value); }}
                onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); if (!framed) void saveContingency(false); } }}
              />
              <span aria-hidden="true">%</span>
              {!framed && <button
                type="button"
                className="fm-btn"
                data-contingency-save={sheet}
                disabled={contWriteDisabled}
                onClick={() => void saveContingency(false)}
              >
                {contBusy ? "Saving…" : "Save %"}
              </button>}
              {contingency.source === "project" && contingency.editable && (
                <button
                  type="button"
                  className="fm-btn"
                  data-contingency-clear={sheet}
                  disabled={contWriteDisabled}
                  onClick={() => void saveContingency(true)}
                >
                  Clear
                </button>
              )}
              {contDirty && !contLocked && !contMoved && (
                <button
                  type="button"
                  className="fm-btn"
                  data-contingency-discard={sheet}
                  disabled={contBusy}
                  onClick={discardContingency}
                >
                  Discard
                </button>
              )}
              {!contingency.editable && (
                <span className="rx-note" data-contingency-lock-note="true">
                  {contingency.scenario_error
                    ? contingency.scenario_error
                    : readOnlyProject
                      ? "Read-only reference."
                      : "Controlled by active scenario override."}
                </span>
              )}
              {!framed && hasStagedLines && contingency.editable && !readOnlyProject && (
                <span className="rx-note" data-contingency-mixed-note="true">
                  Save or discard staged lines above first before changing contingency.
                </span>
              )}
            </span>
            {contStatus && (
              <div className="fm-info-note ci-contingency-status" data-contingency-status={contStatus.tone} data-tone={contStatus.tone} role={contStatus.tone === "ok" ? "status" : "alert"}>
                {contStatus.text}
              </div>
            )}
            {((contMoved && !framed) || contLocked) && (
              <div className="ci-contingency-reconcile" data-contingency-reconcile={sheet} role="alert">
                <span>
                  {contMoved && !contAttemptRef.current
                    ? "The workbook changed on the server while you held an unsaved contingency edit. Discard to load the latest saved state (your typed number remains visible until you discard)."
                    : contAttemptRef.current && contUnchanged
                      ? "Contingency save outcome is unresolved (no change observed on the server yet)."
                      : "Contingency save is locked for reconciliation."}
                </span>
                {contAttemptRef.current && contUnchanged && (
                  <>
                    <button type="button" className="fm-btn" data-contingency-recheck={sheet} disabled={contBusy} onClick={() => void recheckContingency()}>
                      Check server
                    </button>
                    {!contMoved && (
                      <button type="button" className="fm-btn" data-contingency-unlock={sheet} disabled={contBusy} onClick={unlockContingency}>
                        Unlock to retry
                      </button>
                    )}
                  </>
                )}
                <button type="button" className="fm-btn" data-contingency-discard={sheet} disabled={contBusy} onClick={discardContingency}>
                  Discard &amp; reload
                </button>
              </div>
            )}
          </div>
        );
      })()}
      {framed && allLines.length > 0 && <CostTotals sheet={sheet} total={contingency?.page_total ?? null} typed={hasStagedLines || contDirty ? total : null}
        saved={contingency ? null : projection ? String(projection.saved_total_keur) : total} show={(v) => <>{fmtKeur(v)} {unit}</>} />}
      <details className="ux-grid-help" open={!denseWorkbench && !framed}><summary>{framed ? "Keyboard and amounts per MW" : "Editing, saving and per-MW basis"}</summary>
      <p hidden={framed} className="rx-save-scope" data-save-scope="cost-lines">
        <strong>Saves:</strong> every edited {title} line below, together — all are saved or none. Saving does not run the model.
        {" "}Edits stay staged while you move between sections and are listed under <em>Changes</em>.
      </p>
      <p className="ws2-grid-keys rx-note">Enter or ↓ next row · ↑ previous · Tab next cell · Esc cancels the cell · paste a block from Excel · Ctrl+Z / Ctrl+Y undo / redo.</p>
      {sheet === "capex" || sheet === "opex" ? (
        <p className="rx-note" data-permw-note={capacity ? (capacity.available ? "available" : "unavailable") : "none"}>
          {capacity?.available
            ? <>One saved amount per line, in kEUR. {perMwLabel(unit, perYear)} = amount ÷ {capacity.mw} MW {capacity.basis}{perYear ? ", per year" : ""} — read-only, never saved.</>
            : <>One saved amount per line, in kEUR. {capacity?.note ?? "Per-MW figures are not available for this project."}</>}
        </p>) : null}
      </details>
      <div className="fm-toolbar" style={{ marginTop: 10 }}>
        {denseWorkbench && <button type="button" className="fm-btn" aria-pressed={density === "compact"} data-density-toggle="true" onClick={toggleDensity}>Compact rows</button>}
        {!framed && <button type="button" className="fm-btn fm-btn-primary" data-cost-save="true" disabled={locked || contDirty || contLocked || contBusy || !stagedLines || readOnlyProject || changes.invalidCount > 0} onClick={() => void save()}>
          Save {stagedLines || ""} staged line{stagedLines === 1 ? "" : "s"} atomically
        </button>}
        <button type="button" className="fm-btn" disabled={locked || !mine.length} onClick={() => changes.revertSection(section)}>{framed ? "Undo all changes here" : "Discard staged edits"}</button>
        {!framed && <><button type="button" className="fm-btn" disabled={!changes.canUndo} onClick={changes.undo}>Undo</button>
        <button type="button" className="fm-btn" disabled={!changes.canRedo} onClick={changes.redo}>Redo</button></>}
        {unknownBatch !== null && <button type="button" className="fm-btn" disabled={inFlight} data-cost-reconcile="true" onClick={() => void reconcile()}>Check saved state</button>}
      </div>
      {!framed && <p className="fm-info-note">If someone else changed one of these lines in the meantime, nothing is saved and you are asked to reload before saving again. Saving never runs the model.</p>}
      {!framed && sheet === "opex" && baseIds.size > 0 && (
        <p className="rx-note" data-base-save-note="true">
          Group base amounts are saved with the other cells, together with cost lines, by <strong>Save changes</strong> (top bar or here).
          {" "}<em>Save staged lines</em> above saves the added lines only.
          {baseStaged.length > 0 && <>{" "}<button type="button" className="fm-btn fm-btn-primary" data-opex-save-all="true" disabled={saveAll.disabled || saveAll.run === null} title={saveAll.reason || undefined}
            onClick={() => saveAll.run?.()}>{saveAll.saving ? "Saving…" : `Save ${saveAll.total} change${saveAll.total === 1 ? "" : "s"}`}</button></>}
        </p>)}
      <CostLineManager key={sheet} project={project} data={data} refreshing={refreshing} presetGroup={groupPreset} rowAction={rowAction}
                       slot={addGroup ? slot : null} openGroup={addGroup} onClose={() => setAddGroup(null)} onLocked={setCmdLocked}
                       onChanged={() => { setAddGroup(null); void load(); onMutated?.(); }} />
    </section>
  );
}

/** The only row actions with a real canonical command: retire (soft deactivation) and reactivate. Duplicate / reorder / delete are not offered.
 *  The list is positioned against the viewport so the table's scroll container never clips it. */
function RowMenu({ line, open, disabled, onToggle, onAction, profileNote }: { line: CostLinePayload; open: boolean; disabled: boolean; onToggle: () => void; onAction: (active: boolean) => void; profileNote?: string }) {
  const id = useId();
  const button = useRef<HTMLButtonElement>(null);
  const first = useRef<HTMLButtonElement>(null);
  const [at, setAt] = useState<{ top?: number; bottom?: number; right: number } | null>(null);
  useEffect(() => { if (open && at) first.current?.focus({ preventScroll: true }); }, [open, at]);
  useLayoutEffect(() => {
    if (!open) { setAt(null); return undefined; }
    const place = () => { const rect = button.current?.getBoundingClientRect(); if (rect) setAt({ ...(rect.bottom + 48 > window.innerHeight ? { bottom: window.innerHeight - rect.top + 2 } : { top: rect.bottom + 2 }), right: Math.max(4, window.innerWidth - rect.right) }); };
    place();
    const away = (event: Event) => { if (!(event.target instanceof Node) || !(button.current?.parentElement?.contains(event.target))) onToggle(); };
    document.addEventListener("mousedown", away);
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    return () => { document.removeEventListener("mousedown", away); window.removeEventListener("scroll", place, true); window.removeEventListener("resize", place); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  return (
    <span className="ci-menuwrap">
      <button ref={button} type="button" className="ci-menu" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined} disabled={disabled}
              aria-label={`Actions for ${line.label}`} data-row-menu={line.sub_line_id}
              onClick={onToggle} onKeyDown={(e) => { if (e.key === "Escape" && open) { e.stopPropagation(); onToggle(); } }}>…</button>
      {open && at && (
        <span id={id} role="menu" className="ci-menulist" aria-label={`Actions for ${line.label}`} style={{ top: at.top, bottom: at.bottom, right: at.right }}>
          <button ref={first} type="button" role="menuitem" className="ci-menuitem" data-row-action={line.active ? "retire" : "reactivate"}
                  onClick={() => onAction(!line.active)} onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onToggle(); button.current?.focus(); } }}>
            {line.active ? "Deactivate line" : "Reactivate line"}
          </button>
          {profileNote && <span className="ci-menunote" role="note" data-row-profile-note={line.sub_line_id}>{profileNote}</span>}
        </span>)}
    </span>
  );
}
