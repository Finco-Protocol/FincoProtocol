type StatementIntegrity = { status: string; failures?: ReadonlyArray<{ title?: string | null }> };

// Freshness is not financial integrity. Show the selected Run's evaluated checks,
// without replacing or recomputing any of its current or historical statement cells.
export function StatementIntegrityWarning({ integrity }: { integrity?: StatementIntegrity | null }) {
  if (integrity?.status !== "FAIL") return null;
  const titles = (integrity.failures ?? []).map((failure) => failure.title).filter(Boolean);
  return (
    <div className="rx-banner rx-banner-fail" role="alert" data-statement-integrity-fail="true">
      <strong>Model checks failed for this Run. Do not rely on these statements for a lender or investment decision.</strong>
      {titles.length > 0 && <p>Failed checks: {titles.join("; ")}.</p>}
      <p>The statement values below are the saved Run’s evidence, shown unchanged.</p>
    </div>
  );
}
