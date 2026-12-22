"""Saved production basis is a read-only explanation, never a Run or a new input."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.v2.effective_production_basis import effective_production_basis
from finco_core.inputs._models import TechnicalParams
from tests.test_f19_capacity_factor_derived_display import _fields, _save_p50
from tests.test_pr394_staging_corrections_v1 import env as renewables_env  # noqa: F401
from tests.test_finco53_bess_creator_lifecycle import released  # noqa: F401
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_finco53a_bess_export import _project as _storage_project


def _basis(tech):
    return effective_production_basis(SimpleNamespace(
        to_projectinputs=lambda: SimpleNamespace(technical=tech)))


def test_p50_display_uses_typed_factors_even_with_selected_p90():
    settings = TechnicalParams(capacity_mw=50, operating_hours_p50=1500,
                               operating_hours_p90_10y=1300, yield_scenario="P90-10y")
    observed = _basis(settings)
    assert observed == pytest.approx({
        "capacity_mw": 50, "p50_hours": 1500, "gross_mwh": 75000, "plant_availability": .99,
        "grid_availability": .99, "after_availability_mwh": 73507.5, "degradation_annual": .004,
        "loss_basis": "GROSS_BEFORE_AVAILABILITY", "loss_basis_explicit": False,
        "plant_assumption": .99, "plant_explicit": False, "plant_embedded": False,
        "grid_assumption": .99, "grid_explicit": False, "grid_embedded": False, "degradation_explicit": False,
    })
    # Explicit zero is a model setting, not an unavailable value or restored default.
    at_zero = _basis(replace(settings, plant_availability=0))
    assert at_zero["plant_availability"] == at_zero["after_availability_mwh"] == 0
    assert _basis(replace(settings, operating_hours_p50=0)) is None
    assert _basis(replace(settings, grid_availability=float("nan"))) is None


@pytest.mark.parametrize(("kind", "saved", "after_saved"), [
    ("solar", 1500, 1752),
    ("wind", 3000, 3504),
])
def test_basis_follows_saved_p50_without_creating_a_run(renewables_env, kind, saved, after_saved):
    env = renewables_env
    rec = env.create(kind)
    payload, _ = _fields(env, rec)
    basis = payload["production_basis"]
    assert basis["p50_hours"] == saved and basis["gross_mwh"] == saved * basis["capacity_mw"]
    assert basis["after_availability_mwh"] == pytest.approx(
        basis["gross_mwh"] * basis["plant_availability"] * basis["grid_availability"])
    response = _save_p50(env, rec, payload, str(after_saved))
    assert response.status_code == 303 and "v2_err" not in response.headers["location"]
    current = _fields(env, rec)[0]["production_basis"]
    assert current["p50_hours"] == after_saved
    assert current["gross_mwh"] == after_saved * current["capacity_mw"]
    assert env.client.get("/v2/model-react/runs", params={"project": rec.project_code}).json()["runs"] == []


@pytest.mark.parametrize("kind", ["data_center", "ev_charging"])
def test_other_technologies_do_not_inherit_this_p50_basis(renewables_env, kind):
    env = renewables_env
    rec = env.create(kind)
    assert "production_basis" not in _fields(env, rec)[0]


def test_storage_does_not_inherit_this_p50_basis(released):
    storage = _storage_project(released, "Basis control")
    assert "production_basis" not in _fields(released, storage)[0]
