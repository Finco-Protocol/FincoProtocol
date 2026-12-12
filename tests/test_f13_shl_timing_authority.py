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


def test_pure_authority_rules():
    from app.workbook.equity_shl_config import shl_timing_authority
    policy = '{"shl_timing_basis": "ABSOLUTE_INDEX"}'
    shl = {"shl": {"timing_basis": "COD_RELATIVE"}}
    assert shl_timing_authority({"financial_core_config_json": policy}, '{"x":1}', "", shl)["source"] == "EQUITY_SHL_TERMS"
    assert shl_timing_authority({}, '{"x":1}', "EQUITY_SHL_INVALID", shl) == {
        "source": "UNAVAILABLE", "effective_basis": None, "valuation_policy_basis": None, "valuation_policy_basis_used": False}
    # an unreadable or unknown policy value is unavailable, never guessed
    for raw in ("not json", '{"shl_timing_basis": "SOMETHING"}', "[1]", '{"shl_timing_basis": null}'):
        out = shl_timing_authority({"financial_core_config_json": raw}, "", "", {"shl": None})
        assert out["valuation_policy_basis"] is None and out["source"] == "MODEL_DEFAULT" and out["effective_basis"] is None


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
    from tests.finco61_support import fin_group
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
    note = page.locator("[data-shl-timing-not-effective='true']")
    note.wait_for(timeout=20000)
    assert note.get_attribute("data-shl-timing-effective") == "COD_RELATIVE"
    assert note.get_attribute("data-shl-timing-differs") == "true"
    assert "Not used by the Run" in note.inner_text() and "COD-relative" in note.inner_text()
    configured = page.locator("[data-shl-policy-panel='configured']").inner_text()
    assert "not used: Equity & SHL terms set SHL timing" in configured

    # Choosing the same basis in the (still editable) policy removes the "differs" sentence; nothing is saved or run.
    page.locator("[data-shl-timing-basis='true']").select_option("COD_RELATIVE")
    page.wait_for_selector("[data-shl-timing-not-effective='true']:not([data-shl-timing-differs])", timeout=10000)
    assert "Not used by the Run" in note.inner_text()
    runs_after = request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]
    assert len(runs_after) == len(runs_before) == 0

    assert not horizontal_overflow(page), f"horizontal overflow at {width}px"
    page.add_script_tag(path=_axe_path())
    out = page.evaluate("async () => (await axe.run(document.querySelector(\"[data-shl-policy-editor='true']\"), "
                        "{runOnly: ['wcag2a', 'wcag2aa']})).violations.map(v => ({id: v.id, impact: v.impact}))")
    assert not [v for v in out if v["impact"] in ("serious", "critical")], out
    assert not [e for e in errors if "Failed to load resource" not in e], errors
