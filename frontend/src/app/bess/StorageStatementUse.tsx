import type { StorageCashDiagnosticPeriod, StorageStatementUse } from "../types";

export function StorageStatementUseBanner({ use }: { use?: StorageStatementUse }) {
  if (!use) return null;
  const failed = use.status === "DIAGNOSTIC_ONLY";
  return <p className={`rx-banner ${failed ? "rx-banner-fail" : "rx-banner-stale"}`}
    role={failed ? "alert" : "status"} data-storage-statement-use={use.status}>{use.message}</p>;
}

const amount = new Intl.NumberFormat("en", { maximumFractionDigits: 6 });
const money = (value: number | null) => value === null ? "Unavailable" : amount.format(value);

export function StorageCashDiagnostics({ use }: { use?: StorageStatementUse & { periods: StorageCashDiagnosticPeriod[] } }) {
  if (!use?.periods.length) return null;
  return <details className="rx-tech-details" data-storage-cash-diagnostics="true">
    <summary>Storage operating cash and balance differences</summary>
    <p className="rx-note">Amounts in kEUR. A period deficit is a cash flow; the balance-sheet difference is a closing amount. A zero closing cash balance does not prove a deficit was funded. These figures do not add or assume funding.</p>
    <div className="fm-table-wrap"><table className="fm-table">
      <thead><tr>{["Period end", "Cash after Senior, before reserve movements", "Deficit after reserve movements", "Signed distribution account release", "Cash passed to the shareholder waterfall", "Closing unrestricted cash", "Balance sheet difference (assets less liabilities and equity)"].map(label => <th key={label} scope="col">{label}</th>)}</tr></thead>
      <tbody>{use.periods.map(row => <tr key={row.period_index}>
        <th scope="row">{row.period_end ?? `Period ${row.period_index}`}</th>
        {[row.cash_before_reserves_keur, row.deficit_after_reserves_keur, row.signed_distribution_release_keur,
          row.cash_entering_shareholder_waterfall_keur, row.closing_unrestricted_cash_keur,
          row.reported_balance_residual_keur].map((value, i) => <td key={i}>{money(value)}</td>)}
      </tr>)}</tbody>
    </table></div>
  </details>;
}
