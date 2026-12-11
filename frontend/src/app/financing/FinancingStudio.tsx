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
  workspace: "senior", "debt-bankability": "senior", terms: "senior", bankability: "senior", facilities: "senior",
  "equity-shl": "equity", investors: "equity",
};
/** Aliases that name a subsection of an input group: the canonical subsection is opened (never a second copy of it). */
export type FinancingTarget = "terms" | "bankability" | "facilities" | "investors";
const TARGET_ALIAS: Readonly<Record<string, FinancingTarget>> = { terms: "terms", bankability: "bankability", facilities: "facilities", investors: "investors" };
const TARGET_SELECTOR: Readonly<Record<FinancingTarget, string>> = {
  terms: '[data-financing-block="terms"]',
  bankability: 'details[data-fin-target="bankability"]',
  facilities: 'details[data-fin-target="facilities"]',
  investors: 'details[data-fin-target="investors"]',
};
/** Legacy aliases that meant a read-only output; they land on the matching Debt overview section. */
const OUTPUT_ALIAS: Readonly<Record<string, DebtOverviewSection>> = {
  overview: "facilities", "debt-metrics": "overview", "term-sheet": "term-sheet", "sources-uses": "sources-uses",
};
export const DM_SECTION_PARAM = "dm_section";

export function financingAliasFromUrl(search: string = window.location.search): { group: FinancingGroup | null; target: FinancingTarget | null; output: DebtOverviewSection | null } {
  const raw = new URLSearchParams(search).get("financing");
  if (!raw) return { group: null, target: null, output: null };
  if (Object.prototype.hasOwnProperty.call(OUTPUT_ALIAS, raw)) return { group: null, target: null, output: OUTPUT_ALIAS[raw] };
  if (Object.prototype.hasOwnProperty.call(INPUT_ALIAS, raw)) {
    return { group: INPUT_ALIAS[raw], target: Object.prototype.hasOwnProperty.call(TARGET_ALIAS, raw) ? TARGET_ALIAS[raw] : null, output: null };
  }
  return { group: null, target: null, output: null };
}

const GROUP_ID: Record<FinancingGroup, string> = { senior: "wf-fin-senior", equity: "wf-fin-equity" };

/**
 * Bring an alias target into view ONCE for this navigation. The target mounts asynchronously (the editors read saved values first), so a
 * MutationObserver waits for it instead of polling; a `details` target is opened; keyboard focus is never taken from a field the user is
 * already typing in. If the target never mounts (e.g. a configuration that does not apply) the group itself is shown.
 */
function revealFinancingTarget(group: FinancingGroup, target: FinancingTarget | null): () => void {
  let done = false;
  let observer: MutationObserver | null = null;
  let timer = 0;
  const finish = () => { done = true; observer?.disconnect(); window.clearTimeout(timer); };
  const show = (el: Element, focusEl: HTMLElement | null) => {
    if (el instanceof HTMLDetailsElement) el.open = true;
    const active = document.activeElement;
    const typing = active instanceof HTMLElement && active !== document.body && /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName);
    if (typing) return;
    el.scrollIntoView({ block: "start" });
    if (focusEl) { if (!focusEl.hasAttribute("tabindex") && !/^(SUMMARY|INPUT|SELECT|BUTTON|A)$/.test(focusEl.tagName)) focusEl.tabIndex = -1; focusEl.focus({ preventScroll: true }); }
  };
  const attempt = () => {
    if (done) return;
    const groupEl = document.getElementById(GROUP_ID[group]);
    if (!groupEl) return;
    const el = target ? groupEl.querySelector(TARGET_SELECTOR[target]) : groupEl;
    if (!el) return;
    finish();
    show(el, el instanceof HTMLDetailsElement ? el.querySelector("summary") : el as HTMLElement);
  };
  observer = new MutationObserver(attempt);
  observer.observe(document.body, { childList: true, subtree: true });
  timer = window.setTimeout(() => {
    if (done) return;
    finish();
    const groupEl = document.getElementById(GROUP_ID[group]);
    if (groupEl) show(groupEl, groupEl);
  }, 20000);
  attempt();
  return finish;
}

export function FinancingStudio({ project, scenarioId, reloadKey, onSaved, onOpenOutput }: {
  project: string; scenarioId: string | null; reloadKey: number; onSaved: () => void;
  /** Called once for a legacy output alias; the workspace moves to Debt overview keeping project, scenario and the selected Run. */
  onOpenOutput?: (section: DebtOverviewSection) => void;
}) {
  const handled = useRef<string>("");
  // The parent may pass a new callback identity on every render; the alias effect must not restart (and so lose its one-shot
  // observer) because of that, so the callback is read through a ref and the effect depends on the project only.
  const openOutput = useRef(onOpenOutput);
  openOutput.current = onOpenOutput;
  useEffect(() => {
    let stop: (() => void) | null = null;
    const resolve = () => {
      const alias = financingAliasFromUrl();
      const key = `${project}|${window.location.search}`;
      if (handled.current === key) return;
      handled.current = key;
      stop?.(); stop = null;
      if (alias.output && openOutput.current) {
        const url = new URL(window.location.href);
        url.searchParams.delete("financing");
        if (alias.output !== "overview") url.searchParams.set(DM_SECTION_PARAM, alias.output); else url.searchParams.delete(DM_SECTION_PARAM);
        window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
        openOutput.current(alias.output);
        return;
      }
      if (alias.group) stop = revealFinancingTarget(alias.group, alias.target);
    };
    resolve();
    // Back / forward between aliases re-resolves the NEW alias once; a Save or a re-render never does.
    window.addEventListener("popstate", resolve);
    return () => { window.removeEventListener("popstate", resolve); stop?.(); };
  }, [project]);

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
