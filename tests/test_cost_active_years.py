"""N-04: a running cost with a first and a last year. The amounts entered by hand stay in the document and come back exactly."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.opex_annual_exceptions import (
    SCHEMA_VERSION, SCHEMA_VERSION_ACTIVE_YEARS, OpexAnnualExceptionError, apply_annual_exceptions_to_opex, document_token, keep_active_years,
    parse_active_years, parse_exceptions, validate_and_canonicalize,
)
from finco_core.inputs import OpexItem
from finco_core.opex.projections import opex_item_amount_at_year, opex_year

LINE, OTHER = "B.01.01", "B.02.01"
ITEMS = (OpexItem(name=LINE, y1_amount_keur=100.0, annual_inflation=0.02), OpexItem(name=OTHER, y1_amount_keur=50.0, annual_inflation=0.02))
HAND = [{"line_key": LINE, "year": 2, "amount_keur": 0.0}, {"line_key": LINE, "year": 7, "amount_keur": 333.25}, {"line_key": OTHER, "year": 7, "amount_keur": 9.0}]


def document(first=None, last=None, hand=HAND, horizon=10):
    years = [] if first is None else [{"line_key": LINE, "first_year": first, "last_year": last}]
    return validate_and_canonicalize({"schema_version": SCHEMA_VERSION_ACTIVE_YEARS, "overrides": hand, "active_years": years},
                                     horizon_years=horizon, allowed_line_keys=[LINE, OTHER])


def amounts(raw, horizon=10, item=0):
    line = apply_annual_exceptions_to_opex(ITEMS, raw, horizon_years=horizon)[item]
    return [opex_item_amount_at_year(line, y) for y in range(1, horizon + 1)]


def rise(year):
    return pytest.approx(100.0 * 1.02 ** (year - 1), abs=1e-9)


@pytest.mark.parametrize("first,last,used", [(3, 5, {3, 4, 5}), (1, 1, {1}), (10, 10, {10}), (4, None, set(range(4, 11))), (1, 6, set(range(1, 7)))])
def test_a_line_costs_nothing_outside_its_years_and_follows_its_rise_inside(first, last, used):
    values = amounts(document(first, last))
    for year, value in enumerate(values, 1):
        if year not in used:
            assert value == 0.0
        elif year == 2:
            assert value == 0.0      # the zero entered by hand
        elif year == 7:
            assert value == 333.25
        else:
            assert value == rise(year)      # the rise counts from year 1, not from the first year of the line
    assert amounts(document(first, last), item=1) == amounts(document(), item=1)


def test_removing_the_years_brings_every_entered_amount_back_byte_for_byte():
    before = document()
    assert json.loads(before)["schema_version"] == SCHEMA_VERSION
    ranged = document(3, 5)
    assert parse_exceptions(ranged) == parse_exceptions(before) and parse_active_years(ranged) == {LINE: (3, 5)}
    assert document() == before and document_token(document()) == document_token(before)
    assert document(1, None) == before      # every year is no choice at all


def test_a_longer_life_does_not_bring_the_cost_back_and_a_shorter_one_can_still_run():
    raw = document(3, 5)
    assert amounts(raw, horizon=15)[5:] == [0.0] * 10
    short = document(3, 9, hand=[])
    assert amounts(short, horizon=6) == [0.0, 0.0, rise(3), rise(4), rise(5), rise(6)]
    assert amounts(document(4, None, hand=[]), horizon=12)[-1] == rise(12)


def test_contingency_follows_the_years():
    items = (*ITEMS, OpexItem(name="B.13", y1_amount_keur=0.0, annual_inflation=0.0, percentage_of_opex=0.05))
    applied = apply_annual_exceptions_to_opex(items, document(3, 5, hand=[]), horizon_years=10)
    assert opex_year(applied, 8) == pytest.approx(50.0 * 1.02 ** 7 * 1.05)


@pytest.mark.parametrize("row,code", [
    ({"line_key": LINE, "first_year": 5, "last_year": 4}, "OPEX_ANNUAL_ACTIVE_YEARS_INVALID"), ({"line_key": LINE, "first_year": 0, "last_year": 4}, "OPEX_ANNUAL_ACTIVE_YEARS_INVALID"),
    ({"line_key": LINE, "first_year": True, "last_year": 4}, "OPEX_ANNUAL_ACTIVE_YEARS_INVALID"), ({"line_key": LINE, "first_year": 1.5, "last_year": 4}, "OPEX_ANNUAL_ACTIVE_YEARS_INVALID"),
    ({"line_key": LINE, "first_year": 1, "last_year": 11}, "OPEX_ANNUAL_YEAR_INVALID"), ({"line_key": "B.99", "first_year": 1, "last_year": 2}, "OPEX_ANNUAL_LINE_UNKNOWN"),
    ({"line_key": "B.13", "first_year": 1, "last_year": 2}, "OPEX_ANNUAL_DERIVED_LINE_UNSUPPORTED"), ({"line_key": LINE, "first_year": 1, "last_year": 2, "note": "x"}, "OPEX_ANNUAL_ROW_INVALID")])
def test_wrong_years_are_refused(row, code):
    with pytest.raises(OpexAnnualExceptionError) as refused:
        validate_and_canonicalize({"schema_version": SCHEMA_VERSION_ACTIVE_YEARS, "overrides": [], "active_years": [row]}, horizon_years=10, allowed_line_keys=[LINE])
    assert refused.value.code == code
    with pytest.raises(OpexAnnualExceptionError, match="DUPLICATE"):
        good = {"line_key": LINE, "first_year": 1, "last_year": 2}
        validate_and_canonicalize({"schema_version": SCHEMA_VERSION_ACTIVE_YEARS, "active_years": [good, good]}, horizon_years=10, allowed_line_keys=[LINE])


def test_a_page_that_does_not_know_the_years_keeps_them():
    stored = document(3, 5)
    old_page = json.dumps({"schema_version": SCHEMA_VERSION, "overrides": HAND[:1]})
    assert parse_active_years(keep_active_years(old_page, stored)) == {LINE: (3, 5)}
    assert keep_active_years(old_page, "") == old_page and parse_active_years(keep_active_years("", stored)) == {LINE: (3, 5)}
    removed = json.dumps({"schema_version": SCHEMA_VERSION_ACTIVE_YEARS, "overrides": [], "active_years": []})
    assert keep_active_years(removed, stored) == removed


def test_a_project_saves_runs_and_restores_the_years(tmp_path, monkeypatch):
    """Full routes: save, read back, run, change the life, remove the years; the old Run keeps its figures."""
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    import uuid
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.auth import COOKIE_NAME, create_session_token
    from app.persistence import db
    from app.persistence.run_history_repository import get_run_history
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.reference_seed_service import create_reference_seeded_project
    from app.v2.react_opex_lines import router as lines_router
    from app.v2.router import router as v2_router
    from app.workbook.financing_csrf import issue_token
    from app.workbook.registry import WORKBOOK
    from app.workbook.workbook_identity import assemble_consistent_for_get
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "years.db"))
    db.init_db()
    app = FastAPI()
    app.include_router(v2_router, prefix="/v2")
    app.include_router(lines_router, prefix="/v2")
    user = "years-owner"
    project = create_reference_seeded_project(user_id=user, template_source="generic_solar_reference", requested_name="Years", capacity_mw=50.0)
    token = create_session_token(user_id=user, username="owner")
    client = TestClient(app)
    client.cookies.set(COOKIE_NAME, token)
    request = SimpleNamespace(cookies={COOKIE_NAME: token}, state=SimpleNamespace())
    code = project.project_code
    assert client.get("/v2/workbook", params={"project": code}).status_code == 200

    def run():
        identity = assemble_consistent_for_get(user, project.project_id, WORKBOOK.version)
        r = client.post("/v2/workbook/run", headers={"Accept": "application/json"}, follow_redirects=False, data={
            "project": code, "csrf_token": issue_token(request, code, purpose="workbook-run-v1"), "content_hash": identity.composite_hash,
            "workbook_version": WORKBOOK.version, "run_intent_id": str(uuid.uuid4())})
        assert r.status_code == 200 and r.json()["outcome"] == "COMMITTED", r.text
        return [p["operating_expenses_keur"] for p in get_run_history(user, project.project_id)[0].financial_statements["pnl"]["periods"]]

    def editor():
        return client.get("/v2/model-react/opex-projection/annual-exceptions/editor", params={"project": code}).json()

    def save(**body):
        meta = editor()
        r = client.post(meta["endpoint"], json={"project": code, **{k: meta[k] for k in ("csrf_token", "workbook_version", "content_hash", "scenario_id", "base_token")}, **body})
        assert r.status_code == 200, r.text

    def line():
        groups = client.get("/v2/model-react/opex-projection/lines", params={"project": code}).json()["groups"]
        return next(ln for g in groups for ln in g["lines"] if ln["y1_keur"] > 0)

    key, plain = line()["business_code"], line()["values"]
    hand = [{"line_key": key, "year": 2, "amount_keur": 0.0}, {"line_key": key, "year": 9, "amount_keur": 77.5}]
    save(overrides=hand)
    stored = get_workspace_state(user, project.project_id).draft_snapshot["opex_annual_exceptions_json"]
    entered = run()
    save(overrides=hand, active_years=[{"line_key": key, "first_year": 3, "last_year": 5}])
    shown = line()
    assert shown["active_years"] == [3, 5] and shown["overridden_years"] == [2, 9] and shown["inherited_values"] == plain
    assert shown["values"] == [0.0, 0.0, *plain[2:5], *[0.0] * (len(plain) - 5)]
    assert editor()["overrides"] == hand
    assert len(get_run_history(user, project.project_id)) == 1      # Save does not run
    ranged = run()
    assert ranged != entered and [r.financial_statements["pnl"]["periods"][-1]["operating_expenses_keur"] for r in get_run_history(user, project.project_id)][1] == entered[-1]
    save(overrides=hand)      # the earlier page: it sends no years, and they stay
    assert editor()["active_years"] == [{"line_key": key, "first_year": 3, "last_year": 5}]
    save(overrides=hand, active_years=[])
    assert get_workspace_state(user, project.project_id).draft_snapshot["opex_annual_exceptions_json"] == stored
    assert run() == entered


def test_the_years_of_a_line_switched_off_later_do_not_block_another_line():
    sent = json.dumps({"schema_version": SCHEMA_VERSION, "overrides": [HAND[2]]})      # an older page: it sends no first and last years
    assert parse_active_years(keep_active_years(sent, document(3, 5), [LINE, OTHER])) == {LINE: (3, 5)}
    kept = keep_active_years(sent, document(3, 5), [OTHER])
    assert json.loads(validate_and_canonicalize(kept, horizon_years=10, allowed_line_keys=[OTHER]))["overrides"] == [HAND[2]]
