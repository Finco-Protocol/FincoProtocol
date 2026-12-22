import { useFramed } from "../frame/layout";
import { useEffect, useRef } from "react";
import "../../styles/rcm-financing.css";
import { FINANCING_GROUP_ID, FinancingEditing } from "./pr3b2/FinancingEditing";

// Financing is one Inputs destination. Sources & Uses here is a read of committed evidence, not a second output/editor.
// Debt overview remains the read-only destination for committed schedules and evidence.

export type FinancingGroup = "senior" | "equity";
export type DebtOverviewSection = "overview" | "sources-uses" | "term-sheet" | "facilities";

/** Legacy `?financing=` aliases that mean an input group. Unknown values land on the first group. */
const INPUT_ALIAS: Readonly<Record<string, FinancingGroup>> = {
  workspace: "senior", "debt-bankability": "senior", terms: "senior", bankability: "senior", facilities: "senior",
  "equity-shl": "equity", investors: "equity", valuation: "equity", "solar-preview": "senior", covenants: "senior",
};
/** Aliases that name a subsection of an input group: the canonical subsection is opened (never a second copy of it). */
export type FinancingTarget = "terms" | "bankability" | "facilities" | "investors" | "valuation" | "solar-preview" | "covenants";
const TARGET_ALIAS: Readonly<Record<string, FinancingTarget>> = {
  terms: "terms", bankability: "bankability", facilities: "facilities", investors: "investors",
  valuation: "valuation", "solar-preview": "solar-preview", covenants: "covenants",
};
const TARGET_SELECTOR: Readonly<Record<FinancingTarget, string>> = {
  terms: '[data-financing-block="terms"]',
  bankability: 'details[data-fin-target="bankability"]',
  facilities: 'details[data-fin-target="facilities"]',
  investors: 'details[data-fin-target="investors"]',
  valuation: 'details[data-fin-target="valuation-policy"]',
  "solar-preview": 'details[data-solar-stack-review]',
  covenants: '[data-financing-advanced-block="repayment"]',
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
    // A previous alias can now address a nested Advanced disclosure. Open each containing disclosure before focusing.
    for (let parent: Element | null = el; parent && !parent.hasAttribute("data-financing-studio"); parent = parent.parentElement) {
      if (parent instanceof HTMLDetailsElement) parent.open = true;
    }
    const active = document.activeElement;
    const typing = active instanceof HTMLElement && active !== document.body && /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName);
    if (typing) return;
    el.scrollIntoView({ block: "start" });
    if (focusEl) { if (!focusEl.hasAttribute("tabindex") && !/^(SUMMARY|INPUT|SELECT|BUTTON|A)$/.test(focusEl.tagName)) focusEl.tabIndex = -1; focusEl.focus({ preventScroll: true }); }
  };
  const attempt = () => {
    if (done) return;
    const groupEl = document.getElementById(FINANCING_GROUP_ID[group]);
    if (!groupEl) return;
    const el = target ? groupEl.closest("[data-financing-studio]")?.querySelector(TARGET_SELECTOR[target]) : groupEl;
    if (!el) return;
    finish();
    show(el, el instanceof HTMLDetailsElement ? el.querySelector("summary") : el as HTMLElement);
  };
  observer = new MutationObserver(attempt);
  observer.observe(document.body, { childList: true, subtree: true });
  timer = window.setTimeout(() => {
    if (done) return;
    finish();
    const groupEl = document.getElementById(FINANCING_GROUP_ID[group]);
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

  const framed = useFramed();
  return (
    <div data-financing-studio="true" data-financing-page="single" className="fin-page">
      {framed && <h2 className="fm-sr-only">Project financing</h2>}
      {!framed && <header className="fin-head fin-workflow-head">
        <div><p className="fin-eyebrow">Inputs / Financing</p><h2>Project financing</h2>
          <p className="rx-note">Set the Senior loan and how the sponsor funds the project. Both use the same review and save.</p></div>
        <a href="#debt-metrics" data-fin-open-debt-overview="true">Open Debt overview <span aria-hidden="true">↗</span></a>
      </header>}
      <FinancingEditing project={project} scenarioId={scenarioId} reloadKey={reloadKey} onSaved={onSaved} />
    </div>
  );
}
