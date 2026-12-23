// B1a: the one row of pages. A page is a name for one or more places that already exist; every old address keeps working and
// lights up the page it now belongs to.
import { workspaceRoute, type WorkspaceDestination, type WorkspaceRoute } from "../workspaceNavigation";

export type PageId = "overview" | "project" | "production" | "battery" | "revenue" | "costs" | "funding" | "tax"
  | "results" | "statements" | "debt" | "scenarios" | "history";

export interface Page {
  id: PageId;
  label: string;
  side: "inputs" | "results";
  /** First place opened by the page link, then the other parts of the page. */
  parts: ReadonlyArray<{ destination: WorkspaceDestination; label: string }>;
  /** Overview: what this page holds. */
  holds?: string;
}

const PAGES: readonly Page[] = [
  { id: "overview", label: "Overview", side: "inputs", parts: [{ destination: "overview", label: "Overview" }] },
  { id: "project", label: "Project", side: "inputs", holds: "Name, country, power, dates and years", parts: [{ destination: "inputs/project", label: "Project" }] },
  { id: "production", label: "Production", side: "inputs", holds: "Hours, losses and ageing", parts: [{ destination: "inputs/technical", label: "Production" }] },
  { id: "battery", label: "Battery", side: "inputs", holds: "Power, energy, hours and prices", parts: [{ destination: "inputs/technical", label: "Battery" }] },
  { id: "revenue", label: "Revenue", side: "inputs", holds: "Contracts, market prices and certificates", parts: [{ destination: "inputs/revenue", label: "Revenue" }] },
  { id: "costs", label: "Costs", side: "inputs", holds: "Building and running costs", parts: [
    { destination: "inputs/capex", label: "Building costs" }, { destination: "inputs/capex/monthly", label: "Building costs by month" },
    { destination: "inputs/opex", label: "Running costs" }, { destination: "inputs/opex/years", label: "Running costs by year" }] },
  { id: "funding", label: "Funding", side: "inputs", holds: "Senior loan, shareholder loan and capital", parts: [{ destination: "financing", label: "Funding" }] },
  { id: "tax", label: "Tax", side: "inputs", holds: "Profit tax, losses and interest limit", parts: [{ destination: "inputs/tax", label: "Tax" }] },
  { id: "results", label: "Results", side: "results", parts: [{ destination: "results", label: "Results" }] },
  { id: "statements", label: "Statements", side: "results", parts: [{ destination: "statements", label: "Statements" }] },
  { id: "debt", label: "Debt", side: "results", parts: [{ destination: "debt-metrics", label: "Debt" }] },
  { id: "scenarios", label: "Scenarios", side: "results", parts: [{ destination: "scenarios", label: "Scenarios" }, { destination: "analysis", label: "Sensitivity and what-if" }] },
  { id: "history", label: "History", side: "results", parts: [
    { destination: "history", label: "Runs" }, { destination: "diagnostics", label: "Model checks" }, { destination: "trust", label: "Certificate" }] },
];

const isStorage = (technology: string) => technology.trim().toLowerCase() === "storage";

export function pagesFor(technology: string): Page[] {
  return PAGES.filter((p) => (isStorage(technology) ? p.id !== "production" && p.id !== "revenue" : p.id !== "battery"));
}

/** The page a place belongs to. `#inputs` alone (the old long page) opens Project. */
export function pageOf(destination: WorkspaceDestination, technology: string): PageId {
  const route = workspaceRoute(destination);
  if (route.section === "inputs") {
    switch (route.input) {
      case "capex": case "opex": return "costs";
      case "tax": return "tax";
      case "revenue": return isStorage(technology) ? "battery" : "revenue";
      case "technical": return isStorage(technology) ? "battery" : "production";
      default: return "project";
    }
  }
  switch (route.section) {
    case "financing": return "funding";
    case "debt-metrics": return "debt";
    case "analysis": return "scenarios";
    case "diagnostics": case "trust": case "history": return "history";
    default: return route.section;
  }
}

const PROJECT_PAGE_FIELDS = new Set(["capacity_mw", "cod_date", "construction_months", "horizon_years"].map((k) => `project_setup.technical.${k}`));

/** The page that shows a field. Also used to link a refused value to its page. */
export function pageOfField(fieldId: string, technology: string): PageId {
  if (fieldId.startsWith("project_setup.bess.")) return "funding";      // how a battery is funded; its other parts have no field of their own
  if (fieldId.startsWith("project_setup.technical.") && !PROJECT_PAGE_FIELDS.has(fieldId)) return isStorage(technology) ? "battery" : "production";
  if (fieldId.startsWith("project_setup.")) return "project";
  if (fieldId.startsWith("revenue.")) return isStorage(technology) ? "battery" : "revenue";
  if (/^(capex|opex)\b/.test(fieldId)) return "costs";
  if (fieldId.startsWith("tax.")) return "tax";
  if (fieldId.startsWith("debt.")) return "funding";
  return "project";
}

/** Grid sections by page, for rows without a stored field id. */
export function pageOfGridSection(sectionId: string, technology: string): PageId {
  return pageOfField(sectionId.replace("-", "."), technology);
}

const SECTION_PAGE: Record<string, PageId> = { ppa: "revenue", capex: "costs", opex: "costs", profile: "costs", financing: "funding", equity_shl: "funding" };
/** The page of a pending change. */
export const pageOfEdit = (edit: { section: string; key: string }, technology: string): PageId =>
  edit.section === "inputs" ? pageOfField(edit.key, technology) : SECTION_PAGE[edit.section] ?? "project";

export const pageLabel = (id: PageId): string => PAGES.find((p) => p.id === id)?.label ?? id;
export const pageDestination = (id: PageId): WorkspaceDestination => PAGES.find((p) => p.id === id)?.parts[0].destination ?? "overview";
export type { WorkspaceRoute };
