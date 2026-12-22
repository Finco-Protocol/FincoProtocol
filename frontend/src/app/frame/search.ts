// N-08: finding a value by its name (pure). It searches labels that the workspace shows and may change; it holds no value.
import type { WorkspaceDestination } from "../workspaceNavigation";

export interface SearchTarget {
  destination: WorkspaceDestination;
  /** Finds the control once its page is shown: a stored field, a cost line, a contract row, or a mark set on the control when it was listed. */
  by?: { kind: "field" | "line" | "contract" | "mark"; id: string };
}
export interface SearchEntry {
  id: string;
  label: string;
  /** Page and, when the same label occurs twice, its section. */
  where: string;
  words?: readonly string[];
  target: SearchTarget;
}

export const plain = (text: string) => text.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^\p{L}\p{N}%€]+/gu, " ").trim();

// Other names in use for the same thing. A group matches when the typed word is any of its names.
const SAME: ReadonlyArray<readonly string[]> = [
  ["capex", "building costs", "construction costs", "investment"], ["opex", "running costs", "operating costs"],
  ["cod", "commercial operation date", "start of operation"], ["ppa", "contract", "offtake", "tariff"], ["merchant", "market price", "spot", "curve"],
  ["cit", "profit tax", "corporate tax", "income tax"], ["shl", "shareholder loan"], ["dscr", "cover ratio", "coverage"], ["dsra", "reserve"],
  ["gearing", "leverage", "debt share"], ["degradation", "ageing"], ["availability", "losses"], ["co2", "certificates", "guarantees of origin", "carbon"],
  ["senior", "bank loan", "debt", "loan"], ["indexation", "escalation", "rise", "inflation"], ["capacity", "power", "mw"], ["hours", "yield", "production", "p50"],
  ["horizon", "project life", "years"], ["tenor", "loan term", "maturity"], ["battery", "bess", "storage"],
  ["limit the interest", "annual interest limit", "atad", "deductible"],
].map((group) => group.map(plain));

const has = (text: string, word: string) => ` ${text} `.includes(` ${word} `);

/** Best matches first: the start of the label, a word of the label, another name, the page. Every typed word must match somewhere. */
export function findEntries(entries: readonly SearchEntry[], query: string, limit = 12): SearchEntry[] {
  const typed = plain(query);
  if (typed === "") return [];
  const words = typed.split(" ");
  const scored = entries.map((entry, order) => {
    const label = plain(entry.label), other = plain([...(entry.words ?? []), entry.target.by?.id.replace(/[._]/g, " ") ?? ""].join(" ")), where = plain(entry.where);
    const names = SAME.filter((group) => group.some((name) => has(label, name) || has(other, name) || has(where, name))).flat().join(" ");
    let score = label === typed ? 0 : label.startsWith(typed) ? 1 : 0;
    if (score === 0 && label !== typed) {
      for (const word of words) {
        const at = ` ${label}`.includes(` ${word}`) ? 2 : ` ${other}`.includes(` ${word}`) ? 3 : ` ${names}`.includes(` ${word}`) ? 4 : ` ${where}`.includes(` ${word}`) ? 5 : 99;
        score = Math.max(score, at);
      }
    }
    return { entry, order, score };
  }).filter((s) => s.score < 99);
  return scored.sort((a, b) => a.score - b.score || a.order - b.order).slice(0, limit).map((s) => s.entry);
}

/** One entry per stored field: a field listed from two sources is still one control. */
export function uniqueEntries(entries: readonly SearchEntry[]): SearchEntry[] {
  const seen = new Set<string>();
  return entries.filter((e) => { const key = e.target.by?.kind === "field" ? `field:${e.target.by.id}` : e.id; if (seen.has(key)) return false; seen.add(key); return true; });
}
