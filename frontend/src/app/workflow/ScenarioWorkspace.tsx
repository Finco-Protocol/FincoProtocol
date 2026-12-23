// WF-React-2 — scenario workspace over the canonical scenario authority.
//
// Create / select / rename / archive and override edits post to the existing
// canonical scenario routes.  NONE of them starts a Run, and nothing here
// computes a financial result: KPI comparison stays explicitly unavailable
// until a persisted per-scenario projection exists.  Every mutation is verified
// against a fresh canonical projection; an unverifiable outcome is UNKNOWN and
// is never retried.

import { SCENARIO_LOAN_NOTE } from "../analysis/LoanInCases";
import { useCallback, useMemo, useState } from "react";
import { fetchScenarios } from "../api";
import { fetchInsightsHistory } from "../insights";
import { RunIdentityLabel } from "../runIdentity";
import { debtMetricsHref, prepareDebtMetrics } from "../debtmetrics/debtMetricsLink";
import { fetchEquityShl, type EquityShlGetPayload } from "../financing/equityShlApi";
import { labelWithUnit } from "../fieldLabel";
import type { HistoryPayload } from "../insights";
import type { ScenarioRecordPayload, ScenariosPayload } from "../types";
import { ScenarioCompareView } from "../ux07ScenarioViews";
import { useFramed } from "../frame/layout";
import { ScenarioKpiComparison } from "./ScenarioKpiComparison";
import { fetchScenarioOverrides, postWorkflowForm } from "./workflowApi";
import { validateOverrideValue } from "./ModelWorkflowValidation";
import {
  Field, LoadingNote, StatusNote, UnavailableNote, WorkflowDialog, useCanonicalRead, useLeaveGuard, useReportDirty,
  useReportPending, useSingleFlight, useUnresolvedLock, type StatusMessage,
} from "./workflowShared";

type DialogState =
  | { kind: "rename"; scenario: ScenarioRecordPayload }
  | { kind: "archive"; scenario: ScenarioRecordPayload }
  | { kind: "reset"; scenario: ScenarioRecordPayload; fieldId: string; label: string }
  | null;

interface Props {
  project: string;
  /** Freshness of the ACTIVE scenario's Last Run (CURRENT / STALE / NOT_RUN). */
  freshness: string;
  /** The ACTIVE scenario changed (select / create): every scope-bound editor must remount. */
  onScenarioChanged: () => void;
  /** A committed change inside the same scope (rename, archive, override): re-read CAS tokens only. */
  onDataChanged: () => void;
}

export function ScenarioWorkspace({ project, freshness, onScenarioChanged, onDataChanged }: Props) {
  const framed = useFramed();        // the new workspace changes values in the grid above; here a scenario is made, chosen, renamed or removed
  const fetcher = useCallback(() => fetchScenarios(project), [project]);
  const read = useCanonicalRead<ScenariosPayload>(fetcher, [project]);
  // Committed-Run attribution comes from the canonical insights history (the same authority as the KPI comparison),
  // so the Base Case row and every scenario agree with the comparison panel below.
  const runsFetcher = useCallback(() => fetchInsightsHistory(project), [project]);
  const runsRead = useCanonicalRead<HistoryPayload>(runsFetcher, [project]);
  const [newName, setNewName] = useState("");
  const [nameError, setNameError] = useState<string | undefined>();
  const [status, setStatus] = useState<StatusMessage | null>(null);
  const [busy, setBusy] = useState(false);
  const [locked, setLocked] = useUnresolvedLock("scenario-workspace");
  const [dialog, setDialog] = useState<DialogState>(null);
  const [compareId, setCompareId] = useState("");
  const [overrideId, setOverrideId] = useState("");
  const [overrideRefresh, setOverrideRefresh] = useState(0);
  useReportDirty("scenario-new", newName.trim() ? 1 : 0);
  useReportPending("scenario-workspace", busy || locked);
  const singleFlight = useSingleFlight();
  const confirmIfDirty = useLeaveGuard();
  // Selecting or creating a scenario changes the scope every other editor is bound to:
  // unsaved edits elsewhere must be explicitly kept (stay) or discarded first.
  const guardScope = (proceed: () => void, onStay?: () => void) =>
    confirmIfDirty(proceed, { ignore: (key) => key.startsWith("scenario-"), onStay });

  const evidenceOf = useMemo(() => {
    const byScenario = new Map<string, { history_id: string; snapshot_id: string; ran_at: string | null }>();
    let base: { history_id: string; snapshot_id: string; ran_at: string | null } | null = null;
    if (runsRead.state === "ready") {
      const identities = new Map(runsRead.data.history.map((r) => [r.identity.history_id, r.identity]));
      for (const entry of runsRead.data.scenarios) {
        if (!entry.committed_run) continue;
        const found = identities.get(entry.committed_run.history_id);
        const evidence = { history_id: entry.committed_run.history_id, snapshot_id: entry.committed_run.snapshot_id, ran_at: found?.ran_at ?? null };
        if (entry.is_base_case) base = evidence; else if (entry.scenario_id) byScenario.set(entry.scenario_id, evidence);
      }
    }
    return (scenario: ScenarioRecordPayload) => (scenario.is_base_case ? base : byScenario.get(scenario.scenario_id) ?? null);
  }, [runsRead]);

  /** Post a scenario mutation and verify THIS mutation in a fresh projection. */
  const act = (
    url: string,
    fields: Record<string, string>,
    verify: (fresh: ScenariosPayload) => boolean,
    success: string,
    scope = false,
  ): Promise<boolean> => singleFlight(() => runAct(url, fields, verify, success, scope)).then(Boolean);

  const runAct = async (
    url: string,
    fields: Record<string, string>,
    verify: (fresh: ScenariosPayload) => boolean,
    success: string,
    scope: boolean,
  ): Promise<boolean> => {
    setBusy(true);
    setStatus(null);
    const contract = [data.mutations.create, data.mutations.select, data.mutations.rename, data.mutations.archive]
      .find((item) => item.url === url);
    const result = await postWorkflowForm(url, { ...fields, csrf_token: contract?.csrf_token ?? "" });
    if (result.outcome !== "ok") {
      if (result.outcome === "unknown") setLocked(true);
      setStatus({ tone: result.outcome === "unknown" ? "conflict" : "error", text: result.message });
      setBusy(false);
      return false;
    }
    const fresh = await fetchScenarios(project);
    setBusy(false);
    if (fresh.ok === true && verify(fresh)) {
      setStatus({ tone: "ok", text: framed ? success : `${success} Verified in the fresh projection. No Run was started.` });
      read.reload();
      if (scope) onScenarioChanged(); else onDataChanged();
      return true;
    }
    setLocked(true);
    setStatus({ tone: "conflict", text: framed ? "We could not confirm this change. Reload the page before you try again."
      : "The scenario action answered success, but the fresh projection could not confirm THIS change. Reload to reconcile - do not re-submit blindly." });
    return false;
  };

  if (read.state === "loading") return <LoadingNote label="Loading scenarios…" />;
  if (read.state === "error") return <UnavailableNote message={read.message} onRetry={read.reload} />;
  const data = read.data;
  const protectedRef = data.project.protected_reference;
  const readOnlyReason = data.project.read_only_reason;
  const disabled = protectedRef || Boolean(readOnlyReason) || busy || locked;
  const activeCase = data.scenarios.find((scenario) => scenario.active)
    ?? (!data.active_scenario_id ? data.scenarios.find((scenario) => scenario.is_base_case && !scenario.archived) : undefined);
  const activeRun = activeCase ? evidenceOf(activeCase) : undefined;
  const canEditFunding = !protectedRef && !readOnlyReason;
  const nameTaken = (name: string) => data.scenarios.some((s) => !s.archived && s.name.trim().toLowerCase() === name.trim().toLowerCase());

  const create = async () => {
    const name = newName.trim();
    if (!name) { setNameError("A scenario name is required."); return; }
    if (name.length > 80) { setNameError("Keep the name within 80 characters."); return; }
    if (nameTaken(name)) { setNameError("A scenario with this name already exists."); return; }
    setNameError(undefined);
    const ok = await new Promise<boolean>((resolve) => guardScope(() => {
      void act(data.mutations.create.url, { project, scenario_name: name },
        (fresh) => fresh.scenarios.some((s) => s.name === name && !data.scenarios.some((old) => old.scenario_id === s.scenario_id)),
        framed ? `Scenario "${name}" was added and is in use.` : `Scenario "${name}" created from the Base Case (no overrides yet) and selected.`, true).then(resolve);
    }, () => resolve(false)));
    if (ok) setNewName("");
  };

  return (
    <section className="fm-card fm-section wf-section" aria-label="Scenario management" data-scenario-workspace="true">
      <div className="fm-card-title"><h2>{framed ? "Add, use or remove a scenario" : "Scenarios"}</h2>{!framed && <span>selecting or editing a scenario never runs the model</span>}</div>
      {protectedRef && <div className="fm-banner" role="note"><span className="fm-demo-label">READ-ONLY TEMPLATE</span><span className="fm-banner-copy">References have a single immutable case. Start a project from this template to manage scenarios.</span></div>}
      {readOnlyReason && <p className="fm-info-note">{readOnlyReason}</p>}
      {locked && <div className="fm-banner" role="alert"><span className="fm-demo-label">RECONCILE</span><span className="fm-banner-copy">The last scenario action could not be confirmed. Reload the workspace before changing scenarios again.</span></div>}
      <StatusNote status={status} />
      {!framed && <p className="fm-info-note" data-active-scenario-banner="true">
        Active scenario: <strong>{data.active_scenario_name || "Base Case"}</strong>. Its Last Run is <strong data-active-freshness={freshness}>{freshness === "NOT_RUN" ? "NOT RUN" : freshness}</strong>.
        Edits in Inputs, Financing and Revenue are saved to the project.
      </p>}
      {!framed && (canEditFunding || activeRun?.history_id) && <div className="rx-boundary" data-scenario-financing-trace="true">
        <p><strong>Financing inputs</strong> · {activeCase && !activeCase.is_base_case ? "Child scenario" : "Base terms"}</p>
        <p>Standard senior sizing terms are shared project inputs. A scenario can change cash flows used by sizing; selecting it does not freeze the old loan commitment or payment schedule. Scenario-specific terms, where supported, are identified in their own editor.</p>
        {activeCase && canEditFunding && <SponsorScenarioSource key={activeCase.scenario_id} project={project} scenario={activeCase} />}
        <div className="wf-scenario-financing-actions">
          {canEditFunding && <a href="#financing">Edit funding inputs</a>}
          {activeRun?.history_id && <a href={debtMetricsHref()} onClick={(event) => prepareDebtMetrics(event, activeRun.history_id)}>See financing recorded for this Run</a>}
          {!activeRun?.history_id && <span>{runsRead.state === "loading" ? "Checking committed Run history…" : runsRead.state === "error" ? "Committed Run history is unavailable." : "No committed financing record is available for this case."}</span>}
        </div>
      </div>}
      <div className="wf-table-wrap">
        <table className="fm-table">
          <thead><tr><th scope="col">Scenario</th>{!framed && <th scope="col">Type</th>}{!framed && <th scope="col">Overrides</th>}<th scope="col">{framed ? "Last run" : "Committed Run evidence"}</th><th scope="col">{framed ? <span className="fm-sr-only">Actions</span> : "Actions"}</th></tr></thead>
          <tbody>
            {data.scenarios.filter((s) => !framed || !s.archived).map((s) => {
              const run = evidenceOf(s);
              return (
                <tr key={s.scenario_id} data-scenario-row={s.name} data-archived={s.archived || undefined}>
                  <th scope="row">{framed && s.is_base_case ? "Base" : s.name}{s.active && <strong data-active-scenario="true">{framed ? " in use" : " · active"}</strong>}</th>
                  {!framed && <td>{s.is_base_case ? "Base Case" : s.archived ? "Archived" : "Child scenario"}</td>}
                  {!framed && <td>{s.is_base_case ? "—" : s.override_count}</td>}
                  <td data-run-evidence={run ? "AVAILABLE" : "UNAVAILABLE"}>
                    {framed ? (runsRead.state !== "ready" ? "…" : run?.ran_at ? run.ran_at.slice(0, 16).replace("T", " ") : "Not run yet") : runsRead.state !== "ready" ? "Unavailable"
                      : run ? <><RunIdentityLabel snapshotId={run.snapshot_id} historyId={run.history_id} ranAt={run.ran_at} />{s.active ? ` · ${freshness === "NOT_RUN" ? "NOT RUN" : freshness}` : " · historical"}</>
                        : "No committed Run"}
                  </td>
                  <td>
                    <span className="fm-toolbar" style={{ flexWrap: "wrap" }}>
                      {!s.active && !s.archived && (
                        <button type="button" className="fm-btn" disabled={disabled} aria-label={`${framed ? "Use" : "Select"} scenario ${s.name}`}
                                onClick={() => guardScope(() => void act(data.mutations.select.url, { project, scenario_id: s.scenario_id },
                                  (fresh) => fresh.active_scenario_id === s.scenario_id, framed ? `"${s.name}" is in use.` : `Scenario "${s.name}" selected.`, true))}>{framed ? "Use" : "Select"}</button>
                      )}
                      {!s.is_base_case && !s.archived && (
                        <>
                          <button type="button" className="fm-btn" disabled={disabled} aria-label={`Rename scenario ${s.name}`}
                                  onClick={() => setDialog({ kind: "rename", scenario: s })}>Rename</button>
                          {!framed && <button type="button" className="fm-btn" disabled={disabled} aria-label={`Edit overrides of ${s.name}`}
                                  aria-pressed={overrideId === s.scenario_id}
                                  onClick={() => confirmIfDirty(() => setOverrideId(overrideId === s.scenario_id ? "" : s.scenario_id),
                                    { ignore: (key) => !key.startsWith("scenario-overrides-") })}>Overrides</button>}
                          <button type="button" className="fm-btn" disabled={disabled} aria-label={`${framed ? "Remove" : "Archive"} scenario ${s.name}`}
                                  onClick={() => setDialog({ kind: "archive", scenario: s })}>{framed ? "Remove" : "Archive"}</button>
                        </>
                      )}
                      {!s.archived && !(framed && s.is_base_case) && (
                        <button type="button" className="fm-btn" aria-label={`Compare with scenario ${s.name}`}
                                aria-pressed={compareId === s.scenario_id}
                                onClick={() => setCompareId(compareId === s.scenario_id ? "" : s.scenario_id)}>Compare</button>
                      )}
                    </span>
                  </td>
                </tr>
              );
            })}
            {!data.scenarios.length && <tr><td colSpan={5}><span role="status">No scenarios exist yet - only the Base Case is present.</span></td></tr>}
          </tbody>
        </table>
      </div>

      {framed && data.scenarios.some((s) => s.archived) && <details data-removed-scenarios="true"><summary>Removed scenarios ({data.scenarios.filter((s) => s.archived).length})</summary>
        <ul>{data.scenarios.filter((s) => s.archived).map((s) => <li key={s.scenario_id}>{s.name}{evidenceOf(s)?.ran_at ? `, last run ${String(evidenceOf(s)?.ran_at).slice(0, 16).replace("T", " ")}` : ""}</li>)}</ul>
        <p>A removed scenario cannot be used again. Its runs are in <a href="#history">History</a>.</p></details>}

      {!framed && <OverrideBoundary supported={data.override_capability?.supported} />}

      {!protectedRef && (
        <div className="wf-inline-form">
          <Field id="wf-new-scenario" label="New scenario name" error={nameError}
                 hint={framed ? "Starts the same as base and is put in use. It is not run." : "Forks the Base Case with no overrides, becomes the active scenario and is not run."}>
            {(p) => <input {...p} className="fm-input" value={newName} disabled={disabled} maxLength={80}
                           onChange={(e) => { setNewName(e.target.value); setNameError(undefined); }}
                           onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void create(); } }} />}
          </Field>
          <div className="fm-toolbar">
            <button type="button" className="fm-btn fm-btn-primary" disabled={disabled} aria-label="Create scenario" onClick={() => void create()}>Create scenario</button>
          </div>
        </div>
      )}

      {overrideId && <OverrideEditor key={`${overrideId}-${overrideRefresh}`} project={project} scenarioId={overrideId} disabled={disabled}
                                     onChange={(s) => { setStatus(s); onDataChanged(); read.reload(); }}
                                     onReset={(fieldId, label) => { const sc = data.scenarios.find((x) => x.scenario_id === overrideId); if (sc) setDialog({ kind: "reset", scenario: sc, fieldId, label }); }} />}

      {compareId && <ScenarioCompareView project={project} scenarioId={compareId} />}

      {framed ? <p><a href="#analysis">Compare saved runs</a></p>
        : <><ScenarioKpiComparison project={project} /><p className="fm-info-note">{data.mutations.note}</p></>}

      {dialog?.kind === "rename" && (
        <WorkflowDialog title={`Rename "${dialog.scenario.name}"`} confirmLabel="Rename" busy={busy}
          input={{ label: "Scenario name", initial: dialog.scenario.name }}
          onCancel={() => setDialog(null)}
          onConfirm={(name) => {
            const sc = dialog.scenario;
            if (nameTaken(name) && name.toLowerCase() !== sc.name.toLowerCase()) { setStatus({ tone: "error", text: "A scenario with this name already exists. Nothing was changed." }); setDialog(null); return; }
            setDialog(null);
            void act(data.mutations.rename.url, { project, scenario_id: sc.scenario_id, new_name: name },
              (fresh) => fresh.scenarios.some((x) => x.scenario_id === sc.scenario_id && x.name === name), `Scenario renamed to "${name}".`);
          }} />
      )}
      {dialog?.kind === "archive" && (
        <WorkflowDialog title={`${framed ? "Remove" : "Archive"} "${dialog.scenario.name}"?`} danger confirmLabel={framed ? "Remove scenario" : "Archive scenario"} busy={busy}
          description={framed ? "It can no longer be used or compared. Its saved runs stay in History."
            : "An archived scenario can no longer be selected or compared. Its committed Run history is kept. This does not run the model."}
          onCancel={() => setDialog(null)}
          onConfirm={() => {
            const sc = dialog.scenario;
            setDialog(null);
            void act(data.mutations.archive.url, { project, scenario_id: sc.scenario_id },
              (fresh) => fresh.scenarios.some((x) => x.scenario_id === sc.scenario_id && x.archived), framed ? `Scenario "${sc.name}" was removed.` : `Scenario "${sc.name}" archived.`);
          }} />
      )}
      {dialog?.kind === "reset" && (
        <WorkflowDialog title={`Remove the ${dialog.label} override?`} confirmLabel="Remove override" danger busy={busy}
          description={`"${dialog.scenario.name}" will inherit the project value again. The saved Run history is unchanged and the model is not run.`}
          onCancel={() => setDialog(null)}
          onConfirm={() => {
            const { scenario, fieldId } = dialog;
            setDialog(null);
            void (async () => {
              setBusy(true);
              const authority = await fetchScenarioOverrides(project, scenario.scenario_id);
              if (!authority.ok) {
                setBusy(false);
                setStatus({ tone: "error", text: "Override security context unavailable. Reload before retrying." });
                return;
              }
              const result = await postWorkflowForm(authority.mutations.remove.url, { project, scenario_id: scenario.scenario_id, field: fieldId, csrf_token: authority.mutations.remove.csrf_token });
              if (result.outcome !== "ok") {
                if (result.outcome === "unknown") setLocked(true);
                setStatus({ tone: result.outcome === "unknown" ? "conflict" : "error", text: result.message });
                setBusy(false);
                return;
              }
              const fresh = await fetchScenarioOverrides(project, scenario.scenario_id);
              setBusy(false);
              const row = fresh.ok === true ? fresh.fields.find((f) => f.field_id === fieldId) : undefined;
              if (row && !row.overridden) {
                setStatus({ tone: "ok", text: `Override removed; "${scenario.name}" inherits the project value. Verified. No Run was started.` });
                read.reload();
                onDataChanged();
                setOverrideRefresh((n) => n + 1);
              } else {
                setLocked(true);
                setStatus({ tone: "conflict", text: "The removal could not be confirmed in the fresh projection. Reload to reconcile." });
              }
            })();
          }} />
      )}
    </section>
  );
}

// ───────────────────────────── what a scenario can change ─────────────────────────────

const SPONSOR_SOURCE_TEXT = {
  CONFIGURED_BASE: "Saved Base terms",
  INHERITED_FROM_BASE: "Inherits saved Base terms",
  CONFIGURED_SCENARIO: "Scenario override",
  LEGACY_DEFAULT: "Existing model defaults",
} as const;

/** The existing Sponsor editor's scoped read; never derive authority from the override count or infer a Run result. */
function SponsorScenarioSource({ project, scenario }: { project: string; scenario: ScenarioRecordPayload }) {
  const fetcher = useCallback(() => fetchEquityShl(project), [project]);
  const read = useCanonicalRead<EquityShlGetPayload>(fetcher, [project, scenario.scenario_id]);
  if (read.state === "loading") return null;
  if (read.state === "error") return <p>Sponsor funding input source is unavailable.</p>;
  const sponsor = read.data.equity_shl;
  if (!sponsor.applicable) return null;
  const scope = sponsor.scope;
  const matches = read.data.project.code === project && scope && scope.is_base_case === scenario.is_base_case
    && (scope.scenario_id === scenario.scenario_id || (scenario.is_base_case && !scope.scenario_id));
  const source = sponsor.authority_state;
  const mode = sponsor.config?.sponsor_funding_mode;
  if (!matches || sponsor.parse_error || !source || !SPONSOR_SOURCE_TEXT[source] || !mode) return <p>Sponsor funding input source is unavailable.</p>;
  return <p data-scenario-sponsor-authority={source}><strong>Sponsor funding inputs:</strong> {SPONSOR_SOURCE_TEXT[source]} · {
    mode === "EQUITY_ONLY" ? "Equity only (no shareholder loan)"
      : mode === "SHARE_CAPITAL_THEN_SHL" ? "Equity + residual shareholder loan" : "Funding method unavailable"
  }. These are effective inputs, not amounts applied in a Run.</p>;
}

/** The assumptions a scenario may override, exactly as the canonical authority lists them. */
function OverrideBoundary({ supported }: { supported?: Array<{ field_id: string; label: string; unit: string }> }) {
  if (!supported) return null;
  return (
    <div className="rx-boundary" data-override-boundary="true" data-override-supported-count={supported.length}>
      <p className="fm-info-note">
        <strong>What a scenario can change.</strong>{" "}
        {supported.length
          ? <>A scenario can override {supported.length === 1 ? "this assumption" : `these ${supported.length} assumptions`}: {supported.map((f) => labelWithUnit(f.label, f.unit)).join(", ")}.</>
          : "A scenario cannot currently override any assumption."}
        {" "}Other terms, including standard Senior sizing terms, are inherited from the project and cannot be changed in this override editor. Dedicated editors can have their own supported scenario terms.
        {" "}A scenario created by <em>What-if</em> carries its one reviewed assumption change (counted under Overrides); that change is made in What-if, not edited here.
        {" "}<span data-debt-basis="SCENARIO">{SCENARIO_LOAN_NOTE}</span>
      </p>
    </div>
  );
}

// ───────────────────────────── override editor ─────────────────────────────

function OverrideEditor({ project, scenarioId, disabled, onChange, onReset }: {
  project: string; scenarioId: string; disabled: boolean;
  onChange: (status: StatusMessage) => void;
  onReset: (fieldId: string, label: string) => void;
}) {
  const fetcher = useCallback(() => fetchScenarioOverrides(project, scenarioId), [project, scenarioId]);
  const read = useCanonicalRead(fetcher, [project, scenarioId]);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [local, setLocal] = useState<StatusMessage | null>(null);
  const [unresolved, setUnresolved] = useUnresolvedLock(`scenario-overrides-${scenarioId}`);
  useReportDirty(`scenario-overrides-${scenarioId}`, Object.keys(drafts).length);
  useReportPending(`scenario-overrides-${scenarioId}`, busy || unresolved);
  const singleFlight = useSingleFlight();

  if (read.state === "loading") return <LoadingNote label="Loading the scenario overrides…" />;
  if (read.state === "error") return <UnavailableNote message={read.message} onRetry={read.reload} />;
  const data = read.data;
  const locked = disabled || busy || unresolved || !data.editable;

  const saveOverride = (fieldId: string, label: string) => (locked ? Promise.resolve() : singleFlight(() => runSaveOverride(fieldId, label)));

  async function runSaveOverride(fieldId: string, label: string) {
    const value = drafts[fieldId];
    if (value === undefined) return;
    const problem = validateOverrideValue(value);
    if (problem) { setErrors((prev) => ({ ...prev, [fieldId]: problem })); return; }
    setBusy(true);
    setLocal(null);
    const result = await postWorkflowForm(data.mutations.update.url, { project, scenario_id: scenarioId, [fieldId]: value.trim(), csrf_token: data.mutations.update.csrf_token });
    if (result.outcome !== "ok") {
      setBusy(false);
      if (result.outcome === "refused") setErrors((prev) => ({ ...prev, [fieldId]: result.message }));
      if (result.outcome === "unknown") setUnresolved(true);
      setLocal({ tone: result.outcome === "unknown" ? "conflict" : "error", text: result.message });
      return;
    }
    const fresh = await fetchScenarioOverrides(project, scenarioId);
    setBusy(false);
    const row = fresh.ok === true ? fresh.fields.find((f) => f.field_id === fieldId) : undefined;
    if (row && row.overridden && Number(row.override_value) === Number(value)) {
      setDrafts((prev) => { const next = { ...prev }; delete next[fieldId]; return next; });
      const message: StatusMessage = { tone: "ok", text: `${label} override saved and verified. The Last Run is unchanged; run the model to price this scenario.` };
      setLocal(message);
      onChange(message);
      read.reload();
    } else {
      setUnresolved(true);
      setLocal({ tone: "conflict", text: "The override save outcome is UNKNOWN: the fresh projection could not confirm it. Reload to reconcile - nothing was re-submitted." });
    }
  }

  return (
    <div className="fm-card fm-section wf-section" style={{ marginTop: 12 }} aria-label={`Overrides of ${data.scenario.name}`} data-override-editor={data.scenario.name}>
      <div className="fm-card-title"><h3>Overrides - {data.scenario.name}</h3><span>only assumptions the model applies per scenario</span></div>
      <p className="rx-save-scope" data-save-scope="scenario-override"><strong>Saves:</strong> one override at a time, with the Save beside it. Saving does not run the model.</p>
      <StatusNote status={local} />
      <div className="wf-table-wrap">
        <table className="fm-table">
          <thead><tr><th scope="col">Assumption</th><th scope="col">Project value</th><th scope="col">Scenario value</th><th scope="col">Source</th><th scope="col">Actions</th></tr></thead>
          <tbody>
            {data.fields.map((f) => {
              const current = drafts[f.field_id] ?? (f.overridden ? String(f.override_value ?? "") : "");
              return (
                <tr key={f.field_id} data-override-field={f.field_id} data-overridden={f.overridden}>
                  <th scope="row">{labelWithUnit(f.label, f.unit)}</th>
                  <td className="fm-mono">{f.base_value === null ? "—" : String(f.base_value)}</td>
                  <td>
                    <Field id={`wf-ov-${f.field_id}`} label={`${f.label} scenario value`} error={errors[f.field_id]}>
                      {(p) => <input {...p} className="fm-input" inputMode="decimal" disabled={locked}
                                     placeholder={f.overridden ? undefined : `inherits ${f.base_value ?? "—"}`}
                                     value={current}
                                     onChange={(e) => { setDrafts((prev) => ({ ...prev, [f.field_id]: e.target.value })); setErrors((prev) => { const n = { ...prev }; delete n[f.field_id]; return n; }); }} />}
                    </Field>
                  </td>
                  <td>{f.overridden ? "Overridden" : "Inherited"}</td>
                  <td>
                    <span className="fm-toolbar" style={{ flexWrap: "wrap" }}>
                      <button type="button" className="fm-btn fm-btn-primary" disabled={locked || drafts[f.field_id] === undefined}
                              aria-label={`Save override for ${f.label}`} onClick={() => void saveOverride(f.field_id, f.label)}>Save</button>
                      <button type="button" className="fm-btn" disabled={locked || drafts[f.field_id] === undefined}
                              onClick={() => setDrafts((prev) => { const n = { ...prev }; delete n[f.field_id]; return n; })}>Cancel</button>
                      <button type="button" className="fm-btn" disabled={locked || !f.overridden}
                              aria-label={`Remove override for ${f.label}`} onClick={() => onReset(f.field_id, f.label)}>Reset to inherited</button>
                    </span>
                  </td>
                </tr>
              );
            })}
            {!data.fields.length && <tr><td colSpan={5}><span role="status">No assumption can currently be overridden per scenario.</span></td></tr>}
          </tbody>
        </table>
      </div>
      {data.interest_tax_override && <p className="fm-info-note">Interest tax is edited in the Tax sheet when this scenario is active.</p>}
      {data.unsupported_override_keys.length > 0 && (
        <p className="fm-info-note" role="note">This scenario also holds stored overrides the model does not apply, so they are not editable here: {data.unsupported_override_keys.join(", ")}.</p>
      )}
      <p className="fm-info-note">{data.mutations.note}</p>
    </div>
  );
}
