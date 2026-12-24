"""The same cover until the last date gives the same Run, bit for bit, in Python and with the native engines."""
from __future__ import annotations

import json

import pytest

from app import project_factories as pf
from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods
from app.workbook.bankability_config import apply_config
from financial_engine.native_v10.config import NativeConfig, native_run
from financial_engine.native_v11.config import Stage3Config, stage3_run
from tests.native_v10_support import evidence_of

pytestmark = pytest.mark.usefixtures("stage3_artifacts")


@pytest.mark.parametrize("kind,project", [("solar", pf.create_generic_solar_reference), ("wind", pf.create_generic_wind_reference)])
def test_python_and_native_give_the_same_run(monkeypatch, kind, project):
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", True)
    inputs = apply_config(project(), json.dumps({"version": 1, "repayment": "same_cover_full_term"}), project_type=kind.title())
    seen = {}
    for first, second in (("off", "off"), ("candidate", "off"), ("off", "candidate")):
        pfa._POLICY_RUN_CACHE.clear()
        with native_run(NativeConfig(mode=first, stage2_experimental=first != "off")) as ten, stage3_run(Stage3Config(mode=second)) as eleven:
            clean = pfa.run_clean_production(inputs, project_type=kind)
        assert (first == "off" or ten.as_dict()["native_solves"] > 0) and (second == "off" or eleven.as_dict()["native_models"] > 0)
        seen[first, second] = (evidence_of(clean), clean.authority_metadata["loan_repayment"])
    pfa._POLICY_RUN_CACHE.clear()
    assert seen["candidate", "off"] == seen["off", "off"] == seen["off", "candidate"]
