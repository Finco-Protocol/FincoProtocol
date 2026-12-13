"""Storage P90-10y production hours: an irrelevant input that crashed Save.

Storage has no P50 production hours (the P50 field is hidden and stored as 0), so the "P90-10y Operating Hours" input
(P90 <= P50, 0.9 x P50 fallback) has no meaning for it: the input adapter ignores a saved P90 for native Storage, and
``bess_config.apply_config`` refuses any non-zero P90 (``BESS_STANDALONE_SCOPE_REQUIRED``) as a backstop. Before this change the Storage Inputs page and its
Assumptions grid still offered the field as editable. Entering a value failed with an HTTP 500, because the OD-P90-01 Save
validator classified a non-positive P50 / P90 with ``FieldErrorClass`` members that do not exist (``OUT_OF_RANGE``,
``NON_FINITE``) and raised ``AttributeError`` instead of a typed field error.

Now the validator uses the existing classes (``OUT_OF_BOUNDS`` for a finite non-positive value, ``INVALID`` for a non-finite
one), so Save refuses the value with a field error and writes nothing, and Storage no longer lists the field. Solar and
Wind keep it unchanged. No calculation, contract or Run change. Synthetic projects only.
"""
from __future__ import annotations

import os

import pytest

from tests.test_finco53_bess_creator_lifecycle import USER, released  # noqa: F401
from tests.test_finco53a_bess_export import _project as _storage_project
from tests.test_model_decision_workspace_v2 import env  # noqa: F401

P90 = "project_setup.technical.p90_10y_hours"


def _snapshot(record) -> dict:
    from app.persistence.workspace_repository import get_workspace_state
    return dict(get_workspace_state(USER, record.project_id).draft_snapshot)


def _fields(client, record) -> dict:
    r = client.get("/v2/model-react/fields/project_setup", params={"project": record.project_code})
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _grid_field_ids(client, record) -> set[str]:
    r = client.get("/v2/model-react/inputs", params={"project": record.project_code})
    assert r.status_code == 200, r.text[:300]
    grid = r.json()["grid"]
    return {row["field_id"] for s in grid["sections"] for cat in s["categories"] for row in cat["rows"] if row.get("field_id")}


def _solar(capacity_mw: float = 16.0):
    from app.services.reference_seed_service import create_reference_seeded_project
    return create_reference_seeded_project(user_id=USER, template_source="generic_solar_reference",
                                           requested_name="P90 scope solar", capacity_mw=capacity_mw)


@pytest.mark.parametrize("snapshot, error_class", [
    ({"operating_hours_p90_10y": "900", "p50_hours": "0"}, "OUT_OF_BOUNDS"),       # Storage: P90 with no P50
    ({"operating_hours_p90_10y": "900", "p50_hours": "-5"}, "OUT_OF_BOUNDS"),
    ({"operating_hours_p90_10y": "0", "p50_hours": "1500"}, "OUT_OF_BOUNDS"),
    ({"operating_hours_p90_10y": "-1", "p50_hours": "1500"}, "OUT_OF_BOUNDS"),
    ({"operating_hours_p90_10y": "inf", "p50_hours": "1500"}, "INVALID"),
    ({"operating_hours_p90_10y": "nan", "p50_hours": "1500"}, "INVALID"),
    ({"operating_hours_p90_10y": "900", "p50_hours": "inf"}, "INVALID"),
])
def test_p90_p50_validator_raises_a_typed_field_error_never_attribute_error(snapshot, error_class):
    from app.workbook.update_service import FieldErrorClass, FieldValidationError, validate_proposed_p90_p50_snapshot
    with pytest.raises(FieldValidationError) as info:
        validate_proposed_p90_p50_snapshot(snapshot)
    assert info.value.error_class is FieldErrorClass(error_class)


def test_p90_p50_validator_still_accepts_valid_and_absent_pairs():
    from app.workbook.update_service import validate_proposed_p90_p50_snapshot
    validate_proposed_p90_p50_snapshot({"operating_hours_p90_10y": "1400", "p50_hours": "1500"})
    validate_proposed_p90_p50_snapshot({"operating_hours_p90_10y": "", "p50_hours": "0"})  # Storage default: no P90
    validate_proposed_p90_p50_snapshot({"p50_hours": "1500"})


def test_storage_does_not_offer_p90_production_hours_solar_still_does(released):  # noqa: F811
    storage = _storage_project(released)
    assert P90 not in {f["field_id"] for f in _fields(released.client, storage)["fields"]}
    assert P90 not in _grid_field_ids(released.client, storage)

    solar = _solar()
    assert P90 in {f["field_id"] for f in _fields(released.client, solar)["fields"]}
    assert P90 in _grid_field_ids(released.client, solar)


def test_storage_p90_save_is_refused_with_a_field_error_and_writes_nothing(released):  # noqa: F811
    """A direct POST (the field is no longer offered) is refused by the existing OD-P90-01 rule: P90 needs a positive P50."""
    storage = _storage_project(released)
    before = _snapshot(storage)
    assert float(before.get("p50_hours") or 0) == 0.0 and not str(before.get("operating_hours_p90_10y") or "").strip()
    save = _fields(released.client, storage)["save"]
    r = released.client.post(save["url"], follow_redirects=False, headers={"Accept": "application/json"}, data={
        "project": storage.project_code, "field_id": P90, "value": "900", "sheet_id": "project_setup",
        "workbook_version": str(save["workbook_version"]), "content_hash": str(save["content_hash"]),
        "csrf_token": str(save["csrf_token"])})
    assert r.status_code < 500, r.text[:300]
    assert "P50 operating hours must be positive" in (r.headers.get("location", "") + r.text).replace("+", " ")
    assert _snapshot(storage) == before
    assert _fields(released.client, storage)["save"]["content_hash"] == save["content_hash"]


def test_storage_p90_batch_save_is_refused_with_a_field_error_and_writes_nothing(released):  # noqa: F811
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.registry import WORKBOOK
    from app.workbook.update_service import FieldErrorClass, FieldValidationError, WorkbookUpdateService

    storage = _storage_project(released)
    ws = get_workspace_state(USER, storage.project_id)
    before = dict(ws.draft_snapshot)
    with pytest.raises(FieldValidationError) as info:
        WorkbookUpdateService.apply_batch_draft_update(
            ws=ws, updates=[(P90, "900")], content_hash=_fields(released.client, storage)["save"]["content_hash"],
            workbook_version=WORKBOOK.version, expected_scenario_id=ws.active_scenario_id, project_record=storage,
            actor_user_id=USER)
    assert info.value.error_class is FieldErrorClass.OUT_OF_BOUNDS
    assert _snapshot(storage) == before


def test_storage_run_ignores_a_saved_p90_and_its_config_gate_refuses_one(released):  # noqa: F811
    """Run-side authority for hiding the field: the input adapter drops a saved P90 for native Storage, and the Storage config
    gate refuses a non-zero P90 as a backstop."""
    import json
    from dataclasses import replace

    from app.workbook import bess_config
    from tests.test_finco53_bess_creator_lifecycle import _projection

    from app.input_adapter import build_projectinputs_from_snapshot

    storage = _storage_project(released)
    stale = {**_snapshot(storage), "operating_hours_p90_10y": "900"}
    assert not build_projectinputs_from_snapshot(stale).technical.operating_hours_p90_10y
    contract = json.dumps(_projection(released, storage)["contract"])
    pi = bess_config.native_base_inputs()
    assert pi.technical.operating_hours_p50 == 0 and pi.technical.operating_hours_p90_10y == 0
    try:  # control: with P90 = 0 the scope gate passes (any later refusal is about the synthetic horizon, not the scope)
        bess_config.apply_config(pi, contract)
    except ValueError as exc:
        assert "BESS_STANDALONE_SCOPE_REQUIRED" not in str(exc)
    with pytest.raises(ValueError, match="BESS_STANDALONE_SCOPE_REQUIRED"):
        bess_config.apply_config(replace(pi, technical=replace(pi.technical, operating_hours_p90_10y=900.0)), contract)


# ── real Chromium ──────────────────────────────────────────────────────────────────────────────────────────────────

from tests.test_finco53_bess_browser import create_through_wizard, live, project_code_from, session  # noqa: E402,F401
from tests.test_workflow_c_browser_v1 import browser  # noqa: E402,F401


def _axe_path():
    path = os.environ.get("FINCO_AXE_CORE_PATH")
    if not path or not os.path.isfile(path):
        pytest.fail("FINCO_AXE_CORE_PATH must point at the pinned axe-core build (model_ci.yml installs it)")
    return path


@pytest.mark.parametrize("width", [390, 1440])
def test_storage_inputs_page_offers_no_p90_production_hours(live, browser, width):  # noqa: F811
    from tests.model_react_overnight_b_acceptance import horizontal_overflow

    context, page, log = session(browser, live, width=width, height=900)
    try:
        create_through_wizard(page, live, name=f"P90 battery {width}")
        code = project_code_from(page)
        for route in ("#inputs/project", "#inputs/technical", "#inputs/revenue"):
            page.goto("about:blank")
            page.goto(f"{live}/v2/model-react/{code}{route}")
            page.wait_for_selector("[data-grid-row], [data-field-id]", timeout=30000)
            page.wait_for_load_state("networkidle")
            assert page.locator(f"[data-grid-row='{P90}'], [data-field-id='{P90}']").count() == 0, route
            assert "P90-10y Operating Hours" not in page.locator("body").inner_text(), route
            assert not horizontal_overflow(page), f"horizontal overflow at {width}px on {route}"
        page.add_script_tag(path=_axe_path())
        out = page.evaluate("async () => (await axe.run(document, {runOnly: ['wcag2a', 'wcag2aa']}))"
                            ".violations.map(v => ({id: v.id, impact: v.impact}))")
        assert not [v for v in out if v["impact"] in ("serious", "critical")], out
        runs = context.request.get(f"{live}/v2/model-react/runs", params={"project": code}).json()["runs"]
        assert runs == []
        assert not log["errors"] and not log["failed"], log
    finally:
        context.close()
