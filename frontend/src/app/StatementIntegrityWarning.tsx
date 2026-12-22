import type { UnfundedCash } from "./types";

type StatementIntegrity = { status: string; failures?: ReadonlyArray<{ title?: string | null }>; first_unfunded_cash?: UnfundedCash };

/** Same sentence wherever a failed Run is shown; amounts and dates are the Run's own. */
export function FirstUnfundedCash({ item }: { item?: UnfundedCash | null }) {
  if (!item) return null;
  const amount = new Intl.NumberFormat("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(item.amount_keur);
  return <p data-first-unfunded-cash={item.period_end ?? ""}>First unfunded cash: <strong>{amount} kEUR</strong> on <strong>{item.period_end ?? "an undated period"}</strong>{item.periods > 1 ? ` (${item.periods} periods affected)` : ""}. The model has no approved source for it.</p>;
}

// Freshness is not financial integrity. Show the selected Run's evaluated checks,
// without replacing or recomputing any of its current or historical statement cells.
export function StatementIntegrityWarning({ integrity }: { integrity?: StatementIntegrity | null }) {
  if (integrity?.status !== "FAIL") return null;
  const titles = (integrity.failures ?? []).map((failure) => failure.title).filter(Boolean);
  return (
    <div className="rx-banner rx-banner-fail" role="alert" data-statement-integrity-fail="true">
      <strong>Model checks failed for this Run. Do not rely on these statements for a lender or investment decision.</strong>
      {titles.length > 0 && <p>Failed checks: {titles.join("; ")}.</p>}
      <FirstUnfundedCash item={integrity.first_unfunded_cash} />
      <p>The statement values below are the saved Run’s evidence, shown unchanged.</p>
    </div>
  );
}
