import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { encodeSpec, fetchCapexPreview, fetchCapexProfiles, PROFILE_WRITER, saveCapexProfile } from "./api";
import type { CapexPlan, CapexProfiles, SavedRow } from "./types";
import { emptyProfileRow, profileD7Document, profileDraftFromSaved, profileDocument, rowProblems, sameDraftRow, sameProfileDocument,
  wireProfileDraft, type ProfileDraft, type ProfileDraftRow } from "./profileDraft";
import { decideDisappearance, type AuthoredSession } from "./profilePublish";
import { useOptionalChanges } from "../editing/ChangesProvider";
import { useDirtyTotal, useRegisterDiscard, useReportDirty, useReportPending, useSingleFlight, useUnresolvedLock } from "../workflow/workflowShared";

import { useFramed } from "../frame/layout";
import { inJointSave } from "../frame/oneSave";
import type { StepResult } from "../frame/saveInOrder";
import { isOwnSave, rememberOwnSave, useSeparateWriter, WRITER_ORDER } from "../frame/writers";

interface WorkspaceSignal { project: string; scenario: string; hash: string; version: number; onSaved: () => void }
interface State {
  data: CapexProfiles | null; baseline: CapexProfiles | null; draft: ProfileDraft; history: ProfileDraft[]; future: ProfileDraft[];
  plan: { plan: CapexPlan; spec: string; project: string; scenario: string; hash: string; invalidated?: boolean } | null;
  busy: "" | "preview" | "save"; loadError: string; stale: string;
  status: { tone: "ok" | "error" | "conflict"; text: string } | null;
  error: { code: string; message: string } | null; dialog: "reset" | "orphans" | null;
}
const initial = (): State => ({ data: null, baseline: null, draft: {}, history: [], future: [], plan: null, busy: "", loadError: "", stale: "", status: null, error: null, dialog: null });
const scopeOf = (data: CapexProfiles) => `${data.project.code}|${data.save.scenario_id}`;
interface Submission { project: string; scope: string; expected: Record<string, SavedRow> }

function useController(project: string, reloadKey = 0, onSaved?: () => void) {
  const [state, setState] = useState<State>(initial);
  const current = useRef(state);
  const projectRef = useRef(project); projectRef.current = project;
  const signal = useRef<WorkspaceSignal | null>(null);
  const active = useRef(false);
  const mountedProject = useRef(project);
  const generation = useRef(0);
  const previewTicket = useRef(0);
  const readAbort = useRef<AbortController | null>(null);
  const previewAbort = useRef<AbortController | null>(null);
  const submitted = useRef<Submission | null>(null);
  const callback = useRef(onSaved); callback.current = onSaved;
  const [locked, setLocked] = useUnresolvedLock("capex-profile");
  const lockedRef = useRef(locked); lockedRef.current = locked;
  const singleFlight = useSingleFlight();
  const { pendingKeys } = useDirtyTotal();
  const externalPending = pendingKeys.some(k => k !== "capex-profile" && k !== "run");
  // PR2c (OD-B2 gated): when the server advertises the combined atomic Save All, the dirty profile
  // draft is published into the pending store (D7 document + base token + one representative edit) so
  // the drawer's Save All carries it in the SAME transaction as staged line amounts.  The flag OFF
  // keeps the PR2b two-writer behavior unchanged.  The pending store is optional: standalone routes
  // without a ChangesProvider simply never arm the combined staging (no throw, no behavior change).
  const changes = useOptionalChanges();
  // One authoring session per dirty period: the staged document is bound to the identity and the
  // server token under which it was authored and is NEVER re-stamped while it stays dirty.  An
  // external identity change (another section saved, scenario switch) leaves the staged document
  // authored against its original identity — Save All then refuses it honestly ("older saved
  // version") instead of silently rebasing a whole document over a changed saved state, and a
  // fresh token is only accepted after the user explicitly reconciles.
  const combinedAuthored = useRef<AuthoredSession | null>(null);
  const registerDiscard = useRegisterDiscard();
  const update = useCallback((fn: (s: State) => State) => { const next = fn(current.current); current.current = next; setState(next); }, []);
  const dirtyOf = (s: State) => {
    if (!s.baseline) return 0;
    const saved = profileDraftFromSaved(s.baseline);
    return [...new Set([...Object.keys(saved), ...Object.keys(s.draft)])]
      .filter(k => !sameDraftRow(s.draft[k] ?? emptyProfileRow(), saved[k] ?? emptyProfileRow())).length;
  };
  const load = useCallback(async () => {
    const askedProject = projectRef.current;
    const askedScenario = signal.current?.project === askedProject ? signal.current.scenario : undefined;
    const ticket = ++generation.current;
    readAbort.current?.abort();
    const abort = new AbortController(); readAbort.current = abort;
    const result = await fetchCapexProfiles(askedProject, abort.signal);
    if (ticket !== generation.current || abort.signal.aborted || askedProject !== projectRef.current) return null;
    if (!result.ok) { update(s => ({ ...s, loadError: result.message ?? result.code, stale: dirtyOf(s) ? "The saved state could not be refreshed. Draft retained; reconcile before saving." : s.stale })); return null; }
    if (result.project.code !== askedProject || (askedScenario !== undefined && result.save.scenario_id !== askedScenario)
      || result.months !== result.timeline.months) {
      update(s => ({ ...s, loadError: "The profile response belongs to a different project/scenario or duration. Reload the workspace.", stale: "Profile identity could not be verified; the draft is retained." }));
      return null;
    }
    update(s => {
      const retain = dirtyOf(s) > 0 || s.busy === "save" || lockedRef.current;
      const moved = s.baseline && (scopeOf(s.baseline) !== scopeOf(result) || s.baseline.save.content_hash !== result.save.content_hash);
      // A save made on this page that left the profile alone: the open draft continues on the new version.
      if (retain && moved && s.busy !== "save" && !lockedRef.current && s.baseline && scopeOf(s.baseline) === scopeOf(result)
        && isOwnSave(result.save.content_hash) && sameProfileDocument(s.baseline.saved.rows, result.saved.rows)) {
        return { ...s, data: result, baseline: result, loadError: "", stale: "", plan: null };
      }
      return { ...s, data: result, loadError: "", ...(retain ? { stale: moved ? "The saved project or scenario changed. Draft retained; reconcile before saving." : s.stale }
        : { baseline: result, draft: profileDraftFromSaved(result), history: [], future: [], stale: "", plan: null }) };
    });
    return result;
  }, [update]);
  const activate = useCallback(() => { if (!active.current) { active.current = true; void load(); } }, [load]);
  const syncWorkspace = useCallback((next: WorkspaceSignal) => {
    if (next.project !== projectRef.current) return;
    const old = signal.current; signal.current = next;
    if (current.current.baseline && dirtyOf(current.current) && (current.current.baseline.save.content_hash !== next.hash || scopeOf(current.current.baseline) !== `${next.project}|${next.scenario}`)) {
      update(s => ({ ...s, stale: "The saved project/scenario changed. The profile draft is retained and must be reconciled." }));
    }
    if (active.current && (!old || old.project !== next.project || old.scenario !== next.scenario || old.hash !== next.hash || old.version !== next.version)) {
      previewAbort.current?.abort(); ++previewTicket.current;
      update(s => ({ ...s, plan: s.plan ? { ...s.plan, invalidated: true } : null }));
      void load();
    }
  }, [load, update]);
  useEffect(() => {
    if (mountedProject.current !== project) {
      mountedProject.current = project;
      if (signal.current?.project !== project) signal.current = null;
    ++generation.current; ++previewTicket.current;
    readAbort.current?.abort(); previewAbort.current?.abort();
    }
    if (active.current) void load();
    return () => { ++generation.current; ++previewTicket.current; readAbort.current?.abort(); previewAbort.current?.abort(); };
  }, [project, load]);
  useEffect(() => { if (active.current && reloadKey) void load(); }, [reloadKey, load]);

  const expectedScenario = signal.current?.project === project ? signal.current.scenario : undefined;
  const data = state.data?.project.code === project && (expectedScenario === undefined || state.data.save.scenario_id === expectedScenario) ? state.data : null;
  const scopeMismatch = Boolean(state.baseline && (state.baseline.project.code !== project || (data && scopeOf(state.baseline) !== scopeOf(data))
    || (signal.current?.project === project && state.baseline.save.scenario_id !== signal.current.scenario)));
  const dirtyCount = dirtyOf(state);
  useReportDirty("capex-profile", dirtyCount);
  useReportPending("capex-profile", state.busy !== "" || locked);
  useEffect(() => {
    if (!dirtyCount && !state.busy && !locked) return;
    const guard = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [dirtyCount, state.busy, locked]);
  const keys = data?.items.map(i => i.item_key) ?? [];
  const saved = data ? profileDraftFromSaved(data) : {};
  const framed = useFramed();
  const readOnly = !data?.edit.allowed || scopeMismatch || locked || state.busy !== "";
  const editable = (key: string) => Boolean(data?.items.some(i => i.item_key === key) && !readOnly);
  const problems = data ? keys.flatMap(key => rowProblems(state.draft[key] ?? emptyProfileRow(), data.months, data.shapes).map(message => ({ key, message }))) : [];
  const orphans = data ? [...new Set([...Object.keys(data.saved.rows), ...Object.keys(state.draft).filter(k => state.draft[k]?.shape)])].filter(k => !keys.includes(k)) : [];
  const orphanKey = JSON.stringify([project, orphans.map(k => [k, data?.saved.rows[k] ?? null])]);
  const [agreed, setAgreed] = useState("");
  const orphansAgreed = agreed === orphanKey;
  useEffect(() => { if (!dirtyCount) setAgreed(""); }, [dirtyCount]);      // agreed for these changes only: saved, taken back or discarded, it is asked again
  const change = (key: string, patch: Partial<ProfileDraftRow>) => {
    if (!editable(key)) return;
    previewAbort.current?.abort(); ++previewTicket.current;
    update(s => ({ ...s, history: [...s.history.slice(-19), s.draft], future: [], draft: { ...s.draft, [key]: { ...(s.draft[key] ?? emptyProfileRow()), ...patch } }, status: null }));
  };
  const changeShape = (key: string, shape: string) => {
    if (shape && !data?.shapes.includes(shape)) return;
    change(key, { ...emptyProfileRow(), shape });
  };
  const undo = () => {
    if (readOnly) return;
    previewAbort.current?.abort(); ++previewTicket.current;
    update(s => s.history.length ? { ...s, draft: s.history[s.history.length - 1], history: s.history.slice(0, -1), future: [s.draft, ...s.future].slice(0, 20), status: null } : s);
  };
  const redo = () => {
    if (readOnly) return;
    previewAbort.current?.abort(); ++previewTicket.current;
    update(s => s.future.length ? { ...s, draft: s.future[0], history: [...s.history.slice(-19), s.draft], future: s.future.slice(1), status: null } : s);
  };
  const discard = useCallback(() => {
    if (current.current.busy === "save" || lockedRef.current) return;
    previewAbort.current?.abort(); ++previewTicket.current;
    update(s => {
      const fresh = s.data?.project.code === projectRef.current ? s.data : null;
      const sameBaseline = fresh && s.baseline && scopeOf(fresh) === scopeOf(s.baseline) && fresh.save.content_hash === s.baseline.save.content_hash;
      return { ...s, baseline: fresh, draft: fresh ? profileDraftFromSaved(fresh) : {}, future: [], history: sameBaseline ? [...s.history.slice(-19), s.draft] : [], stale: "", status: null, plan: null };
    });
  }, [update]);
  useEffect(() => registerDiscard(ks => { if (ks.includes("capex-profile")) discard(); }), [registerDiscard, discard]);
  const applyBulk = (shape: string) => {
    if (readOnly || !data?.shapes.includes(shape) || ["EXPLICIT", "MILESTONE"].includes(shape)) return;
    update(s => ({ ...s, history: [...s.history.slice(-19), s.draft], future: [], draft: { ...s.draft,
      ...Object.fromEntries(keys.map(k => [k, { ...emptyProfileRow(), shape }])) }, status: null }));
  };
  const clearAll = () => {
    if (readOnly) return;
    update(s => ({ ...s, history: [...s.history.slice(-19), s.draft], future: [], draft: { ...s.draft,
      ...Object.fromEntries(keys.map(k => [k, emptyProfileRow()])) }, status: null }));
  };
  let specNow = "";
  try { specNow = encodeSpec(keys, wireProfileDraft(keys, state.draft)); } catch { /* Ambiguous/invalid lexical input cannot be sent as a spec. */ }
  const outdated = Boolean(state.plan && (state.plan.invalidated || state.stale || state.plan.spec !== specNow || state.plan.project !== project || state.plan.scenario !== data?.save.scenario_id || state.plan.hash !== data?.save.content_hash));
  const runPreview = () => singleFlight(async () => {
    const s = current.current, snapshot = s.data;
    if (!snapshot || snapshot.project.code !== projectRef.current || scopeMismatch || !specNow || specNow.length > 8000 || locked) return;
    const spec = specNow, askedProject = projectRef.current, askedScope = scopeOf(snapshot), ticket = ++previewTicket.current;
    previewAbort.current?.abort(); const abort = new AbortController(); previewAbort.current = abort;
    update(v => ({ ...v, busy: "preview", error: null }));
    const result = await fetchCapexPreview(askedProject, spec, abort.signal);
    if (ticket !== previewTicket.current || abort.signal.aborted || askedProject !== projectRef.current) { update(v => v.busy === "preview" ? { ...v, busy: "" } : v); return; }
    if (result.ok && result.content_hash === snapshot.save.content_hash && result.plan.months_count === snapshot.months && current.current.data && scopeOf(current.current.data) === askedScope) {
      update(v => ({ ...v, busy: "", plan: { plan: result.plan, spec, project: askedProject, scenario: snapshot.save.scenario_id, hash: result.content_hash } }));
    } else update(v => ({ ...v, busy: "", plan: null, error: { code: result.ok ? "PREVIEW_IDENTITY_CHANGED" : result.code,
      message: result.ok ? "Saved inputs changed during preview. Refresh and preview again; nothing was saved." : result.message ?? "The server preview is unavailable." } }));
  });
  const verify = (fresh: CapexProfiles, submission: Submission) => fresh.project.code === submission.project && scopeOf(fresh) === submission.scope && !fresh.saved.error && sameProfileDocument(fresh.saved.rows, submission.expected);
  const save = (action: "save" | "reset", confirmed = false) => singleFlight(async () => {
    const s = current.current, snapshot = s.data, baseline = s.baseline;
    if (combinedCapable) {
      // Under the advertised combined capability there is exactly ONE writer for the
      // profile document (the D7 combined transaction).  Profile-only Save AND Reset are
      // blocked with honest guidance: a removal rides Save All as the canonical empty
      // document, in the same transaction as any staged line amounts — never as a second
      // concurrent writer racing them.  Reset keeps its PR2b meaning while the flag is OFF.
      update(v => ({ ...v, status: { tone: "conflict",
        text: action === "reset"
          ? "Use Save All to remove the profile: clear the profile rows here, and Save All will remove the saved profile together with the staged line amounts in one all-or-none transaction."
          : "Use Save All: it will save this profile together with the staged line amounts in one all-or-none transaction." } }));
      return;
    }
    if (!snapshot || !baseline || readOnly || lockedRef.current || (action === "reset" || inJointSave(PROFILE_WRITER) ? false : externalPending) || s.stale || scopeMismatch || (action === "save" && (problems.length || snapshot.saved.error || (!dirtyOf(s) && !orphans.length)))) return;
    if (action === "save" && orphans.length && !confirmed && !orphansAgreed) { update(v => ({ ...v, dialog: "orphans" })); return; }
    const wire = action === "reset" ? Object.fromEntries(keys.map(k => [k, { shape: "", explicit: "", milestone: "" }])) : wireProfileDraft(keys, s.draft);
    // In the one Save the plan travels as its document; without one there is nothing that could be sent with the others.
    const joint = inJointSave(PROFILE_WRITER), token = baseline.save.save_all_combined?.profile_base_token;
    const text = joint ? profileD7Document(keys, s.draft, profileDraftFromSaved(baseline)) : null;
    if (joint && (text === null || !token)) { update(v => ({ ...v, status: { tone: "error", text: "The payment plan by month cannot be saved now. Look at it, then save again." } })); return; }
    const submission: Submission = { project, scope: scopeOf(snapshot), expected: action === "reset" ? {} : profileDocument(keys, s.draft) };
    submitted.current = submission;
    update(v => ({ ...v, busy: "save", status: null, dialog: null }));
    const outcome = await saveCapexProfile({ url: snapshot.save.url, project, csrfToken: baseline.save.csrf_token,
      contentHash: baseline.save.content_hash, action, items: keys, draft: wire, ...(text !== null && token ? { together: { profile_json: text, profile_base_token: token } } : {}) });
    if (projectRef.current !== submission.project || (signal.current && `${signal.current.project}|${signal.current.scenario}` !== submission.scope)) {
      setLocked(true); update(v => ({ ...v, busy: "", status: { tone: "conflict", text: "The save belongs to the previous project/scenario. Draft retained and locked; return to that context to reconcile." } })); return;
    }
    if (outcome.kind === "unknown") { setLocked(true); update(v => ({ ...v, busy: "", status: { tone: "conflict", text: outcome.message } })); return; }
    if (outcome.kind === "refused") {
      submitted.current = null;
      if (outcome.moved !== undefined) {      // the one Save: nothing was stored, and the draft goes on from the saved plan if that is still the same
        update(v => ({ ...v, busy: "", status: { tone: "error", text: outcome.message } }));
        // A read of its own: the page reads the project again at the same time, and the later of two shared reads would drop the earlier one.
        const next = await fetchCapexProfiles(submission.project).catch(() => null);
        if (!next?.ok) { if (outcome.moved) void load(); return; }
        if (scopeOf(next) === submission.scope && sameProfileDocument(next.saved.rows, baseline.saved.rows)) {
          update(v => (v.baseline && scopeOf(v.baseline) === scopeOf(next) && (outcome.moved || v.baseline.save.content_hash === next.save.content_hash)
            ? { ...v, data: next, baseline: next, stale: "", plan: null, loadError: "" } : v));
        } else if (outcome.moved) await load();
        return;
      }
      update(v => ({ ...v, busy: "", stale: "The save was refused. Refresh and reconcile the retained draft before trying again.", status: { tone: "error", text: outcome.message } }));
      void load(); return;
    }
    const fresh = await load();
    if (fresh && verify(fresh, submission)) {
      submitted.current = null; setLocked(false);
      // A completed profile-only save (including Reset) ends any staged combined mirror: the
      // profile state it was authored against is gone, and the store must not carry a stale
      // document.  (When the combined capability is advertised, profile-only save is refused
      // above, so this only fires on the OFF path or after an external capability flip.)
      combinedAuthored.current = null;
      if (changes && changes.get("profile", "document")) {
        changes.setDocument("profile", null);
        changes.revert("profile:document");
      }
      update(v => ({ ...v, busy: "", baseline: fresh, data: fresh, draft: profileDraftFromSaved(fresh), history: [], future: [], plan: null, stale: "",
        status: { tone: "ok", text: framed ? action === "reset" ? "The plan is removed. The results are out of date until you run the model." : "The plan is saved. The results are out of date until you run the model."
          : action === "reset" ? "Saved profile removed and verified in the fresh projection. The results are now STALE; the model was not run."
          : "Profile saved and verified in the fresh projection. The results are now STALE; the model was not run. Only profiles were saved, not staged line amounts or comments." } }));
      rememberOwnSave(fresh.save.content_hash);
      (signal.current?.onSaved ?? callback.current)?.();
    } else { setLocked(true); update(v => ({ ...v, busy: "", status: { tone: "conflict", text: "The server answered success but full shape, percentages and milestone read-back did not confirm this change. Draft retained; reconcile without resubmitting." } })); }
  });
  const reconcile = () => singleFlight(async () => {
    const fresh = await load();
    if (!fresh) return;
    const s = current.current;
    if (lockedRef.current) {
      if (submitted.current && verify(fresh, submitted.current)) {
        submitted.current = null; setLocked(false);
        update(v => ({ ...v, baseline: fresh, data: fresh, draft: profileDraftFromSaved(fresh), history: [], future: [], stale: "", plan: null,
          status: { tone: "ok", text: framed ? "The plan is saved. The results are out of date until you run the model." : "The latest saved full profile matches the requested change. Verified by read-back; the model was not run." } }));
        rememberOwnSave(fresh.save.content_hash);
        (signal.current?.onSaved ?? callback.current)?.();
      } else update(v => ({ ...v, status: { tone: "conflict", text: "The outcome is still UNKNOWN. The retained draft does not match the saved full document. No save was retried; reload the workspace to reconcile." } }));
      return;
    }
    if (s.baseline && scopeOf(s.baseline) === scopeOf(fresh) && sameProfileDocument(s.baseline.saved.rows, fresh.saved.rows)) {
      update(v => ({ ...v, baseline: fresh, stale: "", plan: null, status: { tone: "ok", text: "The saved profile is unchanged. Draft retained against the latest inputs/token; it has not been saved. Review duration/validation and preview again." } }));
    } else update(v => ({ ...v, stale: "The saved profile or scope differs from the draft baseline. Draft retained. Review it, then explicitly discard or return to its original context; no overwrite or retry was made." }));
  });
  // PR2c: publish (or clear) the staged profile into the pending store.  Idempotent per render:
  // each dispatch is guarded so no store update loop can start.  The document is serialised with
  // the saved baseline in evidence, so a real removal of the final/only profile rides the combined
  // path as the canonical EMPTY document (the server removes the saved profile in the same
  // transaction); "nothing to save" and "not serialisable yet" both stay unpublished.
  const combinedContract = data?.save.save_all_combined;
  const combinedCapable = Boolean(changes && combinedContract?.available) && !scopeMismatch && !state.stale;
  const savedBaseline = state.baseline ? profileDraftFromSaved(state.baseline) : undefined;
  useEffect(() => {
    if (!changes) return;
    const authored = combinedAuthored.current;
    if (combinedCapable && changes.identity && data && dirtyCount > 0 && !state.busy && !lockedRef.current) {
      const identityUnchanged = !authored || (changes.identity.contentHash === authored.authoredHash
        && combinedContract?.profile_base_token === authored.baseToken);
      if (!authored) {
        // FIRST publication of this dirty session: author once against the live identity + token.
        const document = profileD7Document(keys, state.draft, savedBaseline);
        if (document === null || problems.length > 0) return;   // nothing serialisable: never published; Save All refuses
        const source = { projectId: changes.identity.projectId, activeScenario: changes.identity.activeScenario,
                         contentHash: changes.identity.contentHash,
                         baseToken: combinedContract?.profile_base_token ?? "" };
        if (!changes.get("profile", "document")) {
          changes.stage({ section: "profile", key: "document", label: "CAPEX monthly profile", unit: "changes",
                          baseline: "", value: "staged" });
        }
        const store = changes.state;
        if (store.documents.profile !== document || store.documentSources.profile?.baseToken !== source.baseToken
            || store.documentSources.profile?.contentHash !== source.contentHash) {
          changes.setDocument("profile", document, source);
        }
        combinedAuthored.current = {
          authoredHash: changes.identity.contentHash, baseToken: source.baseToken,
          submission: { project, scope: scopeOf(data), expected: profileDocument(keys, state.draft) },
          baselineExpected: profileDocument(keys, savedBaseline ?? {}) };
      } else if (identityUnchanged) {
        // Same authoring session: only refresh the serialisation of the SAME draft (undo/redo,
        // further edits) while the identity and token are unchanged.  An advanced identity never
        // re-stamps here; the staged document stays authored against its original identity.
        const document = profileD7Document(keys, state.draft, savedBaseline);
        if (document !== null && problems.length === 0 && changes.state.documents.profile !== document) {
          changes.setDocument("profile", document, { projectId: changes.identity.projectId, activeScenario: changes.identity.activeScenario,
                                                     contentHash: authored.authoredHash, baseToken: authored.baseToken });
          combinedAuthored.current = { ...authored, submission: { project, scope: scopeOf(data), expected: profileDocument(keys, state.draft) } };
        }
      }
      // identity advanced while dirty: no dispatch at all — the honest "older saved version"
      // refusal applies if Save All is attempted; the user reconciles explicitly.
    } else if (dirtyCount === 0) {
      // clean: the authoring session ends with the store mirror.
      combinedAuthored.current = null;
      if (changes.get("profile", "document")) {
        changes.setDocument("profile", null);
        changes.revert("profile:document");
      }
    }
  });
  // The staged profile edit disappearing means EITHER a committed combined save (the fresh saved
  // document matches exactly what was published -> verify and clear) OR an explicit revert/discard
  // through the pending store (nothing written since authoring -> clear the local draft honestly)
  // OR an external change that cleared the staged mirror while the saved profile is unchanged
  // (draft retained, never silently rebased or locked).  A capability flip while the edit is still
  // staged is NOT a disappearance.  Anything else stays locked for human reconciliation; nothing
  // is retried here and no HTTP success is trusted without the read-back.
  const stagedAlive = combinedCapable && Boolean(changes?.get("profile", "document"));
  const stagedAliveRef = useRef(stagedAlive);
  useEffect(() => {
    const was = stagedAliveRef.current;
    stagedAliveRef.current = stagedAlive;                     // track BOTH edges: false -> true -> false
    if (!(was && !stagedAlive)) return;                       // only the true -> false edge observes completion
    if (changes && changes.get("profile", "document")) return; // capability flip, not a disappearance
    const published = combinedAuthored.current;
    void (async () => {
      const fresh = await load();
      const verdict = decideDisappearance(published, fresh);
      if (verdict.kind === "committed" && fresh) {
        combinedAuthored.current = null;
        setLocked(false);
        update(v => ({ ...v, baseline: fresh, data: fresh, draft: profileDraftFromSaved(fresh), history: [], future: [], plan: null, stale: "",
          status: { tone: "ok", text: "The profile and the staged line amounts were saved together in one transaction and verified by read-back. The model was not run." } }));
        (signal.current?.onSaved ?? callback.current)?.();
      } else if (verdict.kind === "reverted" && fresh) {
        combinedAuthored.current = null;
        update(v => ({ ...v, draft: profileDraftFromSaved(fresh), history: [], future: [], status: null }));
      } else if (verdict.kind === "unstaged" && fresh) {
        combinedAuthored.current = null;
        update(v => ({ ...v, status: { tone: "conflict", text: "The saved workbook changed while the profile draft was staged. The draft is retained here; reconcile the saved state, then stage the profile again for Save All." } }));
      } else {
        setLocked(true);
        update(v => ({ ...v, status: { tone: "conflict", text: "The combined save outcome could not be verified against the saved profile. Draft retained; reconcile without resubmitting." } }));
      }
    })();
  }, [stagedAlive]);
  // With the frame: the profile goes with the combined save when it is staged there, otherwise it has its own writer.
  const problemText = () => current.current.status?.tone !== "ok" && current.current.status?.text || problems[0]?.message || state.stale || "The monthly cost profile cannot be saved now.";
  const joins = Boolean(data?.save.save_all_combined?.available) && !scopeMismatch;
  const orphansFirst = (): string | null => {
    if (!orphans.length || orphansAgreed) return null;
    update(v => ({ ...v, dialog: "orphans" }));
    return "Some costs with a payment plan are no longer used. Confirm that their plan is removed, then press Save again.";
  };
  useSeparateWriter(framed ? {
    key: PROFILE_WRITER, label: "Costs", order: WRITER_ORDER.costProfile, dirty: dirtyCount > 0 && !stagedAlive,
    hash: state.stale ? null : state.baseline?.save.content_hash ?? null,
    // The server saves this plan inside the one Save. A plan that could not be staged there is not finished, or started on an older version.
    joins,
    refuses: () => problems[0]?.message ?? (state.stale || orphansFirst()) ?? (combinedCapable ? "Look at the monthly cost profile again, then save." : null),
    save: async (): Promise<StepResult> => {
      if (combinedCapable) return { kind: "refused", message: problems[0]?.message ?? "Complete the monthly cost profile, then save again." };
      await save("save");
      const s = current.current;
      if (lockedRef.current || submitted.current) return { kind: "unknown", message: "We could not confirm the monthly cost profile." };
      return dirtyOf(s) === 0 && s.baseline ? { kind: "saved", hash: s.baseline.save.content_hash } : { kind: "refused", message: problemText() };
    },
    check: async () => {
      await reconcile();
      const s = current.current;
      if (!submitted.current && dirtyOf(s) === 0 && s.baseline) return { kind: "saved", hash: s.baseline.save.content_hash };
      if (s.loadError) return { kind: "unknown", message: "The saved monthly cost profile could not be read." };
      submitted.current = null; setLocked(false); lockedRef.current = false;
      update(v => ({ ...v, status: null }));                     // the answer is known now; the draft is open again
      return { kind: "not_saved" };
    },
  } : null);
  return { ...state, data, draft: state.draft, saved, keys, dirtyCount, orphans, problems, readOnly, editable, locked, scopeMismatch, externalPending, joins,
    /** New workspace: the user agreed; the one Save then removes these plans with everything else it stores. */
    agreeOrphans: () => { setAgreed(orphanKey); update(s => ({ ...s, dialog: null })); },
    specNow, outdated, activate, syncWorkspace, reload: load, change, changeShape, undo, redo, applyBulk, clearAll, discard, runPreview, save, reconcile,
    setDialog: (dialog: State["dialog"]) => update(s => ({ ...s, dialog })) };
}

type Controller = ReturnType<typeof useController>;
const Context = createContext<Controller | null>(null);
export function CapexProfileDraftProvider({ project, children, reloadKey = 0, onSaved }: { project: string; children: ReactNode; reloadKey?: number; onSaved?: () => void }) {
  const controller = useController(project, reloadKey, onSaved);
  return <Context.Provider value={controller}>{children}<ProfileConfirm controller={controller} /></Context.Provider>;
}
export function EnsureCapexProfileDraft({ project, reloadKey, onSaved, children }: { project: string; reloadKey?: number; onSaved?: () => void; children: ReactNode }) {
  const existing = useContext(Context);
  return existing ? <>{children}</> : <CapexProfileDraftProvider project={project} reloadKey={reloadKey} onSaved={onSaved}>{children}</CapexProfileDraftProvider>;
}
export const useOptionalCapexProfileDraft = () => useContext(Context);
export function useCapexProfileDraft(activate = true) {
  const value = useContext(Context);
  if (!value) throw new Error("CAPEX profile editor requires its shared draft provider");
  const start = value.activate;
  useEffect(() => { if (activate) start(); }, [start, activate]);
  return value;
}
function ProfileConfirm({ controller: c }: { controller: Controller }) {
  const framed = useFramed();
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { if (c.dialog && !ref.current?.open) ref.current?.showModal(); else if (!c.dialog && ref.current?.open) ref.current.close(); }, [c.dialog]);
  return <dialog ref={ref} className="wf-dialog pr2b-confirm" data-wf-dialog={c.dialog ? "true" : undefined} aria-label={c.dialog === "reset" ? "Remove the saved profile?" : "Remove the saved profile of retired lines?"}
    onCancel={e => { e.preventDefault(); if (!c.busy) c.setDialog(null); }}>
    {c.dialog && <><h3>{c.dialog === "reset" ? "Remove the saved profile?" : "Remove profiles of inactive or retired lines?"}</h3>
      <p>{c.dialog === "reset" ? "The full saved profile will be removed. Unsaved profile edits are discarded only if you confirm. The model is not run."
        : framed ? `The next Save removes the plan of ${c.orphans.length} cost(s) that are no longer used. Cancel to keep them, or bring the cost back first.` : `Saving removes ${c.orphans.length} saved or draft profile(s) whose line is no longer eligible. Cancel to retain them or reactivate the line first.`}</p>
      <button type="button" className="rx-button rx-button-secondary" disabled={Boolean(c.busy)} onClick={() => c.setDialog(null)}>Cancel</button>
      <button type="button" className="rx-button" disabled={Boolean(c.busy || c.stale || c.locked || c.scopeMismatch || !c.data?.edit.allowed)} onClick={() => framed && c.dialog === "orphans" ? c.agreeOrphans() : void c.save(c.dialog === "reset" ? "reset" : "save", true)}>{c.dialog === "reset" ? "Remove profile" : framed ? "Remove with the next Save" : "Save and remove"}</button></>}
  </dialog>;
}
