import { useEffect, useRef } from "react";
import "../../styles/rcm-financing.css";
import { InvestorsPanel } from "./InvestorsPanel";
import { FinancingEditing } from "./pr3b2/FinancingEditing";

// FINCO61 — Financing is ONE normal Inputs page: vertically grouped sections, no tab strip, no evidence pane.
// Results (Sources & Uses, term sheet, run compare, debt metrics) live on Debt overview (Outputs) and are read-only.
// Every editor below is the single existing typed writer for its inputs (this component adds no writer and no store).

export type FinancingGroup = "senior" | "equity";
export type DebtOverviewSection = "overview" | "sources-uses" | "term-sheet" | "facilities";

/** Legacy `?financing=` aliases that mean an input group. Unknown values land on the first group. */
const INPUT_ALIAS: Readonly<Record<string, FinancingGroup>> = {
  workspace: "senior", "debt-bankability": "senior", terms: "senior", bankability: "senior",
  "equity-shl": "equity", investors: "equity",
};
/** Legacy aliases that meant a read-only output; they land on the matching Debt overview section. */
const OUTPUT_ALIAS: Readonly<Record<string, DebtOverviewSection>> = {
  overview: "facilities", facilities: "facilities", "debt-metrics": "overview", "term-sheet": "term-sheet", "sources-uses": "sources-uses",
};
export const DM_SECTION_PARAM = "dm_section";

export function financingAliasFromUrl(search: string = window.location.search): { group: FinancingGroup | null; output: DebtOverviewSection | null } {
  const raw = new URLSearchParams(search).get("financing");
  if (!raw) return { group: null, output: null };
  if (Object.prototype.hasOwnProperty.call(OUTPUT_ALIAS, raw)) return { group: null, output: OUTPUT_ALIAS[raw] };
  if (Object.prototype.hasOwnProperty.call(INPUT_ALIAS, raw)) return { group: INPUT_ALIAS[raw], output: null };
  return { group: null, output: null };
}

const GROUP_ID: Record<FinancingGroup, string> = { senior: "wf-fin-senior", equity: "wf-fin-equity" };

export function FinancingStudio({ project, scenarioId, reloadKey, onSaved, onOpenOutput }: {
  project: string; scenarioId: string | null; reloadKey: number; onSaved: () => void;
  /** Called once for a legacy output alias; the workspace moves to Debt overview keeping project, scenario and the selected Run. */
  onOpenOutput?: (section: DebtOverviewSection) => void;
}) {
  const handled = useRef<string>("");
  useEffect(() => {
    const alias = financingAliasFromUrl();
    const key = `${project}|${window.location.search}`;
    if (handled.current === key) return;
    handled.current = key;
    if (alias.output && onOpenOutput) {
      const url = new URL(window.location.href);
      url.searchParams.delete("financing");
      if (alias.output !== "overview") url.searchParams.set(DM_SECTION_PARAM, alias.output); else url.searchParams.delete(DM_SECTION_PARAM);
      window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
      onOpenOutput(alias.output);
      return;
    }
    if (alias.group) {
      let tries = 0;
      const timer = window.setInterval(() => {
        const el = document.getElementById(GROUP_ID[alias.group as FinancingGroup]);
        tries += 1;
        if (el) {
          window.clearInterval(timer);
          // The bankability configuration is a section of the Senior debt group; its legacy alias opens it (it is collapsed otherwise).
          if (new URLSearchParams(window.location.search).get("financing") === "bankability") {
            const bank = el.querySelector<HTMLDetailsElement>("details.pr3b2-bank");
            if (bank) bank.open = true;
          }
          el.scrollIntoView({ block: "start" }); el.focus({ preventScroll: true });
        }
        else if (tries > 30) window.clearInterval(timer);
      }, 100);
      return () => window.clearInterval(timer);
    }
    return undefined;
  }, [project, onOpenOutput]);

  return (
    <div data-financing-studio="true" data-financing-page="single" className="fin-page">
      <header className="fin-head">
        <h2>Financing</h2>
        <p className="rx-note">Every financing assumption is edited on this page. Results, Sources &amp; Uses and the term sheet are on{" "}
          <a href="#debt-metrics" data-fin-open-debt-overview="true">Debt overview</a> and are read-only.</p>
      </header>
      <section id={GROUP_ID.senior} tabIndex={-1} className="fin-group" data-fin-group="senior" aria-label="Senior debt, covenants and reserves">
        <FinancingEditing project={project} scenarioId={scenarioId} reloadKey={reloadKey} onSaved={onSaved} />
      </section>
      <section id={GROUP_ID.equity} tabIndex={-1} className="fin-group" data-fin-group="equity" aria-label="Equity and shareholder loan">
        <InvestorsPanel project={project} reloadKey={reloadKey} onSaved={onSaved} />
      </section>
    </div>
  );
}
