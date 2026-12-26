"""Corrections after #560: rounding of construction funding, the loan shown in the earlier reports, and the earlier Run page."""
from __future__ import annotations

import io
import json
import re
import sqlite3
from dataclasses import replace
from fractions import Fraction as F
from types import SimpleNamespace as N

import pytest

from app import project_factories as factories
from app.persistence import db
from app.persistence.workspace_repository import get_workspace_state
from app.services.production_waterfall_seam import execute_production_waterfall
from finco_core.construction.stage_b2 import FUNDING_ROUNDING_LIMIT_KEUR, FUNDING_ROUNDING_SHARE, funding_tolerance_keur
from tests.test_b2_one_save import USER as OWNER, _own_money, client, cost_lines, project  # noqa: F401 - fixture
from tests.test_no_senior_loan_earlier_runs import USER, _form, _old_project, web  # noqa: F401 - fixture


# ── rounding of construction funding, OD-FUND-ROUND-01/v1 ──────────────────────

@pytest.mark.parametrize("uses,missing,accepted", [
    (16851.0, F(3, 10**9), True), (16851.0, F(2, 10**8), False),       # one part in 1e12 of 16,851 kEUR is 1.69e-8 kEUR
    (5e6, F(9, 10**7), True), (5e6, F(2, 10**6), False),               # never more than 0.001 EUR
    (100.0, F(1, 10**8), False), (16851.0, F(1), False)])
def test_only_a_difference_within_the_limit_is_rounding(uses, missing, accepted):
    sources = float(F(uses) - missing)
    exact = F(uses) - F(sources)
    limit = min(F(FUNDING_ROUNDING_SHARE) * F(uses), F(FUNDING_ROUNDING_LIMIT_KEUR))
    assert (exact <= limit) is accepted                                # the rule, by exact arithmetic
    assert (sources >= uses - funding_tolerance_keur(uses, sources, 1e-9)) is accepted


@pytest.mark.parametrize("missing", [-5.0, 0.0, 5e-10])
def test_a_project_that_already_runs_keeps_its_own_tolerance(missing):
    assert funding_tolerance_keur(16851.0, 16851.0 - missing, 1e-9) == 1e-9


def _with_lines(client, share_capital):  # noqa: F811
    from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base as fold
    from app.workbook.input_set import ProjectInputSet
    record = project()
    lines = [{**line, "amount_keur": repr((float(line["amount_keur"]) - 7) * 2)} for line in cost_lines(record, 99)]
    assert _own_money(client, record, share_capital, lines).status_code == 200
    inputs = ProjectInputSet.from_snapshot(get_workspace_state(OWNER, record.project_id).draft_snapshot).to_projectinputs()
    return replace(inputs, capex=fold(inputs.capex, project_id=record.project_id, scenario_overrides=None))


def test_a_solar_project_is_not_refused_for_a_millionth_of_a_cent(client):  # noqa: F811
    """4,800 kEUR of share capital was refused with "shortfall=0.000000 kEUR"; 4,750 and 4,850 were calculated."""
    inputs = _with_lines(client, 4800)
    execution = execute_production_waterfall(inputs, project_type="solar")
    money = execution.result.sources_and_uses
    assert inputs.financing.share_capital_keur == 4800.0                                # nothing was added to the capital
    assert abs(F(money.total_sources_keur) - F(money.total_uses_keur)) <= F(1, 10**6)
    near = [execute_production_waterfall(replace(inputs, financing=replace(inputs.financing, share_capital_keur=c)), project_type="solar").result.sponsor_irr
            for c in (4750.0, 4850.0)]
    assert near[0] > execution.result.sponsor_irr > near[1]


# ── the loan in the earlier reports ────────────────────────────────────────────

@pytest.fixture(scope="module", params=["solar", "wind"])
def calculated(request):
    inputs = getattr(factories, f"create_generic_{request.param}_reference")()
    return inputs, execute_production_waterfall(inputs, project_type=request.param)


def _money(execution):
    """The money by what is repaid and paid in, not by the summary under test. The loan also pays for the opening reserve."""
    financing = execution.clean_run.g2c_result.financing_result
    months = financing.construction_financing
    total = lambda source, *names: float(sum(F(v) for n in names for v in getattr(source, n)))  # noqa: E731
    return (total(financing.project_model_result.senior_debt, "senior_principal_keur"), total(months, "shl_cash_contribution_keur"),
            total(months, "share_capital_draws_keur", "share_premium_draws_keur", "other_committed_equity_draws_keur", "additional_equity_draws_keur"))


def test_reports_show_the_calculated_loan(calculated):
    from docx import Document
    from openpyxl import load_workbook

    from app.services.ic_report_service import build_credit_pack, build_ic_pack, export_report_docx, export_report_xlsx
    from app.services.lender_case_service import build_credit_summary
    inputs, execution = calculated
    senior, owners, equity = _money(execution)
    guess = inputs.capex.total_capex * inputs.financing.gearing_ratio
    assert abs(senior - guess) > 1.0                                   # the estimate shown before is another amount
    ic = build_ic_pack(inputs, execution.result)
    credit = build_credit_pack(inputs, execution.result)
    summary = build_credit_summary(inputs, {}, result=execution.result)
    for shown in (ic["exec_summary"], credit["exec_summary"], summary):
        assert shown["debt_keur"] == pytest.approx(senior, abs=1e-6)
        assert shown["shareholder_loan_keur"] == pytest.approx(owners, abs=1e-6)
        assert shown["equity_keur"] == pytest.approx(equity, abs=1e-6)
        assert shown["gearing_pct"] == pytest.approx(100 * senior / shown["total_uses_keur"], abs=1e-9)
        assert shown["debt_keur"] + shown["shareholder_loan_keur"] + shown["equity_keur"] + shown["junior_keur"] == pytest.approx(shown["total_uses_keur"], abs=1e-6)
    assert ic["debt_summary"]["debt_keur"] == pytest.approx(senior, abs=1e-6)
    assert summary["financing_status"] == "CALCULATED NOW"

    book = load_workbook(io.BytesIO(export_report_xlsx(inputs, execution.result)))
    sheet, schedule = book.worksheets[0], book["Debt Schedule"]
    assert schedule.cell(2, 3).value == pytest.approx(senior, abs=1e-6)            # the first opening balance is the whole loan
    cells = {row[0].value: row[1] for row in sheet.iter_rows(min_row=4) if row[0].value}
    assert cells["Senior Debt (kEUR)"].value == pytest.approx(senior, abs=1e-6)
    assert "%" not in cells["Senior debt / total uses (%)"].number_format          # 75.0 is not 7500 %
    assert "%" not in cells["Corp Tax Rate (%)"].number_format and "%" not in cells["Min DSCR"].number_format
    assert cells["Project IRR"].number_format == "0.00%"
    for kind in ("ic", "credit"):
        document = Document(io.BytesIO(export_report_docx(inputs, execution.result, report_type=kind)))
        text = "\n".join([p.text for p in document.paragraphs] + [c.text for t in document.tables for r in t.rows for c in r.cells])
        assert f"{senior:,.0f} kEUR" in text and f"{guess:,.0f} kEUR" not in text


def test_a_report_without_calculated_money_says_so(calculated):
    from app.services.ic_report_service import build_exec_summary, calculated_capital, export_report_docx, export_report_xlsx
    from openpyxl import load_workbook
    inputs, execution = calculated
    bare = replace(execution.result, sources_and_uses=None)
    assert set(calculated_capital(bare).values()) == {None}            # not available, never zero and never an estimate
    summary = build_exec_summary(inputs, bare)
    assert summary["debt_keur"] is summary["equity_keur"] is summary["gearing_pct"] is summary["payback_years"] is None
    cells = {row[0].value: row[1].value for row in load_workbook(io.BytesIO(export_report_xlsx(inputs, bare))).worksheets[0].iter_rows(min_row=4)}
    assert cells["Senior Debt (kEUR)"] == "Not available"
    assert export_report_docx(inputs, bare)
    # The credit page: a calculation without its money is not a reason to estimate a loan from costs and a loan share.
    from app.services.lender_case_service import build_credit_summary
    credit = build_credit_summary(inputs, {}, result=bare)
    assert credit["financing_status"] == "UNAVAILABLE" and "no amount is estimated" in credit["financing_source"]
    assert credit["debt_keur"] is credit["equity_keur"] is credit["gearing_pct"] is credit["total_uses_keur"] is None
    assert build_credit_summary(inputs, {})["financing_status"] == "ESTIMATE"      # nothing was calculated: the named estimate stays


def test_a_calculated_loan_of_zero_is_zero_and_not_missing(calculated):
    from app.services.lender_case_service import build_credit_summary
    inputs, execution = calculated
    money = execution.result.sources_and_uses
    alone = replace(execution.result, sources_and_uses=replace(money, senior_debt_keur=0.0,
                    share_capital_and_other_equity_keur=money.share_capital_and_other_equity_keur + money.senior_debt_keur))
    credit = build_credit_summary(inputs, {}, result=alone)
    assert credit["financing_status"] == "CALCULATED NOW" and credit["debt_keur"] == 0.0 and credit["gearing_pct"] == 0.0


def test_payback_is_counted_from_the_start_of_operation_by_dates():
    from datetime import date

    from app.services.ic_report_service import _calc_payback
    row = lambda day, paid, op=True: N(is_operation=op, date=day, cum_distribution_keur=paid, period=0)  # noqa: E731
    rows = [row(date(2030, 6, 30), 999, False), row(date(2030, 12, 31), 40), row(date(2031, 3, 31), 100)]      # quarters count too
    start = date(2030, 6, 30)
    assert _calc_payback(N(periods=rows), 100.0, start) == pytest.approx(274 / 365.25)
    assert _calc_payback(N(periods=rows), 101.0, start) is None and _calc_payback(N(periods=rows), None, start) is None


def test_the_lowest_cover_and_the_payback_are_those_of_the_calculation(calculated):
    from app.services.ic_report_service import _build_stress_delta, build_exec_summary, build_ic_pack
    inputs, execution = calculated
    result = execution.result
    covers = [p.dscr for p in result.periods if p.is_operation and p.dscr]
    summary = build_exec_summary(inputs, result)
    assert summary["min_dscr"] == result.actual_min_dscr == pytest.approx(min(covers), abs=1e-9)
    assert summary["rag_debt"] == "green" and summary["rag_covenants"] == "green"      # above 1.15; before it was missing and shown red
    paid, when = 0.0, None
    for p in (p for p in result.periods if p.is_operation):
        paid += p.distribution_keur
        if paid >= summary["equity_keur"]:
            when = p.date
            break
    assert summary["payback_years"] == pytest.approx((when - inputs.info.cod_date).days / 365.25) and summary["payback_years"] > 0

    # a low cover is named as a risk; a cover the calculation does not have is not rated and is not "no risk"
    low = replace(result, actual_min_dscr=1.1446)
    assert "1.14x" in next(r["note"] for r in build_ic_pack(inputs, low)["risks"] if r["risk"] == "Debt service headroom")
    assert _build_stress_delta(low, {"kpis": {}})["min_dscr_base"] == 1.1446
    none = replace(result, actual_min_dscr=None, equity_irr=None)
    assert {build_exec_summary(inputs, none)[k] for k in ("rag_debt", "rag_covenants", "rag_financial")} == {"not rated"}
    assert "Not checked" in next(r["note"] for r in build_ic_pack(inputs, none)["risks"] if r["risk"] == "Debt service headroom")
    assert build_exec_summary(inputs, replace(result, actual_min_dscr=0.0))["rag_debt"] == "red"      # a cover of zero is a figure
    unknown = replace(result, periods=[replace(p, distribution_keur=None) for p in result.periods])
    assert build_exec_summary(inputs, unknown)["payback_years"] is None


def test_the_report_pages_show_it(web):  # noqa: F811
    from app.services.sensitivity_service import _resolve_sensitivity_project
    record = _old_project("solar")
    inputs = _resolve_sensitivity_project(N(user_id=USER), record.project_code, "")[0]
    senior = _money(execute_production_waterfall(inputs, project_type="solar"))[0]
    assert web.get("/scenarios/covenant", params={"project": record.project_code}).status_code == 200          # a period after the last repayment
    for path in ("exec-summary", "ic-pack", "credit-pack", "credit-summary"):
        page = web.get(f"/scenarios/{path}", params={"project": record.project_code})
        plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page.text)).replace(",", "")
        assert page.status_code == 200 and re.search(rf"Senior Debt {senior:.0f} kEUR", plain), (path, plain[max(0, plain.find("Senior Debt") - 60):][:300])


# ── the earlier Run page ───────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_the_earlier_run_page_calculates_a_project_of_the_user(web, kind):  # noqa: F811
    record = _old_project(kind)
    page = web.post("/run", data=_form(record))
    assert page.status_code == 200 and "Model error" not in page.text and "not defined" not in page.text, page.text[:800]
    with sqlite3.connect(db.DB_PATH) as conn:
        stored = json.loads(conn.execute("SELECT last_runtime_summary_json FROM workspace_states WHERE project_id=?", (record.project_id,)).fetchone()[0])
    assert stored["senior_debt_keur"] > 0
