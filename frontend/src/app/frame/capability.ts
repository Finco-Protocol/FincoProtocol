// B2: how the server saves this project, as an explicit state, and what one press of Save will therefore do. Pure: no React, no network.
// "Not known yet" and "could not be read" are states of their own. They are never taken for an older server, because that would
// save the pages one after the other where the user was promised all or nothing.
import type { SaveAllCapability } from "../editing/saveAll";

export type SaveSupport =
  /** The server was not heard yet for the project, version and scenario on the screen. */
  | { state: "loading" }
  /** It stores the listed documents and the changed fields in one request. */
  | { state: "together"; capability: SaveAllCapability }
  /** It answered, and it does not know the one Save: every editor keeps its own request, in a fixed order. */
  | { state: "in_order"; capability: SaveAllCapability | null }
  /** It says that this project cannot be saved. */
  | { state: "refused"; capability: SaveAllCapability; reason: string }
  /** No answer, or one that cannot be understood. */
  | { state: "failed" };

const isText = (v: unknown): v is string => typeof v === "string" && v !== "";

/** Reads the workspace answer for `project`; anything unexpected is "failed", never a guess. */
export function readSupport(payload: unknown, project: string): SaveSupport {
  const answer = payload as { ok?: unknown; project?: { code?: unknown }; save_all?: unknown } | null;
  if (!answer || answer.ok !== true || answer.project?.code !== project) return { state: "failed" };
  if (answer.save_all === undefined || answer.save_all === null) return { state: "in_order", capability: null };
  const capability = answer.save_all as SaveAllCapability;
  if (typeof capability !== "object" || typeof capability.available !== "boolean") return { state: "failed" };
  if (!capability.available) return { state: "refused", capability, reason: isText(capability.reason) ? capability.reason : "This project cannot be saved now." };
  if (!isText(capability.url) || !isText(capability.csrf_token)) return { state: "failed" };
  const offered: unknown = capability.workspace_documents;
  if (offered === undefined) return { state: "in_order", capability };
  return Array.isArray(offered) && offered.every(isText) ? { state: "together", capability } : { state: "failed" };
}

export const offeredBy = (support: SaveSupport): readonly string[] => (support.state === "together" ? support.capability.workspace_documents ?? [] : []);
/** What the staged changes need to be sent; null while that is not known. */
export const capabilityOf = (support: SaveSupport): SaveAllCapability | null => ("capability" in support ? support.capability : null);

export interface SavePlan {
  /** The parts that go in one request: stored completely or not at all. */
  together: string[];
  /** The requests after it, in their order. */
  after: string[];
  /** Unfinished entries that no Save sends. */
  left: string[];
}

const unique = (names: readonly string[]) => Array.from(new Set(names));

/** What to say before Save when one request cannot hold everything; null when it can. */
export function planText(plan: SavePlan): string | null {
  const together = unique(plan.together), requests = (together.length ? 1 : 0) + plan.after.length;
  const left = plan.left.length ? `Not part of this save: ${unique(plan.left).join(", ")}. Finish or cancel it on its page.` : "";
  if (requests < 2) return left || null;
  const steps = together.length === 1 ? `One after the other: ${[...together, ...plan.after].join(", ")}.` : together.length ? `First ${together.join(", ")} together, then one after the other: ${plan.after.join(", ")}.` : `One after the other: ${plan.after.join(", ")}.`;
  return `These changes cannot be saved in one step. ${steps} If one is refused, the ones before it stay saved.${left ? ` ${left}` : ""}`;
}
