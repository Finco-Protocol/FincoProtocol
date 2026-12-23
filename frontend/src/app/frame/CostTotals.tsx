// B1b: the foot of a cost table. The total is the server's: every line once, then the reserve over them. Group rows are never added to it.
import type { ReactNode } from "react";
import type { CostLineContingencyInfo } from "../types";

export function CostTotals({ sheet, total, typed, saved, show }: {
  sheet: "capex" | "opex"; total: CostLineContingencyInfo["page_total"] | null;
  /** Sum of the lines as typed, while something is not saved. */
  typed: string | null;
  /** Sum of the saved lines, for a project without a reserve. */
  saved: string | null;
  show: (value: string) => ReactNode;
}) {
  const row = (name: string, label: string, value: string, strong = false) => <tr className={strong ? "is-total" : undefined} data-cost-total={name}>
    <th scope="row">{label}</th><td className="num" data-exact={value}>{show(value)}</td></tr>;
  const table = (rows: ReactNode) => <table className="wsf-table wsf-cost-total" aria-label={sheet === "capex" ? "Total building costs" : "Total running costs"}><tbody>{rows}</tbody></table>;
  const all = sheet === "capex" ? "Total building costs" : "Total running costs, first year";
  if (typed !== null) return table(row("typed", sheet === "opex" ? "Cost lines as typed, without group amounts. The total is shown again after Save" : "Lines as typed. The total is shown again after Save", typed, true));
  if (total) return table(<>
    {row("lines", sheet === "capex" ? "All lines" : "All lines and group amounts, first year", String(total.lines_keur))}
    {row("reserve", total.reserve_pct !== null ? `Reserve for the unexpected, ${Number(total.reserve_pct.toFixed(4))} % of the row above` : "Reserve for the unexpected", String(total.reserve_keur))}
    {row("all", all, String(total.total_keur), true)}</>);
  return saved === null ? null : table(row("all", all, saved, true));
}
