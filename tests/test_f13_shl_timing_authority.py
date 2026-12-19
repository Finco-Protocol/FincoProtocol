"""F-13 (duplicate input): the SHL timing basis is set in two documents; the Run uses only one of them.

The valuation policy (``debt.valuation.configuration``, ``shl_timing_basis``) and the Equity & SHL terms
(``equity_shl_config_json``, ``shl.timing_basis``) both carry an SHL timing basis. ``app.input_adapter`` applies the policy
first and saved Equity & SHL terms with an SHL after it, so with both saved the policy's selector has no effect. Before this
change the Investors panel showed the policy value (e.g. "Explicit period schedule") with no hint that the Run uses
COD-relative timing from the Equity & SHL terms.

Now the Equity & SHL projection states the source (read-only, never written) and the policy editor discloses it. The oracle
is the real input adapter (``ProjectInputSet.from_snapshot(...).to_projectinputs()``), not the projection code.
No calculation, contract, Save or Run change. Synthetic reference-seeded projects only.
"""
from __future__ import annotations

import os

import pytest

from tests.fin_v2_3_support import config_json
from tests.test_finco58_http_save_run_export import (  # noqa: F401
    USER, _eq_shl_cfg, _get_eq_shl, _post_eq_shl, _project, _save_valuation_policy, env,
)


def _runtime_basis(record) -> str:
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.input_set import ProjectInputSet
    ws = get_workspace_state(USER, record.project_id)
    return ProjectInputSet.from_snapshot(dict(ws.draft_snapshot)).to_projectinputs().financing.shl_timing_basis.name


def _authority(client, record) -> dict:
    return _get_eq_shl(client, record.project_code)["equity_shl"]["shl_timing_authority"]


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_the_projection_names_the_document_the_run_uses(env, kind):
    record = _project(kind)
    first = _authority(env, record)
    assert first["source"] == "MODEL_DEFAULT" and first["valuation_policy_basis"] is None
    assert first["effective_basis"] == _runtime_basis(record)

    _save_valuation_policy(env, record.project_code, config_json(timing="COD_RELATIVE"))
    policy_only = _authority(env, record)
    assert policy_only == {"source": "VALUATION_POLICY", "effective_basis": "COD_RELATIVE",
                           "valuation_policy_basis": "COD_RELATIVE", "valuation_policy_basis_used": True}
    assert _runtime_basis(record) == "COD_RELATIVE"

    _save_valuation_policy(env, record.project_code, config_json(timing="ABSOLUTE_INDEX"))
    assert _authority(env, record)["effective_basis"] == "ABSOLUTE_INDEX" == _runtime_basis(record)

    response, _ = _post_eq_shl(env, record.project_code, {"action": "save", "config": _eq_shl_cfg()})   # COD_RELATIVE terms
    assert response.status_code == 200, response.text[:300]
    both = _authority(env, record)
    # The policy still says ABSOLUTE_INDEX, but the Run uses the Equity & SHL terms (the real adapter is the oracle).
    assert _runtime_basis(record) == "COD_RELATIVE"
    assert both == {"source": "EQUITY_SHL_TERMS", "effective_basis": "COD_RELATIVE",
                    "valuation_policy_basis": "ABSOLUTE_INDEX", "valuation_policy_basis_used": False}


def test_equity_only_terms_have_no_shl_timing(env):
    record = _project("solar")
    _save_valuation_policy(env, record.project_code, config_json(timing="COD_RELATIVE"))
    response, _ = _post_eq_shl(env, record.project_code, {"action": "save", "config": _eq_shl_cfg(mode="EQUITY_ONLY")})
    assert response.status_code == 200, response.text[:300]
    authority = _authority(env, record)
    assert authority["source"] == "NO_SHL" and authority["effective_basis"] is None
    assert authority["valuation_policy_basis_used"] is False


def test_reading_the_authority_never_writes_or_runs(env):
    from app.persistence.run_history_repository import get_run_history
    from app.persistence.workspace_repository import get_workspace_state
    record = _project("wind")
    _post_eq_shl(env, record.project_code, {"action": "save", "config": _eq_shl_cfg()})
    before = get_workspace_state(USER, record.project_id)
    for _ in range(3):
        _authority(env, record)
    after = get_workspace_state(USER, record.project_id)
    assert after.draft_snapshot == before.draft_snapshot
    assert getattr(after, "content_hash", None) == getattr(before, "content_hash", None)
    assert get_run_history(USER, record.project_id) == []


def test_a_scenario_reports_the_terms_its_own_run_resolves(env):
    """Inherited, overridden and re-inherited Equity & SHL terms in a non-base scenario (review Low 2)."""
    from types import SimpleNamespace

    from app.persistence.scenarios_repository import get_scenario, list_scenarios, resolve_scenario_snapshot
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.input_set import ProjectInputSet
    from app.workbook.mutation_csrf import mutation_token
    from tests.model_mutation_csrf import post_valid_mutation

    record = _project("solar")
    _save_valuation_policy(env, record.project_code, config_json(timing="ABSOLUTE_INDEX"))
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": _eq_shl_cfg()})[0].status_code == 200
    created = post_valid_mutation(env, "/v2/workbook/scenarios/create",
                                  data={"project": record.project_code, "scenario_name": "Alt"})
    assert created.status_code == 200, created.text[:300]
    alt = next(s for s in list_scenarios(USER, record.project_id) if not s.is_base_case)
    selected = env.post("/v2/workbook/scenarios/select", follow_redirects=False, data={
        "project": record.project_code, "scenario_id": alt.scenario_id,
        "csrf_token": mutation_token(SimpleNamespace(cookies=env.cookies, state=SimpleNamespace()),
                                     record.project_code, "scenario-select")})
    assert selected.status_code in (200, 303), selected.text[:300]

    def scenario_runtime_basis() -> str:   # the snapshot a Run of this scenario resolves, through the real adapter
        draft = dict(get_workspace_state(USER, record.project_id).draft_snapshot)
        snap = resolve_scenario_snapshot(draft, dict(get_scenario(alt.scenario_id, USER).overrides or {}))
        return ProjectInputSet.from_snapshot(snap).to_projectinputs().financing.shl_timing_basis.name

    inherited = _authority(env, record)
    assert inherited["source"] == "EQUITY_SHL_TERMS" and inherited["valuation_policy_basis"] == "ABSOLUTE_INDEX"
    assert inherited["effective_basis"] == "COD_RELATIVE" == scenario_runtime_basis()

    saved, _ = _post_eq_shl(env, record.project_code, {"action": "save", "config": _eq_shl_cfg(mode="EQUITY_ONLY")})
    assert saved.status_code == 200 and saved.json()["equity_shl"]["scope"]["overridden_in_scenario"] is True
    overridden = _authority(env, record)
    assert overridden["source"] == "NO_SHL" and overridden["effective_basis"] is None
    assert overridden["valuation_policy_basis_used"] is False

    inherit, _ = _post_eq_shl(env, record.project_code, {"action": "inherit"})
    assert inherit.status_code == 200 and inherit.json()["equity_shl"]["authority_state"] == "INHERITED_FROM_BASE"
    assert _authority(env, record) == inherited
    assert scenario_runtime_basis() == "COD_RELATIVE"


_UNAVAILABLE = {"source": "UNAVAILABLE", "effective_basis": None, "valuation_policy_basis": None,
                "valuation_policy_basis_used": False}


def test_pure_authority_rules():
    from app.workbook.equity_shl_config import shl_timing_authority
    from app.workbook.financial_core_config import SNAPSHOT_KEY
    policy = config_json(timing="ABSOLUTE_INDEX")                   # a complete policy the Run accepts
    shl = {"shl": {"timing_basis": "COD_RELATIVE"}}
    terms = shl_timing_authority({SNAPSHOT_KEY: policy}, '{"x":1}', "", shl)
    assert terms["source"] == "EQUITY_SHL_TERMS" and terms["valuation_policy_basis"] == "ABSOLUTE_INDEX"
    assert shl_timing_authority({SNAPSHOT_KEY: policy}, "", "", {"shl": None}) == {
        "source": "VALUATION_POLICY", "effective_basis": "ABSOLUTE_INDEX", "valuation_policy_basis": "ABSOLUTE_INDEX",
        "valuation_policy_basis_used": True}
    assert shl_timing_authority({}, '{"x":1}', "EQUITY_SHL_INVALID", shl) == _UNAVAILABLE
    assert shl_timing_authority({}, "", "", {"shl": None})["source"] == "MODEL_DEFAULT"
    # A policy the Run's strict parser rejects is unavailable, never guessed or labelled as the source, even when its
    # shl_timing_basis value alone looks valid and even when Equity & SHL terms are saved.
    import json
    incomplete = json.dumps({"shl_timing_basis": "ABSOLUTE_INDEX"})
    bad_owner = json.loads(policy)
    bad_owner["project"]["authority_label"] = "nobody"
    for raw in ("not json", '{"shl_timing_basis": "SOMETHING"}', "[1]", '{"shl_timing_basis": null}', incomplete,
                json.dumps(bad_owner)):
        assert shl_timing_authority({SNAPSHOT_KEY: raw}, "", "", {"shl": None}) == _UNAVAILABLE, raw
        assert shl_timing_authority({SNAPSHOT_KEY: raw}, '{"x":1}', "", shl) == _UNAVAILABLE, raw


# ── real Chromium ──────────────────────────────────────────────────────────────────────────────────────────────────

from tests.model_react_rcm_financing_acceptance import fin_session  # noqa: E402,F401
from tests.model_react_rcm_support import rcm_react_flag  # noqa: E402,F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: E402,F401


def _axe_path():
    path = os.environ.get("FINCO_AXE_CORE_PATH")
    if not path or not os.path.isfile(path):
        pytest.fail("FINCO_AXE_CORE_PATH must point at the pinned axe-core build (model_ci.yml installs it)")
    return path


@pytest.mark.parametrize("width", [320, 1440])
def test_policy_editor_discloses_that_equity_shl_terms_set_the_timing(live_server, fin_session, width):  # noqa: F811
    from fastapi.testclient import TestClient  # noqa: F401  (session cookies come from fin_session)
    from tests.finco61_support import fin_group, open_sponsor_valuation
    from tests.model_react_overnight_b_acceptance import horizontal_overflow

    context, page, record, errors = fin_session(f"f13-timing-{width}", kind="wind", width=width, height=900)
    request = context.request
    base = f"{live_server}/v2/model-react/{record.project_code}"

    # Save both documents through the canonical routes (policy: explicit schedule; terms: COD-relative).
    fields = request.get(f"{live_server}/v2/model-react/fields/project_setup", params={"project": record.project_code}).json()
    save = fields["save"]
    r = request.post(f"{live_server}{save['url']}", form={"project": record.project_code, "field_id": "debt.valuation.configuration",
                                        "value": config_json(timing="ABSOLUTE_INDEX"), "sheet_id": "project_setup",
                                        "workbook_version": str(save["workbook_version"]), "content_hash": str(save["content_hash"]),
                                        "csrf_token": str(save["csrf_token"])}, max_redirects=0)
    assert r.status in (200, 303), r.text()[:300]
    g = request.get(f"{live_server}/v2/model-react/financing/equity-shl", params={"project": record.project_code}).json()
    r = request.post(f"{live_server}/v2/model-react/financing/equity-shl", data={
        "project": record.project_code, "csrf_token": g["save"]["csrf_token"], "content_hash": g["save"]["content_hash"],
        "workbook_version": g["save"]["workbook_version"], "base_token": g["save"]["base_token"],
        "scenario_id": (g["equity_shl"].get("scope") or {}).get("scenario_id"), "action": "save", "config": _eq_shl_cfg()})
    assert r.status == 200, r.text()[:300]
    runs_before = request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]

    page.goto(f"{base}#financing")
    page.wait_for_selector("[data-financing-studio='true'][data-financing-page='single']", timeout=30000)
    fin_group(page, "equity")
    open_sponsor_valuation(page)
    note = page.locator("[data-shl-timing-not-effective='true']")
    note.wait_for(timeout=20000)
    assert note.get_attribute("data-shl-timing-effective") == "COD_RELATIVE"
    assert note.get_attribute("data-shl-timing-differs") == "true"
    assert "This SHL timing basis is not used by the Run" in note.inner_text() and "COD-relative" in note.inner_text()
    configured = page.locator("[data-shl-policy-panel='configured']").inner_text()
    assert "not used: Equity & SHL terms set SHL timing" in configured

    # Choosing the same basis in the (still editable) policy removes the "differs" sentence; nothing is saved or run.
    page.locator("[data-shl-timing-basis='true']").select_option("COD_RELATIVE")
    page.wait_for_selector("[data-shl-timing-not-effective='true']:not([data-shl-timing-differs])", timeout=10000)
    assert "This SHL timing basis is not used by the Run" in note.inner_text()
    runs_after = request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]
    assert len(runs_after) == len(runs_before) == 0

    assert not horizontal_overflow(page), f"horizontal overflow at {width}px"
    page.add_script_tag(path=_axe_path())
    out = page.evaluate("async () => (await axe.run(document.querySelector(\"[data-shl-policy-editor='true']\"), "
                        "{runOnly: ['wcag2a', 'wcag2aa']})).violations.map(v => ({id: v.id, impact: v.impact}))")
    assert not [v for v in out if v["impact"] in ("serious", "critical")], out
    assert not [e for e in errors if "Failed to load resource" not in e], errors
