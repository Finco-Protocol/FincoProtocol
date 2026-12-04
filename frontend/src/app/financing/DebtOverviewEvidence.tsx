import { useEffect, useState, type SyntheticEvent } from "react";
import { selectedRunFromUrl } from "../debtmetrics/debtMetricsLink";
import { LoadingNote, UnavailableNote } from "../workflow/workflowShared";
import { fetchFinancingStudio } from "./financingApi";
import { CapitalStackView, OverviewView, SourcesUsesPanel } from "./FinancingViews";
import { FinancingReadLayer } from "./pr3b1/FinancingReadLayer";
import type { FinancingStudioPayload } from "./types";

// FINCO61 — read-only financing evidence on Debt overview: Sources & Uses with the DSRA policy, and the term sheet / Run compare.
// Presentation of existing saved-Run evidence only: nothing here edits, saves or recomputes; the editors live on Inputs > Financing.
export function DebtOverviewEvidence({ project, scenarioId, reloadKey, open, onEditFinancing }: {
  project: string; scenarioId: string | null; reloadKey: number; open: string | null; onEditFinancing: (group: "senior" | "equity") => void;
}) {
  const [studio, setStudio] = useState<FinancingStudioPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  // Which evidence section is open is kept in the URL (dm_section) so a reload or a shared link lands on the same view; presentation state only.
  const [openSection, setOpenSection] = useState<string | null>(open);
  const toggle = (id: string) => (event: SyntheticEvent<HTMLDetailsElement>) => {
    const isOpen = event.currentTarget.open;
    setOpenSection((current) => (isOpen ? id : current === id ? null : current));
    const url = new URL(window.location.href);
    if (isOpen) url.searchParams.set("dm_section", id); else if (url.searchParams.get("dm_section") === id) url.searchParams.delete("dm_section");
    window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
  };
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
      <details className="dm-card" data-dm-section="facilities" open={openSection === "facilities"} onToggle={toggle("facilities")}>
        <summary>Senior terms, facilities and closed structures</summary>
        {!studio && (error ? <UnavailableNote message={error} onRetry={() => setNonce((n) => n + 1)} /> : <LoadingNote label="Loading senior terms…" />)}
        {studio && <><OverviewView studio={studio} /><CapitalStackView studio={studio} /></>}
      </details>
      <details className="dm-card" data-dm-section="sources-uses" open={openSection === "sources-uses"} onToggle={toggle("sources-uses")}>
        <summary>Sources &amp; Uses and DSRA (Last Run)</summary>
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
      <details className="dm-card" data-dm-section="term-sheet" open={openSection === "term-sheet"} onToggle={toggle("term-sheet")}>
        <summary>Term sheet and Run compare</summary>
        <FinancingReadLayer scope={{ project, scenarioId, historyId: selectedRunFromUrl() ?? undefined }} reloadKey={reloadKey}
          onOpenExisting={(view) => onEditFinancing(view === "investors" ? "equity" : "senior")} />
      </details>
    </div>
  );
}
