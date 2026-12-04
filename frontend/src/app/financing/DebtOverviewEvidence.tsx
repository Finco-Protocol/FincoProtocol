import { useEffect, useState } from "react";
import { selectedRunFromUrl } from "../debtmetrics/debtMetricsLink";
import { LoadingNote, UnavailableNote } from "../workflow/workflowShared";
import { fetchFinancingStudio } from "./financingApi";
import { OverviewView, SourcesUsesPanel } from "./FinancingViews";
import { DM_SECTION_PARAM } from "./FinancingStudio";
import { FinancingReadLayer } from "./pr3b1/FinancingReadLayer";
import type { FinancingStudioPayload } from "./types";

// FINCO61 — read-only financing evidence on Debt overview: Sources & Uses with the DSRA policy, and the term sheet / Run compare.
// Presentation of existing saved-Run evidence only: nothing here edits, saves or recomputes; the editors live on Inputs > Financing.
/** Opening or closing a section records it in the URL (replaceState: no history entry, no navigation) so a reload or a shared link keeps it. */
function rememberSection(id: string, isOpen: boolean) {
  const url = new URL(window.location.href);
  const current = url.searchParams.get(DM_SECTION_PARAM);
  if (isOpen) url.searchParams.set(DM_SECTION_PARAM, id); else if (current === id) url.searchParams.delete(DM_SECTION_PARAM); else return;
  window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
}

/** Recorded on the user's own click/keypress of a summary (not on the `toggle` event, which also fires for programmatic opens and would race). */
const onSummary = (id: string) => (e: { currentTarget: HTMLElement }) => rememberSection(id, !(e.currentTarget.parentElement as HTMLDetailsElement).open);

export function DebtOverviewEvidence({ project, scenarioId, reloadKey, open, onEditFinancing }: {
  project: string; scenarioId: string | null; reloadKey: number; open: string | null; onEditFinancing: (group: "senior" | "equity") => void;
}) {
  const [studio, setStudio] = useState<FinancingStudioPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  useEffect(() => {
    let live = true;
    setStudio(null);
    void fetchFinancingStudio(project).then((result) => {
      if (!live) return;
      if (result.ok) { setStudio(result); setError(null); } else setError(result.message || "The funding view is unavailable right now. Nothing was changed.");
    });
    return () => { live = false; };
  }, [project, reloadKey, nonce]);
  return (
    <div className="dm-evidence" data-dm-evidence="true">
      <details className="dm-card" data-dm-section="overview" open={open === "overview"}>
        <summary onClick={onSummary("overview")}>Financing overview: authority, terms and Last Run evidence</summary>
        {!studio && (error ? <UnavailableNote message={error} onRetry={() => setNonce((n) => n + 1)} /> : <LoadingNote label="Loading the financing overview…" />)}
        {studio && <OverviewView studio={studio} />}
      </details>
      <details className="dm-card" data-dm-section="sources-uses" open={open === "sources-uses"}>
        <summary onClick={onSummary("sources-uses")}>Sources &amp; Uses and DSRA (Last Run)</summary>
        {!studio && (error ? <UnavailableNote message={error} onRetry={() => setNonce((n) => n + 1)} /> : <LoadingNote label="Loading Sources & Uses…" />)}
        {studio && <>
          <SourcesUsesPanel studio={studio} />
          <dl className="rcm-facts" data-reserve-policy="true">
            <div><dt>DSRA effective support</dt><dd>{studio.reserve_view.support}</dd></div>
            <div><dt>DSRA target policy</dt><dd>{studio.reserve_view.target}</dd></div>
            <div><dt>DSRA coverage</dt><dd>{studio.reserve_view.months === null ? "Not available" : `${studio.reserve_view.months} months`}</dd></div>
          </dl>
          <p className="rx-note">{studio.reserve_view.last_run_target_status || "Initial funded cash and target reserve requirement are distinct."}</p>
        </>}
      </details>
      <details className="dm-card" data-dm-section="term-sheet" open={open === "term-sheet"}>
        <summary onClick={onSummary("term-sheet")}>Term sheet and Run compare</summary>
        <FinancingReadLayer scope={{ project, scenarioId, historyId: selectedRunFromUrl() ?? undefined }} reloadKey={reloadKey}
          onOpenExisting={(view) => onEditFinancing(view === "investors" ? "equity" : "senior")} />
      </details>
    </div>
  );
}
