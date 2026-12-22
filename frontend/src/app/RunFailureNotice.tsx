import { FriendlyError } from "./productLanguage";
import type { RunFailureLocator } from "./api";
import { useFramed } from "./frame/layout";
import { pageLabel, pageOf } from "./frame/pages";
import { PlainText } from "./frame/PlainText";
import type { WorkspaceDestination } from "./workspaceNavigation";

/** How a failed Run is explained.  Presentation only: the server's refusal is never overridden and nothing is retried here. */
export type RunFailureKind = "SHL" | "TIMELINE" | "FINANCING" | "INPUTS" | "TRANSIENT" | "CONFLICT" | "EXECUTION" | "REFUSED";

export interface RunFailureView {
  kind: RunFailureKind;
  /** True only for a failure the server reports as transient (busy or timed out, or a changed project). A financial refusal is never retryable. */
  retryable: boolean;
  guidance: string;
  /** Hash destinations that exist in the workspace (`workspaceNavigation.ts`, `WorkspaceNav.tsx`). */
  links: ReadonlyArray<{ href: string; label: string }>;
}

const INPUTS = { href: "#inputs", label: "the saved inputs" } as const;
const PROJECT = { href: "#inputs/project", label: "Project & Timeline" } as const;
const FINANCING = { href: "#financing", label: "Financing / Equity" } as const;
const CHECKS = { href: "#diagnostics", label: "Model checks" } as const;
const TAX = { href: "#inputs/tax", label: "Tax" } as const;
const TECHNICAL = { href: "#inputs/technical", label: "Technical (Storage panel)" } as const;
const NEW_PROJECT = { href: "#new-project", label: "New project" } as const;
const CAPEX_MONTHLY = { href: "#inputs/capex/monthly", label: "CAPEX · Monthly schedule" } as const;

/** Batch A: allow-listed server reason codes (`app/v2/run_failure_locator.py`) are classified before any text matching. */
const BY_REASON: Record<string, RunFailureView> = {
  CAPEX_LINE_TIMING_REQUIRED: { kind: "INPUTS", retryable: false, links: [CAPEX_MONTHLY, INPUTS],
    guidance: "Give each CAPEX line listed below an explicit construction payment profile in CAPEX · Monthly schedule (or set its amount to 0), save, then Run again. Nothing is spread or normalised automatically. The previous Last Run is preserved." },
  CAPEX_PROFILE_NOT_BINDABLE: { kind: "INPUTS", retryable: false, links: [CAPEX_MONTHLY, PROJECT],
    guidance: "The saved monthly CAPEX profile no longer fits the saved inputs (for example after the construction duration or a line changed). Open CAPEX · Monthly schedule, correct or remove the profile, save, then Run again. Nothing was calculated, re-timed or rescaled, and the previous Last Run is preserved." },
  ZERO_SENIOR_GEARING_NOT_SUPPORTED: { kind: "FINANCING", retryable: false, links: [FINANCING, CHECKS],
    guidance: "A Solar or Wind project without Senior debt is not a supported structure yet. Set a positive Senior gearing in Financing, save, then Run again. Nothing was calculated or saved." },
  BESS_MINIMUM_SOH_BREACHED: { kind: "INPUTS", retryable: false, links: [TECHNICAL, CHECKS],
    guidance: "The battery reaches its minimum state of health before operation ends. Review minimum state of health, degradation, useful life or the dispatch plan in the Storage panel, save, then Run again. The previous Last Run is preserved." },
  BESS_USEFUL_LIFE_EXCEEDED: { kind: "INPUTS", retryable: false, links: [TECHNICAL, CHECKS],
    guidance: "Operation continues beyond the battery's useful life without a paid replacement. Review the useful life or operating period in the Storage panel, save, then Run again. The previous Last Run is preserved." },
  BESS_DISPATCH_SOC_INFEASIBLE: { kind: "INPUTS", retryable: false, links: [TECHNICAL, CHECKS],
    guidance: "The dispatch plan cannot be delivered within the usable state-of-charge range. Review the daily charge and discharge plan in the Storage panel, save, then Run again. The previous Last Run is preserved." },
  BESS_TERMINAL_SOC_NOT_MET: { kind: "INPUTS", retryable: false, links: [TECHNICAL, CHECKS],
    guidance: "The dispatch plan does not end at the closing state of charge you set. Review the plan or the closing energy in the Storage panel, save, then Run again. The previous Last Run is preserved." },
};

/**
 * Classifies from the typed envelope the server already sends (`error_code` of the Run intent and its user-safe `message`).
 * `error_code` is one of ADMISSION_REFUSED, ENGINE_TIMEOUT, ENGINE_FAILED, FINANCIAL_REFUSED, FINAL_CAS_CONFLICT, CANCELLED; the
 * reviewed refusal wording (shareholder loan, F3 facility rules, period grid) arrives in `message`.
 */
export function classifyRunFailure(code: string | undefined, message: string, reasonCode?: string): RunFailureView {
  if (reasonCode && Object.prototype.hasOwnProperty.call(BY_REASON, reasonCode)) return BY_REASON[reasonCode];
  const text = `${code || ""} ${message}`;
  if (/R04_PHYSICAL_SHORTFALL_NO_SETTLEMENT_CONTRACT|R04_GLOBAL_P50_CAP_EXCEEDED/i.test(text)) {
    return { kind: "REFUSED", retryable: false, links: [INPUTS, FINANCING, CHECKS],
      guidance: "Physical PPA delivery obligations cannot be met without an approved settlement contract or within the P50 envelope. Adjust physical commitments, review supported lender-case settings in Financing / Equity, or supply an approved settlement contract when supported. The previous Last Run is preserved." };
  }
  if (/FUNDING_GAP_NOBODY_PAYS|nobody pays the rest/.test(text)) {
    return { kind: "FINANCING", retryable: false, links: [FINANCING],
      guidance: "Nobody is chosen to fund the remainder. Choose who funds it in Financing, or raise the fixed amounts, then Run again. Nothing was calculated or saved." };
  }
  if (/BESS_RUN_CIT_RATE_NOT_ENTERED/.test(text)) {
    // D2-M (Storage): an explicit corporate income tax rate is required before Run; 0 % is valid. No confirmation is offered for a template default.
    return { kind: "INPUTS", retryable: false, links: [TAX, INPUTS],
      guidance: "Enter the corporate income tax rate in Tax and save it (0 % is a valid rate). Then Run again, confirm the Storage costs and tax, and Run. Nothing was calculated or saved; the previous Last Run is preserved." };
  }
  if (/BESS_STORAGE_CONTRACT_REQUIRED/.test(text)) {
    // FINCO53G: only the supported standalone merchant Storage contract, once saved, can run.
    return { kind: "INPUTS", retryable: false, links: [TECHNICAL, INPUTS],
      guidance: "Save the Storage battery and dispatch inputs in the Storage panel under Technical, then Run again. Nothing was calculated or saved; the previous Last Run is preserved." };
  }
  if (/BESS_STORAGE_CREATOR_REQUIRED/.test(text)) {
    // FINCO53G D6: only a Storage project made with New project can be edited or run in the limited release.
    return { kind: "REFUSED", retryable: false, links: [NEW_PROJECT],
      guidance: "This Storage project was not created with New project, so it cannot be run. Create a Storage project with New project. Nothing was changed." };
  }
  if (/SHL_MATURITY|shareholder.loan.*(?:matur|repa|residual|unpaid)/i.test(text)) {
    return { kind: "SHL", retryable: false, links: [FINANCING, CHECKS],
      guidance: "The shareholder loan cannot be repaid under the current model terms. Review its maturity and available cash in Financing / Equity. Terms that are read-only need Financial Owner review; this screen cannot override the refusal. The previous Last Run is preserved." };
  }
  if (/PERIOD_GRID|horizon|timeline/i.test(text)) {
    return { kind: "TIMELINE", retryable: false, links: [PROJECT, FINANCING, CHECKS],
      guidance: "The saved dates do not fit the model's period grid. Adjust the project timeline, then Run again. Running again without a change gives the same result." };
  }
  if (/\bF3_|gearing cap|facility|Senior service|financing structure/i.test(text)) {
    return { kind: "FINANCING", retryable: false, links: [FINANCING, INPUTS, CHECKS],
      guidance: "The financing terms stopped this Run as a financial constraint, not a system fault. Change the facility or cash inputs; running again without a change gives the same result. The previous Last Run is preserved." };
  }
  if (/ADMISSION_REFUSED|ENGINE_TIMEOUT/i.test(text)) {
    return { kind: "TRANSIENT", retryable: true, links: [CHECKS],
      guidance: "Nothing was calculated or saved and the inputs are unchanged. It is safe to choose Run model again shortly. The previous Last Run is preserved." };
  }
  if (/FINAL_CAS_CONFLICT/i.test(text)) {
    return { kind: "CONFLICT", retryable: true, links: [INPUTS],
      guidance: "The project changed while the model was running, so nothing was saved. Use Reload to read the latest saved version, review it, then Run again." };
  }
  if (/\b(incomplete|missing|not runnable|not classified|required input)\b/i.test(text)) {
    return { kind: "INPUTS", retryable: false, links: [INPUTS, PROJECT, CHECKS],
      guidance: "The saved inputs are incomplete or not runnable. Complete the required inputs, save them, then Run again. Nothing is estimated for missing values." };
  }
  if (/FINANCIAL_REFUSED|integrity checks stopped|FAIL_CLOSED/i.test(text)) {
    return { kind: "REFUSED", retryable: false, links: [INPUTS, FINANCING, CHECKS],
      guidance: "The model's checks refused these inputs, so no result was produced. Review your recent changes first; running again without a change gives the same result. The previous Last Run is preserved." };
  }
  return { kind: "EXECUTION", retryable: false, links: [INPUTS, CHECKS],
    guidance: "The calculation did not complete and nothing was saved. The previous Last Run is preserved. If a second Run fails the same way, contact support and quote the reference shown above." };
}

/** Only the server's already-safe typed failure reaches this presentation layer. */
export function RunFailureNotice({ code, message, reasonCode, locator }: { code?: string; message: string; reasonCode?: string; locator?: RunFailureLocator }) {
  const view = classifyRunFailure(code, message, reasonCode);
  if (useFramed()) return <FramedFailure view={view} code={code} message={message} reasonCode={reasonCode} locator={locator} />;
  return <div data-run-failure="true" data-run-failure-kind={view.kind} data-run-failure-retryable={view.retryable ? "true" : "false"}
              data-run-failure-reason={reasonCode || undefined}>
    <FriendlyError code={code} message={message} />
    <p className="rx-note" data-run-failure-guidance="true">{view.guidance}</p>
    {locator && <RunFailureLocatorView locator={locator} />}
    <p className="rx-note" data-run-failure-links="true">Review {view.links.map((link, index) =>
      <span key={link.href}>{index > 0 && " · "}<a href={link.href}>{link.label}</a></span>)}.</p>
  </div>;
}

const pageName = (href: string) => (href === "#new-project" ? "New project" : href === "#diagnostics" ? "Model checks" : href === "#inputs" ? "Overview"
  : href === "#inputs/capex/monthly" ? "Building costs by month" : pageLabel(pageOf(destinationOf(href), "solar")));
const destinationOf = (href: string) => href.slice(1) as WorkspaceDestination;

/** The new workspace: one sentence, the input it is about, and the pages that can change it. */
function FramedFailure({ view, code, message, reasonCode, locator }: { view: RunFailureView; code?: string; message: string; reasonCode?: string; locator?: RunFailureLocator }) {
  const battery = `${reasonCode ?? ""} ${message}`.includes("BESS_");
  const links = view.links.map((l) => (l.href === "#inputs" ? { ...l, href: "#overview" } : l));
  return <div className="wsf-alert" role="alert" data-run-failure="true" data-run-failure-kind={view.kind} data-run-failure-retryable={view.retryable ? "true" : "false"} data-run-failure-reason={reasonCode || undefined}>
    <PlainText message={message} code={reasonCode ?? code} /> <span>Earlier results stay.</span>
    {locator && <RunFailureLocatorView locator={locator} />}
    <p data-run-failure-links="true">{links.map((l) => <a key={l.href} href={l.href}>Open {battery && l.href === "#inputs/technical" ? "Battery" : pageName(l.href)}</a>)}</p>
  </div>;
}

/** The exact input(s) the server named for this refusal, with a link to the existing editor. Text is rendered, never HTML. */
function RunFailureLocatorView({ locator }: { locator: RunFailureLocator }) {
  return <div className="rx-note" data-run-failure-locator={locator.kind}>
    {locator.kind === "CAPEX_LINES" && (locator.categories ?? []).map((category, index) =>
      <p key={`${category.category}-${index}`} data-run-failure-capex-category="true">
        {category.category}{Number.isFinite(category.timing_total_pct) ? ` (payment timing totals ${category.timing_total_pct} %)` : ""}:{" "}
        {category.lines.length > 0
          ? category.lines.map((line, i) => <span key={line.line_id || i} data-run-failure-line-id={line.line_id}>{i > 0 && ", "}{line.label}</span>)
          : "the category amount itself"}
      </p>)}
    {locator.kind === "CAPEX_PROFILE" && locator.label && <p data-run-failure-profile="true">Why: {locator.label}.</p>}
    {locator.kind === "FIELD" && locator.label && <p data-run-failure-field="true">Input: {locator.label}</p>}
    <p><a href={locator.editor.href} data-run-failure-editor="true">Open {locator.editor.label}</a></p>
  </div>;
}
