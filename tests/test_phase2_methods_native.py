"""Bank prices, cover by income, payment days and tax rules by year give the same Run, bit for bit, in Python and with the native engines."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from app import project_factories as pf
from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods
from app.workbook.bankability_config import apply_config
from financial_engine.native_v10.config import NativeConfig, native_run
from financial_engine.native_v11.config import Stage3Config, stage3_run
from finco_core.inputs.payment_days import PaymentDays
from tests.native_v10_support import evidence_of
from tests.test_bank_prices_cover_by_income import COVERS, PRICES
from tests.test_tax_rules import LIMITED

pytestmark = pytest.mark.usefixtures("stage3_artifacts")


def _of(kind, method):
    project = getattr(pf, f"create_generic_{kind}_reference")()
    if method == "tax_rules":
        return replace(project, tax_rules=LIMITED)
    if method == "payment_days":
        return replace(project, payment_days=PaymentDays(45, 30))
    project = replace(project, revenue=replace(project.revenue, ppa_production_share=0.5))
    return apply_config(project, json.dumps({"version": 1, **({"bank_prices": PRICES} if method == "bank_prices" else {"cover_by_income": COVERS})}),
                        project_type=kind.title())


@pytest.mark.parametrize("method", ["bank_prices", "cover_by_income", "payment_days", "tax_rules"])
@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_python_and_native_give_the_same_run(monkeypatch, kind, method):
    for switch in ("BANK_PRICES", "COVER_BY_INCOME", "PAYMENT_DAYS", "TAX_RULES_BY_YEAR"):
        monkeypatch.setattr(methods, f"{switch}_ACTIVATION_ENABLED", True)
    inputs, seen = _of(kind, method), {}
    for first, second in (("off", "off"), ("candidate", "off"), ("off", "candidate")):
        pfa._POLICY_RUN_CACHE.clear()
        with native_run(NativeConfig(mode=first, stage2_experimental=first != "off")) as ten, stage3_run(Stage3Config(mode=second)) as eleven:
            clean = pfa.run_clean_production(inputs, project_type=kind)
        assert (first == "off" or ten.as_dict()["native_solves"] > 0) and (second == "off" or eleven.as_dict()["native_models"] > 0)
        seen[first, second] = evidence_of(clean)
    pfa._POLICY_RUN_CACHE.clear()
    assert seen["candidate", "off"] == seen["off", "off"] == seen["off", "candidate"]
