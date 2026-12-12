"""F-19: the P50 capacity factor shown in the React Inputs field grid is derived from the saved P50 hours on every read.

Before: ``GET /v2/model-react/fields/project_setup`` returned the seed-time snapshot string, so after a P50 edit the grid kept
showing the old capacity factor (Solar 17.12 % after P50 was saved as 1,752 h, which is 20 %). The legacy Inputs/Production
sheets already compute ``P50 hours / 8,760``; the registry help text put ``capacity_mw`` in the denominator, which is
dimensionally wrong (P50 hours are full-load hours per MW). Storage has no P50 hours, so the field is not offered there.

Display only: the engine never reads this value; no Run, no write, missing P50 stays missing (never 0).
Synthetic reference-seeded projects only. Hand oracle: 1,752 / 8,760 = 0.2 exactly; 3,504 / 8,760 = 0.4 exactly.
"""
from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from tests.test_pr394_staging_corrections_v1 import env  # noqa: F401

CF = "project_setup.technical.capacity_factor"
P50 = "project_setup.technical.p50_hours"


def _fields(env, record):
    response = env.client.get("/v2/model-react/fields/project_setup", params={"project": record.project_code})
    assert response.status_code == 200, response.text[:300]
    payload = response.json()
    return payload, {f["field_id"]: f for f in payload["fields"]}


def _save_p50(env, record, payload, hours: str):
    save = payload["save"]
    return env.client.post(save["url"], data={
        "field_id": P50, "value": hours, "project": record.project_code, "sheet_id": "project_setup",
        "workbook_version": save["workbook_version"], "content_hash": save["content_hash"], "csrf_token": save["csrf_token"]},
        follow_redirects=False)


def _stored_snapshot_cf(record):
    from app.persistence.workspace_repository import get_workspace_state
    ws = get_workspace_state(user_id=record.user_id, project_id=record.project_id)
    return (ws.draft_snapshot or {}).get("capacity_factor")


@pytest.mark.parametrize(("kind", "seed_hours", "new_hours", "expected_pct"), [
    ("solar", 1500.0, "1752", 20.0),
    ("wind", 3000.0, "3504", 40.0),
])
def test_capacity_factor_follows_the_saved_p50_hours_without_a_run(env, kind, seed_hours, new_hours, expected_pct):
    record = env.create(kind)
    payload, fields = _fields(env, record)
    assert fields[P50]["value"] == seed_hours
    assert fields[CF]["binding_label"] == "display-only"
    assert fields[CF]["value"] == round(seed_hours / 8760 * 100, 2)

    response = _save_p50(env, record, payload, new_hours)
    assert response.status_code == 303 and "v2_err" not in response.headers.get("location", ""), response.headers

    _, fields = _fields(env, record)
    assert fields[P50]["value"] == float(new_hours)
    # Hand oracle (not the implementation): 1752/8760 = 0.2 and 3504/8760 = 0.4 exactly.
    assert fields[CF]["value"] == expected_pct
    assert fields[CF]["display_value"] == expected_pct

    # Save != Run and a read never writes: no Run history, and the stored seed-time string is left as it was.
    history = env.client.get("/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]
    assert history == []
    assert _stored_snapshot_cf(record) == f"{seed_hours / 8760 * 100:.2f}"


def test_help_text_never_puts_capacity_in_the_denominator(env):
    record = env.create("solar")
    _, fields = _fields(env, record)
    text = fields[CF]["help_text"]
    assert "8760 × capacity_mw" not in text and "capacity_mw)" not in text
    assert "8,760" in text and "Display only" in text


@pytest.mark.parametrize("raw", [None, "", "abc", float("nan"), float("inf"), -float("inf"), 0, 0.0, -5, True, False])
def test_missing_or_invalid_p50_is_unavailable_never_zero(raw):
    from app.v2.router import _derived_capacity_factor_pct
    pis = SimpleNamespace(get=lambda field_id: raw if field_id == P50 else None)
    assert _derived_capacity_factor_pct(pis) is None


@pytest.mark.parametrize(("hours", "pct"), [(876, 10.0), ("2190", 25.0), (8760, 100.0), (1, 0.01), (1314.0, 15.0)])
def test_formula_matches_the_hand_oracle(hours, pct):
    from app.v2.router import _derived_capacity_factor_pct
    pis = SimpleNamespace(get=lambda field_id: hours if field_id == P50 else None)
    value = _derived_capacity_factor_pct(pis)
    assert value is not None and math.isclose(value, pct, abs_tol=1e-12)


def test_storage_does_not_offer_a_p50_capacity_factor(tmp_path, monkeypatch):
    """Storage hides P50 hours and capacity; the derived P50 capacity factor is hidden with them (F-19 / irrelevant option)."""
    from app.v2.router import _build_sheet_fields

    class _Pis:
        template_source = "generic_storage_reference"
        snapshot_origin: dict = {}

        def get(self, field_id):
            return {"project_setup.identity.project_type": "Storage", P50: 1500.0}.get(field_id)

    ids = {row["field_id"] for row in _build_sheet_fields("project_setup", _Pis())}
    assert CF not in ids and P50 not in ids

    class _SolarPis(_Pis):
        template_source = "generic_solar_reference"

        def get(self, field_id):
            return {"project_setup.identity.project_type": "Solar", P50: 1500.0}.get(field_id)

    rows = {row["field_id"]: row for row in _build_sheet_fields("project_setup", _SolarPis())}
    assert rows[CF]["value"] == 17.12
