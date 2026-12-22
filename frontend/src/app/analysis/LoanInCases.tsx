// N-01: what happened to the senior loan in each analysis case. Every value and sentence comes from the server, which reads the
// case's own run; nothing is calculated here.
import { copyTsv, downloadCsv } from "./shared";
import type { CaseDebt, DebtBasis, MatrixView } from "./types";

/** Said wherever a scenario is created, chosen or compared (no case is calculated there, so there is no server text to show). */
export const SCENARIO_LOAN_NOTE = "If the project has a senior loan, running a scenario works it out again from its values: the amount and the repayment plan. "
  + "Two senior loans entered in Funding keep their entered amounts and repayments. This is not a stress test of an agreed loan.";

export function DebtBasisNote({ basis }: { basis: DebtBasis | undefined }) {
  if (!basis) return null;
  return <p className="rx-note" data-debt-basis={basis.key}><strong>{basis.label}.</strong> {basis.text}</p>;
}

/** Last two columns of every exported table with loans: each row carries how its own case treated the loan. */
export const TREATMENT_COLUMNS = ["Loan treatment", "Loan treatment explained"];
export const treatmentCells = (d: CaseDebt | undefined): string[] => (d ? [d.treatment_label, d.treatment_text] : ["Not available", "Not available"]);

/** The loan table as copied and downloaded: one row per case, beside the matrix file, which stays one plain grid. */
export function matrixLoanRows(m: MatrixView): string[][] {
  return [[m.driver_b.label, m.driver_a.label, "Status", "Senior loan", "Last repayment", "Min DSCR", ...TREATMENT_COLUMNS],
    ...m.rows.flatMap((row, j) => row.map((c) => [m.driver_b.levels[j].label, m.driver_a.levels[c.i].label, c.status,
      c.debt?.loan ?? "Not available", c.debt?.last_repayment ?? "Not available",
      c.debt?.min_dscr ?? (c.debt && c.debt.status !== "DEBT" ? c.debt.loan : "Not available"), ...treatmentCells(c.debt)]))];
}

export function MatrixLoanTable({ matrix: m }: { matrix: MatrixView }) {
  return (
    <>
      <h4 className="rcm-h3">Senior loan in each case</h4>
      <div className="rcm-table-actions">
        <button type="button" className="rx-button rx-button-secondary" data-copy-loans="true" onClick={() => void copyTsv(matrixLoanRows(m))}>Copy loan table</button>
        <button type="button" className="rx-button rx-button-secondary" data-download-loans="true" onClick={() => downloadCsv("sensitivity-matrix-loans.csv", matrixLoanRows(m))}>Download loan CSV</button>
      </div>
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
