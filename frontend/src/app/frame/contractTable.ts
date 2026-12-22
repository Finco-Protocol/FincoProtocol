// B1a: revenue contracts as rows of the shared table (pure). It maps cells to the fields of the existing contract draft and back;
// the draft, its checks and its writer stay in the contract editor.
import { formatDecimal, parseDecimal, shift } from "../editing/decimal";
import { toCanonical, toDisplay } from "../editing/percent";
import { newRevenueStream, type ContractModel, type StreamDraft } from "../workflow/ModelWorkflowValidation";
import { unitOf, type CellColumn, type PasteCheck } from "./paste";
import type { TableCell } from "./EditTable";

type Kind = "ppa" | "merchant" | "cfd";
type Quantity = "share" | "mwh" | "gwh" | "rest";
const LEFT = "Everything left";

export const contractColumns: readonly CellColumn[] = [
  { id: "name", label: "Contract", kind: "text", aliases: ["Name", "Contract name", "Ugovor"] },
  { id: "type", label: "Type", kind: "choice", aliases: ["Vrsta"], choices: [
    { value: "ppa", label: "PPA" }, { value: "merchant", label: "Market", aliases: ["Merchant", "Market sale"] }, { value: "cfd", label: "CfD", aliases: ["Two-way CfD"] }] },
  { id: "starts", label: "Starts", kind: "date", aliases: ["Start", "Start date"] },
  { id: "ends", label: "Ends", kind: "date", aliases: ["End", "End date"] },
  { id: "quantity", label: "Quantity", kind: "choice", choices: [
    { value: "share", label: "Share", aliases: ["Share, %", "%"] }, { value: "mwh", label: "MWh a year", aliases: ["MWh"] },
    { value: "gwh", label: "GWh a year", aliases: ["GWh"] }, { value: "rest", label: LEFT, aliases: ["Rest"] }] },
  { id: "amount", label: "Share, % or amount", kind: "number", units: ["%", "MWh", "GWh"], aliases: ["Share", "Share, %", "Share %", "Amount"] },
  { id: "price", label: "Price, €/MWh", kind: "number", units: ["€", "EUR", "€/MWh", "EUR/MWh"], aliases: ["Price", "Tariff"] },
  { id: "rise", label: "Rise, % a year", kind: "percent", units: ["%"], aliases: ["Rise", "Rise, %", "Indexation"] },
];

const isAnnual = (s: StreamDraft) => s.annual_amount.trim() !== "" || s.annual_unit !== "";
export const quantityOf = (s: StreamDraft): Quantity => isAnnual(s) ? (s.annual_unit === "GWh" ? "gwh" : "mwh")
  : s.type === "merchant" && (s.merchantVolume ?? (s.volume_share === "" ? "residual" : "share")) === "residual" ? "rest" : "share";
const percent = (ratio: string) => ratio.trim() === "" ? "" : toDisplay(ratio) ?? ratio;

/** The draft field behind a cell. */
export function fieldOf(stream: StreamDraft, columnId: string): keyof StreamDraft {
  switch (columnId) {
    case "name": return "id";
    case "type": return "type";
    case "starts": return "start_date";
    case "ends": return "end_date";
    case "price": return "price_eur_mwh";
    case "rise": return "indexation_rate";
    default: return isAnnual(stream) ? "annual_amount" : "volume_share";
  }
}

export function contractCells(model: ContractModel, i: number, problem: (field: string) => { error?: string; text?: string }): Record<string, TableCell> {
  const s = model.streams[i];
  const quantity = quantityOf(s);
  const cell = (columnId: string, value: string, more: Partial<TableCell> = {}): TableCell => {
    const p = more.fixed ? {} : problem(fieldOf(s, columnId));
    return { value: p.text ?? value, error: p.error, ...more };
  };
  const annualAllowed = s.type === "ppa" && !s.curve && model.version === 2;
  const quantities = s.type === "merchant" ? ["share", "rest"] : s.type === "cfd" ? ["share"] : ["share", "mwh", "gwh"];
  const labels = contractColumns.find((c) => c.id === "quantity")?.choices ?? [];
  return {
    name: cell("name", s.id),
    type: { value: s.type, fixed: !s.isNew, why: s.isNew ? undefined : "The type of a saved contract stays. Delete it and add another.", error: problem("reference_stream_id").error },
    starts: cell("starts", s.start_date),
    ends: cell("ends", s.end_date),
    quantity: { value: quantity, fixed: quantities.length === 1, choices: labels.filter((c) => quantities.includes(c.value))
      .map((c) => ({ value: c.value, label: c.label, disabled: (c.value === "mwh" || c.value === "gwh") && !annualAllowed })) },
    amount: quantity === "rest" ? { value: "", fixed: true, empty: "–", why: "Sells what the other contracts leave." }
      : cell("amount", quantity === "share" ? percent(s.volume_share) : s.annual_amount),
    price: cell("price", s.price_eur_mwh),
    rise: s.type === "cfd" ? { value: "", fixed: true, empty: "–", why: "A two-way CfD has a fixed strike." }
      : s.curve ? { value: "", fixed: true, empty: "–", why: "The price follows its own dates. See Details." } : cell("rise", percent(s.indexation_rate)),
  };
}

const typePatch = (kind: Kind): Partial<StreamDraft> => ({ type: kind, volume_share: "", annual_amount: "", annual_unit: "", curve: null,
  merchantVolume: kind === "merchant" ? "share" : undefined, reference_stream_id: kind === "cfd" ? "" : undefined, ...(kind === "cfd" ? { indexation_rate: "0" } : {}),
  ...(kind === "merchant" ? {} : { capture_rate: "" }) });

/** The draft change for one cell. `raw`: the text as typed or pasted; a unit in it must be the unit of this contract. `error`: the text is a number but not a possible one for this cell. */
export function contractChange(s: StreamDraft, columnId: string, value: string, raw = ""): { patch: Partial<StreamDraft>; field: keyof StreamDraft; error?: string } {
  const field = fieldOf(s, columnId);
  switch (columnId) {
    case "type": return { field, patch: value === "" || value === s.type ? {} : typePatch(value as Kind) };
    case "quantity": {
      if (value === "" || value === quantityOf(s)) return { field, patch: {} };
      // A unit change keeps the typed amount; going between a share and an amount starts empty, because one is never the other.
      if ((value === "mwh" || value === "gwh") && isAnnual(s)) return { field, patch: { annual_unit: value === "mwh" ? "MWh" : "GWh" } };
      return { field, patch: { volume_share: "", annual_amount: "", annual_unit: value === "mwh" ? "MWh" : value === "gwh" ? "GWh" : "",
        ...(s.type === "merchant" ? { merchantVolume: value === "rest" ? "residual" as const : "share" as const } : {}) } };
    }
    case "amount": {
      const unit = unitOf(raw), own = isAnnual(s) ? (s.annual_unit === "GWh" ? "GWh" : "MWh") : "%";
      if (unit !== null && unit.toLowerCase() !== own.toLowerCase()) {
        return { field, patch: { [field]: "" }, error: `${unit} does not match the quantity of this contract (${own}).` };
      }
      if (isAnnual(s) || value === "") return { field, patch: isAnnual(s) ? { annual_amount: value } : { volume_share: "" } };
      const ratio = toCanonical(value, ".");
      return ratio.ok ? { field, patch: { volume_share: ratio.canonical } } : { field, patch: { volume_share: "" }, error: "Use a share from 0 to 100." };
    }
    case "rise": {
      if (value === "") return { field, patch: { indexation_rate: "" } };
      const parsed = parseDecimal(value, ".");
      return { field, patch: { indexation_rate: parsed.ok ? formatDecimal({ negative: false, ...shift(parsed.integer, parsed.fraction, -2) }) : "" } };
    }
    default: return { field, patch: { [field]: value } };
  }
}

/** While a name is being typed it can be empty or equal to another contract. Which contracts follow it is then known only from here. */
export type RenameMemory = Map<string, { last: string; followers: ReadonlySet<string> }>;

/** A new name is followed by the contracts that refer to this row, also when the name passes through an empty or a taken one. */
export function renameContract(model: ContractModel, i: number, name: string, memory: RenameMemory): ContractModel {
  const keyOf = (k: number) => model.streams[k].uiKey ?? `#${k}`;
  const before = model.streams[i].id;
  const clear = before !== "" && model.streams.filter((s) => s.id === before).length === 1;
  const known = memory.get(keyOf(i));
  const followers: ReadonlySet<string> = clear
    ? new Set(model.streams.flatMap((s, k) => s.type === "cfd" && s.reference_stream_id === before ? [keyOf(k)] : []))
    : known?.last === before ? known.followers : new Set<string>();
  memory.set(keyOf(i), { last: name, followers });
  return { ...model, streams: model.streams.map((s, k) => k === i ? { ...s, id: name }
    : s.type === "cfd" && s.reference_stream_id === before && followers.has(keyOf(k)) ? { ...s, reference_stream_id: name } : s) };
}

/** Enters checked rows as one change, or nothing. `from`: first shown row to fill; null = the same name changes a contract, a new name adds one. */
export function contractsFromPaste(model: ContractModel, order: readonly number[], check: PasteCheck, from: number | null,
  window: { start: string; end: string } | null): { model: ContractModel; touched: string[] } | { problem: string } {
  let next = model;
  const names: RenameMemory = new Map();
  const touched: string[] = [];
  if (from === null) {
    const given = check.rows.map((r) => r.cells.name?.value ?? "");
    if (given.some((n) => n === "")) return { problem: `Row ${given.indexOf("") + 1} has no contract name.` };
    const twice = given.find((n, k) => given.indexOf(n) !== k);
    if (twice) return { problem: `${twice} is there twice.` };
  }
  for (const [r, row] of check.rows.entries()) {
    const value = (id: string) => row.cells[id]?.value ?? "";
    let i = from === null ? next.streams.findIndex((s) => s.id === value("name")) : order[from + r] ?? -1;
    if (i < 0) {
      if (from !== null) return { problem: "The rows go past the end of the table." };
      const kind = (value("type") || "ppa") as Kind;
      next = { ...next, streams: [...next.streams, { ...newRevenueStream(next.streams, window, kind), id: value("name") }], preservedKeys: [...next.preservedKeys, []] };
      i = next.streams.length - 1;
    }
    // The kind of contract and of quantity decide what the other cells mean, so they come first.
    for (const id of ["type", "quantity", "name", "starts", "ends", "amount", "price", "rise"]) {
      if (!check.columns.includes(id)) continue;
      const s = next.streams[i];
      const cell = contractCells(next, i, () => ({}))[id];
      const text = value(id);
      const label = contractColumns.find((c) => c.id === id)?.label ?? id;
      if (cell.fixed || cell.choices) {
        const same = text === "" || text === cell.value;
        if (same) continue;
        if (cell.fixed && id === "rise" && Number(text) === 0) continue;
        if (cell.fixed || !cell.choices?.some((c) => c.value === text && !c.disabled)) return { problem: `Row ${r + 1}: ${label} cannot be changed for ${s.id}.` };
      }
      if (id === "type" && text === "") continue;
      const { patch, field, error } = contractChange(s, id, text, row.cells[id]?.raw);
      if (error) return { problem: `Row ${r + 1}, ${label}: ${error}` };
      touched.push(`${i}.${field}`);
      next = id === "name" ? renameContract(next, i, text, names) : { ...next, streams: next.streams.map((x, k) => (k === i ? { ...x, ...patch } : x)) };
    }
  }
  if (next.streams.length > 24) return { problem: "A project can have at most 24 contracts." };
  return { model: next, touched };
}
