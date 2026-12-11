// FINCO61 — the ONE Save review.  Opened by the header "Save changes"; it replaces the inline Changes panel.
//
// Presentational only: the staged set comes from the single pending-change store (live, never a copied array), and the one confirmation calls
// the existing atomic Save All handler the shell owns.  Opening, cancelling, undoing and discarding never issue a request.  Specialised editors
// whose documents are saved by their own writers are listed as "Saved separately" instead of being pretended into this save.
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import "../../styles/ws2-editing.css";
import { EDIT_SECTIONS, SECTION_LABEL, type EditSection, type PendingEdit } from "./pendingEdits";
import type { BalancingReading, BalancingResolution } from "./balancingBasis";
import { balancingConflictKeys, BALANCING_CHOOSE_ONE } from "./balancingBasis";

/** Review-level wording for each domain (the store's own labels stay for other uses). */
const DOMAIN_LABEL: Record<EditSection, string> = {
  inputs: "Project, technical & revenue", ppa: "Revenue & PPA contracts", capex: "CAPEX", opex: "OPEX", financing: "Financing",
  equity_shl: "Sponsor equity & shareholder loan", profile: "CAPEX monthly profile",
};

export interface SeparateEditor { key: string; name: string; count: number; blocking: boolean; hint: string }
export interface ReviewIssue { kind: "balancing" | "rejected" | "stale" | "unknown"; message: string; code?: string }

export interface ReviewChangesModalProps {
  edits: readonly PendingEdit[];
  total: number;
  canUndo: boolean;
  canRedo: boolean;
  saving: boolean;
  /** Reason the single confirmation is unavailable, or `null` when it can be pressed. */
  blockedReason: string | null;
  separate: readonly SeparateEditor[];
  issue: ReviewIssue | null;
  balancing: BalancingReading | null;
  resolutions: readonly BalancingResolution[];
  confirmLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
  onRevert: (id: string) => void;
  onRevertSection: (section: EditSection) => void;
  onUndo: () => void;
  onRedo: () => void;
  onDiscardAll: () => void;
  onResolve: (resolution: BalancingResolution) => void;
  onFocusField: (fieldId: string) => void;
}

const FOCUSABLE = "button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary, [tabindex]:not([tabindex='-1'])";

function valueText(text: string, unit: string): ReactNode {
  // Missing is not zero: an empty draft or baseline shows as an em dash, a typed 0 shows as 0.
  return <>{text === "" ? "—" : text}{unit ? ` ${unit}` : ""}</>;
}

export function ReviewChangesModal(props: ReviewChangesModalProps) {
  const { edits, total, saving, blockedReason, separate, issue, balancing, resolutions } = props;
  const titleId = useId();
  const descId = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const [confirmDiscard, setConfirmDiscard] = useState(false);

  useEffect(() => {
    opener.current = document.activeElement as HTMLElement | null;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    // Initial focus: the dialog itself (title is read first), so a keystroke cannot trigger Save.
    rootRef.current?.focus();
    return () => { document.body.style.overflow = previous; const target = opener.current; if (target && document.contains(target)) target.focus(); };
  }, []);

  // A server refusal moves focus to the first offending row (or the issue itself); nothing else steals focus on re-render.
  useEffect(() => {
    if (!issue) return;
    const target = rootRef.current?.querySelector<HTMLElement>("[data-review-issue='true']");
    target?.focus();
  }, [issue]);

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      if (confirmDiscard) { setConfirmDiscard(false); return; }
      if (!saving) props.onCancel();
      return;
    }
    if (event.key !== "Tab") return;
    const focusable = Array.from(rootRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []).filter((el) => el.offsetParent !== null || el === document.activeElement);
    if (!focusable.length) { event.preventDefault(); return; }
    const first = focusable[0], last = focusable[focusable.length - 1];
    const active = document.activeElement;
    if (event.shiftKey && (active === first || active === rootRef.current)) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && active === last) { event.preventDefault(); first.focus(); }
  };

  const grouped = EDIT_SECTIONS.map((section) => ({ section, rows: edits.filter((e) => e.section === section) })).filter((g) => g.rows.length > 0);
  const conflictKeys = new Set(balancing ? balancingConflictKeys(balancing) : []);
  const showResolutions = !!balancing && balancing.state !== "none";

  return (
    <div className="ws2-review-backdrop" data-review-backdrop="true" onKeyDown={onKeyDown}>
      <div ref={rootRef} className="ws2-review" role="dialog" aria-modal="true" aria-labelledby={titleId} aria-describedby={descId} tabIndex={-1}
           data-review-modal="true" data-changes-drawer="open" data-review-count={total}>
        <header className="ws2-review-head">
          <h2 id={titleId}>Review changes ({total})</h2>
          <p id={descId} className="ws2-review-note">Saving does not run the model.</p>
        </header>

        <div className="ws2-review-body" data-review-body="true">
          {issue && (
            <div className="ws2-review-issue" role="alert" tabIndex={-1} data-review-issue="true" data-review-issue-kind={issue.kind}>
              <strong>{issue.kind === "balancing" ? BALANCING_CHOOSE_ONE : issue.message}</strong>
              <p>{issue.kind === "unknown"
                ? "Whether the save was applied is not confirmed yet. Your changes are kept; confirm again to check — the same request is repeated safely."
                : "Nothing was saved. Your changes are retained."}</p>
              {issue.kind !== "balancing" ? null : <p>{issue.message}</p>}
              {(issue.code || issue.message) && (
                <details className="ws2-review-diag"><summary>Technical details</summary><code>{issue.code ? `${issue.code}: ` : ""}{issue.message}</code></details>
              )}
            </div>
          )}

          {showResolutions && balancing && (
            <div className="ws2-review-resolve" data-review-balancing="true">
              <p className="ws2-review-note">{balancing.state === "proven" ? BALANCING_CHOOSE_ONE : "The server reported both balancing methods as nonzero. Setting the unused method to 0 is staged here and is not saved until you confirm."}</p>
              <div className="ws2-review-resolve-actions">
                {resolutions.map((r) => (
                  <button key={r.keep} type="button" className="fm-btn" data-balancing-keep={r.keep} onClick={() => props.onResolve(r)} disabled={saving}>{r.label}</button>
                ))}
                <button type="button" className="fm-btn" data-balancing-focus="true" onClick={() => props.onFocusField(balancing.pct.fieldId)} disabled={saving}>Edit in Revenue</button>
              </div>
            </div>
          )}

          {total === 0 && separate.length === 0 && <p role="status" className="ws2-review-note">No pending changes.</p>}

          {grouped.map(({ section, rows }) => (
            <section key={section} className="ws2-review-group" data-changes-section={section} aria-label={DOMAIN_LABEL[section]}>
              <h3>{DOMAIN_LABEL[section] ?? SECTION_LABEL[section]} <span className="ws2-changes-badge">{rows.length}</span>
                <button type="button" className="fm-btn" onClick={() => props.onRevertSection(section)} disabled={saving} aria-label={`Undo all ${DOMAIN_LABEL[section]} changes`}>Undo section</button>
              </h3>
              <ul>
                {rows.map((edit) => (
                  <li key={edit.id} className="ws2-change" data-change-id={edit.id} data-conflict={edit.conflict?.code} data-invalid={edit.error ? "true" : undefined}
                      data-review-conflict={conflictKeys.has(edit.key) ? "true" : undefined}>
                    <div className="ws2-change-main">
                      <span className="ws2-change-label">{edit.label}</span>
                      <span className="ws2-change-values">
                        <del aria-label="Saved value">{valueText(edit.meta?.displayBaseline ?? edit.baseline, edit.unit)}</del>
                        <span aria-hidden="true"> → </span>
                        <ins aria-label="New value">{valueText(edit.meta?.displayValue ?? edit.value, edit.unit)}</ins>
                      </span>
                      {conflictKeys.has(edit.key) && <span className="ws2-change-flag" role="note">Conflicts with the other balancing method. Set one to 0.</span>}
                      {edit.error && <span className="ws2-change-flag" role="note">Invalid: {edit.error}</span>}
                      {edit.conflict && <span className="ws2-change-flag" role="note" data-conflict-code={edit.conflict.code}>Conflict: {edit.conflict.message}{edit.conflict.serverValue !== undefined ? ` Current saved value: ${edit.conflict.serverValue}${edit.unit ? ` ${edit.unit}` : ""}.` : ""}</span>}
                    </div>
                    <button type="button" className="fm-btn ws2-change-undo" onClick={() => props.onRevert(edit.id)} disabled={saving} aria-label={`Undo change to ${edit.label}`}>Undo</button>
                  </li>
                ))}
              </ul>
            </section>
          ))}

          {separate.length > 0 && (
            <section className="ws2-review-group ws2-review-separate" data-review-separate="true" aria-label="Saved separately">
              <h3>Saved separately <span className="ws2-changes-badge">{separate.reduce((s, e) => s + e.count, 0)}</span></h3>
              <p className="ws2-review-note">These editors have their own save. They are not part of this save{separate.some((e) => e.blocking) ? " and must be saved or discarded in their own editor first" : ""}.</p>
              <ul>
                {separate.map((e) => (
                  <li key={e.key} className="ws2-change" data-separate-key={e.key} data-separate-blocking={e.blocking ? "true" : undefined}>
                    <div className="ws2-change-main">
                      <span className="ws2-change-label">{e.name}</span>
                      <span className="ws2-change-values">{e.count > 0 ? `${e.count} unsaved edit${e.count === 1 ? "" : "s"}` : "Save or change in progress"} · {e.blocking ? "action required" : "saved with its own button"}</span>
                      <span className="ws2-review-note">{e.hint}</span>
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>

        <footer className="ws2-review-foot" data-review-footer="true">
          {blockedReason && <p className="ws2-review-blocked" role="note" data-save-all-reason="true" id={`${descId}-why`}>{blockedReason}</p>}
          {confirmDiscard ? (
            <div className="ws2-review-discard" role="group" aria-label="Confirm discard">
              <span>Remove all {total} staged change{total === 1 ? "" : "s"}? This cannot be undone here.</span>
              <button type="button" className="fm-btn" onClick={() => setConfirmDiscard(false)}>Keep changes</button>
              <button type="button" className="fm-btn wf-btn-danger" data-review-discard-confirm="true" onClick={() => { setConfirmDiscard(false); props.onDiscardAll(); }}>Discard all</button>
            </div>
          ) : (
            <div className="ws2-review-actions">
              <div className="ws2-review-tools">
                <button type="button" className="fm-btn" disabled={!props.canUndo || saving} onClick={props.onUndo}>Undo last</button>
                <button type="button" className="fm-btn" disabled={!props.canRedo || saving} onClick={props.onRedo}>Redo</button>
                <button type="button" className="fm-btn" data-changes-discard-all="true" disabled={total === 0 || saving} onClick={() => setConfirmDiscard(true)}>Discard all…</button>
              </div>
              <div className="ws2-review-primary">
                <button type="button" className="fm-btn" data-review-cancel="true" onClick={props.onCancel} disabled={saving}>Cancel</button>
                <button ref={confirmRef} type="button" className="fm-btn fm-btn-primary" data-save-all="true" data-review-confirm="true"
                        disabled={saving || blockedReason !== null || total === 0}
                        aria-describedby={blockedReason ? `${descId}-why` : undefined} onClick={props.onConfirm}>
                  {saving ? "Saving…" : props.confirmLabel}
                </button>
              </div>
            </div>
          )}
        </footer>
      </div>
    </div>
  );
}
