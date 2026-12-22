// N-08: search in the header. It lists the pages and the controls that can be changed now, goes to the page and puts the cursor in
// the control. It reads labels from the open editors and the existing read routes; it changes no value and sends no save.
import { useEffect, useId, useRef, useState } from "react";
import { fetchCostLines } from "../api";
import type { InputsPayload, SheetFieldsPayload } from "../types";
import type { WorkspaceDestination } from "../workspaceNavigation";
import { pageDestination, pageLabel, pageOfField, pagesFor, type PageId } from "./pages";
import { findEntries, uniqueEntries, type SearchEntry, type SearchTarget } from "./search";

const CONTROL = "input:not([type='hidden']):not([type='radio']), select, textarea";
let marks = 0;

const text = (el: Element | null | undefined) => (el?.textContent ?? "").replace(/\s+/g, " ").trim();

function labelOf(el: HTMLElement): string {
  const aria = el.getAttribute("aria-label");
  if (aria) return aria;
  const by = el.getAttribute("aria-labelledby");
  if (by) return by.split(/\s+/).map((id) => text(document.getElementById(id))).join(" ").trim();
  const label = (el as HTMLInputElement).labels?.[0];
  if (!label) return "";
  // The words of the label, without the choices or notes that sit inside it.
  const copy = label.cloneNode(true) as HTMLElement;
  copy.querySelectorAll("select, textarea, small, option, .rx-note, .rcm-reason, .wf-hint").forEach((n) => n.remove());
  return text(copy);
}

/** Hidden inside its own page (a closed part of a form), not merely on a page that is not shown now. */
function hiddenInPage(el: HTMLElement, page: HTMLElement): boolean {
  for (let node: HTMLElement | null = el; node && node !== page; node = node.parentElement) if (node.hidden || node.style.display === "none") return true;
  return false;
}

/** The controls of the open editors that can be changed now. */
function openControls(technology: string): SearchEntry[] {
  const out: SearchEntry[] = [];
  document.querySelectorAll<HTMLElement>("[data-search-page]").forEach((host) => {
    const page = host.dataset.searchPage as PageId;
    host.querySelectorAll<HTMLElement>("[data-open-row]").forEach((row) => {
      const name = row.closest<HTMLElement>("[data-row]")?.dataset.row ?? text(row.querySelector("strong"));
      if (name) out.push({ id: `contract:${name}`, label: name, where: `${pageLabel(page)}, contract`, words: ["contract"], target: { destination: pageDestination(page), by: { kind: "contract", id: name } } });
    });
    host.querySelectorAll<HTMLInputElement>(`${CONTROL}, [data-revenue-curves-editor] button`).forEach((el) => {
      if (el.matches(":disabled") || el.readOnly || el.closest("[data-edit-table], [role='dialog'], table[role='grid']") || hiddenInPage(el, host)) return;
      const field = el.dataset.fieldId;
      const label = field ? text(el.closest("tr")?.querySelector("th, td")) || labelOf(el) : el.tagName === "BUTTON" ? text(el) : labelOf(el);
      if (!label) return;
      const of = field ? pageOfField(field, technology) : page;
      if (!field && !el.dataset.searchMark) { marks += 1; el.dataset.searchMark = String(marks); }
      const section = text(el.closest("fieldset")?.querySelector("legend"));
      out.push({ id: field ? `field:${field}` : `mark:${el.dataset.searchMark}`, label, where: section && !field ? `${pageLabel(of)}, ${section}` : pageLabel(of),
        target: { destination: pageDestination(of), by: field ? { kind: "field", id: field } : { kind: "mark", id: el.dataset.searchMark ?? "" } } });
    });
  });
  return out;
}

const find = (by: NonNullable<SearchTarget["by"]>): HTMLElement | null => {
  const id = CSS.escape(by.id);
  const all = by.kind === "field" ? `[data-field-id="${id}"]` : by.kind === "line" ? `[data-line="${id}"] input, [data-line="${id}"] button, [data-base-row="${id}"] input`
    : by.kind === "mark" ? `[data-search-mark="${id}"]` : `[data-row="${id}"] [data-cell='name'], [data-open-row]`;
  const found = Array.from(document.querySelectorAll<HTMLElement>(all));
  return found.find((el) => !el.matches(":disabled") && el.tagName !== "OUTPUT"
    && (by.kind !== "contract" || el.dataset.cell === "name" || text(el.querySelector("strong")) === by.id)) ?? null;
};

/** Goes to the control once its page is drawn. Gives up quietly on the page itself: the control may have closed meanwhile. */
async function focusTarget(target: SearchTarget): Promise<boolean> {
  const end = Date.now() + 6000;
  while (Date.now() < end) {
    const el = target.by ? find(target.by) : document.querySelector<HTMLElement>(".wsf-title h1");
    if (el) {
      for (let d = el.closest("details"); d; d = d.parentElement?.closest("details") ?? null) d.open = true;
      if (el.getClientRects().length) {
        if (!target.by) el.tabIndex = -1;
        el.focus({ preventScroll: true });
        el.scrollIntoView({ block: "center" });
        return document.activeElement === el;
      }
    }
    await new Promise((r) => window.setTimeout(r, 60));
  }
  document.querySelector<HTMLElement>("#rx-main-content")?.focus();
  return false;
}

export function FrameSearch({ project, technology, inputs, projectFields, readOnly, onOpen, onNavigate }: {
  project: string; technology: string; inputs: InputsPayload | null; projectFields: SheetFieldsPayload | null; readOnly: boolean;
  /** The input pages are drawn (hidden) so that their controls can be listed. */
  onOpen: () => void; onNavigate: (destination: WorkspaceDestination) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [at, setAt] = useState(0);
  const [lines, setLines] = useState<SearchEntry[]>([]);
  const [controls, setControls] = useState<SearchEntry[]>([]);
  const [lost, setLost] = useState<string | null>(null);
  const uid = useId().replace(/:/g, "");
  const input = useRef<HTMLInputElement>(null);
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const keys = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k" && !document.querySelector('[aria-modal="true"]')) {
        event.preventDefault(); input.current?.focus(); input.current?.select();
      }
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, []);

  // Read once each time the search is opened; what is typed only filters.
  useEffect(() => {
    if (!open || readOnly) return undefined;
    let live = true;
    onOpen();
    const take = () => { if (live) setControls(openControls(technology)); };
    take();
    const timers = [300, 1000, 2500].map((ms) => window.setTimeout(take, ms));      // editors that are still loading
    void Promise.all((["capex", "opex"] as const).map(async (sheet) => {
      const read = await fetchCostLines(project, sheet);
      if (!read.ok || !read.lines) return [];
      return read.lines.filter((l) => l.active).map((l): SearchEntry => ({ id: `line:${l.sub_line_id}`, label: l.label,
        where: sheet === "capex" ? "Building costs" : "Running costs", words: [l.category], target: { destination: `inputs/${sheet}`, by: { kind: "line", id: l.sub_line_id } } }));
    })).then((all) => { if (live) setLines(all.flat()); }).catch(() => undefined);
    return () => { live = false; timers.forEach((t) => window.clearTimeout(t)); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, project, technology, readOnly]);

  const bases: SearchEntry[] = readOnly ? [] : (inputs?.grid.sections ?? []).flatMap((s) => s.categories.flatMap((c) => c.rows)).filter((r) => r.editable && /^(capex|opex)\./.test(r.field_id ?? ""))
    .map((r) => { const sheet = r.field_id.startsWith("capex") ? "capex" : "opex"; return { id: `line:${r.field_id}`, label: r.label, where: sheet === "capex" ? "Building costs" : "Running costs",
      target: { destination: `inputs/${sheet}`, by: { kind: "line", id: r.field_id } } }; });
  const pages: SearchEntry[] = pagesFor(technology).flatMap((p) => p.parts.map((part) => ({ id: `page:${part.destination}`, label: part.label,
    where: part.label === p.label ? "Page" : `Page, ${p.label}`, words: p.holds ? [p.holds] : [], target: { destination: part.destination } })));
  // Values of pages that are not drawn now. Costs, dates and curves have their own editors and are listed from those.
  const known = [...(inputs?.grid.sections ?? []).flatMap((s) => s.categories.flatMap((c) => c.rows)).filter((r) => r.editable && r.field_id).map((r) => ({ id: r.field_id, label: r.label })),
    ...(projectFields?.fields ?? []).filter((f) => f.binding_label === "bound").map((f) => ({ id: f.field_id, label: f.label }))];
  const rows: SearchEntry[] = readOnly ? [] : known.filter((r) => !/^(capex|opex)\.|construction_months|cod_date|co2_|\.configuration$|^project_setup\.bess\./.test(r.id))
    .map((r) => { const page = pageOfField(r.id, technology); return { id: `field:${r.id}`, label: r.label, where: pageLabel(page), target: { destination: pageDestination(page), by: { kind: "field" as const, id: r.id } } }; });
  const found = open ? findEntries(uniqueEntries([...pages, ...rows, ...(readOnly ? [] : [...controls, ...bases, ...lines])]), query) : [];
  const active = Math.min(at, Math.max(0, found.length - 1));

  const pick = (entry: SearchEntry | undefined) => {
    if (!entry) return;
    setOpen(false); setQuery(""); setLost(null);
    onNavigate(entry.target.destination);
    void focusTarget(entry.target).then((ok) => { if (!ok && entry.target.by) setLost(`${entry.label} is on this page but cannot be changed now.`); });
  };
  const keys = (event: React.KeyboardEvent) => {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault(); setOpen(true);
      if (found.length) setAt((active + (event.key === "ArrowDown" ? 1 : found.length - 1)) % found.length);
    } else if (event.key === "Enter") { event.preventDefault(); pick(found[active]); }
    else if (event.key === "Escape") { event.stopPropagation(); setQuery(""); setOpen(false); }
  };
  const list = `${uid}-list`;
  return (
    <div className="wsf-search" ref={root} role="search" onBlur={(e) => { if (!root.current?.contains(e.relatedTarget as Node | null)) setOpen(false); }}>
      <input ref={input} type="text" role="combobox" autoComplete="off" spellCheck={false} aria-label="Search values and pages" placeholder="Search" title="Ctrl+K" value={query}
        aria-expanded={open && query.trim() !== ""} aria-controls={list} aria-autocomplete="list" aria-activedescendant={open && found.length ? `${uid}-${active}` : undefined} data-frame-search="true"
        onFocus={() => setOpen(true)} onKeyDown={keys} onChange={(e) => { setQuery(e.target.value); setAt(0); setOpen(true); setLost(null); }} />
      {open && query.trim() !== "" && <div className="wsf-found">
        <ul id={list} role="listbox" aria-label="Found">{found.map((entry, i) => (
          <li key={entry.id} id={`${uid}-${i}`} role="option" aria-selected={i === active} data-found={entry.id} onMouseDown={(e) => e.preventDefault()} onClick={() => pick(entry)}>
            <span>{entry.label}</span> <small>{entry.where}</small></li>))}</ul>
        {found.length === 0 && <p data-found-none="true">Nothing found for “{query.trim()}”.</p>}
      </div>}
      <span className="fm-sr-only" role="status">{open && query.trim() !== "" ? (found.length ? `${found.length} found` : "Nothing found") : ""}</span>
      {lost && <p className="wsf-found" role="status" data-search-lost="true">{lost}</p>}
    </div>
  );
}
