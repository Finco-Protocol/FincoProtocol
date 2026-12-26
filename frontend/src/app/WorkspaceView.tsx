import { afterJointSave } from "./frame/oneSave";
import { PRODUCTION_FIELDS, ProductionPage } from "./frame/ProductionPage";
import { RunWord } from "./frame/Words";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import StatementWorkbook from "../finco/_workbook/StatementWorkbook";
import { Shell } from "../finco/_shared/FincoShell";
import { AnalysisTools } from "./analysis/AnalysisTools";
import { HistoryCertificate, HistoryChecks, HistoryRuns } from "./frame/HistoryPages";
import { OverviewLastRun } from "./frame/OverviewLastRun";
import { ScenarioGrid } from "./frame/ScenarioGrid";
import { TornadoPanel } from "./analysis/TornadoPanel";
import { FinancingStudio } from "./financing/FinancingStudio";
import { workspaceHeading } from "./adapters";
import { fetchInputs, fetchStatements, fetchWorkspace } from "./api";
import { RecoveryPanel } from "./RecoveryPanel";
import { toStatementSnapshot, toStatementStatus } from "./adapters";
import { FinancialResults } from "./FinancialResults";
import { type WorkspaceSection } from "./WorkspaceNav";
import { WorkspaceSidebar } from "./WorkspaceSidebar";
import { FinancialOverview } from "./FinancialOverview";
import { DebtMetricsWorkspace } from "./debtmetrics/DebtMetricsWorkspace";
import { ReportPrecisionControl } from "./ReportPrecision";
import { financialInputOrder } from "./inputLayout";
import { workspaceRoute, canonicalHash, isCostWorkbench, INPUT_DESTINATIONS, type CostView, type InputDestination, type WorkspaceDestination } from "./workspaceNavigation";
import { WorkspaceExtensionBoundary, type WorkspaceExtensionContext, type ConfirmedRun, type WorkspaceExtensions } from "./workspaceExtensions";
import "../styles/wsv2-core.css";
import { CanonicalInputGrid, type GridSaveOutcome } from "./CanonicalInputGrid";
import { DiagnosticsView, RunsView, TrustView } from "./ux040506Views";
import { CapexProfileDraftProvider, useCapexProfileDraft } from "./capex/ProfileDraftProvider";
import { CostWorkbench } from "./CostWorkbench";
import { InputsCostCards } from "./InputsCostCards";
import { FinancialInsights } from "./insights";
import { RunInsights } from "./frame/LenderReview";
import { InputsJumpNav, SaveScopeGuide, type InputsJump } from "./InputsGuide";
import { InputsOverview, InputsRail, type FocusedField } from "./InputsOverview";
import { ImportWorkspace } from "./importer/ImportWorkspace";
import { ConstructionTiming } from "./timing/ConstructionTiming";
import { FriendlyError, resultStatus, RESULT_STATUS_HELP } from "./productLanguage";
import { RunIdentityLabel } from "./runIdentity";
import { VerticalScopeBanner } from "./VerticalScope";
import BessWorkspace from "./bess/BessWorkspace";
import { StorageStatementUseBanner } from "./bess/StorageStatementUse";
import { StatementIntegrityWarning } from "./StatementIntegrityWarning";
import "../styles/rc-react-mvp.css";
import "../styles/ux-pr1-workbench.css";
import { ModelExportView } from "./workflow/ModelExportView";
import { PpaContractsEditor } from "./workflow/PpaContractsEditor";
import { coverageProjectBasis } from "./workflow/contractCoverage";
import { RevenueCurvesEditor } from "./revenue/RevenueCurvesEditor";
import { ScenarioWorkspace } from "./workflow/ScenarioWorkspace";
import { SheetFieldsEditor } from "./workflow/SheetFieldsEditor";
import { InterestTaxEditor } from "./tax/InterestTaxEditor";
import { TaxRules } from "./tax/TaxRules";
import { WorkflowBar } from "./workflow/WorkflowBar";
import { DirtyProvider, useLeaveGuard, useDirtyTotal, useReportPending } from "./workflow/workflowShared";
import { isRecoveryPayload, type InputsPayload, type RecoveryPayload, type RevenueContractsPayload, type SheetFieldsPayload, type StatementsPayload, type WorkspacePayload } from "./types";
import { fetchRevenueContracts } from "./api";
import { changeLifecycle } from "./library/api";
import { cancelTimingFocus } from "./timing/timingFocus";
import type { LifecycleCapability } from "./library/types";
import { useFramed } from "./frame/layout";
import { OverviewToFix } from "./frame/OverviewToFix";
import { pageLabel, pageOf, pageOfField, pageOfGridSection, pagesFor, type PageId } from "./frame/pages";
import { FrameHeader } from "./frame/WorkspaceFrame";
import { StagedTiming } from "./frame/StagedTiming";
import "../styles/workspace-frame.css";

type Section = WorkspaceSection;

/** A short link (#capex, #opex/years ...) is rewritten to its canonical hash once, so Back/Forward and refresh keep working. */
function normalizeAliasHash() {
  const raw = window.location.hash.replace(/^#/, "");
  const canonical = canonicalHash(raw);
  if (raw && canonical !== raw) window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#${canonical}`);
}

function sectionFromHash(): Section {
  normalizeAliasHash();
  return workspaceRoute(window.location.hash).section;
}

/** Chip text for the shell: whether the saved results match the project as it is saved now. */
// UX-FINAL-01: the chrome chip names the DATA ORIGIN only. Run freshness (UP TO DATE / OUTDATED / NOT RUN) is shown once, in the project bar.
const ORIGIN_CHIP = "SAVED PROJECT DATA";

function FreshnessBadge({ state }: { state: string }) {
  const cls = state === "CURRENT" ? "rx-badge rx-badge-ok"
    : state === "STALE" ? "rx-badge rx-badge-stale" : "rx-badge";
  return <span className={cls} data-freshness={state}>{resultStatus(state)}</span>;
}

function StatusRow({ workspace }: { workspace: WorkspacePayload }) {
  const identity = workspace.identity;
  return (
    <div className="rx-card" aria-labelledby="rx-status-heading" data-workspace-status="true">
      <h2 id="rx-status-heading">Project status</h2>
      <div className="rx-badges" data-working-copy-hash={workspace.workbook.composite_hash}>
        <FreshnessBadge state={workspace.freshness.state} />
      </div>
      <p className="rx-note" data-status-help="true">{RESULT_STATUS_HELP[workspace.freshness.state] ?? ""}</p>
      <p className="rx-run-identity" data-run-state={workspace.freshness.state}>
        {identity
          ? <>Last Run: <RunIdentityLabel snapshotId={identity.snapshot_id} />{" · "}scenario {identity.scenario_proven ? identity.scenario : "not available"}</>
          : <>No Run yet. Use <RunWord /> above to calculate results; saving never runs the model.</>}
      </p>
      <p className="rx-note">Active scenario: {workspace.workbook.scenario_name || "Base Case"}</p>
      <VerticalScopeBanner vertical={workspace.vertical} />
      <details className="rx-advanced" data-advanced-details="true">
        <summary>Advanced details · audit trail</summary>
        <dl className="rcm-facts">
          <div><dt>Model checks</dt><dd data-integrity={workspace.integrity?.status ?? "UNAVAILABLE"}>{workspace.integrity?.status === "PASS" ? "Passed" : workspace.integrity?.status ?? "Not available"}</dd></div>
          <div><dt>Calculation engine</dt><dd data-engine-currency={workspace.engine.currency ?? "ENGINE_IDENTITY_UNKNOWN"}>{workspace.engine.currency === "CURRENT_ENGINE" ? "Current version"
            : workspace.engine.currency === "ENGINE_SUPERSEDED" ? "Superseded version" : "Version not recorded"}</dd></div>
          <div><dt>Saved inputs version</dt><dd className="fm-mono" style={{ overflowWrap: "anywhere" }}>{workspace.workbook.composite_hash}</dd></div>
          {identity && <div><dt>Last Run record</dt><dd className="fm-mono" style={{ overflowWrap: "anywhere" }}>{identity.snapshot_id}</dd></div>}
        </dl>
      </details>
    </div>
  );
}

function StatementIdentityConflict({ workspace, statements }: { workspace: WorkspacePayload; statements: StatementsPayload }) {
  return (
    <section className="rx-card" role="alert" data-statement-identity="conflict">
      <h2>Run views could not be matched</h2>
      <p>
        The statements for <strong>{statements.project.name}</strong> and the workspace for{" "}
        <strong>{workspace.project.name}</strong> describe different projects, Runs or input states.
        Figures are withheld. Reload to reconcile; if this persists, open the project again from My Projects.
      </p>
    </section>
  );
}

interface WorkspaceViewProps {
  project: string;
  onNavigateToLibrary: () => void;
  extensions?: WorkspaceExtensions;
}

/** The unsaved-change registry wraps the whole workspace so navigation, Reload and
 *  Run all consult the same state the editors report into. */
const GRID_DELEGATED_FIELDS: ReadonlySet<string> = new Set(["project_setup.technical.construction_months", "project_setup.technical.cod_date"]);

/** Controls that the market price and certificate editor already holds. */
const CURVE_EDITOR_FIELDS: ReadonlySet<string> = new Set(["revenue.balancing.co2_price_eur_mwh", "revenue.balancing.co2_enabled"]);
const notInCurveEditor = (fieldId: string) => !CURVE_EDITOR_FIELDS.has(fieldId);
/** One filter per page and technology, so an editor does not rebuild on every render. */
const pageFilters = new Map<string, (fieldId: string) => boolean>();
function pageFilter(page: PageId, technology: string) {
  const key = `${page}|${technology}`;
  const found = pageFilters.get(key) ?? ((fieldId: string) => pageOfField(fieldId, technology) === page);
  pageFilters.set(key, found);
  return found;
}

export function WorkspaceView(props: WorkspaceViewProps) {
  return <DirtyProvider><CapexProfileDraftProvider project={props.project}><WorkspaceViewInner {...props} /></CapexProfileDraftProvider></DirtyProvider>;
}

function WorkspaceViewInner({ project, onNavigateToLibrary, extensions }: WorkspaceViewProps) {
  const profileSync = useCapexProfileDraft(false).syncWorkspace;
  const confirmIfDirty = useLeaveGuard();
  const framed = useFramed();
  const { total: dirtyTotal } = useDirtyTotal();
  const dirtyTotalRef = useRef(dirtyTotal);
  dirtyTotalRef.current = dirtyTotal;
  const [section, setSection] = useState<Section>(sectionFromHash);
  const [destination, setDestination] = useState<WorkspaceDestination>(() => workspaceRoute(window.location.hash).destination);
  const destinationRef = useRef(destination);
  destinationRef.current = destination;
  const readEpoch = useRef(0);
  const [runRefresh, setRunRefresh] = useState<"idle" | "reading" | "blocked">("idle");
  const sectionRef = useRef<Section>(section);
  sectionRef.current = section;
  const allowNextHash = useRef(false);
  // Bumped when the ACTIVE scenario changes: every scope-bound editor remounts so a
  // draft can never be applied to a different scenario's CAS identity.
  const [scopeEpoch, setScopeEpoch] = useState(0);
  const [workspace, setWorkspace] = useState<WorkspacePayload | null>(null);
  const [error, setError] = useState<{ code: string; message?: string } | null>(null);
  const [statements, setStatements] = useState<StatementsPayload | null>(null);
  const [inputs, setInputs] = useState<InputsPayload | null>(null);
  const [inputQuery, setInputQuery] = useState("");
  const [railOpen, setRailOpen] = useState(false);
  const [focusInfo, setFocusInfo] = useState<FocusedField | null>(null);
  const displayedInputs = useMemo(() => inputs ? financialInputOrder(inputs) : null, [inputs]);
  const [recovery, setRecovery] = useState<RecoveryPayload | null>(null);
  const [revenuePayload, setRevenuePayload] = useState<RevenueContractsPayload | null>(null);
  const [projectFields, setProjectFields] = useState<SheetFieldsPayload | null>(null);
  // The data version the revenue projection (and so its CAS identity) was read at, and the newest request ticket: a PPA Save may use the
  // projection only when it is current, and an older answer can never replace a newer one.
  const [revenueVersion, setRevenueVersion] = useState(0);
  const revenueTicket = useRef(0);
  const [busy, setBusy] = useState(false);
  useReportPending("grid-save", busy);
  // Bumped after ANY committed change so every editor re-reads its CAS tokens;
  // unsaved drafts in other editors are reconciled, never silently rebased.
  const [dataVersion, setDataVersion] = useState(0);
  // The last cost workbench stays mounted (hidden) while another Inputs view is shown, so its staged edits keep being reported as unsaved work.
  const [lastBench, setLastBench] = useState<{ sheet: "capex" | "opex"; view: CostView } | null>(null);
  const [visitedInterestTax, setVisitedInterestTax] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [bessActive, setBessActive] = useState(false);
  const [timingOpen, setTimingOpen] = useState(true);
  /** New workspace: input pages stay open (hidden) once visited. */
  const seenRef = useRef({ inputs: false, financing: false, scenarios: false });
  const [held, setHeld] = useState(false);
  const [searched, setSearched] = useState(false);
  // FINCO53E-A: a pending "focus the construction start" intent never survives a project or workspace-route change.
  useEffect(() => () => cancelTimingFocus(), [project, section]);

  // Reads of the workspace identity in flight: while any is running the identity the editors hold is the older one.
  const [identityReads, setIdentityReads] = useState(0);
  const [readFailed, setReadFailed] = useState(false);
  const opened = useRef(false);
  opened.current = workspace?.project.code === project;
  const loadWorkspace = useCallback(async () => {
    setError(null);
    const epoch = readEpoch.current;
    setIdentityReads((n) => n + 1);
    try {
      const result = await fetchWorkspace(project);
      if (epoch !== readEpoch.current) return;
      if ("ok" in result && result.ok === true) { setWorkspace(result); setReadFailed(false); }
      // New workspace: a read that fails for a moment closes nothing; unsaved values stay and the page offers to read again.
      else if (framed && opened.current && /^(SERVER_UNREACHABLE|HTTP_(429|5\d\d))$/.test((result as { code: string }).code)) setReadFailed(true);
      else setError(result as { code: string; message?: string });
    } finally {
      setIdentityReads((n) => Math.max(0, n - 1));
    }
  }, [project, framed]);

  const loadStatements = useCallback(async () => {
    const epoch = readEpoch.current;
    const result = await fetchStatements(project);
    if (epoch !== readEpoch.current) return;
    if ("ok" in result && result.ok === true) setStatements(result);
  }, [project]);

  const loadInputs = useCallback(async () => {
    const result = await fetchInputs(project);
    if ("ok" in result && result.ok === true) { setRecovery(null); setInputs(result); }
    else if (isRecoveryPayload(result)) setRecovery(result);
  }, [project]);

  useEffect(() => {
    void loadWorkspace();
  }, [loadWorkspace]);

  const dataVersionRef = useRef(0);
  dataVersionRef.current = dataVersion;      // mirrors the rendered version: every bump path (afterMutation and the direct ones) is covered
  const loadRevenue = useCallback(async () => {
    const version = dataVersionRef.current;
    const ticket = ++revenueTicket.current;
    const result = await fetchRevenueContracts(project);
    if (ticket !== revenueTicket.current) return;
    if (result.ok === true) { setRevenuePayload(result); setRevenueVersion(version); }
    else setRevenuePayload(null);      // a failed refresh must not leave an outdated identity usable: drop it; the missing-projection effect retries once
  }, [project]);

  const mutated = useRef<() => void>(() => undefined);
  const afterMutation = useCallback(() => {
    if (afterJointSave(() => mutated.current())) return;
    ++readEpoch.current;
    setRunRefresh((state) => state === "reading" ? "blocked" : state);
    setStatements(null);
    setDataVersion((v) => v + 1);
    void loadWorkspace();
  }, [loadWorkspace]);
  mutated.current = afterMutation;

  useEffect(() => {
    if (workspace?.project.code === project) profileSync({ project, scenario: workspace.workbook.scenario_id ?? "",
      hash: workspace.workbook.composite_hash, version: dataVersion, onSaved: afterMutation });
  }, [project, workspace, dataVersion, profileSync, afterMutation]);

  useEffect(() => {
    if (dataVersion === 0) return;
    void loadInputs();
    void loadRevenue();
  }, [dataVersion, loadInputs, loadRevenue]);

  // A scenario switch changes the scope of every projection: drop them all.
  const onScenarioChanged = useCallback(() => {
    setScopeEpoch((n) => n + 1);
    setInputs(null);
    setRecovery(null);
    setStatements(null);
    setRevenuePayload(null);
    setProjectFields(null);
    afterMutation();
  }, [afterMutation]);

  useEffect(() => {
    if (runRefresh !== "idle") return;
    if ((section === "statements" || section === "overview") && !statements) void loadStatements();
    if ((section === "results" || section === "analysis") && !statements) void loadStatements();
    if ((section === "inputs" || (framed && section === "overview")) && !inputs && !recovery) void loadInputs();
    if (section === "inputs" && !revenuePayload) void loadRevenue();
  }, [section, statements, inputs, recovery, revenuePayload, loadStatements, loadInputs, loadRevenue, runRefresh, framed]);

  function sharesCapexDraft(next: WorkspaceDestination) {
    const current = workspaceRoute(destinationRef.current), target = workspaceRoute(next);
    return isCostWorkbench(current) && isCostWorkbench(target) && current.input === "capex" && target.input === "capex"
      && ["lines", "monthly"].includes(current.view) && ["lines", "monthly"].includes(target.view);
  }

  // New workspace: the pages of the inputs stay open while another page is shown, so moving between pages keeps every change. Only what a
  // move really closes is asked about: the forms of Scenarios below its table, and the cost forms that belong to one cost table.
  const benchRef = useRef<{ sheet: "capex" | "opex"; view: CostView } | null>(null);
  const keptOpen = (next: WorkspaceDestination) => {
    const from = workspaceRoute(destinationRef.current), to = workspaceRoute(next), bench = benchRef.current;
    const closesBench = isCostWorkbench(to) && bench !== null && (bench.sheet !== to.input || bench.view !== to.view);
    return (key: string) => !((from.section === "scenarios" && to.section !== "scenarios" && key.startsWith("scenario-") && key !== "scenario-grid")
      || (from.section === "analysis" && to.section !== "analysis" && key.startsWith("whatif-"))
      || (closesBench && (key.startsWith("cost-add-") || key.startsWith("cost-contingency-"))));
  };
  const keptOpenRef = useRef(keptOpen);
  keptOpenRef.current = keptOpen;

  // Hash changes (typed URL, Back/Forward) are guarded like tab clicks: the URL has
  // already moved, so "stay" restores the hash of the section that is still shown.
  useEffect(() => {
    const onHash = () => {
      normalizeAliasHash();
      const route = workspaceRoute(window.location.hash);
      const raw = window.location.hash.replace(/^#/, "");
      // Native anchors (including Skip to main content) are not section routes.
      if (raw && route.destination !== raw) return;
      const adopt = () => { setSection(route.section); setDestination(route.destination); };
      if (allowNextHash.current) { allowNextHash.current = false; adopt(); return; }
      if (route.destination === destinationRef.current) return;
      if (framed) {
        confirmIfDirty(adopt, { ignore: keptOpenRef.current(route.destination),
          onStay: () => window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#${destinationRef.current}`) });
        return;
      }
      // Moving between groups leaves the same editors mounted, so their drafts survive.
      if (route.section === sectionRef.current) {
        // Leaving the Monthly view unmounts its editor, so an unsaved spending-profile draft is asked about first (Back / typed URL included).
        if (workspaceRoute(destinationRef.current).view === "monthly" && route.view !== "monthly" && !sharesCapexDraft(route.destination)) {
          confirmIfDirty(adopt, {
            ignore: (key) => key !== "capex-profile",
            onStay: () => window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#${destinationRef.current}`),
          });
        } else {
          const current = workspaceRoute(destinationRef.current);
          if (isCostWorkbench(current) && isCostWorkbench(route) && (current.input !== route.input || current.view !== route.view)) {
            confirmIfDirty(adopt, {
              ignore: (key) => (sharesCapexDraft(route.destination) && key === "capex-profile") || (!key.startsWith("cost-") && key !== "opex-base" && key !== "capex-profile"),
              onStay: () => window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#${destinationRef.current}`),
            });
          } else adopt();
        }
        return;
      }
      confirmIfDirty(adopt, {
        ignore: (key) => key === "run",
        onStay: () => window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#${destinationRef.current}`),
      });
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [confirmIfDirty, framed]);

  function navigateTo(next: WorkspaceDestination, financingView?: "terms" | "equity-shl" | "covenants") {
    if (next === destinationRef.current) return;
    const target = workspaceRoute(next);
    const adopt = () => {
      if (next === "financing" && financingView) {
        const url = new URL(window.location.href);
        url.searchParams.set("financing", financingView);
        window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
      }
      if (window.location.hash !== `#${next}`) allowNextHash.current = true;
      window.location.hash = next;
      setDestination(next);
      setSection(target.section);
    };
    if (framed) confirmIfDirty(adopt, { ignore: keptOpen(next) });
    else if (target.section === sectionRef.current) adopt();
    else confirmIfDirty(adopt, { ignore: (key) => key === "run" });
  }
  // A primary sheet/view change can unmount a cost editor or add-line form.
  // Consult the same existing cost-scope guard used by the workbench's own tabs.
  function navigateFromSidebar(next: WorkspaceDestination) {
    const current = workspaceRoute(destinationRef.current);
    const target = workspaceRoute(next);
    if (current.section === "inputs" && target.section === "inputs" &&
      ((isCostWorkbench(current) && isCostWorkbench(target) && (current.input !== target.input || current.view !== target.view)) ||
        (current.view === "monthly" && target.view !== "monthly"))) {
      confirmIfDirty(() => navigateTo(next), {
        ignore: sharesCapexDraft(next)
          ? (key) => key === "capex-profile" || (!key.startsWith("cost-") && key !== "opex-base")
          : current.view === "monthly"
          ? (key) => key !== "capex-profile"
          : (key) => !key.startsWith("cost-") && key !== "opex-base" && key !== "capex-profile",
      });
    } else navigateTo(next);
  }
  function navigate(sectionId: Section) { navigateTo(sectionId); }

  const page = framed ? destination : section;
  useEffect(() => { window.scrollTo({ top: 0 }); }, [page]);

  useEffect(() => {
    const route = workspaceRoute(destination);
    if (route.input === "tax") setVisitedInterestTax(true);
    if (isCostWorkbench(route)) benchRef.current = { sheet: route.input, view: route.view };
    if (isCostWorkbench(route)) setLastBench((prev) => (prev && prev.sheet === route.input && prev.view === route.view ? prev : { sheet: route.input, view: route.view }));
  }, [destination]);

  // FINCO53E-A: an #inputs/<group> navigation moves focus to its group ONCE.  A later refresh of the Inputs projection (after any
  // Save) re-renders with the same destination and must never pull focus out of the field the user is typing in.
  // The group is only rendered once the Inputs read lands, so the move can happen well after the navigation: if the user has
  // meanwhile moved into an editable control (anything but what was focused when they navigated), the jump never takes it away.
  const routeFocusApplied = useRef<string | null>(null);
  const routeFocusOrigin = useRef<Element | null>(null);
  useEffect(() => { routeFocusApplied.current = null; routeFocusOrigin.current = document.activeElement; }, [destination, section]);
  useEffect(() => {
    const route = workspaceRoute(destination);
    if (framed || !route.input || section !== "inputs" || !inputs) return;     // a page of the new workspace starts at its own title
    if (routeFocusApplied.current === destination) return;
    const active = document.activeElement;
    if (active instanceof HTMLElement && active !== routeFocusOrigin.current && active.isConnected
        && active.matches("input, select, textarea, [contenteditable='true']")) {
      routeFocusApplied.current = destination;
      return;
    }
    const target = isCostWorkbench(route)
      ? document.getElementById("wf-inputs-costs")
      : route.input === "tax"
        ? document.querySelector<HTMLElement>('[data-grid-section="tax-assumptions"]') ?? document.getElementById(INPUT_DESTINATIONS.tax.target)
      : route.input === "technical"
        ? document.querySelector<HTMLElement>('[data-grid-section="project_setup-technical"]') ?? document.getElementById(INPUT_DESTINATIONS[route.input].target)
        : document.getElementById(INPUT_DESTINATIONS[route.input].target);
    if (target) {
      routeFocusApplied.current = destination;
      if (target instanceof HTMLDetailsElement) target.open = true;
      target.tabIndex = -1;
      target.scrollIntoView({ block: "start" });
      target.focus({ preventScroll: true });
    }
  }, [destination, section, inputs, framed]);

  // Any other in-app link that leaves this page (Project Library breadcrumb, legacy
  // workbook, ...) asks first when edits are unsaved.  Modified clicks open a new
  // tab/window and downloads stay on the page, so they are not intercepted.
  const guardLinkClick = (event: React.MouseEvent) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const anchor = (event.target as HTMLElement).closest("a");
    if (!anchor) return;
    const href = anchor.getAttribute("href") || "";
    if (!href || href.startsWith("#") || anchor.hasAttribute("download") || (anchor.target && anchor.target !== "_self")) return;
    // The read layer handles these same-scope transitions in React. Its own
    // callback selects only the existing Financing views; no writer is left.
    if (anchor.getAttribute("data-financing-read-link") === "true" && anchor.closest('[data-financing-read-layer="true"]')) return;
    if (anchor.hasAttribute("data-debt-run-link")) return;      // its own click makes it a hash link of this page before it is followed
    if (anchor.hasAttribute("data-nav-my-projects") || anchor.hasAttribute("data-nav-new-project-workspace")) return;
    event.preventDefault();
    event.stopPropagation();
    confirmIfDirty(() => window.location.assign(anchor.href));
  };

  // Jumps to a real Inputs group are history entries (#inputs/capex ...), so Back/Forward and deep links work and the mounted editors keep
  // their staged text. Only anchors without a route (Studios) still scroll in place.
  const JUMP_DESTINATION: Record<string, InputDestination> = { "wf-inputs-setup": "project", "wf-inputs-grid": "technical", "wf-inputs-revenue": "revenue" };
  const jumpWithinInputs = (jump: InputsJump) => {
    if (jump.kind === "section" && jump.section) { navigate(jump.section as Section); return; }
    const dest: InputDestination | null = jump.kind === "cost-sheet" && jump.sheet ? jump.sheet : JUMP_DESTINATION[jump.id] ?? null;
    if (dest && sectionRef.current === "inputs") {
      const next = `inputs/${dest}` as WorkspaceDestination;
      if (next !== destinationRef.current) navigateTo(next);   // history entry first; the scroll/focus below stays synchronous as before
    }
    if (jump.id === "wf-inputs-import") { setImportOpen(true); if (workspaceRoute(destinationRef.current).input !== null) navigateTo("inputs"); }
    const target = document.getElementById(jump.id);
    target?.scrollIntoView({ block: "start" });
    target?.focus({ preventScroll: true });
  };

  const refreshAll = useCallback(() => {
    window.location.reload();
  }, []);

  const reconcileRun = useCallback(async (run: ConfirmedRun) => {
    const epoch = ++readEpoch.current;
    setRunRefresh("reading");
    setStatements(null);
    // No writes, engine calls or scope remounts here. Both projections must name
    // the exact Run the existing D-029 API already verified in persisted history.
    try {
      const [nextWorkspace, nextStatements] = await Promise.all([fetchWorkspace(project), fetchStatements(project)]);
      const fence = await fetchWorkspace(project);
      if (epoch !== readEpoch.current) return;
      if (!("ok" in nextWorkspace && nextWorkspace.ok === true && "ok" in nextStatements && nextStatements.ok === true && "ok" in fence && fence.ok === true)
        || nextWorkspace.project.code !== project || nextStatements.project.code !== project
        || fence.project.code !== project || fence.identity?.snapshot_id !== run.snapshotId
        || fence.workbook.composite_hash !== nextWorkspace.workbook.composite_hash
        || fence.workbook.version !== nextWorkspace.workbook.version
        || fence.workbook.scenario_id !== nextWorkspace.workbook.scenario_id
        || fence.freshness.state !== nextWorkspace.freshness.state
        || nextStatements.state !== nextWorkspace.freshness.state
        || nextStatements.freshness.state !== nextWorkspace.freshness.state
        || nextWorkspace.identity?.snapshot_id !== run.snapshotId || nextStatements.status.runId !== run.snapshotId) {
        setRunRefresh("blocked");
        return;
      }
      setWorkspace(nextWorkspace);
      setStatements(nextStatements);
      setDataVersion((version) => version + 1);
      setRunRefresh("idle");
      // A resume may happen with drafts, or from inside Financing where Run refreshes in place.
      if (dirtyTotalRef.current === 0 && sectionRef.current !== "financing") {
        setSection("results"); setDestination("results");
        window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#results`);
      }
    } catch { if (epoch === readEpoch.current) setRunRefresh("blocked"); }
  }, [project]);

  // Reads the canonical Inputs projection again WITHOUT a page reload, so a staged draft survives reconciliation
  // of a lost Save response or a CAS conflict.  Every editor re-reads its CAS token through the data version.
  const reconcileInputs = useCallback(async (): Promise<InputsPayload | null> => {
    const result = await fetchInputs(project);
    if (!("ok" in result && result.ok === true)) return null;
    setRecovery(null);
    setInputs(result);
    setDataVersion((v) => v + 1);
    void loadWorkspace();
    return result;
  }, [project, loadWorkspace]);

  const saveCells = useCallback(async (cells: Array<{ field_id: string; value: string }>): Promise<GridSaveOutcome> => {
    if (!inputs) return { kind: "rejected", message: "The grid is not loaded." };
    if (!inputs.save.csrf_token) return { kind: "rejected", message: "This project is read-only." };
    setBusy(true);
    try {
      let response: Response;
      try {
        response = await fetch(inputs.save.url, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({
            project,
            csrf_token: inputs.save.csrf_token,
            cells,
            workbook_version: inputs.save.workbook_version,
            content_hash: inputs.save.content_hash,
            scenario_id: inputs.save.scenario_id,
          }),
        });
      } catch {
        return {
          kind: "unknown",
          message: "The Save result is UNKNOWN: the connection failed before a definitive response. The server may have committed this Save. Reload to reconcile before saving again.",
        };
      }
      let body: unknown = null;
      try {
        body = await response.json();
      } catch {
        body = null;
      }
      const b = (body ?? {}) as Record<string, unknown>;
      if (response.status === 409) {
        return { kind: "stale", message: (b.message as string) || "The model changed since this page loaded. Reload to continue." };
      }
      if (response.status === 401) {
        return { kind: "rejected", message: "Your session is not authorized. Sign in again; nothing was saved." };
      }
      if (response.ok && b.ok === true
        && Array.isArray(b.saved) && typeof b.content_hash === "string" && b.content_hash.length > 0
        && typeof b.workbook_version === "string"
        && (b.run_state === "NOT_RUN" || b.run_state === "CURRENT" || b.run_state === "STALE")
        && b.model_executed === false) {
        // Canonical Save: adopt the NEW authoritative composite hash and refresh
        // the inputs projection (fresh values + a fresh CSRF token for the next save).
        setInputs((prev) => prev ? {
          ...prev,
          save: { ...prev.save, content_hash: b.content_hash as string, csrf_token: "" },
        } : prev);
        afterMutation();
        const warnings = Array.isArray(b.warnings)
          ? (b.warnings as Array<{ code: string; message: string }>)
          : undefined;
        return { kind: "saved", contentHash: b.content_hash as string, runState: b.run_state as string, warnings };
      }
      if (response.ok) {
        return {
          kind: "unknown",
          message: "We could not confirm the Save: the response was not readable. The server may have committed this Save. Reload to reconcile before saving again.",
        };
      }
      if (b.cells && Array.isArray(b.cells)) {
        const failed = (b.cells as Array<{ message?: string }>).find((c) => c.message);
        return { kind: "rejected", message: failed?.message || (b.message as string) || "The server rejected the Save." };
      }
      return { kind: "rejected", message: (b.message as string) || `The server rejected the Save (HTTP ${response.status}).` };
    } finally {
      setBusy(false);
    }
  }, [inputs, project, afterMutation]);

  if (error) {
    const lifecycle = (error as { lifecycle?: LifecycleCapability }).lifecycle;
    return (
      <main className="rx-page" role="main">
        <section className="rx-card" data-workspace-state={error.code}>
          <h2>{error.code === "PROJECT_ARCHIVED" ? "Project archived" : "This project is unavailable"}</h2>
          <FriendlyError code={error.code} message={error.message} />
          {error.code === "PROJECT_ARCHIVED" && lifecycle?.can_restore && <p><button type="button" className="rx-button"
            onClick={async (event) => {
              const button = event.currentTarget;
              button.disabled = true;
              try {
                const result = await changeLifecycle(project, lifecycle);
                if (result.confirmed) await loadWorkspace();
                else setError({ ...error, message: result.message });
              } finally { button.disabled = false; }
            }}>Restore project</button></p>}
          {error.code === "PROJECT_ARCHIVED" && !lifecycle?.can_restore && <p>This archived record cannot be restored because its completed user archive could not be proven.</p>}
          {error.code === "PROJECT_ARCHIVED" && <RunsView project={project} />}
          <p>
            <button type="button" className="rx-button rx-button-secondary" onClick={onNavigateToLibrary}>Back to My Projects</button>
          </p>
        </section>
      </main>
    );
  }

  if (!workspace) {
    return <main className="rx-page" role="main"><p className="rx-boot-loading" role="status">Loading the FINCO Model React workspace…</p></main>;
  }

  // Statements carry their own project block; if it names a different project than the authorized
  // workspace, nothing from it is shown (no cross-project data under the wrong identity).
  // A project block without a code makes no identity claim (as before); a code that differs, or a Run/state that differs from the
  // workspace's own Run, withholds every figure.
  const statementsConflict = Boolean(statements && ((statements.project.code && statements.project.code !== workspace.project.code)
    || (statements.snapshot && (statements.status.runId !== workspace.identity?.snapshot_id
      || statements.state !== workspace.freshness.state))));

  const extensionContext: WorkspaceExtensionContext = {
    projectId: project, workbookVersion: workspace.workbook.version, contentHash: workspace.workbook.composite_hash,
    activeScenario: workspace.workbook.scenario_id, activeScenarioName: workspace.workbook.scenario_name,
    lastRunSnapshotId: workspace.identity?.snapshot_id ?? null,
    pendingChanges: extensions?.pendingChanges ?? [], validation: extensions?.validation ?? [],
    draftState: extensions?.draftState ?? "clean", onCommitted: afterMutation, onRefetch: framed ? async () => { setDataVersion((v) => v + 1); await loadWorkspace(); } : loadWorkspace, refreshing: identityReads > 0,
  };

  const alerts = <>
        {readFailed && <div role="alert" className="wsf-alert" data-read-failed="true">The saved project could not be read. Your unsaved changes are kept here.{" "}
          <button type="button" className="fm-btn" onClick={() => { setDataVersion((v) => v + 1); void loadWorkspace(); }}>Read again</button></div>}
        {runRefresh !== "idle" && <div role={runRefresh === "blocked" ? "alert" : "status"} className="rx-card" data-run-refresh={runRefresh}>
          {runRefresh === "reading" ? "Reading the confirmed Run…" : "The Run was committed, but its current views could not be matched. Reload to reconcile before relying on the results. No extra Run was started."}
        </div>}
        {workspace.bank_case_readiness && workspace.bank_case_readiness.status === "BANK_CASE_SHORTFALL_BLOCKED" && (
          <div role="alert" className="rx-card wf-error" data-workspace-bank-readiness={workspace.bank_case_readiness.status}>
            <strong>Bank-case Run readiness: BLOCKED ({workspace.bank_case_readiness.error_code})</strong>
            <p>{workspace.bank_case_readiness.message}</p>
            {workspace.bank_case_readiness.remediation && <p>{workspace.bank_case_readiness.remediation}</p>}
          </div>
        )}
  </>;

  // The parts of the workspace. Both layouts show the same parts; only their place differs.
  const overviewBlock = () => <>
        {section === "overview" && <>
          {runRefresh === "idle" && (statements ? statementsConflict
            ? <StatementIdentityConflict workspace={workspace} statements={statements} />
            : <FinancialOverview project={project} payload={statements} />
            : <p role="status">Loading saved Run overview…</p>)}
          <StatusRow workspace={workspace} />
        </>}
  </>;
  const inputsBlock = () => (
          recovery
            ? <RecoveryPanel project={project} payload={recovery} onRepaired={refreshAll} />
            : inputs && displayedInputs
            ? (() => {
              const route = workspaceRoute(destination);
              const onBench = isCostWorkbench(route);
              const bench = isCostWorkbench(route) ? { sheet: route.input, view: route.view } : lastBench;
              const protectedReference = Boolean(workspace.project.protected_reference);
              // CAPEX / OPEX are edited ONLY in their workbenches (one editable authority per cost): the derived CAPEX / OPEX sections of the
              // assumptions grid are not rendered (the registry fields and every calculation are unchanged).
              // Only Solar and Wind have the cost-line ledger (and its group base rows). Any other technology keeps its CAPEX / OPEX amounts in the
              // Assumptions grid, which stays their one editor, so no base amount ever loses its editor.
              const isStorageProject = (workspace.project.project_type ?? "").trim().toLowerCase() === "storage";
              const ledgerTechnology = ["solar", "wind"].includes((workspace.project.project_type ?? "").trim().toLowerCase());
              const costFiltered: InputsPayload = ledgerTechnology ? { ...displayedInputs, grid: { ...displayedInputs.grid,
                sections: displayedInputs.grid.sections.filter((sec) => sec.section_id !== "capex" && sec.section_id !== "opex") } } : displayedInputs;
              // FINCO61: the typed Project / Revenue sheet editors own identity, capacity, dates, choices and the delegated timing rows; the assumption grid keeps
              // only the scalar fields it edits, so no assumption is shown twice. Read-only grid rows of those sections are the sheet editors' rows.
              const gridPayload: InputsPayload = { ...costFiltered, grid: { ...costFiltered.grid, sections: costFiltered.grid.sections.map((sec) => {
                if (!/^(project_setup|revenue)-/.test(sec.section_id)) return sec;
                const categories = sec.categories
                  .map((cat) => ({ ...cat, rows: cat.rows.filter((row) => row.editable && !GRID_DELEGATED_FIELDS.has(row.field_id)) }))
                  .filter((cat) => cat.rows.length > 0);
                return { ...sec, categories };
              }).filter((sec) => sec.categories.length > 0) } };
              // One editable authority per assumption: scalar fields the canonical grid below already edits are not repeated in the typed sheet editors.
              const coveredByGrid = new Map<string, boolean>(gridPayload.grid.sections.flatMap((sec) => sec.categories.flatMap((cat) => cat.rows))
                .map((row) => [row.field_id || row.code, row.editable] as [string, boolean]));
              const coverageBasis = revenuePayload && revenueVersion === dataVersion &&
                workspace.workbook.composite_hash === revenuePayload.save.content_hash
                ? coverageProjectBasis(projectFields, project, revenuePayload.save.content_hash, revenuePayload.save.workbook_version) : null;
              if (framed) {
                const technology = workspace.project.project_type;
                const page = pageOf(destination, technology);
                const on = (...pages: PageId[]) => pages.includes(page);
                const pagePayload: InputsPayload = { ...gridPayload, grid: { ...gridPayload.grid, sections: gridPayload.grid.sections.map((sec) => ({ ...sec,
                  categories: sec.categories.map((cat) => ({ ...cat, rows: cat.rows.filter((row) => !(ledgerTechnology && (CURVE_EDITOR_FIELDS.has(row.field_id) || PRODUCTION_FIELDS.has(row.field_id)))
                    && (row.field_id ? pageOfField(row.field_id, technology) : pageOfGridSection(sec.section_id, technology)) === page) })).filter((cat) => cat.rows.length > 0) }))
                  .filter((sec) => sec.categories.length > 0) } };
                // The Tax page of these projects shows its two rates itself; everywhere else the table does.
                const taxRows = pagePayload.grid.sections.flatMap((sec) => sec.categories.flatMap((cat) => cat.rows)).filter((row) => row.field_id.startsWith("tax."));
                const grid = pagePayload.grid.sections.length > 0 && !(ledgerTechnology && page === "tax");
                return <div className="wsf-inputs" data-inputs-page={page}>
                  {bench && <div hidden={!onBench || (isStorageProject && bessActive)} data-cost-workbench-host={onBench ? "visible" : "hidden"}>
                    <CostWorkbench project={project} sheet={bench.sheet} view={bench.view} protectedReference={protectedReference}
                      reloadKey={dataVersion} query="" scenarioName={workspace.workbook.scenario_name || "Base Case"} onMutated={afterMutation} onNavigate={navigateTo} /></div>}
                  {ledgerTechnology && <div id="wf-inputs-revenue" hidden={!on("revenue")} data-search-page="revenue" tabIndex={-1}>
                    {revenuePayload && <PpaContractsEditor project={project} protectedReference={protectedReference} contracts={revenuePayload.contracts} save={revenuePayload.save}
                      coverageBasis={coverageBasis} refreshing={revenueVersion !== dataVersion} onSaved={afterMutation} />}
                    <RevenueCurvesEditor project={project} protectedReference={protectedReference} reloadKey={dataVersion} onSaved={afterMutation} />
                  </div>}
                  {ledgerTechnology && on("production") && <ProductionPage key={project} data={projectFields} disabled={busy} />}
                  <div id="wf-inputs-setup" hidden={!on("project", "production", "battery") || (ledgerTechnology && on("production"))} tabIndex={-1}>
                    <SheetFieldsEditor project={project} sheet="project_setup" title={pageLabel(page)} reloadKey={dataVersion} onSaved={afterMutation} coveredByGrid={coveredByGrid}
                      showField={pageFilter(on("project", "production", "battery") && !(ledgerTechnology && page === "production") ? page : "project", technology)} onProjection={setProjectFields} />
                    <div className="rx-card" id="wf-inputs-timing" data-timing-section="true" data-search-page="project" hidden={!on("project")}>
                      <StagedTiming project={project} protectedReference={protectedReference || !displayedInputs.save.csrf_token} reloadKey={dataVersion} fields={projectFields} onSaved={afterMutation} /></div>
                  </div>
                  {ledgerTechnology && <div hidden={!on("tax")} data-search-page="tax"><InterestTaxEditor key={project} project={project} scenarioId={workspace.workbook.scenario_id} reloadKey={dataVersion} onSaved={afterMutation} rateRows={taxRows} /></div>}
                  <div hidden={!on("tax")} data-search-page="tax"><TaxRules key={project} project={project} reloadKey={dataVersion} /></div>
                  {!(isStorageProject && bessActive) && <div data-revenue-assumptions="true" hidden={!on("revenue", "battery")}>
                    <SheetFieldsEditor project={project} sheet="revenue" title="Other revenue settings" reloadKey={dataVersion} onSaved={afterMutation} coveredByGrid={coveredByGrid}
                      showField={ledgerTechnology ? notInCurveEditor : undefined} /></div>}
                  <div id="wf-inputs-grid" hidden={!grid} tabIndex={-1}>
                    <CanonicalInputGrid payload={grid ? pagePayload : { ...pagePayload, grid: { ...pagePayload.grid, sections: [] } }} busy={busy} onSave={saveCells} onReconcile={reconcileInputs} onFocusRow={setFocusInfo} /></div>
                  {on("tax") && !grid && taxRows.length === 0 && <p role="status" data-tax-navigation-fallback="true">This project has no tax inputs here.</p>}
                  <details className="rx-card" id="wf-inputs-import" hidden={!on("project")} data-inputs-import="true" open={importOpen}
                    onToggle={(event) => setImportOpen((event.currentTarget as HTMLDetailsElement).open)}>
                    <summary>Import from Excel / CSV</summary>
                    {importOpen && <ImportWorkspace project={project} protectedReference={protectedReference} onSaved={afterMutation} />}
                  </details>
                </div>;
              }
              return <>
                {bench && (
                  <div hidden={!onBench} data-cost-workbench-host={onBench ? "visible" : "hidden"}>
                    <CostWorkbench project={project} sheet={bench.sheet} view={bench.view} protectedReference={protectedReference}
                      reloadKey={dataVersion} query={inputQuery} scenarioName={workspace.workbook.scenario_name || "Base Case"} onMutated={afterMutation}
                      onNavigate={(next) => confirmIfDirty(() => navigateTo(next), { ignore: (key) => (sharesCapexDraft(next) && key === "capex-profile") || (!key.startsWith("cost-") && key !== "opex-base" && key !== "capex-profile") })} />
                  </div>)}
                <div hidden={onBench} data-inputs-overview-host={onBench ? "hidden" : "visible"}>
                  <>
                    <div className="ci-layout" data-ci-layout={railOpen ? "rail" : "full"}>
                    <div className="ci-main">
                    <InputsOverview project={project} workspace={workspace} reloadKey={dataVersion} query={inputQuery} onQuery={setInputQuery} railOpen={railOpen} onRail={() => setRailOpen((v) => !v)}
                      tools={<details className="ux-input-tools"><summary>Input shortcuts and import</summary><InputsJumpNav onJump={jumpWithinInputs} /></details>} />
                    <div id="wf-inputs-setup" tabIndex={-1}>
                      <SheetFieldsEditor project={project} sheet="project_setup" title="Project & Timeline" reloadKey={dataVersion} onSaved={afterMutation} coveredByGrid={coveredByGrid}
                        onProjection={setProjectFields} />
                      <details className="rx-card" id="wf-inputs-timing" data-timing-section="true" open={timingOpen}
                               onToggle={(event) => {
                                 const open = (event.currentTarget as HTMLDetailsElement).open;
                                 if (!open) cancelTimingFocus(project);          // closing the section drops a pending jump focus
                                 setTimingOpen(open);
                               }}>
                        <summary>Plan construction timing</summary>
                        {timingOpen && <ConstructionTiming project={project} protectedReference={protectedReference || !displayedInputs.save.csrf_token} reloadKey={dataVersion} onSaveCells={saveCells} onSaved={afterMutation} />}
                      </details>
                    </div>
                    {isStorageProject && bessActive
                      // FINCO53E: Storage CAPEX/OPEX are owned by the Storage cost authority (total-only or itemized lines) shown in the Storage
                      // panel below; the generic line-item cards would show a non-authoritative figure ("Unavailable" / template OPEX lines).
                      ? <p className="rx-card" role="note" data-storage-cost-pointer="true">Storage CAPEX and fixed OPEX: see <a href="#bess-costs" onClick={(e) => { e.preventDefault(); const panel = document.getElementById("bess-costs"); panel?.scrollIntoView({ block: "start" }); panel?.focus({ preventScroll: true }); }}>Hard CAPEX and fixed OPEX</a> in the Storage panel below (the active cost authority used by the Run).</p>
                      : <InputsCostCards project={project} workspace={workspace} reloadKey={dataVersion} onOpen={(sheet) => navigateTo(`inputs/${sheet}` as WorkspaceDestination)} />}
                    <div id="wf-inputs-grid" tabIndex={-1}>
                      {route.input === "tax" && !gridPayload.grid.sections.some((item) => item.section_id === "tax-assumptions") &&
                        <p role="status" data-tax-navigation-fallback="true">Tax assumptions are not available in this project's input grid. Showing available assumptions.</p>}
                      {ledgerTechnology && (route.input === "tax" || visitedInterestTax) && (
                        <div hidden={route.input !== "tax"}>
                          <InterestTaxEditor key={project} project={project} scenarioId={workspace.workbook.scenario_id}
                            reloadKey={dataVersion} onSaved={afterMutation} />
                        </div>
                      )}
                      <CanonicalInputGrid payload={gridPayload} busy={busy} onSave={saveCells} onReconcile={reconcileInputs} query={inputQuery} onFocusRow={setFocusInfo}
                        onOpenInterestTax={ledgerTechnology && route.input === "tax" ? () => {
                          const editor = document.getElementById("wf-inputs-interest-tax");
                          editor?.scrollIntoView({ block: "start" });
                          editor?.focus({ preventScroll: true });
                        } : undefined} />
                    </div>
                    </div>
                    {railOpen && <InputsRail project={project} reloadKey={dataVersion} focus={focusInfo} />}
                    </div>
                    {isStorageProject && (workspace.vertical?.runnable === true || workspace.vertical?.registry_status === "LIVE") && <BessWorkspace project={project} reloadKey={dataVersion} onSaved={afterMutation} onAvailable={setBessActive} />}
                    {!(isStorageProject && bessActive) && <div id="wf-inputs-revenue" tabIndex={-1}>
                      <div data-revenue-assumptions="true">
                        <SheetFieldsEditor project={project} sheet="revenue" title="Revenue assumptions" reloadKey={dataVersion} onSaved={afterMutation} coveredByGrid={coveredByGrid} />
                      </div>
                      <RevenueCurvesEditor
                        project={project}
                        protectedReference={protectedReference}
                        reloadKey={dataVersion}
                        onSaved={afterMutation}
                      />
                      {revenuePayload && (
                        <PpaContractsEditor
                          project={project}
                          protectedReference={protectedReference}
                          contracts={revenuePayload.contracts}
                          save={revenuePayload.save}
                          coverageBasis={coverageBasis}
                          refreshing={revenueVersion !== dataVersion}
                          onSaved={afterMutation}
                        />
                      )}
                    </div>}
                    <details className="rx-card" id="wf-inputs-import" tabIndex={-1} data-inputs-import="true" open={importOpen}
                             onToggle={(event) => setImportOpen((event.currentTarget as HTMLDetailsElement).open)}>
                      <summary>Import from Excel / CSV</summary>
                      {importOpen && <ImportWorkspace project={project} protectedReference={protectedReference} onSaved={afterMutation} />}
                    </details>
                    <SaveScopeGuide />
                  </>
                </div>
              </>;
            })()
            : <p className="rx-boot-loading" role="status">Loading the project assumptions…</p>
        );
  const debtBlock = () => <DebtMetricsWorkspace project={project} reloadKey={dataVersion} scenarioId={workspace.workbook.scenario_id} onEditTerms={() => navigateTo("financing", "covenants")}
          onEditFinancing={(group) => navigateTo("financing", group === "equity" ? "equity-shl" : "terms")} />;
  const financingBlock = () => (
          <FinancingStudio project={project} scenarioId={workspace.workbook.scenario_id} reloadKey={dataVersion} onSaved={afterMutation} onOpenOutput={() => navigateTo("debt-metrics")} />
        );
  const scenariosBlock = () => (<>
          <ScenarioWorkspace project={project} freshness={workspace.freshness.state}
            onScenarioChanged={onScenarioChanged} onDataChanged={afterMutation} />
        </>);
  const resultBlocks = () => <>
        {!framed && section === "diagnostics" && <DiagnosticsView project={project} />}
        {!framed && section === "trust" && <TrustView project={project} />}
        {section === "statements" && runRefresh === "idle" && (
          statements
            ? statementsConflict
            ? <StatementIdentityConflict workspace={workspace} statements={statements} />
            : <>
              {statements.state === "STALE" && (
                <p className="rx-banner rx-banner-stale" role="status" data-stale-banner="true">
                  Results outdated — the project changed after the last Run. The statements
                  are the prior Run&rsquo;s values; they are not the current inputs.
                </p>
              )}
              <div data-statements-view="true" data-statements-state={statements.state}>
                <VerticalScopeBanner vertical={workspace.vertical} />
                <StorageStatementUseBanner use={statements.integrity?.storage_statement_use} />
                <StatementIntegrityWarning integrity={statements.integrity} />
                <StatementWorkbook
                  projectIdentity={{ code: workspace.project.code, name: workspace.project.name, type: workspace.project.project_type }}
                  snapshot={statements.state === "NOT_RUN" || statements.state === "UNAVAILABLE" ? null : toStatementSnapshot(statements)}
                  status={toStatementStatus(statements)}
                />
              </div>
            </>
            : <p className="rx-boot-loading" role="status">Loading the statements…</p>
        )}
        {section === "results" && runRefresh === "idle" && (
          statements
            ? statementsConflict
            ? <StatementIdentityConflict workspace={workspace} statements={statements} />
            : <div data-results-view="true" data-results-state={statements.state}>
              {!framed && <><div className="rx-badges" data-results-freshness="true"><FreshnessBadge state={workspace.freshness.state} /></div>
              <VerticalScopeBanner vertical={workspace.vertical} /></>}
              <FinancialResults payload={statements} page="results" compare={framed && !workspace.project.protected_reference && ["solar", "wind", "data_center"].includes(workspace.vertical?.key ?? "")
                ? <TornadoPanel project={project} workbookHash={workspace.workbook.composite_hash} /> : null}
                insights={framed && !workspace.project.protected_reference ? <RunInsights project={project} snapshotId={statements.state === "NOT_RUN" || statements.state === "UNAVAILABLE" ? null : statements.status.runId} reloadKey={dataVersion} /> : null} />
              {framed && <VerticalScopeBanner vertical={workspace.vertical} />}
              {framed ? <p><a href="#history">All runs and downloads are in History</a></p> : <>
              <RunsView project={project} showFinancingTax={["solar", "wind"].includes(workspace.project.project_type.toLowerCase())} />
              <ModelExportView project={project} freshness={workspace.freshness.state} /></>}
            </div>
            : <p className="rx-boot-loading" role="status">Loading the results…</p>
        )}
        {section === "analysis" && runRefresh === "idle" && (
          <AnalysisTools project={project} protectedReference={Boolean(workspace.project.protected_reference)}
            workbookHash={workspace.workbook.composite_hash} onApplied={afterMutation}
            overview={(
          <div data-analysis-view="true" data-analysis-state={statements?.state ?? "LOADING"}>
            {statements
              ? statementsConflict
              ? <StatementIdentityConflict workspace={workspace} statements={statements} />
              : <>
                <VerticalScopeBanner vertical={workspace.vertical} />
                {!framed && <p className="rx-note" data-analysis-scope="last-run">
                  Charts below show the project&rsquo;s Last Run. Credit intelligence further down reads only the committed Runs you select explicitly.
                </p>}
                <FinancialResults payload={statements} page="analysis" />
              </>
              : <p className="rx-boot-loading" role="status">Loading the analysis…</p>}
            {!framed && <div data-financial-insights="true">
              <FinancialInsights project={project} />
            </div>}
          </div>
            )} />
        )}
  </>;

  if (framed) {
    const technology = workspace.project.project_type;
    const here = pageOf(destination, technology);
    const pageInfo = pagesFor(technology).find((p) => p.id === here);
    const seen = seenRef.current;
    if (section === "inputs" || searched) seen.inputs = true;
    if (section === "financing" || searched) seen.financing = true;
    if (section === "scenarios") seen.scenarios = true;
    const go = (next: WorkspaceDestination) => (event: React.MouseEvent) => { event.preventDefault(); navigateTo(next); };
    return (
      <div style={{ display: "contents" }} onClickCapture={guardLinkClick} data-leave-guard="true">
      <Shell crumb={workspace.project.name} dataOrigin="canonical-run" mainContentId="rx-main-content" hideBreadcrumb originLabel={ORIGIN_CHIP}>
        <div className="wsf" data-workspace-frame="true" data-frame-page={here}>
        <WorkspaceExtensionBoundary extensions={extensions} context={extensionContext}>
          <FrameHeader project={project} projectName={workspace.project.name} technology={technology} scenarioName={workspace.workbook.scenario_name || "Base Case"}
            protectedReference={Boolean(workspace.project.protected_reference)} freshness={workspace.freshness.state} contentHash={workspace.workbook.composite_hash}
            workbookVersion={workspace.workbook.version} destination={destination} refreshing={identityReads > 0 || busy || readFailed} reconciliationBlocked={runRefresh !== "idle"}
            financingRunBlock={workspace.financing_run_block} trial={workspace.trial} onRan={reconcileRun} onReload={refreshAll} onStored={afterMutation} onLock={setHeld} onNavigate={navigateTo}
            onLibrary={() => confirmIfDirty(onNavigateToLibrary)} inputs={displayedInputs} projectFields={projectFields} onSearch={() => setSearched(true)} />
          <div className="rx-page wsv2-page wsf-page" role="main" id="rx-main-content" tabIndex={-1} data-react-workspace-version={workspace.react_workspace.version}>
            {extensions?.renderChanges?.(extensionContext)}
            <div className="wsf-title"><h1>{pageInfo?.label ?? "Overview"}</h1>
              {pageInfo && pageInfo.parts.length > 1 && <nav aria-label={pageInfo.label} className="wsf-parts">{pageInfo.parts.map((part) => (
                <a key={part.destination} href={`#${part.destination}`} aria-current={part.destination === destination ? "page" : undefined} onClick={go(part.destination)}>{part.label}</a>))}</nav>}</div>
            {alerts}
            <div className="wsv2-content" id="wsv2-content" data-held={held || undefined} {...(held ? { inert: "" } : {})}>
              <div key={`scope-${scopeEpoch}`} data-scope-epoch={scopeEpoch}>
                {section === "overview" && <OverviewToFix workspace={workspace} inputs={displayedInputs} onNavigate={navigateTo} />}
                {section === "overview" && <OverviewLastRun workspace={workspace} statements={statementsConflict ? null : statements} />}
                {(seen.inputs || seen.financing) && technology.trim().toLowerCase() === "storage" && (workspace.vertical?.runnable === true || workspace.vertical?.registry_status === "LIVE")
                  && <BessWorkspace page={here} project={project} reloadKey={dataVersion} onSaved={afterMutation} onAvailable={setBessActive} />}
                {seen.inputs && <div hidden={section !== "inputs"}>{inputsBlock()}</div>}
                {seen.financing && <div hidden={section !== "financing"} data-search-page="funding">{financingBlock()}</div>}
                {section === "debt-metrics" && debtBlock()}
                {resultBlocks()}
                {section === "history" && <HistoryRuns project={project} freshness={workspace.freshness.state} reloadKey={dataVersion} showFunding={["solar", "wind"].includes(technology.toLowerCase())} />}
                {section === "diagnostics" && <HistoryChecks project={project} reloadKey={dataVersion} />}
                {section === "trust" && <HistoryCertificate project={project} reloadKey={dataVersion} />}
              </div>
              {seen.scenarios && <div key="scenario-grid" hidden={section !== "scenarios"}>
                <ScenarioGrid project={project} reloadKey={`${dataVersion}|${scopeEpoch}|${workspace.workbook.composite_hash}`} onSaved={afterMutation} /></div>}
              <div key="scenarios">{section === "scenarios" && scenariosBlock()}</div>
            </div>
            <p className="rx-note">Results come from the saved Run. This page does not calculate them.</p>
          </div>
        </WorkspaceExtensionBoundary>
        </div>
      </Shell>
      </div>
    );
  }

  return (
    <div style={{ display: "contents" }} onClickCapture={guardLinkClick} data-leave-guard="true">
    <Shell crumb={workspace.project.name} dataOrigin="canonical-run" mainContentId="rx-main-content" hideBreadcrumb
      originLabel={ORIGIN_CHIP}>
      <div className="rx-page wsv2-page" role="main" id="rx-main-content" tabIndex={-1} data-react-workspace-version={workspace.react_workspace.version} data-ux-pr1="true">
        <h1 className="fm-sr-only">{workspaceHeading(workspace)}{workspace.project.protected_reference && " · TEMPLATE · READ ONLY"}</h1>
        <WorkflowBar
          project={project}
          freshness={workspace.freshness.state}
          protectedReference={Boolean(workspace.project.protected_reference)}
          contentHash={workspace.workbook.composite_hash}
          workbookVersion={workspace.workbook.version}
          projectName={workspace.project.name}
          technology={workspace.project.project_type}
          scenarioName={workspace.workbook.scenario_name || "Base Case"}
          onRan={reconcileRun}
          onReload={refreshAll}
          reconciliationBlocked={runRefresh !== "idle"}
          identityRefreshing={identityReads > 0 || busy}
          financingRunBlock={workspace.financing_run_block}
        >
          <ReportPrecisionControl />
          <nav aria-label="Project actions" className="ux-project-actions">
            <a className="rx-legacy-link" href="/v2/model-react/" data-nav-my-projects="true" onClick={(e) => { e.preventDefault(); confirmIfDirty(onNavigateToLibrary); }}>My Projects</a>
            <a className="rx-legacy-link" href="/v2/model-react/#new-project" data-nav-new-project-workspace="true" data-nav-new-project="true" onClick={(e) => { e.preventDefault(); confirmIfDirty(() => { window.location.href = "/v2/model-react/#new-project"; }); }}>New Project</a>
          </nav>
        </WorkflowBar>
        <div className="wsv2-layout">
          <WorkspaceSidebar active={destination} onNavigate={navigateFromSidebar} />
          <div className="wsv2-content" id="wsv2-content">

        {alerts}
        <WorkspaceExtensionBoundary extensions={extensions} context={extensionContext}>
        {extensions?.renderChanges?.(extensionContext)}
        <div key={section === "scenarios" ? "scenarios" : `scope-${scopeEpoch}`} data-scope-epoch={scopeEpoch}>
        {overviewBlock()}
        {section === "inputs" && inputsBlock()}
        {section === "debt-metrics" && debtBlock()}
        {section === "financing" && financingBlock()}
        {section === "scenarios" && scenariosBlock()}
        {resultBlocks()}
        </div>
        </WorkspaceExtensionBoundary>
        <footer className="rx-footer">
          <p className="rx-note">
            Figures are read from this project&rsquo;s saved Run and workspace records; the browser
            never calculates financial results.
          </p>
        </footer>
        </div>
        </div>
      </div>
    </Shell>
    </div>
  );
}
