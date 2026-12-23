"""The agreed-loan analysis gives the same figures, bit for bit, whichever engine made the Run and settles its shareholder loan."""
from __future__ import annotations

import pytest

from app import project_factories as pf
from app.services import production_financial_authority as pfa
from app.services.agreed_loan_service import changed_inputs
from financial_engine.agreed_loan import require_run_reproduced, run_agreed_loan_case
from financial_engine.native_v10.config import NativeConfig, native_run
from financial_engine.native_v11.config import Stage3Config, stage3_run

pytestmark = pytest.mark.usefixtures("stage3_artifacts")


def _cases(project, kind, first, second):
    pfa._POLICY_RUN_CACHE.clear()
    with native_run(NativeConfig(mode=first, stage2_experimental=first != "off")) as ten, \
            stage3_run(Stage3Config(mode=second)) as eleven:
        clean = pfa.run_clean_production(project, project_type=kind)
        run, inputs = clean.g2c_result, clean.project_inputs
        zero = run_agreed_loan_case(run, inputs)
        require_run_reproduced(zero, run)
        cases = [zero] + [run_agreed_loan_case(run, inputs, changed_inputs=changed_inputs(inputs, driver, level))
                          for driver, level in (("price", -10.0), ("price", -40.0), ("opex", 60.0))]
    pfa._POLICY_RUN_CACHE.clear()
    return cases, ten.as_dict(), eleven.as_dict()


@pytest.mark.parametrize("kind,project", [("solar", pf.create_generic_solar_reference), ("wind", pf.create_generic_wind_reference)])
def test_python_and_native_give_the_same_analysis(kind, project):
    python, ten, eleven = _cases(project(), kind, "off", "off")
    assert ten["native_solves"] == 0 and eleven["native_models"] == 0
    for first, second in (("candidate", "off"), ("off", "candidate"), ("candidate", "candidate")):
        native, ten, eleven = _cases(project(), kind, first, second)
        assert (ten["native_solves"] if second == "off" else eleven["native_models"]) > 0, (first, second)
        assert [repr(c) for c in native] == [repr(c) for c in python], (first, second)
