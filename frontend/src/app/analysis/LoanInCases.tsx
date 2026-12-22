// N-01: what happened to the senior loan in each analysis case. Every value and sentence comes from the server, which reads the
// case's own run; nothing is calculated here.
import type { CaseDebt, DebtBasis, MatrixView } from "./types";

/** Said wherever a scenario is created, chosen or compared (no case is calculated there, so there is no server text to show). */
export const SCENARIO_LOAN_NOTE = "Running a scenario works out the senior loan again from its values: the amount and the repayment plan. "
  + "Two senior loans entered in Funding keep their entered amounts and repayments. This is not a stress test of an agreed loan.";

export function DebtBasisNote({ basis }: { basis: DebtBasis | undefined }) {
  if (!basis) return null;
  return <p className="rx-note" data-debt-basis={basis.key}><strong>{basis.label}.</strong> {basis.text}</p>;
}

export const basisLine = (basis: DebtBasis): string[] => [basis.label, basis.text];
const cellText = (d: CaseDebt) => `${d.loan} · ${d.last_repayment}${d.min_dscr ? ` · ${d.min_dscr}` : ""}`;

/** The rows of the loan table, for the copied and downloaded matrix. */
export function matrixLoanRows(m: MatrixView): string[][] {
  return [[`Senior loan · last repayment · Min DSCR: ${m.driver_b.label} ↓ / ${m.driver_a.label} →`, ...m.driver_a.levels.map((l) => l.label)],
    ...m.rows.map((row, j) => [m.driver_b.levels[j].label, ...row.map((c) => (c.debt ? cellText(c.debt) : "Not available"))])];
}

export function MatrixLoanTable({ matrix: m }: { matrix: MatrixView }) {
  return (
    <>
      <h4 className="rcm-h3">Senior loan in each case</h4>
      <div className="rcm-scroll" tabIndex={0} role="region" aria-label="Senior loan in each case (scrolls horizontally)">
        <table className="rcm-table rcm-matrix" data-matrix-loans="true">
          <thead>
            <tr><th scope="col" className="rcm-sticky">{m.driver_b.label} ↓ · {m.driver_a.label} →</th>{m.driver_a.levels.map((l) => <th scope="col" key={l.value}>{l.label}</th>)}</tr>
          </thead>
          <tbody>
            {m.rows.map((row, j) => (
              <tr key={j}>
                <th scope="row" className="rcm-sticky">{m.driver_b.levels[j].label}</th>
                {row.map((c) => (
                  <td key={c.i} className="rcm-num" data-loan-cell={`${c.i},${c.j}`} data-loan-status={c.debt?.status ?? "MISSING"}>
                    {!c.debt ? "Not available" : c.debt.status !== "DEBT" ? c.debt.loan : <>{c.debt.loan}
                      <span className="rcm-delta">last repayment {c.debt.last_repayment}</span><span className="rcm-delta">Min DSCR {c.debt.min_dscr ?? "not available"}</span></>}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
