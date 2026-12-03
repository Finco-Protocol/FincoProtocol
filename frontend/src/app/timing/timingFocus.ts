/** FINCO53E-A: one pending "focus the construction start" intent from a delegated jump link (Assumptions grid, Project & Timeline).
 *
 *  Opening the collapsed timing section remounts ConstructionTiming, which shows its loading state until the construction-timing
 *  read answers.  Instead of polling for the start input for a fixed number of frames (which silently gave up when the read was
 *  slower), the jump records an intent for the current project; ConstructionTiming consumes it exactly once, after its start
 *  input is mounted and its read is ready.  The intent is dropped when the user moves focus elsewhere in the meantime, when the
 *  section is closed, and when the workspace route or project changes, so an ordinary reload or Save never moves focus. */

export const TIMING_FOCUS_EVENT = "finco:timing-focus";

interface Intent { project: string; origin: Element | null }
let pending: Intent | null = null;

/** Open the canonical timing section and ask for its start input to be focused once it is ready. */
export function requestTimingFocus(project: string): void {
  const section = document.getElementById("wf-inputs-timing");
  pending = { project, origin: document.activeElement };          // a later request supersedes an earlier one
  if (section instanceof HTMLDetailsElement && !section.open) section.open = true;
  section?.scrollIntoView({ block: "nearest" });
  window.dispatchEvent(new Event(TIMING_FOCUS_EVENT));             // an editor that is already ready focuses immediately
}

/** Drop the pending intent (for one project, or any). */
export function cancelTimingFocus(project?: string): void {
  if (!project || pending?.project === project) pending = null;
}

/** True exactly once per intent, for its own project, while focus is still where the user left it (the jump link or nothing). */
export function consumeTimingFocus(project: string): boolean {
  if (!pending || pending.project !== project) return false;
  const { origin } = pending;
  pending = null;
  const active = document.activeElement;
  return active === null || active === document.body || active === origin || (origin !== null && !origin.isConnected);
}
