"""Market prices of the bank, and one cover for contract income and another for market income: closed by default; own arithmetic."""
from __future__ import annotations

import json
from dataclasses import replace
from functools import lru_cache

import pytest

from app import project_factories as pf
from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods
from app.workbook.bankability_config import CLOSED, apply_config, assert_materialized_fee_authority, build_view, parse_config
from financial_engine.financing.cover_by_income import CoverByIncomeError, income_of_bank_case, one_cover

START, LOW = 2020, [30.0 + (i % 4) for i in range(60)]
PRICES = {"start_year": START, "prices_eur_mwh": LOW}
COVERS = {"contract": 1.15, "market": 1.8}


def _config(**kw):
    return json.dumps({"version": 1, **kw})


def _project(kind, **financing):
    """Half of the power is under contract, so both kinds of income exist in the loan years."""
    project = getattr(pf, f"create_generic_{kind}_reference")()
    return replace(project, revenue=replace(project.revenue, ppa_production_share=0.5),
                   financing=replace(project.financing, gearing_ratio=0.95, **financing))


@pytest.fixture(autouse=True)
def _opened(request, monkeypatch):
    if "closed" not in request.node.name:
        monkeypatch.setattr(methods, "BANK_PRICES_ACTIVATION_ENABLED", True)
        monkeypatch.setattr(methods, "COVER_BY_INCOME_ACTIVATION_ENABLED", True)


@lru_cache(maxsize=None)
def _run(kind, raw):
    return pfa.run_clean_production(apply_config(_project(kind), raw, project_type=kind.title()), project_type=kind)


def _model(run):
    return run.g2c_result.financing_result.project_model_result


def _debt(run):
    return _model(run).senior_debt


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_the_bank_prices_size_the_loan_and_the_expected_prices_pay_it(kind):
    usual, bank = _run(kind, None), _run(kind, _config(bank_prices=PRICES))
    first, second = _model(usual), _model(bank)
    assert max(_debt(bank).senior_debt_opening_keur) < max(_debt(usual).senior_debt_opening_keur) - 100
    revenue = lambda model: [p.revenue_keur for p in model.periods]                # noqa: E731
    assert revenue(first) == revenue(second)                                      # the project keeps its own prices
    # the lender's cash falls, every payment follows it at the lender's cover, and the expected case covers the same payments better
    lender = dict(zip(second.debt_sizing.period_indices, second.debt_sizing.bank_cfads_keur))
    expected = dict(zip(second.post_senior_cash.period_indices, second.post_senior_cash.base_cfads_keur))
    cover = bank.project_inputs.financing.target_dscr
    debt = _debt(bank)
    checked = 0
    for index, paid, left in zip(debt.period_indices, debt.senior_debt_service_keur, debt.senior_debt_closing_keur):
        assert expected[index] > lender[index]
        if left > 1.0:
            assert paid == pytest.approx(lender[index] / cover, abs=1e-6)
            checked += 1
    assert checked > 10
    assert _debt(bank).senior_debt_closing_keur[-1] == pytest.approx(0, abs=1e-4)


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_two_covers_allow_the_sum_of_the_two_parts_in_every_period(kind):
    run = _run(kind, _config(bank_prices=PRICES, cover_by_income=COVERS))
    evidence = run.authority_metadata["cover_by_income"]
    assert evidence["method_id"] == "COVER_BY_INCOME_V1"
    model, debt = _model(run), _debt(run)
    lender = dict(zip(model.debt_sizing.period_indices, model.debt_sizing.bank_cfads_keur))
    project = run.base_project_inputs
    share = project.revenue.ppa_production_share
    checked = mixed = 0
    for row, index, paid, left in zip(evidence["periods"], debt.period_indices, debt.senior_debt_service_keur, debt.senior_debt_closing_keur):
        assert row["period_index"] == index
        contract, market = row["contract_keur"], row["market_keur"]
        if contract and market:                                                   # both sold in one year at half and half
            year = int(row["period_end"][:4])
            price = LOW[year - START]
            quantity = market / price * 1000
            assert contract * 1000 / (quantity * share / (1 - share)) > project.revenue.ppa_base_tariff - 1e-6
            mixed += 1
        cash = lender[index]
        allowed = cash * contract / (contract + market) / 1.15 + cash * market / (contract + market) / 1.8
        assert cash / row["cover"] == pytest.approx(allowed, abs=1e-6)
        if left > 1.0:
            assert paid == pytest.approx(allowed, abs=1e-6)
            checked += 1
    assert checked > 10 and mixed > 5


def test_equal_covers_are_the_usual_loan():
    usual = pfa.run_clean_production(_project("solar", target_dscr=1.3), project_type="solar")
    same = _run("solar", _config(cover_by_income={"contract": 1.3, "market": 1.3}))
    assert _debt(same).senior_debt_service_keur == pytest.approx(_debt(usual).senior_debt_service_keur, abs=1e-6)
    assert same.g2c_result.total_sponsor_xirr == pytest.approx(usual.g2c_result.total_sponsor_xirr, abs=1e-9)


def test_one_cover_by_hand():
    assert one_cover(60, 40, 1.2, 1.8) == (0.6, pytest.approx(1 / (0.5 + 0.4 / 1.8)))
    assert one_cover(100, 0, 1.2, 1.8) == (1.0, 1.2) and one_cover(0, 100, 1.2, 1.8) == (0.0, 1.8)
    assert one_cover(0, 0, 1.2, 1.8) == (None, 1.8)
    assert one_cover(60, 40, 1.2, 1.8)[1] < one_cover(40, 60, 1.2, 1.8)[1]


def _with_cfd(capture, share):
    from app.workbook.revenue_multistream import apply_config as with_contracts
    from tests.test_agreed_loan_contracts import contracts
    project = pf.create_generic_solar_reference()
    document = contracts(project, "solar")
    market, cfd = (next(s for s in document["streams"] if s["id"] == n) for n in ("market", "cfd"))
    market |= {"price_eur_mwh": 100.0, "indexation_rate": 0.0, "capture_rate": capture}
    cfd |= {"price_eur_mwh": 80.0, "volume_share": share, "end_date": market["end_date"]}
    project = with_contracts(project, json.dumps({**document, "streams": [market, cfd]}), project_type="solar")
    return apply_config(project, _config(cover_by_income=COVERS), project_type="Solar")


def test_income_below_zero_is_not_given_a_cover():
    # 100 MWh, reference 100, achieved 90, strike 80, all under contract: 7 kEUR in all, 8 from the contract and -1 from the market.
    with pytest.raises(CoverByIncomeError, match="COVER_BY_INCOME_NEGATIVE_INCOME"):
        one_cover(8.0, -1.0, 1.2, 1.8)
    with pytest.raises(CoverByIncomeError, match="COVER_BY_INCOME_NEGATIVE_INCOME"):
        one_cover(-1.0, 8.0, 1.2, 1.8)
    assert one_cover(8.0, -1e-9, 1.2, 1.8) == (1.0, 1.2)                    # rounding is not income
    all_sold = _with_cfd(0.9, 1.0)
    for _period, contract, market in income_of_bank_case(all_sold):
        assert contract > 0 and market == pytest.approx(-contract / 8, rel=1e-9)
    with pytest.raises(pfa.CleanProductionRunUnavailable, match="COVER_BY_INCOME_NEGATIVE_INCOME: in the period to 20"):
        pfa.run_clean_production(all_sold, project_type="solar")


def test_a_contract_for_difference_and_the_market_add_up_to_the_sales():
    project = _with_cfd(0.9, 0.5)                                           # half at 80, half at 90 less 5 of the reference it does not reach
    for _period, contract, market in income_of_bank_case(project):
        assert contract / market == pytest.approx(80 * 0.5 / (90 - 100 * 0.5), rel=1e-9)
    run = pfa.run_clean_production(project, project_type="solar")
    assert all(abs(p.balance_check_keur) < 1e-4 for p in run.financial_statements_result.balance_sheet_periods)


def test_the_plan_is_refused_or_entered_as_a_reader_expects():
    project = _project("solar")
    for bad, said in (
        (_config(bank_prices={"start_year": 2020}), "exactly a first year"),
        (_config(bank_prices={"start_year": 2020, "prices_eur_mwh": []}), "one bank price"),
        (_config(bank_prices={"start_year": 2020, "prices_eur_mwh": [-1]}), "Bank price"),
        (_config(cover_by_income={"contract": 1.2}), "Enter a cover"),
        (_config(cover_by_income={"contract": 0.9, "market": 1.8}), "contract income"),
        (_config(cover_by_income=COVERS, targets=[1.3] * 30), "Choose one"),
        (_config(cover_by_income=COVERS, sizing_mode="gearing_cap"), "evel principal"),
    ):
        with pytest.raises(ValueError, match=said):
            parse_config(bad)
    with pytest.raises(ValueError, match="cover every year of the loan"):
        apply_config(project, _config(bank_prices={"start_year": 2032, "prices_eur_mwh": [40]}), project_type="Solar")
    with pytest.raises(ValueError, match="Solar and Wind only"):
        apply_config(pf.create_generic_ev_charging_reference(), _config(bank_prices=PRICES), project_type="EV_Charging")
    from app.workbook.revenue_multistream import apply_config as with_contracts
    from tests.test_agreed_loan_contracts import contracts
    with pytest.raises(ValueError, match="not for several contracts"):
        apply_config(with_contracts(project, json.dumps(contracts(project, "solar")), project_type="Solar"), _config(bank_prices=PRICES), project_type="Solar")
    view = build_view(project, None, project_type="Solar")
    assert view["bank_prices"]["available"] and view["cover_by_income"] == {"available": True}
    assert view["bank_prices"]["expected"][0][0] == view["bank_prices"]["first_year"]


def test_closed_nothing_is_offered_or_run():
    assert methods.BANK_PRICES_ACTIVATION_ENABLED is False and methods.COVER_BY_INCOME_ACTIVATION_ENABLED is False
    project = _project("solar")
    view = build_view(project, None, project_type="Solar")
    assert "bank_prices" not in view and "cover_by_income" not in view
    for key, value in (("bank_prices", PRICES), ("cover_by_income", COVERS)):
        raw = _config(**{key: value})
        stored = apply_config(project, raw, project_type="Solar")                 # the project still opens
        with pytest.raises(ValueError, match="not available now"):
            assert_materialized_fee_authority(stored, raw)                        # but it does not run
        from app.workbook.update_service import WorkbookUpdateService
        assert WorkbookUpdateService.validate_field_update("debt.bankability.configuration", raw).error == CLOSED[key]
    with pytest.raises(pfa.CleanProductionRunUnavailable, match="COVER_BY_INCOME_CLOSED"):
        pfa.run_clean_production(stored, project_type="solar")
    from financial_engine.shareholder_waterfall import run_project_shareholder_waterfall_model
    with pytest.raises(ValueError, match="COVER_BY_INCOME_NOT_RESOLVED"):
        run_project_shareholder_waterfall_model(stored)


def test_the_request_survives_storage():
    from finco_core.inputs.serialization import _deser_senior_sculpting_config, _ser_senior_sculpting_config
    config = apply_config(_project("solar"), _config(cover_by_income=COVERS), project_type="Solar").financing.senior_sculpting_config
    assert _deser_senior_sculpting_config(_ser_senior_sculpting_config(config)) == config
    assert "cover_by_income" not in _ser_senior_sculpting_config(replace(config, cover_by_income=None))
