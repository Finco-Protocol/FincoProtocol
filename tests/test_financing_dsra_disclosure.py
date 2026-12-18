"""Working reserve disclosure is descriptive, not a financial input or historical calculation."""
from types import SimpleNamespace

import pytest

from app.v2.financing_projection import build_reserve_view
from finco_core.inputs import DebtServiceReserveSupportMode as Mode


def _working(mode, months, amount=0):
    return SimpleNamespace(dsra_support_mode=mode, dsra_target_policy=None, dsra_months=months,
                           debt_service_reserve_requirement_keur=amount, dsrf_commitment_keur=0)


def test_automatic_working_target_names_the_shortcut_and_does_not_invent_funding():
    view = build_reserve_view(_working(Mode.NONE, 9))
    assert view["activation"] == "ACTIVE_VIA_GENERIC_POLICY_H1" and view["months"] == 9
    assert "next semiannual senior debt service × coverage months ÷ 6" in view["target"]
    assert "not a sum of payments on contractual due dates" in view["target"]
    assert view["requirement"].value is None and view["last_run_initial_funded"].value is None


@pytest.mark.parametrize("fin,historical", [
    (_working(Mode.NONE, 0), False), (_working(Mode.CASH_DSRA, 0, 100), False),
    (_working(Mode.DSRF, 6), False), (None, False), (_working(Mode.NONE, 9), True),
])
def test_other_policies_missing_inputs_and_history_do_not_claim_the_automatic_estimate(fin, historical):
    view = build_reserve_view(fin, historical=historical)
    assert "Automatic cash DSRA estimate" not in view["target"]
