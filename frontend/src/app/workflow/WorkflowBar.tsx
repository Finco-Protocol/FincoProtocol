// WF-React-2 — one status and action bar for every editable section.
//
// Save stays inside each editor; this bar is the single place that shows the
// Run state (CURRENT / STALE / NOT RUN), the number of unsaved edits, a Reload
// action and the one explicit Run action.  Run is refused while edits are
// unsaved, so the model can never silently run against a different state than
// the one on screen, and Save never triggers it.
//
// D-029: every deliberate Run carries one UUIDv4 intent.  After an ambiguous
// outcome (lost response, in-progress, reload) the SAME intent is resumed with
// its ORIGINAL binding; the server returns the original committed result and
// never recalculates.  A definitive failure consumes the intent.

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { fetchRuns, runModel, type BessConfirmationOffer, type RunFailureLocator } from "../api";
import { clearRunIntent, createRunIntent, loadRunIntent, type RunIntent } from "../runIntent";
import { RunFailureNotice } from "../RunFailureNotice";
import { BessRunConfirmation } from "../bess/BessRunConfirmation";
import type { ConfirmedRun } from "../workspaceExtensions";
import type { RunsPayload, WorkspacePayload } from "../types";
import { SAVE_ALL_EXCLUDES } from "../InputsGuide";
import { useSaveAllBridge } from "../saveAllBridge";
import { StatusNote, useCanonicalRead, useDirtyTotal, useReportPending, useUnresolvedLock, type StatusMessage } from "./workflowShared";

interface Props {
  project: string;
  freshness: string;
  protectedReference: boolean;
  contentHash: string;
  workbookVersion: string;
  reconciliationBlocked?: boolean;
  identityRefreshing?: boolean;
  financingRunBlock?: WorkspacePayload["financing_run_block"];
  /** Presentation only: shown in the top bar. */
  projectName?: string;
  technology?: string;
  scenarioName?: string;
  children?: ReactNode;
  onRan: (run: ConfirmedRun) => Promise<void>;
  onReload: () => void;
}

const LABEL: Record<string, string> = { CURRENT: "UP TO DATE", STALE: "OUTDATED", NOT_RUN: "NOT RUN" };
const MEANING: Record<string, string> = {
  CURRENT: "Results match the current inputs.",
  STALE: "Inputs changed after the Last Run; results show the prior Run.",
  NOT_RUN: "No committed Run yet.",
};

type RunControlInput = Pick<Props, "project" | "protectedReference" | "contentHash" | "workbookVersion" | "reconciliationBlocked" | "identityRefreshing" | "financingRunBlock" | "onRan">;

/** The one Run authority of the workspace: the gate, the Run intent and its outcome. Whichever header is shown renders it. */
export function useRunControl({ project, protectedReference, contentHash, workbookVersion, reconciliationBlocked = false, identityRefreshing = false, financingRunBlock, onRan }: RunControlInput) {
  const { total, pendingKeys, getLiveState } = useDirtyTotal();
  const fetcher = useCallback(() => fetchRuns(project), [project]);
  const read = useCanonicalRead<RunsPayload>(fetcher, [project]);
  const [status, setStatus] = useState<StatusMessage | null>(null);
  const [failure, setFailure] = useState<{ code?: string; message: string; bessConfirmation?: BessConfirmationOffer;
    reasonCode?: string; locator?: RunFailureLocator } | null>(null);
  const [running, setRunning] = useState(false);
  const [locked, setLocked] = useUnresolvedLock("run");
  // The unresolved intent for this project (kept across reloads; bounded client storage, no tokens).
  const [pending, setPending] = useState<RunIntent | null>(() => loadRunIntent(project));
  useEffect(() => {
    const restored = loadRunIntent(project);
    setPending(restored);
    if (restored) setLocked(true);
  }, [project, setLocked]);
  // Synchronous guard: two activations in the same tick (double click, repeated
  // Enter) must produce at most one canonical Run request.
  const inFlight = useRef(false);
  // A Run in flight or with an unknown outcome also blocks every other mutation's
  // "Run" path and is visible to the rest of the workspace.
  useReportPending("run", running || locked);

  const contract = read.state === "ready" ? read.data.run_contract : null;
  // A NEW Run keeps every original guard.  While an earlier Run is unconfirmed, the primary Run action stays
  // locked (as before) and a separate Resume action re-sends that Run's ORIGINAL intent and binding: it can only
  // replay or refuse, never calculate against today's draft, so unsaved edits do not block it.
  const resuming = pending !== null;
  const blockedReason = protectedReference ? "Templates cannot be run. Start a project from this template."
    : reconciliationBlocked ? "Refresh the confirmed Run views before starting another Run."
    : identityRefreshing ? "Refreshing saved project state before Run…"
    : total > 0 ? `Save or cancel your ${total} unsaved edit${total === 1 ? "" : "s"} before running.`
      : pendingKeys.some((k) => k !== "run") ? "A save or change is still in progress or unresolved. Wait for it, or reload to reconcile, before running."
        : locked || resuming ? "The last Run outcome is not confirmed. Resume it, or reload to reconcile, before starting a new Run."
          : financingRunBlock?.message || (!contract ? "Run is unavailable until the run contract is loaded." : "");

  // Last committed Run identity (newest by time). A STALE result is the prior Run, so its id and date are always shown with the label.
  const runs = read.state === "ready" ? read.data.runs : [];
  const lastRun = runs.length ? runs.reduce((a, b) => (Date.parse(b.ran_at) > Date.parse(a.ran_at) ? b : a)) : null;
  const lastRunWhen = lastRun && !Number.isNaN(Date.parse(lastRun.ran_at)) ? new Date(lastRun.ran_at).toISOString().slice(0, 16).replace("T", " ") + " UTC" : "";

  async function run(resume = false) {
    if (inFlight.current || !contract || protectedReference) return;
    const live = getLiveState();
    const liveBlocked = !resume && (live.total > 0 || live.pendingKeys.some((k) => k !== "run"));
    if (resume ? pending === null : (Boolean(blockedReason) || liveBlocked)) return;
    inFlight.current = true;
    setRunning(true);
    setStatus(null);
    setFailure(null);
    let intent = pending;
    if (!intent) {
      try {
        intent = createRunIntent(project, contentHash, workbookVersion);
      } catch {
        setRunning(false);
        inFlight.current = false;
        setStatus({ tone: "error", text: "Run could not start: this browser cannot create a secure Run key. Nothing was run." });
        return;
      }
      setPending(intent);
    }
    const result = await runModel({ runUrl: contract.url, csrfToken: contract.csrf_token, project, intent });
    if ("kind" in result) {
      // Ambiguous: keep the intent so the next press resumes it with the original binding.
      setLocked(true);
      setStatus({ tone: "conflict", text: result.message });
    } else if (result.ok) {
      clearRunIntent(project);
      setPending(null);
      setLocked(false);
      setStatus({ tone: "ok", text: result.outcome === "REPLAYED"
        ? "This Run was already committed; its original result is shown. Nothing was recalculated."
        : "Run committed. Results come from the saved Run only. Check Run Integrity and Credit findings before relying on them." });
      await onRan({ historyId: result.historyId, snapshotId: result.snapshotId, runIntentId: intent.id });
    } else {
      if (!result.retain) {
        clearRunIntent(project);
        setPending(null);
      }
      // A committed Run whose history cannot be read back needs a reload before anything else.
      setLocked(result.outcome === "HISTORY_UNAVAILABLE");
      // The typed outcome keeps its established status contract (conflict for an unreadable history, error otherwise) next to the guidance notice.
      setStatus({ tone: result.outcome === "HISTORY_UNAVAILABLE" ? "conflict" : "error", text: result.message });
      setFailure({ code: result.errorCode, message: result.message, bessConfirmation: result.bessConfirmation,
        reasonCode: result.reasonCode, locator: result.locator });
    }
    setRunning(false);
    inFlight.current = false;
  }

  return { contract, running, status, setStatus, failure, setFailure, resuming, blockedReason, lastRun, lastRunWhen, run };
}

export function WorkflowBar({ project, freshness, protectedReference, contentHash, workbookVersion, onRan, onReload, reconciliationBlocked = false, identityRefreshing = false, financingRunBlock, projectName, technology, scenarioName, children }: Props) {
  const saveAll = useSaveAllBridge();
  const { total, breakdown, pendingKeys, confirmIfDirty } = useDirtyTotal();
  const { contract, running, status, setStatus, failure, setFailure, resuming, blockedReason, lastRun, lastRunWhen, run } = useRunControl({
    project, protectedReference, contentHash, workbookVersion, reconciliationBlocked, identityRefreshing, financingRunBlock, onRan });

  const techLabel = technology ? technology.charAt(0).toUpperCase() + technology.slice(1) : "";
  const savePending = identityRefreshing || saveAll.saving || pendingKeys.some((key) => key !== "run");
  const saveAllDisabled = total === 0 || saveAll.disabled || saveAll.run === null || running;
  return (
    <div className="wf-bar ci-bar" role="region" aria-label="Model status and actions" data-workflow-bar="true"
         data-bar-freshness={freshness} data-unsaved={total}
         data-dirty-keys={Object.keys(breakdown).join(",")} data-pending-keys={pendingKeys.join(",")}>
      <span className="ci-bar-id" data-bar-project="true">
        <strong>{projectName || project}</strong>
        {techLabel && <span className="ci-chip ci-chip-tech">{techLabel}</span>}
        {protectedReference && <span className="ci-chip" data-template-read-only="true">Template · Read-only</span>}
      </span>
      <label className="ci-bar-scenario">
        <span>Scenario</span>
        <select disabled aria-label="Active scenario" title="The active scenario is chosen in the Scenarios section." data-bar-scenario="true">
          <option>{scenarioName || "Base Case"}</option>
        </select>
      </label>
      {total > 0
        ? <span className="wf-dirty ci-state" role="status" data-unsaved-indicator="true">{total} staged · unsaved edit{total === 1 ? "" : "s"}</span>
        : savePending ? <span className="ci-state" role="status" data-save-unconfirmed="true">Save in progress or unconfirmed</span>
        : <span className="ci-state ci-saved" data-saved-indicator="true">Saved</span>}
      <span className="rx-badge ci-run-badge" data-run-state-label={freshness} title={MEANING[freshness] ?? ""}><strong>{LABEL[freshness] ?? freshness}</strong></span>
      {lastRun && (
        <span className="ci-lastrun" data-last-run-id={lastRun.history_id}>
          Run <code>{lastRun.history_id.slice(0, 8)}</code>{lastRunWhen && ` · ${lastRunWhen}`}{lastRun.active_scenario_name ? ` · ${lastRun.active_scenario_name}` : " · Base"}
        </span>
      )}
      {children}
      <div className="wf-bar-actions">
        <button type="button" className="fm-btn" onClick={() => confirmIfDirty(onReload, { draftsOnly: true })} data-wf-reload="true">Reload</button>
        <button type="button" className="fm-btn ci-save-all" disabled={saveAllDisabled} data-bar-save-all="true" data-bar-save-all-total={total}
                title={saveAllDisabled && total > 0 ? saveAll.reason : "Review your unsaved changes, then save them together in one step. Saving does not run the model."}
                aria-haspopup="dialog" onClick={() => saveAll.run?.()}>
          {saveAll.saving ? "Saving…" : total > 0 ? `Save changes (${total})` : "Save changes"}
        </button>
        <button type="button" className="fm-btn fm-btn-primary" disabled={running || Boolean(blockedReason)}
                aria-describedby="wf-run-hint" data-wf-run="true" onClick={() => void run()}>
          {running ? "Run in progress…" : "Run model"}
        </button>
        {resuming && !protectedReference && contract && (
          <button type="button" className="fm-btn" disabled={running}
                  aria-describedby="wf-run-hint" data-wf-resume="true" onClick={() => void run(true)}>
            Resume last Run
          </button>
        )}
      </div>
      <p id="wf-run-hint" data-financing-run-gate={financingRunBlock?.code} className={blockedReason || resuming ? "ci-hint" : "ci-hint rx-sr-only"}>
        {blockedReason || "Run is a separate, deliberate action: Save, scenario selection and comparison never execute the model."}
        {financingRunBlock && blockedReason === financingRunBlock.message && <> <a href="#financing">Open Financing</a></>}
        {resuming && " Resuming asks the server for that Run's original result; it does not calculate again."}
      </p>
      <details className="ci-help" data-bar-help="true">
        <summary>How saving and running work</summary>
        <p className="fm-info-note" data-save-scope-note="true">
          Save All writes staged assumptions, contracts and cost lines in one step. Not included — saved separately: {SAVE_ALL_EXCLUDES.toLowerCase()}.
        </p>
        <p className="fm-info-note">{MEANING[freshness] ?? ""}</p>
      </details>
      <div style={{ flexBasis: "100%" }}><StatusNote status={status} />{failure && <RunFailureNotice code={failure.code} message={failure.message} reasonCode={failure.reasonCode} locator={failure.locator} />}{failure?.bessConfirmation && (technology ?? "").toLowerCase() === "storage" && <BessRunConfirmation key={`${project}|${failure.bessConfirmation.scope}|${failure.bessConfirmation.digest}|${failure.bessConfirmation.content_hash}`} project={project} offer={failure.bessConfirmation} onSaved={(text) => { setFailure(null); setStatus({ tone: "ok", text }); onReload(); }} />}</div>
    </div>
  );
}
