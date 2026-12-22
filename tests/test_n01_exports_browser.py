"""N-01 in real Chromium: the copied and downloaded analysis tables are plain tables and equal what the page shows. Synthetic data only."""
from __future__ import annotations

import csv
import json

from tests.model_react_rcm_analysis_acceptance import HDR, an_session, open_tool  # noqa: F401
from tests.test_model_workspace_consolidation_browser import rcm_react_flag  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401

LOAN = ["Senior loan", "Last repayment"]
TREATMENT = ["Loan treatment", "Loan treatment explained"]


def read(page, tmp_path, button):
    with page.expect_download() as info:
        page.locator(button).click()
    path = tmp_path / info.value.suggested_filename
    info.value.save_as(path)
    text = path.read_text(encoding="utf-8")
    rows = list(csv.reader(text.splitlines(), strict=True))
    assert len(rows) == len(text.splitlines()), "one line per row"
    assert len({len(r) for r in rows}) == 1, "every row has every column"
    return text, rows


def copied(page, button):
    page.evaluate("() => { window.__copied = null; navigator.clipboard.writeText = async (t) => { window.__copied = t; }; }")
    page.locator(button).click()
    page.wait_for_function("() => window.__copied !== null")
    return [line.split("\t") for line in page.evaluate("() => window.__copied").split("\n")]


def calculate(page, base, record, mode=None):
    open_tool(page, base, record.project_code, "sensitivity")
    if mode:
        page.locator(f"[data-sens-mode='{mode}']").click()
    with page.expect_response(lambda r: "/analysis/sensitivity/" in r.url and r.request.method != "OPTIONS" and ("strip" in r.url or "matrix" in r.url), timeout=240000) as info:
        page.locator("[data-sens-run='true']").click()
    page.wait_for_selector(f"[data-{mode or 'strip'}-table='true']", timeout=240000)
    return info.value.json()


def test_the_strip_file_is_one_plain_table_equal_to_the_page_and_to_each_case(live_server, an_session, tmp_path):  # noqa: F811
    _context, page, record, errors = an_session("n01-csv-strip")
    body = calculate(page, live_server, record)
    text, rows = read(page, tmp_path, "[data-download-csv='true']")
    head = rows[0]
    assert head[:2] == ["Case", "Status"] and head[2].startswith("Driver input: ") and head[3:5] == LOAN and head[-2:] == TREATMENT
    assert len(rows) == 1 + len(body["rows"]) and '"' in text, "values with a comma are quoted"
    for row, case in zip(rows[1:], body["rows"]):
        record_ = dict(zip(head, row))
        shown = page.locator(f"[data-strip-row='{case['label']}']")
        assert (record_["Case"], record_["Status"]) == (case["label"], "OK")
        assert record_["Senior loan"] == case["debt"]["loan"] == f"{case['debt']['loan_keur']:,.0f} kEUR" == shown.locator("[data-case-loan]").inner_text()
        assert record_["Last repayment"] == case["debt"]["last_repayment"] == shown.locator("[data-case-last-repayment]").inner_text()
        assert row[5:-2] == [case["values"][c["key"]]["display"] for c in body["columns"]]
        for value, column in zip(row[5:-2], body["columns"]):
            assert shown.locator(f"[data-kpi='{column['key']}']").inner_text().startswith(value)
        assert record_["Loan treatment"] == "Loan recalculated in every case" and "not a stress test" in record_["Loan treatment explained"]
    assert next(r for r in rows if r[0] == "Base")[1] == "OK"
    assert copied(page, "[data-copy-table='true']") == rows
    assert errors == []


def test_failed_missing_no_loan_and_unpaid_cases_stay_words_in_the_file(live_server, an_session, tmp_path):  # noqa: F811
    """The server's own display of the four cases (``debt_view``), put in the reply of a real calculation."""
    from app.services.case_debt import case_debt, debt_view
    from tests.test_n01_loan_in_cases import _loan_result
    none = {"financing_evidence": {"senior_debt_evidence": {"status": "NOT_APPLICABLE_NO_SENIOR"}}}
    unpaid = _loan_result(actual_payoff_date=None, payoff_status="NOT_EXTINGUISHED_AT_CONTRACTUAL_MATURITY")
    cases = [debt_view({"error": "X"}), debt_view({"debt": case_debt(none)}), debt_view({"debt": case_debt({})}), debt_view({"debt": case_debt(unpaid)})]
    _context, page, record, _errors = an_session("n01-csv-words")

    def change(route):
        reply = route.fetch()
        body = reply.json()
        for row, debt in zip([r for r in body["rows"] if not r["is_base"]], cases):
            row["debt"] = debt
            if debt["status"] == "FAILED":
                row.update(status="FAILED", reason='The model, as asked, did not "complete"', values={})
        route.fulfill(response=reply, body=json.dumps(body))
    page.route("**/analysis/sensitivity/strip*", change)
    calculate(page, live_server, record)
    _text, rows = read(page, tmp_path, "[data-download-csv='true']")
    others = [dict(zip(rows[0], r)) for r in rows[1:] if r[0] != "Base"]
    assert [(o["Status"], o["Senior loan"], o["Last repayment"], o["Loan treatment"]) for o in others] == [
        ("FAILED", "Failed", "Failed", "Failed"), ("OK", "No loan", "No loan", "No senior loan"),
        ("OK", "Not available", "Not available", "Loan treatment not available"), ("OK", "100 kEUR", "Not fully repaid", "Loan recalculated in every case")]
    assert set(rows[1:][0][5:-2]) == {"—"}, "a failed case has no figures, and no zero"


def test_the_matrix_file_is_a_plain_grid_and_the_loans_have_their_own_file(live_server, an_session, tmp_path):  # noqa: F811
    _context, page, record, errors = an_session("n01-csv-matrix")
    matrix = calculate(page, live_server, record, "matrix")["matrix"]
    _text, grid = read(page, tmp_path, "[data-download-csv='true']")
    a, b = matrix["driver_a"], matrix["driver_b"]
    assert grid[0] == [f"{b['label']} ↓ / {a['label']} →", *[level["label"] for level in a["levels"]]]
    assert [r[1:] for r in grid[1:]] == [[c["display"] for c in row] for row in matrix["rows"]]
    assert copied(page, "[data-copy-table='true']") == grid
    _text, loans = read(page, tmp_path, "[data-download-loans='true']")
    assert loans[0] == [b["label"], a["label"], "Status", *LOAN, "Min DSCR", *TREATMENT]
    cells = [c for row in matrix["rows"] for c in row]
    assert len(loans) == 1 + len(cells)
    for row, cell in zip(loans[1:], cells):
        debt = cell["debt"]
        assert row == [b["levels"][cell["j"]]["label"], a["levels"][cell["i"]]["label"], "OK", debt["loan"], debt["last_repayment"], debt["min_dscr"],
                       debt["treatment_label"], debt["treatment_text"]]
        shown = page.locator(f"[data-loan-cell='{cell['i']},{cell['j']}']").inner_text()
        assert all(value in shown for value in (debt["loan"], debt["last_repayment"], debt["min_dscr"]))
    assert copied(page, "[data-copy-loans='true']") == loans
    assert errors == []

