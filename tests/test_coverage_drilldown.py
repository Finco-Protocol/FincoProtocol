"""Numerical resolution is presentation only; a material payment, shortfall or covenant never disappears."""
from types import SimpleNamespace
import pytest
from app.v2.coverage_drilldown import ratio_display_basis, raw_tail_evidence, weakest_period
from app.v2.debt_metrics_projection import CASH_TOL_KEUR, build_debt_metrics
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_financing_f37_instrument_su import _two_senior_run

T = CASH_TOL_KEUR


def small(**kw):
    d=dict(period_index=9, date="2043-04-30", debt_service_keur=T/20, principal_keur=0.0, interest_keur=T/20,
           senior_opening_keur=2*T, senior_closing_keur=2*T, base_cfads_keur=-74.5,
           raw_recorded_dscr=-74.5/(T/20), dscr=None, cash_after_senior_keur=-74.50000005)
    return {**d, **kw}


@pytest.mark.parametrize("changes,outcome", [({},"BELOW_CASH_RESOLUTION"),({"debt_service_keur":0},"ZERO_SERVICE"),
    ({"debt_service_keur":0.1},"RAW"),({"senior_opening_keur":13},"RAW"),({"principal_keur":None},"RAW"),({"interest_keur":0.0},"RAW"),
    ({"senior_closing_keur":0.00001},"RAW"),({"senior_closing_keur":-0.1},"RAW")])
def test_display_boundary_needs_both_outstanding_and_new_service(changes,outcome):
    assert ratio_display_basis(small(**changes),T)==outcome


def test_separated_raw_tail_preserves_short_cash_and_will_not_relabel_unknown_average():
    row=small()
    material=small(period_index=5, dscr=-2.3, raw_recorded_dscr=-2.3, senior_opening_keur=500.0, debt_service_keur=203.0)
    avg=(row["raw_recorded_dscr"]+material["raw_recorded_dscr"])/2
    tail=raw_tail_evidence([row, material], T, avg)
    assert tail["cash_after_senior_keur"]==row["cash_after_senior_keur"]<0
    assert tail["dscr"]==row["raw_recorded_dscr"] and tail["average_includes_tail"]
    assert not raw_tail_evidence([row,material],T,-2.3)["average_includes_tail"]
    assert raw_tail_evidence([material],T,-2.3) is None
    achieved={"available":True,"min":-2.3,"period":{"period_index":5}}
    assert weakest_period(SimpleNamespace(),[row,material],achieved,"CURRENT",T)["display_basis"]=="RAW"
    assert weakest_period(SimpleNamespace(),[row],achieved,"CURRENT",T) is None


@pytest.mark.parametrize("technology",["solar","wind"])
def test_selected_run_two_pari_passu_rows_sum_to_actual_senior_service(env,monkeypatch,technology):
    from app.persistence.run_history_repository import get_run_history
    record,_,_=_two_senior_run(env,monkeypatch,technology)
    entry=get_run_history("decision-user",record.project_id,limit=1)[0]
    dm=build_debt_metrics(entry)
    weakest=dm["weakest_period_evidence"]
    assert weakest and len(weakest["facilities"])==2, weakest
    assert weakest["dscr"]==dm["kpis"]["achieved_min_dscr"]["value"]
    assert sum(x["debt_service_keur"] for x in weakest["facilities"])==pytest.approx(weakest["debt_service_keur"],abs=T)
    assert all(x["drawn_keur"]>0 and x["maturity_date"] for x in weakest["facilities"])
    assert dm["evaluation"]["achieved_min_dscr"]["min"]==weakest["dscr"]
