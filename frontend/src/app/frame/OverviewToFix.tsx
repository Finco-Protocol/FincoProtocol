// B1a: the start page of the new workspace: what needs attention, and where each input lives. It repeats saved texts and server
// messages; it derives nothing.
import { useMemo } from "react";
import { useChanges } from "../editing/ChangesProvider";
import type { InputsPayload, WorkspacePayload } from "../types";
import { useDirtyTotal } from "../workflow/workflowShared";
import type { WorkspaceDestination } from "../workspaceNavigation";
import { outsideList } from "./count";
import { pageDestination, pageLabel, pageOfEdit, pageOfField, pagesFor, type PageId } from "./pages";

interface Item { id: string; text: string; page: PageId }

const PAGE_OF_KEY = (key: string): PageId => key.startsWith("sheet-tax") ? "tax" : key.startsWith("cost-") || key === "capex-profile" ? "costs"
  : key.startsWith("bess-") ? "battery" : key.startsWith("revenue-") ? "revenue" : key.startsWith("scenario-") || key.startsWith("whatif") ? "scenarios"
    : key.startsWith("sheet-debt") ? "funding" : "project";

export function OverviewToFix({ workspace, inputs, onNavigate }: {
  workspace: WorkspacePayload; inputs: InputsPayload | null; onNavigate: (destination: WorkspaceDestination) => void;
}) {
  const technology = workspace.project.project_type;
  const changes = useChanges();
  const { breakdown } = useDirtyTotal();

  const items = useMemo<Item[]>(() => {
    const out: Item[] = changes.edits.filter((e) => e.error || e.conflict)
      .map((e) => ({ id: e.id, text: `${e.label}: ${e.error ?? e.conflict?.message}`, page: pageOfEdit(e, technology) }));
    if (workspace.financing_run_block) out.push({ id: "funding", text: workspace.financing_run_block.message, page: "funding" });
    const bank = workspace.bank_case_readiness;
    if (bank && bank.status === "BANK_CASE_SHORTFALL_BLOCKED" && bank.message) out.push({ id: "bank", text: bank.message, page: "revenue" });
    if (workspace.integrity?.status === "FAIL") {
      for (const [i, f] of workspace.integrity.failures.entries()) out.push({ id: `check-${f.id ?? i}`, text: `Check failed: ${f.title ?? f.id ?? "unnamed check"}`, page: "history" });
    }
    return out;
  }, [changes.edits, technology, workspace]);

  const unsaved = useMemo(() => {
    const by = new Map<PageId, number>();
    const add = (id: PageId, n: number) => by.set(id, (by.get(id) ?? 0) + n);
    changes.edits.forEach((e) => add(pageOfEdit(e, technology), 1));
    outsideList(breakdown, { profile: changes.bySection.profile > 0, contracts: changes.bySection.ppa > 0 }).forEach((e) => add(PAGE_OF_KEY(e.key), e.count));
    return by;
  }, [changes.edits, changes.bySection, breakdown, technology]);

  // The first saved values of each page, exactly as the server wrote them.
  const values = useMemo(() => {
    const by = new Map<PageId, string[]>();
    for (const section of inputs?.grid.sections ?? []) for (const category of section.categories) for (const row of category.rows) {
      if (!row.field_id || !row.value) continue;
      const id = pageOfField(row.field_id, technology);
      const list = by.get(id) ?? [];
      if (list.length < 3) list.push(`${row.label} ${row.value}${row.unit ? ` ${row.unit}` : ""}`);
      by.set(id, list);
    }
    return by;
  }, [inputs, technology]);

  const open = (destination: WorkspaceDestination) => (event: React.MouseEvent) => { event.preventDefault(); onNavigate(destination); };
  return (
    <>
      <section className="wsf-panel" aria-labelledby="wsf-fix" data-overview-to-fix={items.length}>
        <h2 id="wsf-fix">To fix</h2>
        {items.length === 0 ? <p>Nothing to fix.</p> : <ul className="wsf-fix">{items.map((item) => (
          <li key={item.id} data-fix={item.id}><span>{item.text}</span> <a href={`#${item.page === "history" ? "diagnostics" : pageDestination(item.page)}`}
            onClick={open(item.page === "history" ? "diagnostics" : pageDestination(item.page))}>Open {pageLabel(item.page)}</a></li>))}</ul>}
      </section>
      <section className="wsf-panel" aria-labelledby="wsf-inputs">
        <h2 id="wsf-inputs">Inputs</h2>
        <p className="wsf-soft">Saved values. These are inputs, not results.</p>
        <ul className="wsf-pages">{pagesFor(technology).filter((p) => p.side === "inputs" && p.id !== "overview").map((p) => {
          const n = unsaved.get(p.id) ?? 0;
          const shown = values.get(p.id);
          return <li key={p.id} data-overview-page={p.id}>
            <a href={`#${p.parts[0].destination}`} onClick={open(p.parts[0].destination)}>{p.label}</a>
            <span>{shown?.length ? shown.join(" · ") : p.holds}</span>
            {n > 0 && <em>{n} not saved</em>}</li>;
        })}</ul>
      </section>
    </>
  );
}
