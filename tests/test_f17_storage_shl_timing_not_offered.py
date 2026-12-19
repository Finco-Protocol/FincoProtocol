"""F-17 (irrelevant SHL option): the valuation policy's SHL timing basis has no effect when the Run has no shareholder loan.

Storage projects cannot hold Equity & SHL terms: the dedicated route, Save All and the generic field save all refuse them
(``EQUITY_SHL_UNSUPPORTED_VERTICAL``), and the Storage Run's adapted inputs carry no clean SHL principal and no legacy SHL
amount, so the engine builds no shareholder loan and never reads ``shl_timing_basis``. Before this change the Storage Financing
page still offered the policy's "SHL timing basis" selector as if it mattered and said "default model SHL timing applies".
Saved Solar/Wind equity-only terms are the same situation (no SHL), and were shown the same way.

Now the Equity & SHL projection of a project type without those terms states ``NO_SHL_FOR_PROJECT_TYPE`` (read-only, only when
the Run's own adapter yields EQUITY_ONLY funding with no SHL amount), and the policy editor says the basis is not used. Oracles:
the real input adapter, the engine's clean SHL builder (returns ``None``) and the engine's funding stack (derived SHL = 0; under
SHARE_CAPITAL_THEN_SHL ``reconcile_financing_stack`` derives a residual SHL even with zero amounts, which must stay
``UNAVAILABLE``). No calculation, contract,
Save or Run change. Synthetic projects only.
"""
from __future__ import annotations

import json
import os

import pytest

from tests.fin_v2_3_support import config_json
from tests.test_finco53_bess_creator_lifecycle import USER, released  # noqa: F401
from tests.test_finco53a_bess_export import _project as _storage_project
from tests.test_finco58_http_save_run_export import EQ_SHL_URL, _eq_shl_cfg
from tests.test_model_decision_workspace_v2 import env  # noqa: F401


def _authority(client, record) -> dict:
    r = client.get(EQ_SHL_URL, params={"project": record.project_code})
    assert r.status_code == 200, r.text[:300]
    projection = r.json()["equity_shl"]
    assert projection["applicable"] is False
    return projection["shl_timing_authority"]


def _snapshot(record) -> dict:
    from app.persistence.workspace_repository import get_workspace_state
    return dict(get_workspace_state(USER, record.project_id).draft_snapshot)


def _derived_shl_keur(pi, residual_keur: float = 1000.0) -> float:
    """Engine authority (G2A funding stack): the SHL the Run derives from a positive funding residual under the project's
    sponsor funding mode, independently of the projection's predicate (EQUITY_ONLY -> 0; SHARE_CAPITAL_THEN_SHL -> residual)."""
    from financial_engine.financing.stack import reconcile_financing_stack
    shl, _equity = reconcile_financing_stack(
        total_project_uses_keur=residual_keur, final_senior_commitment_keur=0.0, junior_or_other_main_project_funding_keur=0.0,
        share_capital_keur=0.0, share_premium_keur=0.0, other_equity_funding_before_shl_keur=0.0,
        sponsor_funding_mode=pi.financing.sponsor_funding_mode)
    return shl


def _engine_builds_no_shl(record) -> bool:
    from app.workbook.input_set import ProjectInputSet
    from financial_engine.adapters.project_inputs import _build_shareholder_loan_model_input_from_project_inputs
    pi = ProjectInputSet.from_snapshot(_snapshot(record)).to_projectinputs()
    return _build_shareholder_loan_model_input_from_project_inputs(pi, ()) is None and _derived_shl_keur(pi) == 0.0


def _field_save(client, record, field_id, value, sheet="project_setup"):
    sf = client.get(f"/v2/model-react/fields/{sheet}", params={"project": record.project_code})
    assert sf.status_code == 200, sf.text[:300]
    sv = sf.json()["save"]
    return client.post(sv["url"], headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
                       data={"project": record.project_code, "field_id": field_id, "value": value, "sheet_id": sheet,
                             "workbook_version": str(sv["workbook_version"]), "content_hash": str(sv["content_hash"]),
                             "csrf_token": str(sv["csrf_token"])}, follow_redirects=False)


def test_storage_states_that_its_run_has_no_shareholder_loan(released):  # noqa: F811
    record = _storage_project(released)
    authority = _authority(released.client, record)
    assert authority == {"source": "NO_SHL_FOR_PROJECT_TYPE", "effective_basis": None, "valuation_policy_basis": None,
                         "valuation_policy_basis_used": False}
    assert _engine_builds_no_shl(record)

    # A saved valuation policy is reported, but its SHL timing basis is still not used: there is no SHL to time.
    saved = _field_save(released.client, record, "debt.valuation.configuration", config_json(timing="COD_RELATIVE"))
    assert saved.status_code in (200, 303) and "v2_err" not in saved.headers.get("location", ""), saved.headers
    assert _snapshot(record).get("financial_core_config_json")
    assert _authority(released.client, record) == {
        "source": "NO_SHL_FOR_PROJECT_TYPE", "effective_basis": None, "valuation_policy_basis": "COD_RELATIVE",
        "valuation_policy_basis_used": False}
    assert _engine_builds_no_shl(record)


def test_storage_cannot_acquire_shl_terms_through_any_writer(released):  # noqa: F811
    record = _storage_project(released)
    for sheet in ("debt", "project_setup"):
        r = _field_save(released.client, record, "debt.equity_shl.configuration", json.dumps(_eq_shl_cfg()), sheet=sheet)
        assert "EQUITY_SHL_UNSUPPORTED_VERTICAL" in r.headers.get("location", ""), (r.status_code, r.headers)
    assert not _snapshot(record).get("equity_shl_config_json")
    assert _authority(released.client, record)["source"] == "NO_SHL_FOR_PROJECT_TYPE"


def test_reading_never_writes_or_runs(released):  # noqa: F811
    from app.persistence.run_history_repository import get_run_history
    from app.persistence.workspace_repository import get_workspace_state
    record = _storage_project(released)
    before = get_workspace_state(USER, record.project_id)
    for _ in range(3):
        _authority(released.client, record)
    after = get_workspace_state(USER, record.project_id)
    assert after.draft_snapshot == before.draft_snapshot
    assert getattr(after, "content_hash", None) == getattr(before, "content_hash", None)
    assert get_run_history(USER, record.project_id) == []


def test_an_unreadable_policy_or_any_shl_amount_is_unavailable_never_no_shl(released, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from app.persistence.projects_repository import get_project_by_code
    from app.workbook import equity_shl_config as eq
    record = _storage_project(released)
    rec = get_project_by_code(USER, record.project_code)
    ws = SimpleNamespace(draft_snapshot={**_snapshot(record), "financial_core_config_json": '{"shl_timing_basis": "COD_RELATIVE"}'},
                         active_scenario_id=None)
    unavailable = {"source": "UNAVAILABLE", "effective_basis": None, "valuation_policy_basis": None,
                   "valuation_policy_basis_used": False}
    assert eq.non_admitted_shl_timing_authority(ws, rec, USER) == unavailable

    from app.workbook.input_set import ProjectInputSet
    real = ProjectInputSet.to_projectinputs

    def with_legacy_shl(self):
        from dataclasses import replace
        pi = real(self)
        return replace(pi, financing=replace(pi.financing, shl_amount_keur=100.0))

    monkeypatch.setattr(ProjectInputSet, "to_projectinputs", with_legacy_shl)
    ws_clean = SimpleNamespace(draft_snapshot=_snapshot(record), active_scenario_id=None)
    assert eq.non_admitted_shl_timing_authority(ws_clean, rec, USER) == unavailable


def test_a_funding_mode_that_derives_an_shl_is_never_reported_as_no_shl(released, monkeypatch):  # noqa: F811
    """Review finding: SHARE_CAPITAL_THEN_SHL derives the SHL from the funding residual even with zero clean/legacy amounts."""
    from dataclasses import replace
    from types import SimpleNamespace

    from app.persistence.projects_repository import get_project_by_code
    from app.workbook import equity_shl_config as eq
    from app.workbook.input_set import ProjectInputSet
    from finco_core.inputs._models import SponsorFundingMode
    from app.services.reference_seed_service import create_reference_seeded_project

    ev = create_reference_seeded_project(user_id=USER, template_source="generic_ev_charging_reference",
                                         requested_name="F17 EV", capacity_mw=5.0)
    pi = ProjectInputSet.from_snapshot(_snapshot(ev)).to_projectinputs()
    assert pi.financing.sponsor_funding_mode is SponsorFundingMode.SHARE_CAPITAL_THEN_SHL
    zero = replace(pi, financing=replace(pi.financing, clean_shl_principal_keur=0.0, shl_amount_keur=0.0))
    assert _derived_shl_keur(zero) > 0.0                     # the engine still models an SHL
    monkeypatch.setattr(ProjectInputSet, "to_projectinputs", lambda self: zero)
    rec = get_project_by_code(USER, ev.project_code)
    out = eq.non_admitted_shl_timing_authority(SimpleNamespace(draft_snapshot=_snapshot(ev), active_scenario_id=None), rec, USER)
    assert out["source"] == "UNAVAILABLE" and out["valuation_policy_basis_used"] is False


@pytest.mark.parametrize("template", ["generic_ev_charging_reference", "generic_data_center_reference"])
def test_verticals_with_a_derived_shl_stay_unavailable(released, template):  # noqa: F811
    from app.services.reference_seed_service import create_reference_seeded_project
    from app.workbook.input_set import ProjectInputSet
    record = create_reference_seeded_project(user_id=USER, template_source=template, requested_name=f"F17 {template}",
                                             capacity_mw=5.0)
    assert _derived_shl_keur(ProjectInputSet.from_snapshot(_snapshot(record)).to_projectinputs()) > 0.0
    assert _authority(released.client, record)["source"] == "UNAVAILABLE"


# ── real Chromium ──────────────────────────────────────────────────────────────────────────────────────────────────

from tests.test_finco53_bess_browser import create_through_wizard, live, project_code_from, session  # noqa: E402,F401
from tests.test_finco53_bess_browser import USER as BROWSER_USER  # noqa: E402
from tests.test_workflow_c_browser_v1 import browser  # noqa: E402,F401


def _axe_path():
    path = os.environ.get("FINCO_AXE_CORE_PATH")
    if not path or not os.path.isfile(path):
        pytest.fail("FINCO_AXE_CORE_PATH must point at the pinned axe-core build (model_ci.yml installs it)")
    return path


def _open_policy(page, live_url, code):  # noqa: F811
    from tests.finco61_support import fin_group, open_sponsor_valuation
    page.goto(f"{live_url}/v2/model-react/{code}#financing")
    page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
    fin_group(page, "equity")
    open_sponsor_valuation(page)
    page.wait_for_selector("[data-shl-policy-editor='true']", timeout=30000)


@pytest.mark.parametrize("width", [320, 1440])
def test_storage_financing_page_says_the_shl_timing_basis_is_not_used(live, browser, width):  # noqa: F811
    from tests.model_react_overnight_b_acceptance import horizontal_overflow

    context, page, log = session(browser, live, width=width, height=900)
    try:
        create_through_wizard(page, live, name=f"F17 battery {width}")
        code = project_code_from(page)
        _open_policy(page, live, code)
        note = page.locator("[data-shl-timing-not-effective='true']")
        note.wait_for(timeout=20000)
        assert note.get_attribute("data-shl-timing-no-shl") == "NO_SHL_FOR_PROJECT_TYPE"
        text = note.inner_text()
        assert "This SHL timing basis is not used by the Run" in text and "no shareholder loan" in text
        assert "no shareholder loan, so SHL timing has no effect" in \
            page.locator("[data-shl-policy-panel='unconfigured']").inner_text()
        assert "default model SHL timing applies" not in page.locator("[data-shl-policy-wrapper='true']").inner_text()
        # The sponsor summary with SHL terms stays hidden for Storage (#520) and nothing was run.
        assert page.locator("[data-sponsor-summary='true']").count() == 0
        runs = context.request.get(f"{live}/v2/model-react/runs", params={"project": code}).json()["runs"]
        assert runs == []
        assert not horizontal_overflow(page), f"horizontal overflow at {width}px"
        page.add_script_tag(path=_axe_path())
        out = page.evaluate("async () => (await axe.run(document.querySelector(\"[data-shl-policy-editor='true']\"), "
                            "{runOnly: ['wcag2a', 'wcag2aa']})).violations.map(v => ({id: v.id, impact: v.impact}))")
        assert not [v for v in out if v["impact"] in ("serious", "critical")], out
        assert not log["errors"] and not log["failed"], log
    finally:
        context.close()


def test_solar_equity_only_terms_say_the_shl_timing_basis_is_not_used(live, browser):  # noqa: F811
    from app.services.reference_seed_service import create_reference_seeded_project

    record = create_reference_seeded_project(user_id=BROWSER_USER, template_source="generic_solar_reference",
                                             requested_name="F17 equity only", capacity_mw=20.0)
    context, page, log = session(browser, live)
    try:
        request = context.request
        g = request.get(f"{live}{EQ_SHL_URL}", params={"project": record.project_code}).json()
        r = request.post(f"{live}{EQ_SHL_URL}", data={
            "project": record.project_code, "csrf_token": g["save"]["csrf_token"], "content_hash": g["save"]["content_hash"],
            "workbook_version": g["save"]["workbook_version"], "base_token": g["save"]["base_token"],
            "scenario_id": (g["equity_shl"].get("scope") or {}).get("scenario_id"), "action": "save",
            "config": _eq_shl_cfg(mode="EQUITY_ONLY")})
        assert r.status == 200, r.text()[:300]
        _open_policy(page, live, record.project_code)
        note = page.locator("[data-shl-timing-not-effective='true']")
        note.wait_for(timeout=20000)
        assert note.get_attribute("data-shl-timing-no-shl") == "NO_SHL"
        assert "equity only, with no shareholder loan" in note.inner_text()
        assert not log["errors"] and not log["failed"], log
    finally:
        context.close()
