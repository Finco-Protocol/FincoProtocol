// FINCO53C-A (closed candidate): choose the Storage financing structure in the UI. The structure and its gearing are only
// valid together (all equity needs an explicit 0 %), so both go in ONE canonical all-or-none Save All, pinned to the CAS this
// panel was read at. Save is never a Run: saved / refused / UNKNOWN, a committed read-back before "saved", a synchronous
// single-flight guard and the shared unresolved lock + pending registry (Run is blocked while unresolved).
import { useEffect, useRef, useState } from "react";
import { useReportPending, useSingleFlight, useUnresolvedLock } from "../workflow/workflowShared";
import { saveStructure, verifyStructure, type StructureChoice, type StructureOutcome, type StructureSave } from "./bessApi";

// The intended choice of an UNKNOWN save outlives a remount (the editor is keyed by the CAS identity) so "Check saved
// state" can always reconcile the sticky lock; it is cleared on saved / refused.
const pendingByProject = new Map<string, StructureChoice>();

const newRequestId = () => `bess-structure-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

export function BessStructureEditor({ project, save, mode, gearing, onSaved }: {
  project: string; save: StructureSave; mode: string; gearing: string | number | null; onSaved: (text: string) => void;
}) {
  const lockKey = `bess-structure:${project}`;
  const [locked, setLocked] = useUnresolvedLock(lockKey);
  const [choice, setChoice] = useState<StructureChoice>({ mode: mode === "ALL_EQUITY" ? "ALL_EQUITY" : "SENIOR_DEBT",
    gearing: gearing === null || gearing === undefined ? "" : String(gearing) });
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ tone: "error" | "conflict"; text: string } | null>(null);
  const requestId = useRef(newRequestId());          // one id per intended change: a retry after UNKNOWN replays, never doubles
  const pendingChoice = useRef<StructureChoice | null>(pendingByProject.get(project) ?? null);
  const singleFlight = useSingleFlight();
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  const changed = choice.mode !== mode || String(choice.gearing) !== String(gearing ?? "");
  useReportPending(lockKey, busy || locked);

  function settle(result: StructureOutcome) {
    if (!live.current) return;
    if (result.kind === "saved") {
      setLocked(false); requestId.current = newRequestId(); pendingChoice.current = null; pendingByProject.delete(project);
      onSaved("Financing structure saved and verified on the server (not run). Press Run to calculate with it.");
    } else if (result.kind === "refused") {
      setLocked(false); requestId.current = newRequestId(); pendingChoice.current = null; pendingByProject.delete(project);
      setNote({ tone: "error", text: result.message });
    } else {
      setLocked(true);
      setNote({ tone: "conflict", text: result.message });
    }
  }

  async function submit() {
    if (locked || !changed) return;
    await singleFlight(async () => {
      setBusy(true); setNote(null);
      pendingChoice.current = choice; pendingByProject.set(project, choice);
      const result = await saveStructure(project, save, choice, requestId.current);
      if (live.current) setBusy(false);
      settle(result);
    });
  }

  async function reconcile() {
    const intended = pendingChoice.current;
    if (!intended) { setLocked(false); setNote({ tone: "error", text: "The earlier change is no longer known here. Reload to see the saved structure." }); return; }
    await singleFlight(async () => {
      setBusy(true);
      const result = await verifyStructure(project, intended);
      if (live.current) setBusy(false);
      settle(result);
    });
  }

  const equity = choice.mode === "ALL_EQUITY";
  return (
    <fieldset className="bess-structure" data-bess-structure-editor="true" data-bess-structure-state={locked ? "unknown" : busy ? "saving" : "open"}>
      <legend>Change the financing structure</legend>
      <label>Structure{" "}
        <select value={choice.mode} disabled={busy || locked} data-bess-structure-mode="true"
                onChange={(e) => {
                  const next = e.target.value === "ALL_EQUITY" ? "ALL_EQUITY" : "SENIOR_DEBT";
                  setChoice({ mode: next, gearing: next === "ALL_EQUITY" ? "0" : (choice.gearing === "0" ? "" : choice.gearing) });
                }}>
          <option value="SENIOR_DEBT">Senior debt + sponsor equity</option>
          <option value="ALL_EQUITY">All equity (no Senior facility)</option>
        </select>
      </label>
      {" "}
      <label>Senior gearing %{" "}
        <input type="text" inputMode="decimal" className="fm-input" value={choice.gearing} disabled={busy || locked || equity}
               aria-describedby="bess-structure-help" data-bess-structure-gearing="true"
               onChange={(e) => setChoice({ ...choice, gearing: e.target.value })} />
      </label>
      {" "}
      <button type="button" className="fm-btn fm-btn-primary" disabled={!changed || busy || locked || choice.gearing.trim() === ""}
              onClick={submit} data-bess-structure-save="true">{busy ? "Saving…" : "Save structure"}</button>
      {locked && <>{" "}<button type="button" className="fm-btn" disabled={busy} onClick={reconcile} data-bess-structure-verify="true">Check saved state</button></>}
      <p id="bess-structure-help" className="rx-note">
        All equity saves an explicit 0 % gearing together with the structure (one all-or-none Save; nothing is run). Senior debt needs a gearing above 0 %.
      </p>
      {note && <p role="alert" data-bess-structure-note={note.tone}>{note.text}</p>}
    </fieldset>
  );
}
