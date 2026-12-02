import { useCallback, useEffect, useState, type KeyboardEvent } from "react";
import "../../styles/rcm-financing.css";
import { useReportPrecision } from "../ReportPrecision";
import { reportEvidence } from "../reportFormatting";
import { SheetFieldsEditor } from "../workflow/SheetFieldsEditor";
import { LoadingNote, UnavailableNote, useLeaveGuard, useDirtyTotal, WorkflowDialog } from "../workflow/workflowShared";
import { BankabilityEditor } from "./BankabilityEditor";
import { fetchFinancingStudio } from "./financingApi";
import { CapitalStackView, OverviewView, SourcesUsesPanel } from "./FinancingViews";
import { InvestorsPanel } from "./InvestorsPanel";
import { DebtMetricsWorkspace } from "../debtmetrics/DebtMetricsWorkspace";
import { selectedRunFromUrl } from "../debtmetrics/debtMetricsLink";
import { FinancingReadLayer } from "./pr3b1/FinancingReadLayer";
import { FinancingEditing } from "./pr3b2/FinancingEditing";
import type { EvidenceMetric, FinancingStudioPayload } from "./types";

type PrimaryTab = "debt-bankability" | "equity-shl" | "sources-uses" | "term-sheet";
type LegacyTab = "overview" | "terms" | "bankability" | "facilities" | "debt-metrics";
type Tab = PrimaryTab | LegacyTab;

const PRIMARY_TABS: ReadonlyArray<{ id: PrimaryTab; label: string }> = [
  { id: "debt-bankability", label: "Debt & Bankability" },
  { id: "equity-shl", label: "Equity & SHL" },
  { id: "sources-uses", label: "Sources & Uses" },
  { id: "term-sheet", label: "Term Sheet & Run Compare" },
];

const LEGACY_TABS: ReadonlyArray<LegacyTab> = ["overview", "terms", "bankability", "facilities", "debt-metrics"];

function tabFromUrl(): Tab {
  const raw = new URLSearchParams(window.location.search).get("financing");
  if (!raw || raw === "workspace" || raw === "debt-bankability") return "debt-bankability";
  if (raw === "investors" || raw === "equity-shl") return "equity-shl";
  if (raw === "sources-uses") return "sources-uses";
  if (raw === "term-sheet") return "term-sheet";
  if ((LEGACY_TABS as ReadonlyArray<string>).includes(raw)) return raw as LegacyTab;
  return "debt-bankability";
}

function primaryTabOf(tab: Tab): PrimaryTab | null {
  if (tab === "debt-bankability" || tab === "equity-shl" || tab === "sources-uses" || tab === "term-sheet") return tab;
  if (tab === "terms" || tab === "bankability") return "debt-bankability";
  if (tab === "overview" || tab === "facilities" || tab === "debt-metrics") return "term-sheet";
  return null;
}

const FRESH_BADGE: Record<string, { label: string; cls: string }> = {
  CURRENT: { label: "LAST RUN · CURRENT", cls: "rx-badge rx-badge-ok" },
  STALE: { label: "LAST RUN · STALE (OUTDATED)", cls: "rx-badge rx-badge-stale" },
  NOT_RUN: { label: "NOT RUN", cls: "rx-badge" },
};

function RailMetric({ m }: { m: EvidenceMetric }) {
  const { precision } = useReportPrecision();
  return (
    <div data-evidence-metric={m.label}>
      <dt>{m.label}</dt>
      <dd title={m.source}>{reportEvidence(m.value, m.display, m.label, precision)}</dd>
    </div>
  );
}

function LastRunSummaryRail({
  studio,
  focusBlock,
  onOpenSourcesUses,
  onOpenDebtMetrics,
}: {
  studio: FinancingStudioPayload | null;
  focusBlock: string;
  onOpenSourcesUses: () => void;
  onOpenDebtMetrics: () => void;
}) {
  const [isNarrow, setIsNarrow] = useState<boolean>(() =>
    typeof window !== "undefined" && typeof window.matchMedia === "function"
      ? window.matchMedia("(max-width: 1099px)").matches
      : false,
  );
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(max-width: 1099px)");
    const onChange = () => setIsNarrow(mq.matches);
    onChange();
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const badge = FRESH_BADGE[studio?.freshness ?? "NOT_RUN"] ?? FRESH_BADGE.NOT_RUN;
  const su = studio?.sources_uses?.view;
  const keyMetrics = (studio?.financing_evidence?.metrics ?? []).filter((m) =>
    ["Actual sized Senior debt", "Actual gearing (Last Run)", "Target DSCR (Last Run)", "Minimum DSCR", "Average DSCR"].includes(m.label),
  );
  const reserveFunded = studio?.reserve_view?.last_run_initial_funded;
  const content = !studio ? (
    <p className="rx-note">Loading immutable Last Run summary…</p>
  ) : (
    <>
      <div className="ux-fin-rail-head">
        {!isNarrow && <span className={badge.cls} data-fin-rail-freshness={studio.freshness}>{badge.label}</span>}
        {studio.identity.scenario_name && <span className="rx-note">Scenario: {studio.identity.scenario_name}</span>}
      </div>
      {studio.freshness === "STALE" && (
        <p className="rx-banner rx-banner-stale" role="status" data-fin-rail-stale="true">
          Results outdated — Working Copy edits are not in Last Run until you press Run model.
        </p>
      )}
      <dl className={`rcm-facts ux-fin-rail-facts${focusBlock ? ` is-focus-${focusBlock}` : ""}`} data-fin-rail-metrics="true">
        {keyMetrics.map((m) => <RailMetric key={m.label} m={m} />)}
        {reserveFunded && <RailMetric m={reserveFunded} />}
        {su?.has_financing_evidence && su.total_sources && typeof su.total_sources === "object" && (
          <RailMetric m={{ label: "Total Sources (Last Run)", value: su.total_sources.value, display: `${su.total_sources.display} kEUR`, source: su.total_sources.authority, reason: su.total_sources.reason }} />
        )}
        {su?.has_financing_evidence && su.total_uses && typeof su.total_uses === "object" && (
          <RailMetric m={{ label: "Total Uses (Last Run)", value: su.total_uses.value, display: `${su.total_uses.display} kEUR`, source: su.total_uses.authority, reason: su.total_uses.reason }} />
        )}
      </dl>
      <div className="ux-fin-rail-links">
        <button type="button" className="rx-button rx-button-secondary" data-fin-open-debt-metrics="true" onClick={onOpenDebtMetrics}>
          Full Debt Metrics &amp; schedule →
        </button>
        <button type="button" className="rx-button rx-button-secondary" onClick={onOpenSourcesUses}>
          Sources &amp; Uses
        </button>
      </div>
    </>
  );

  return (
    <div data-financing-summary-rail="true" className="ux-fin-rail-card rx-card">
      {!isNarrow ? (
        <div className="ux-fin-rail-desktop">
          <h3 className="rcm-h3">Last Run funding &amp; key metrics <span className="rcm-badge rcm-badge-derived">IMMUTABLE</span></h3>
          {content}
        </div>
      ) : (
        <details className="ux-fin-rail-mobile">
          <summary data-fin-rail-freshness={studio?.freshness ?? "NOT_RUN"}>
            Last Run funding &amp; key metrics ({badge.label})
          </summary>
          {content}
        </details>
      )}
    </div>
  );
}

/** Consolidated 4-tab Financing workspace: Debt & Bankability (default), Equity & SHL,
 *  Sources & Uses, Term Sheet & Run Compare, plus preserved legacy route aliases. */
export function FinancingStudio({ project, scenarioId, reloadKey, onSaved }: {
  project: string; scenarioId: string | null; reloadKey: number; onSaved: () => void;
}) {
  const [tab, setTab] = useState<Tab>(tabFromUrl);
  const [studio, setStudio] = useState<FinancingStudioPayload | null>(null);
  const [error, setError] = useState<{ code: string; message?: string } | null>(null);
  const [nonce, setNonce] = useState(0);
  const [focusBlock, setFocusBlock] = useState<string>("");
  const guard = useLeaveGuard();
  const { pendingKeys, breakdown, isUnresolved, getLiveState } = useDirtyTotal();
  const [leaveDocument, setLeaveDocument] = useState<Tab | null>(null);
  const [navigationNotice, setNavigationNotice] = useState<string | null>(null);
  useEffect(() => { setLeaveDocument(null); setNavigationNotice(null); }, [project, scenarioId]);

  const load = useCallback(async () => {
    const result = await fetchFinancingStudio(project);
    if (result.ok) { setStudio(result); setError(null); } else setError(result);
  }, [project]);

  const needsStudio = tab !== "equity-shl" && tab !== "terms" && tab !== "debt-metrics" && tab !== "term-sheet";
  useEffect(() => { if (needsStudio) void load(); }, [load, reloadKey, nonce, needsStudio]);

  const applyUrl = useCallback((next: Tab, mode: "push" | "replace" = "push") => {
    setTab(next);
    const url = new URL(window.location.href);
    url.hash = "financing";
    if (next === "debt-bankability") url.searchParams.delete("financing");
    else url.searchParams.set("financing", next);
    const targetUrl = `${url.pathname}${url.search}${url.hash}`;
    const currentUrl = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (targetUrl !== currentUrl) {
      if (mode === "push") window.history.pushState(null, "", targetUrl);
      else window.history.replaceState(null, "", targetUrl);
    }
  }, []);

  const choose = useCallback((next: Tab) => {
    if (next === tab) return;
    const documentKeys = tab === "equity-shl" ? ["sheet-debt-investors", "sheet-debt-shl-policy"]
      : tab === "debt-bankability" || tab === "bankability" ? ["sheet-debt-bankability"] : [];
    const live = getLiveState();
    const mergedPending = Array.from(new Set([...pendingKeys, ...live.pendingKeys]));
    const relevant = (key: string) => documentKeys.includes(key) || key === "sheet-debt" || key === "sheet-debt-inline";
    if (mergedPending.some((key) => relevant(key) && !isUnresolved(key))) {
      setNavigationNotice("A Financing Save is in progress. Wait for its result before changing views.");
      return;
    }
    setNavigationNotice(null);
    if (documentKeys.some((k) => (breakdown[k] ?? 0) > 0 || (live.breakdown[k] ?? 0) > 0 || mergedPending.includes(k))) {
      setLeaveDocument(next);
      return;
    }
    guard(() => applyUrl(next, "push"), { ignore: (key) => !["sheet-debt", "sheet-debt-inline"].includes(key) || !mergedPending.includes(key) });
  }, [tab, getLiveState, pendingKeys, isUnresolved, breakdown, guard, applyUrl]);

  useEffect(() => {
    const onPop = () => {
      if (window.location.hash && window.location.hash !== "#financing") return;
      const next = tabFromUrl();
      setTab((prev) => (prev === next ? prev : next));
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const onTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>, idx: number) => {
    const buttons = Array.from(event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="tab"]') ?? []);
    if (!buttons.length) return;
    let nextIdx = -1;
    if (event.key === "ArrowRight") nextIdx = (idx + 1) % buttons.length;
    else if (event.key === "ArrowLeft") nextIdx = (idx - 1 + buttons.length) % buttons.length;
    else if (event.key === "Home") nextIdx = 0;
    else if (event.key === "End") nextIdx = buttons.length - 1;
    if (nextIdx >= 0 && nextIdx < PRIMARY_TABS.length) {
      event.preventDefault();
      buttons[nextIdx].focus();
      choose(PRIMARY_TABS[nextIdx].id);
    }
  };

  const activePrimary = primaryTabOf(tab);
  return (
    <div data-financing-studio="true" data-financing-tab={tab} data-financing-freshness={studio?.freshness ?? "LOADING"}>
      {navigationNotice && <p role="status">{navigationNotice}</p>}
      {leaveDocument && <WorkflowDialog title="Leave this Financing document?"
        description="Unsaved edits in this document will be discarded. Separate scalar drafts are retained. Leaving does not cancel or retry an unresolved Save; reload the workspace to reconcile its outcome."
        confirmLabel="Discard document and continue" cancelLabel="Stay and keep editing" danger
        onCancel={() => setLeaveDocument(null)} onConfirm={() => { const next = leaveDocument; setLeaveDocument(null); applyUrl(next, "push"); }} />}

      <div className="ux-fin-header">
        <div className="ux-fin-tabs" role="tablist" aria-label="Financing sections">
          {PRIMARY_TABS.map((t, idx) => {
            const selected = activePrimary === t.id && tab === t.id;
            return (
              <button
                key={t.id}
                type="button"
                role="tab"
                id={`ux-fin-tab-${t.id}`}
                aria-selected={selected}
                aria-current={selected ? "page" : undefined}
                tabIndex={selected || (!PRIMARY_TABS.some((p) => p.id === tab) && idx === 0) ? 0 : -1}
                className="rx-button rx-button-secondary ux-fin-tab"
                data-financing-tab-button={t.id}
                onKeyDown={(e) => onTabKeyDown(e, idx)}
                onClick={() => choose(t.id)}
              >
                {t.label}
              </button>
            );
          })}
        </div>
        {(LEGACY_TABS as ReadonlyArray<string>).includes(tab) && (
          <button
            type="button"
            className="rx-button rx-button-secondary ux-fin-back-btn"
            data-financing-workspace-button="true"
            onClick={() => choose("debt-bankability")}
          >
            Back to Debt &amp; Bankability
          </button>
        )}
      </div>

      {tab === "debt-bankability" && (
        <div
          className="ux-fin-split"
          data-financing-inspector="true"
          data-focus-block={focusBlock || undefined}
          onFocusCapture={(event) => {
            const b = (event.target as HTMLElement).closest("[data-financing-block]")?.getAttribute("data-financing-block");
            if (b) setFocusBlock(b);
          }}
        >
          <div className="ux-fin-editors">
            <FinancingEditing
              project={project}
              scenarioId={scenarioId}
              reloadKey={reloadKey}
              onSaved={() => { setNonce((n) => n + 1); onSaved(); }}
            />
          </div>
          <aside className="ux-fin-evidence" tabIndex={0} aria-label="Last Run funding and key metrics (read-only)">
            <LastRunSummaryRail
              studio={studio}
              focusBlock={focusBlock}
              onOpenSourcesUses={() => choose("sources-uses")}
              onOpenDebtMetrics={() => choose("debt-metrics")}
            />
          </aside>
        </div>
      )}

      {tab === "equity-shl" && (
        <div id="rcm-fin-panel">
          <InvestorsPanel project={project} reloadKey={reloadKey} onSaved={() => { onSaved(); setNonce((n) => n + 1); }} />
        </div>
      )}

      {tab === "sources-uses" && (
        <div id="rcm-fin-panel" className="ux-fin-stack">
          {!studio && (error
            ? <UnavailableNote message={error.message || "The financing view is unavailable right now. Nothing was changed."} onRetry={() => setNonce((n) => n + 1)} />
            : <LoadingNote label="Loading Sources & Uses…" />)}
          {studio && <SourcesUsesPanel studio={studio} />}
          {studio && (
            <section className="rx-card rcm-fin" aria-label="DSRA policy and initial funding">
              <h3 className="rcm-h3">DSRA Policy vs Last Run Initial Funding <span className="rcm-badge rcm-badge-derived">{studio.freshness}</span></h3>
              <dl className="rcm-facts" data-reserve-policy="true">
                <div><dt>Effective support</dt><dd>{studio.reserve_view.support}</dd></div>
                <div><dt>Target policy</dt><dd>{studio.reserve_view.target}</dd></div>
                <div><dt>Coverage</dt><dd>{studio.reserve_view.months === null ? "Not available" : `${studio.reserve_view.months} months`}</dd></div>
                {studio.reserve_view.last_run_initial_funded && (
                  <RailMetric m={studio.reserve_view.last_run_initial_funded} />
                )}
              </dl>
              <p className="rx-note">{studio.reserve_view.last_run_target_status || "Initial funded cash and target reserve requirement are distinct."}</p>
            </section>
          )}
        </div>
      )}

      {tab === "term-sheet" && (
        <div className="ux-fin-stack">
          <div className="ux-fin-subnav">
            <a className="rx-button rx-button-secondary" href="?financing=debt-metrics#financing" data-fin-debt-metrics-link="true"
              onClick={(e) => { e.preventDefault(); choose("debt-metrics"); }}>
              Full Debt Metrics &amp; schedule →
            </a>
          </div>
          <FinancingReadLayer
            scope={{ project, scenarioId, historyId: selectedRunFromUrl() ?? undefined }}
            reloadKey={reloadKey}
            onOpenExisting={(view) => {
              if (view === "investors") choose("equity-shl");
              else if (view === "sources-uses") choose("sources-uses");
              else if ((LEGACY_TABS as ReadonlyArray<string>).includes(view)) choose(view as Tab);
            }}
          />
        </div>
      )}

      {(LEGACY_TABS as ReadonlyArray<string>).includes(tab) && (
        <div id="rcm-fin-panel">
          {tab === "terms" && <SheetFieldsEditor project={project} sheet="debt" title="Debt & Equity financing" reloadKey={reloadKey} onSaved={onSaved} />}
          {tab !== "terms" && tab !== "debt-metrics" && !studio && (error
            ? <UnavailableNote message={error.message || "The financing view is unavailable right now. Nothing was changed."} onRetry={() => setNonce((n) => n + 1)} />
            : <LoadingNote label="Loading the financing view…" />)}
          {studio && tab === "overview" && <OverviewView studio={studio} />}
          {studio && tab === "bankability" && (
            <BankabilityEditor project={project} view={studio.bankability} editable={studio.editable} identityHash={studio.identity.content_hash}
                               onSaved={() => { onSaved(); setNonce((n) => n + 1); }} onChanged={() => setNonce((n) => n + 1)} />
          )}
          {studio && tab === "facilities" && <CapitalStackView studio={studio} />}
          {tab === "debt-metrics" && <DebtMetricsWorkspace project={project} reloadKey={reloadKey} onEditTerms={() => choose("terms")} />}
        </div>
      )}
    </div>
  );
}
