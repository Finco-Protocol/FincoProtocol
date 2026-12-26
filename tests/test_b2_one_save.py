"""B2: one Save for the whole workspace. Real HTTP on synthetic projects.

``POST /v2/workbook/save-all`` takes every document of the workspace, writes each through the body of its own existing writer and
commits all of them or none. The separate routes stay; for each document the one Save must store exactly what its own route stores.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import re
import threading
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.auth import COOKIE_NAME, create_session_token
from app.persistence import db
from app.persistence.run_history_repository import get_run_history
from app.persistence.scenarios_repository import list_scenarios
from app.persistence.workspace_repository import get_workspace_state
from app.v2 import save_documents
from tests.test_finco53_bess_creator_lifecycle import USER as BESS_USER, _projection, released  # noqa: F401
from tests.test_finco53d_bess_cost_categories import _doc as cost_document, _n_periods, _prepare as storage_project
from tests.test_finco59_interest_tax_http import _config as tax_config
from tests.test_investor_f4_p1 import document as agreement_document
from tests.test_model_decision_workspace_v2 import env  # noqa: F401

URL = "/v2/workbook/save-all"
USER = "one-save-owner"
SOLAR = ("interest_tax", "merchant_curve", "co2_curve", "project_name", "capacity", "contingency_capex", "contingency_opex", "scenarios", "investors")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "one_save.db"))
    db.init_db()
    import main_web
    return TestClient(main_web.app, cookies={COOKIE_NAME: create_session_token(user_id=USER, username="admin")})


def project(kind="solar", user=USER):
    from app.services.reference_seed_service import create_reference_seeded_project
    return create_reference_seeded_project(user_id=user, requested_name=f"One save {uuid.uuid4().hex[:6]}",
                                           template_source=f"generic_{kind}_reference", capacity_mw=16)


def read(client, path, code, **params):
    reply = client.get(path, params={"project": code, **params})
    assert reply.status_code == 200, reply.text[:400]
    return reply.json()


def workspace(client, code):
    return read(client, "/v2/model-react/workspace", code)


def curves(client, code):
    return read(client, "/v2/model-react/revenue/curves", code)


def scenario(client, record, name, active=False):
    """Creating a scenario opens it; the tests go back to Base unless they are about the open scenario."""
    from tests.model_mutation_csrf import post_valid_mutation
    assert post_valid_mutation(client, "/v2/workbook/scenarios/create", data={"project": record.project_code, "scenario_name": name}).status_code == 200
    if not active:
        from tests.test_n05_scenario_grid import select
        select(client, record, next(s for s in list_scenarios(USER, record.project_id) if s.is_base_case).scenario_id)


def documents(client, record, *keys, **values):
    """The request part of each document, from the same reads the pages use."""
    code, out = record.project_code, {}
    for key in keys or SOLAR:
        if key == "interest_tax":
            page = read(client, "/v2/model-react/tax/interest", code)
            out[key] = ({"action": "save", "config": tax_config("fully_non_deductible", cap=False)}, page["save"]["base_token"])
        elif key == "merchant_curve":
            page = curves(client, code)
            out[key] = ({"action": "save", "points": [{"year": r["year"], "price_eur_mwh": 95.0} for r in page["curves"]["rows"] if r["merchant_required"]]}, page["save"]["base_token"])
        elif key == "co2_curve":
            out[key] = ({"action": "save", "co2_enabled": True, "co2_mode": "scalar", "co2_scalar_eur_mwh": 4}, curves(client, code)["save"]["base_token"])
        elif key == "project_name":
            out[key] = ({"value": "Renamed together"}, None)
        elif key == "capacity":
            out[key] = ({"value": "18"}, None)
        elif key.startswith("contingency"):
            out[key] = ({"pct": 0 if key.endswith("opex") else 6}, None)
        elif key == "scenarios":
            grid = read(client, "/v2/model-react/scenario-grid", code)
            column = next(c for c in grid["columns"] if not c["is_base"])
            out[key] = ({"edits": [{"scenario_id": column["id"], "version": column["version"], "values": {"price": 41}}]}, None)
        elif key == "investors":
            out[key] = ({"action": "save", "agreement": json.dumps(agreement_document())}, None)
    for key, value in values.items():
        out[key] = (value, out.get(key, (None, None))[1])
    return out


def body(client, record, parts, **over):
    page = workspace(client, record.project_code)
    return {"project": record.project_code, "csrf_token": page["save_all"]["csrf_token"], "workbook_version": page["workbook"]["version"],
            "content_hash": page["workbook"]["composite_hash"], "scenario_id": page["workbook"]["scenario_id"], "request_id": "b2-" + uuid.uuid4().hex[:16],
            "workspace_documents": [{"key": k, "value": v if isinstance(v, str) else json.dumps(v), **({"base_token": t} if t else {})} for k, (v, t) in parts.items()],
            **over}


def everything():
    """Every row of every table: a refused Save must leave all of it as it was, versions, ledgers and requests included."""
    conn = db.get_connection()
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {t: sorted(repr(tuple(r)) for r in conn.execute(f'SELECT * FROM "{t}"')) for t in tables}
    finally:
        conn.close()


def cost_lines(record, count=2):
    with db.get_cursor() as cur:
        rows = cur.execute("SELECT * FROM capex_sub_lines WHERE project_id=? AND is_active=1 ORDER BY sub_line_id", (record.project_id,)).fetchall()[:count]
    return [{"kind": "capex", "sub_line_id": r["sub_line_id"], "label": r["label"], "amount_keur": repr(float(r["amount_keur"]) + 7), "row_version": r["updated_at"]} for r in rows]


CELLS = [{"field_id": "project_setup.technical.p50_hours", "value": "1611"}]


def equity(client, record, coupon=11.0):
    page = read(client, "/v2/model-react/financing/equity-shl", record.project_code)
    from tests.test_finco58_http_save_run_export import _eq_shl_cfg
    return {"action": "save", "config_json": json.dumps(_eq_shl_cfg(sc=900, sp=0, oe=0, coupon=coupon)), "base_token": page["save"]["base_token"]}


# ── B-20, B-24: together or not at all, once ──

@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_everything_in_one_request_is_saved_once_and_read_back(client, kind):
    record = project(kind)
    scenario(client, record, "Low", active=kind == "wind")           # Wind: the same Save while a scenario of its own is open
    history = get_run_history(USER, record.project_id)
    request = body(client, record, documents(client, record), cells=[] if kind == "wind" else CELLS, cost_lines=cost_lines(record), equity_shl=equity(client, record, 11.0 if kind == "solar" else 5.0))
    assert set(workspace(client, record.project_code)["save_all"]["workspace_documents"]) == set(SOLAR)
    price = 41
    if kind == "wind":                                               # the open scenario gets 41 in this very Save, and 41 does not repay the loan of this very Save
        before, refused = everything(), client.post(URL, json=request)
        assert refused.status_code == 422 and refused.json()["code"] == "SHL_MATURITY_RESIDUAL_FAILS_CLOSED" and everything() == before
        price, part = 90, next(d for d in request["workspace_documents"] if d["key"] == "scenarios")
        part["value"] = part["value"].replace('"price": 41', '"price": 90')
    reply = client.post(URL, json=request)
    assert reply.status_code == 200, reply.text[:600]
    answer = reply.json()
    now = workspace(client, record.project_code)
    assert answer["content_hash"] == now["workbook"]["composite_hash"] and answer["model_executed"] is False and answer["replayed"] is False
    assert now["project"]["name"] == "Renamed together"
    assert read(client, "/v2/model-react/tax/interest", record.project_code)["effective"]["shl_deductibility"] == "fully_non_deductible"
    prices = curves(client, record.project_code)["curves"]
    assert {p["price_eur_mwh"] for p in json.loads(prices["merchant"]["raw_json"])} == {95.0} and prices["co2"]["scalar_eur_mwh"] == 4
    draft = get_workspace_state(USER, record.project_id).draft_snapshot
    assert float(draft["capacity_mw"]) == 18
    from app.persistence.projects_repository import get_project_by_id
    from app.contingency_authority import read_authority
    replay = get_project_by_id(record.project_id).replay_metadata
    assert read_authority(replay, "capex") == 6 and read_authority(replay, "opex") == 0                    # 0 is stored, not "empty"
    own = next(s for s in list_scenarios(USER, record.project_id) if s.scenario_name == "Low").overrides
    assert own["tariff_eur_mwh"] == price and (len(own) == 1) == (kind == "solar")
    from app.model_v2.investor_f4 import SNAPSHOT_KEY
    assert json.loads((draft if kind == "solar" else own)[SNAPSHOT_KEY])["agreement_id"] == agreement_document()["agreement_id"]
    assert SNAPSHOT_KEY not in (own if kind == "solar" else draft)
    assert get_run_history(USER, record.project_id) == history

    stored = everything()
    again = client.post(URL, json=request)                                             # the same request once more: the same answer, nothing written
    assert again.status_code == 200 and again.json()["replayed"] is True and again.json()["content_hash"] == answer["content_hash"]
    assert everything() == stored
    other = copy.deepcopy(request)
    other["workspace_documents"][0]["value"] = json.dumps({"action": "clear", "config": None})
    refused = client.post(URL, json=other)
    assert refused.status_code == 409 and refused.json()["code"] == "SAVE_ALL_REQUEST_ID_REUSED" and everything() == stored


def test_the_order_of_the_documents_does_not_matter_and_an_old_request_keeps_its_fingerprint(client):
    from app.v2.save_all_commands import SaveAllInput
    from app.v2.save_documents import WorkspaceDocument
    old = SaveAllInput(request_id="x" * 8, workbook_version="v", content_hash="h", scenario_id=None, cells=(("a", "1"),))
    assert "workspace_documents" not in old.canonical_body()
    a, b = WorkspaceDocument("capacity", "1"), WorkspaceDocument("interest_tax", "2", "t")
    assert replace(old, workspace_documents=(a, b)).canonical_body() == replace(old, workspace_documents=(b, a)).canonical_body()


SEPARATE = {
    "interest_tax": lambda c, r, v, t: _own(c, "/v2/model-react/tax/interest", r, {**v, "scenario_id": None}, t),
    "merchant_curve": lambda c, r, v, t: _own(c, "/v2/model-react/revenue/curves", r, {**v, "target": "merchant"}, t),
    "co2_curve": lambda c, r, v, t: _own(c, "/v2/model-react/revenue/curves", r, {**v, "target": "co2"}, t),
}


def _own(client, path, record, value, _token):
    saved = read(client, path, record.project_code)["save"]
    keys = ("csrf_token", "content_hash", "workbook_version", "base_token")
    reply = client.post(path, json={"project": record.project_code, **{k: saved[k] for k in keys}, **value})
    assert reply.status_code == 200, reply.text[:300]


@pytest.mark.parametrize("key", sorted(SEPARATE))
def test_one_save_stores_exactly_what_the_separate_route_stores(client, key):
    one, two = project(), project()
    part = documents(client, one, key)
    assert client.post(URL, json=body(client, one, part)).status_code == 200
    SEPARATE[key](client, two, *part[key])
    drafts = [dict(get_workspace_state(USER, r.project_id).draft_snapshot) for r in (one, two)]
    different = {k for k in drafts[0].keys() | drafts[1].keys() if drafts[0].get(k) != drafts[1].get(k)}
    assert different <= {"active_project", "project_name", "project_code"}, different


# ── B-20: one bad part, one old version ──

BAD = {
    "interest_tax": ({"action": "save", "config": {**tax_config(), "custom_deductible_pct": 140}}, "Tax"),
    "merchant_curve": ({"action": "save", "points": [{"year": 2031, "price_eur_mwh": 50}]}, "Revenue"),
    "co2_curve": ({"action": "save", "co2_enabled": True, "co2_mode": "scalar", "co2_scalar_eur_mwh": -1}, "Revenue"),
    "project_name": ({"value": ""}, "Project"), "capacity": ({"value": "-5"}, "Project"),
    "contingency_capex": ({"pct": 101}, "Costs"), "contingency_opex": ({"pct": True}, "Costs"),
    "scenarios": ({"edits": []}, "Scenarios"), "investors": ({"action": "save", "agreement": "{}"}, "Funding"),
}


@pytest.mark.parametrize("key", SOLAR)
def test_one_bad_document_stops_all_and_is_named_with_its_page(client, key):
    record = project()
    scenario(client, record, "Low")
    before = everything()
    reply = client.post(URL, json=body(client, record, documents(client, record, **{key: BAD[key][0]}), cells=CELLS))
    answer = reply.json()
    assert reply.status_code in (409, 422), reply.text[:300]
    assert [(p["document"], p["page"]) for p in answer["problems"]] == [(key, BAD[key][1])], answer
    assert answer["problems"][0]["message"] and answer["message"] == answer["problems"][0]["message"]
    assert everything() == before


def test_every_problem_is_listed_at_once_also_from_the_first_combined_save(client):
    record = project()
    before = everything()
    parts = documents(client, record, "capacity", "co2_curve", "merchant_curve", merchant_curve={"action": "save", "points": [{"year": 2031, "price_eur_mwh": 50}]})
    first = first_save(client, record)
    years = {**json.loads(first["opex_annual_exceptions_json"]), "overrides": [{"line_key": "NO-SUCH-LINE", "year": 2, "amount_keur": 44}]}
    bad = {"opex_annual_exceptions_json": json.dumps(years), "opex_annual_exceptions_base_token": first["opex_annual_exceptions_base_token"]}
    reply = client.post(URL, json=body(client, record, parts, cells=CELLS, cost_lines=cost_lines(record, 1), **bad))
    assert reply.status_code == 422 and {p["document"]: p["page"] for p in reply.json()["problems"]} == {"merchant_curve": "Revenue", "opex_annual_exceptions": "Costs"}, reply.text[:600]
    assert everything() == before
    # 552-04: with an old version among the parts the Save ends there, before the first write, so only the versions are reported.
    lines = cost_lines(record, 1)
    lines[0]["row_version"] = "2001-01-01T00:00:00"
    reply = client.post(URL, json=body(client, record, parts, cells=CELLS, cost_lines=lines, **bad))
    assert reply.status_code == 409 and [(p["document"], p["page"]) for p in reply.json()["problems"]] == [("cost_lines", "Costs")] and everything() == before
    twice = body(client, record, documents(client, record, "capacity"))
    twice["workspace_documents"] *= 2
    unknown = body(client, record, {"run": ({}, None), "bess_costs": ({"document": "{}"}, None)})
    for request, codes in ((twice, {"SAVE_ALL_DUPLICATE_DOCUMENT"}), (unknown, {"SAVE_ALL_DOCUMENT_UNKNOWN", "SAVE_ALL_DOCUMENT_NOT_APPLICABLE"})):
        reply = client.post(URL, json=request)
        assert reply.status_code == 422 and {p["code"] for p in reply.json()["problems"]} == codes
    assert everything() == before


@pytest.mark.parametrize("key", ["interest_tax", "merchant_curve", "co2_curve", "scenarios", "investors"])
def test_an_old_document_version_stops_all_even_with_the_newest_project_version(client, key):
    record = project()
    scenario(client, record, "Low")
    old = documents(client, record)
    assert client.post(URL, json=body(client, record, {key: old[key]})).status_code == 200
    before = everything()
    request = body(client, record, old if key != "investors" else {k: v for k, v in old.items() if k != "scenarios"}, cells=CELLS)       # newest project version, old document versions
    reply = client.post(URL, json=request)
    names = {p["document"] for p in reply.json()["problems"]}
    assert reply.status_code == 409 and key in names and names <= {key, "merchant_curve", "co2_curve", "scenarios"}, reply.text[:500]
    # the two price lists share one version, and a scenario's version covers the project values it inherits
    assert everything() == before


def test_an_old_project_version_names_the_document_that_was_changed(client):
    record = project()
    request = body(client, record, documents(client, record, "interest_tax", "capacity"))
    assert client.post(URL, json=body(client, record, documents(client, record, "interest_tax"))).status_code == 200
    before = everything()
    reply = client.post(URL, json=request)
    assert reply.status_code == 409 and reply.json()["reload"] is True and [p["document"] for p in reply.json()["problems"]] == ["interest_tax"]
    assert everything() == before


def test_the_same_co2_price_from_two_pages_is_refused(client):
    record = project()
    scenario(client, record, "Low", active=True)
    parts = documents(client, record, "co2_curve", "scenarios")
    parts["scenarios"][0]["edits"][0]["values"] = {"co2": 9}
    before = everything()
    reply = client.post(URL, json=body(client, record, parts))
    assert reply.status_code == 422 and reply.json()["problems"][0]["code"] == "SAVE_ALL_SAME_VALUE_TWICE" and everything() == before


@pytest.mark.parametrize("field,key", [("revenue.balancing.co2_price_eur_mwh", "co2_curve"), ("revenue.merchant.price_curve_json", "merchant_curve"),
                                       ("investor.agreement.common_equity", "investors"), ("project_setup.technical.capacity_mw", "capacity")])
def test_a_field_and_the_document_that_writes_it_are_not_both_accepted(client, field, key):
    record = project()
    before = everything()
    reply = client.post(URL, json=body(client, record, documents(client, record, key), cells=[{"field_id": field, "value": "7"}]))
    assert reply.status_code == 422 and [(p["document"], p["code"]) for p in reply.json()["problems"]] == [(key, "SAVE_ALL_SAME_VALUE_TWICE")], reply.text[:400]
    assert everything() == before


def test_an_old_version_of_any_part_says_so_in_words_and_asks_to_read_again(client):
    record = project()
    before = everything()
    parts = documents(client, record, "capacity")
    lines = cost_lines(record, 1)
    lines[0]["row_version"] = "2001-01-01T00:00:00"
    old = {"cost_lines": {"cost_lines": lines},
           "opex_annual_exceptions": {"opex_annual_exceptions_json": "{}", "opex_annual_exceptions_base_token": "old"},
           "equity_shl": {"equity_shl": {"action": "clear", "base_token": "old"}}}
    for name, extra in old.items():
        reply = client.post(URL, json=body(client, record, parts, **extra))
        problem = next(p for p in reply.json()["problems"] if p["document"] == name)
        assert reply.status_code == 409 and problem["reload"] is True and problem["message"].startswith("These values were changed elsewhere"), (name, reply.text[:400])
        assert problem["code"].isupper() and everything() == before


def test_a_huge_number_and_a_broken_character_are_refused_in_words(client):
    record = project()
    before = everything()
    for key, value, code in (("co2_curve", {"action": "save", "co2_enabled": True, "co2_mode": "scalar", "co2_scalar_eur_mwh": 10 ** 400}, "CO2_CURVE_NUMBER_TOO_LARGE"),
                             ("project_name", {"value": "\ud800"}, "PROJECT_NAME_TEXT_INVALID")):
        token = documents(client, record, "co2_curve")["co2_curve"][1] if key == "co2_curve" else None
        reply = client.post(URL, json=body(client, record, {key: (value, token)}))
        assert reply.status_code == 422 and reply.json()["problems"][0]["code"] == code and "codec" not in reply.text, reply.text[:400]
    assert everything() == before


# ── B-23: a fault after each step ──

@pytest.mark.parametrize("key", SOLAR)
def test_a_fault_after_each_document_leaves_nothing(client, monkeypatch, key):
    record = project()
    scenario(client, record, "Low")
    request = body(client, record, documents(client, record), cells=CELLS, cost_lines=cost_lines(record))
    before, owner, written = everything(), save_documents.OWNERS[key], []

    def broken(scope, document):
        owner.apply(scope, document)
        written.append(scope.cur.connection.total_changes)
        raise RuntimeError("disk")
    monkeypatch.setitem(save_documents.OWNERS, key, replace(owner, apply=broken))
    assert client.post(URL, json=request).status_code == 500
    assert written and written[0] > 0 and everything() == before


@pytest.mark.parametrize("step", ["finalize_identity_in_tx", "apply_cost_lines_in_tx", "request row"])
def test_a_fault_at_the_shared_steps_leaves_nothing(client, monkeypatch, step):
    from app.v2 import save_all_commands as module
    record = project()
    request = body(client, record, documents(client, record, "interest_tax", "capacity"), cost_lines=cost_lines(record))
    before = everything()
    if step == "request row":
        with db.get_connection() as conn:
            conn.execute("CREATE TRIGGER no_requests AFTER INSERT ON save_all_requests BEGIN SELECT RAISE(ABORT, 'full'); END")
    else:
        real = getattr(module, step)

        def broken(*args, **kwargs):
            real(*args, **kwargs)
            raise RuntimeError("disk")
        monkeypatch.setattr(module, step, broken)
    assert client.post(URL, json=request).status_code == 500
    assert everything() == before


# ── B-25: two at the same time ──

def test_two_browsers_at_the_same_time_one_is_saved_and_one_is_told(client):
    record = project()
    requests = [body(client, record, documents(client, record, "capacity", "interest_tax", capacity={"value": v})) for v in ("18", "19")]
    answers, gate = [None, None], threading.Barrier(2)

    def send(i):
        mine = TestClient(client.app, cookies=dict(client.cookies))
        gate.wait()
        answers[i] = mine.post(URL, json=requests[i])
    threads = [threading.Thread(target=send, args=(i,)) for i in range(2)]
    [t.start() for t in threads]; [t.join(60) for t in threads]
    assert sorted(a.status_code for a in answers) == [200, 409], [a.text[:200] for a in answers]
    winner = next(i for i, a in enumerate(answers) if a.status_code == 200)
    assert answers[1 - winner].json()["reload"] is True
    assert float(get_workspace_state(USER, record.project_id).draft_snapshot["capacity_mw"]) == (18, 19)[winner]


# ── B-26: the same people are refused ──

def test_other_users_and_example_projects_are_refused(client):
    record = project()
    request = body(client, record, documents(client, record, "interest_tax", "capacity"))
    before = everything()
    stranger = TestClient(client.app, cookies={COOKIE_NAME: create_session_token(user_id="someone-else", username="admin")})
    assert stranger.post(URL, json=request).status_code == 403                    # the token belongs to another session
    assert TestClient(client.app).post(URL, json=request).status_code in (401, 403)
    assert client.post(URL, json={**request, "csrf_token": "x"}).status_code == 403
    from app.workbook.financing_csrf import issue_token
    foreign = issue_token(SimpleNamespace(cookies=dict(stranger.cookies), state=SimpleNamespace()), record.project_code, purpose="model-save-all-v1")
    assert stranger.post(URL, json={**request, "csrf_token": foreign}).status_code == 404
    assert everything() == before
    page = client.get("/v2/model-react/workspace", params={"project": "generic_solar_reference"})
    if page.status_code == 200:
        assert page.json()["save_all"]["available"] is False
    token = issue_token(SimpleNamespace(cookies=dict(client.cookies), state=SimpleNamespace()), "generic_solar_reference", purpose="model-save-all-v1")
    assert client.post(URL, json={**request, "project": "generic_solar_reference", "csrf_token": token}).status_code in (403, 404)


def test_a_visitor_gets_the_same_answer_as_on_the_separate_routes(client):
    """A visitor (demo) may save what the separate pages let a visitor save, and nothing else."""
    from app import auth
    from app.workbook.solar_financing_draft import FIELD_ID
    visitor, stranger = auth.new_demo_user_id(), auth.new_demo_user_id()
    session = lambda who: TestClient(client.app, cookies={auth.DEMO_COOKIE_NAME: auth.create_demo_session_token(who)})  # noqa: E731
    own, other, record = session(visitor), session(stranger), project(user=visitor)
    parts = documents(own, record, "interest_tax", "capacity")
    request, before = body(own, record, parts), everything()
    locked = own.post(URL, json={**request, "request_id": "visitor-locked-1", "document_cells": [{"field_id": FIELD_ID, "value": "", "base": ""}]})
    assert locked.status_code == 403 and "SIGNED_IN_OWNER_REQUIRED" in locked.text      # the one document a visitor may not save stops all of them
    from app.workbook.financing_csrf import issue_token
    foreign = issue_token(SimpleNamespace(cookies=dict(other.cookies), state=SimpleNamespace()), record.project_code, purpose="model-save-all-v1")
    assert other.post(URL, json={**request, "csrf_token": foreign}).status_code == 404
    assert everything() == before
    assert own.post(URL, json=request).status_code == 200
    assert float(get_workspace_state(visitor, record.project_id).draft_snapshot["capacity_mw"]) == 18


# ── B-27: Save is not Run ──

def test_twenty_saves_never_run_the_model_and_write_no_history(client, monkeypatch):
    from app.runtime import model_execution

    async def never(*args, **kwargs):
        raise AssertionError("a Save ran the model")
    monkeypatch.setattr(model_execution, "run_model_process", never)
    record = project()
    for n in range(20):
        reply = client.post(URL, json=body(client, record, documents(client, record, "capacity", "co2_curve", capacity={"value": str(17 + n)},
                                                                    co2_curve={"action": "save", "co2_enabled": True, "co2_mode": "scalar", "co2_scalar_eur_mwh": n})))
        assert reply.status_code == 200, reply.text[:300]
    assert get_run_history(USER, record.project_id) == []
    assert curves(client, record.project_code)["curves"]["co2"]["scalar_eur_mwh"] == 19


def test_other_technologies_accept_only_what_they_have(client):
    for kind in ("data_center", "ev_charging"):
        record = project(kind)
        assert workspace(client, record.project_code)["save_all"]["workspace_documents"] == ["project_name", "capacity", "investors"]
        reply = client.post(URL, json=body(client, record, {"project_name": ({"value": f"{kind} renamed"}, None)}))
        assert reply.status_code == 200, reply.text[:300]
        assert workspace(client, record.project_code)["project"]["name"] == f"{kind} renamed"
        refused = client.post(URL, json=body(client, record, {"interest_tax": ({"action": "clear", "config": None}, "x")}))
        assert refused.status_code == 422 and refused.json()["code"] == "SAVE_ALL_DOCUMENT_NOT_APPLICABLE"


# ── Battery ──

@pytest.fixture
def storage(released, monkeypatch):  # noqa: F811
    from app.v2.grid_router import router as grid
    released.client.app.include_router(grid, prefix="/v2")
    return released


def _battery(env, record):  # noqa: F811
    page = _projection(env, record)
    contract = copy.deepcopy(page["contract"])
    contract["variable_om_eur_per_dc_mwh"] = 0.75
    periods = _n_periods(env, record)
    capex = {"battery": (8000.5, "bess_cells", 8, [100] + [0] * (periods - 1))}
    return page, {"bess_contract": (json.dumps(contract), page["save"]["contracts_base_token"]), "bess_costs": ({"document": json.dumps(cost_document(capex=capex))}, None)}


def test_battery_plan_costs_and_fields_are_one_save_and_the_change_of_cost_basis_is_still_confirmed(storage):
    record = storage_project(storage, "One save battery")
    page, parts = _battery(storage, record)
    client = storage.client
    assert workspace(client, record.project_code)["save_all"]["workspace_documents"] == ["project_name", "capacity", "bess_contract", "bess_costs", "investors"]
    before = everything()
    cells = [{"field_id": "debt.senior.interest_rate_pct", "value": "6"}]
    reply = client.post(URL, json=body(client, record, parts, cells=cells))
    problem = reply.json()["problems"][0]
    assert reply.status_code == 409, reply.text[:400]
    assert problem["code"] == "BESS_COST_CONVERSION_ACK_REQUIRED" and problem["page"] == "Costs" and everything() == before
    parts["bess_costs"] = ({"document": parts["bess_costs"][0]["document"], "acknowledge": problem["detail"]["acknowledge"]}, None)
    reply = client.post(URL, json=body(client, record, parts, cells=cells))
    assert reply.status_code == 200, reply.text[:500]
    now = _projection(storage, record)
    assert now["contract"]["variable_om_eur_per_dc_mwh"] == 0.75 and now["costs"]["mode"] == "ITEMIZED"
    assert float(get_workspace_state(BESS_USER, record.project_id).draft_snapshot["interest_rate_pct"]) == 6
    assert get_run_history(BESS_USER, record.project_id) == []


@pytest.mark.parametrize("key", ["bess_contract", "bess_costs"])
def test_a_fault_after_a_battery_document_leaves_nothing(storage, monkeypatch, key):
    record = storage_project(storage, "Battery fault")
    _page, parts = _battery(storage, record)
    client = storage.client
    first = client.post(URL, json=body(client, record, parts)).json()["problems"][0]["detail"]["acknowledge"]      # the change of the cost basis, as previewed
    parts["bess_costs"] = ({"document": parts["bess_costs"][0]["document"], "acknowledge": first}, None)
    request, before, owner = body(client, record, parts), everything(), save_documents.OWNERS[key]

    def broken(scope, document):
        owner.apply(scope, document)
        raise RuntimeError("disk")
    monkeypatch.setitem(save_documents.OWNERS, key, replace(owner, apply=broken))
    with pytest.raises(RuntimeError):
        client.post(URL, json=request)
    assert everything() == before


def test_an_old_battery_plan_and_a_closed_release_are_refused(storage, monkeypatch):
    from app.workbook import bess_config
    record = storage_project(storage, "Battery old")
    _page, parts = _battery(storage, record)
    client = storage.client
    contract = {"bess_contract": parts["bess_contract"]}
    assert client.post(URL, json=body(client, record, contract)).status_code == 200
    before = everything()
    reply = client.post(URL, json=body(client, record, contract))
    assert reply.status_code == 409 and reply.json()["problems"][0]["page"] == "Battery" and everything() == before
    fresh = body(client, record, {"bess_contract": (parts["bess_contract"][0], _projection(storage, record)["save"]["contracts_base_token"])})
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)
    assert client.post(URL, json=fresh).status_code == 422 and everything() == before


def test_new_years_and_the_plan_for_them_are_saved_together(storage):
    """The hours of the plan and the years of operation must agree. Alone, new years are refused; with the plan for them they are saved."""
    record = storage_project(storage, "Battery years")
    page, _parts = _battery(storage, record)
    client, cells = storage.client, [{"field_id": "project_setup.technical.horizon_years", "value": "8"}]
    before = everything()
    alone = client.post(URL, json=body(client, record, {}, cells=cells))
    assert alone.status_code == 422 and "BESS_FINANCE_AXIS" in alone.text and everything() == before
    contract = copy.deepcopy(page["contract"])
    dispatch = contract["configuration"]
    years = int(float(get_workspace_state(BESS_USER, record.project_id).draft_snapshot["horizon_years"]))
    assert years != 8
    dispatch["end"] = f"{int(dispatch['end'][:4]) + 8 - years}{dispatch['end'][4:]}"
    dispatch["battery"]["useful_life_years"] = 8
    parts = {"bess_contract": (json.dumps(contract), page["save"]["contracts_base_token"])}
    reply = client.post(URL, json=body(client, record, parts, cells=cells))
    assert reply.status_code == 200, reply.text[:500]
    assert float(get_workspace_state(BESS_USER, record.project_id).draft_snapshot["horizon_years"]) == 8
    assert _projection(storage, record)["contract"]["configuration"]["end"] == dispatch["end"]


def _plan_dates(env, record, **typed):  # noqa: F811
    before = everything()
    reply = env.client.get("/v2/model-react/bess/plan-dates", params={"project": record.project_code, **typed})
    assert everything() == before and get_run_history(BESS_USER, record.project_id) == []      # a preview, never a Save or a Run
    return reply


def _dated(env, record, years):  # noqa: F811
    """A saved plan for ``years`` years."""
    page = _projection(env, record)
    contract, plan = page["contract"], _plan_dates(env, record, horizon_years=years).json()
    config = contract["configuration"]
    config.update(plan["required"])
    parts = {"bess_contract": (json.dumps(contract, separators=(",", ":")), page["save"]["contracts_base_token"])}
    reply = env.client.post(URL, json=body(env.client, record, parts, cells=[{"field_id": "project_setup.technical.horizon_years", "value": str(years)}]))
    assert reply.status_code == 200, reply.text[:400]
    return _projection(env, record)


def test_other_years_are_shown_against_the_saved_plan_and_nothing_is_stored(storage):
    record = storage_project(storage, "Battery dates")
    config = _dated(storage, record, 6)["contract"]["configuration"]
    same = _plan_dates(storage, record).json()
    assert not same["changed"] and same["added"] == same["removed"] == [] and same["present"] == same["required"] == {"start": config["start"], "end": config["end"]}
    longer = _plan_dates(storage, record, horizon_years="8").json()
    assert longer["mode"] == "daily" and longer["changed"] and not longer["blocked"] and longer["years"] == 8
    assert longer["added"] == [{"start": config["end"], "end": longer["required"]["end"], "hours": longer["hours"]["required"] - longer["hours"]["present"]}]
    assert longer["hours"]["kept"] == longer["hours"]["present"] and longer["removed"] == []
    assert len(longer["periods"]) == 16 and sum(p["hours"] for p in longer["periods"]) == longer["hours"]["required"]
    assert sum(p["kept"] for p in longer["periods"]) == longer["hours"]["kept"]
    shorter = _plan_dates(storage, record, horizon_years="4").json()
    assert shorter["added"] == [] and shorter["hours"]["kept"] == shorter["hours"]["required"]
    assert shorter["removed"][0]["hours"] == shorter["hours"]["present"] - shorter["hours"]["required"]
    # The proposed dates are the ones the Save accepts.
    contract = copy.deepcopy(_projection(storage, record)["contract"])
    contract["configuration"]["end"] = longer["required"]["end"]
    contract["configuration"]["battery"]["useful_life_years"] = 8
    parts = {"bess_contract": (json.dumps(contract), _projection(storage, record)["save"]["contracts_base_token"])}
    reply = storage.client.post(URL, json=body(storage.client, record, parts, cells=[{"field_id": "project_setup.technical.horizon_years", "value": "8"}]))
    assert reply.status_code == 200, reply.text[:400]
    assert not _plan_dates(storage, record).json()["changed"]


@pytest.mark.parametrize("typed, said", [({"horizon_years": "26"}, "at most 25 years"), ({"horizon_years": "2.5"}, "years of operation"), ({"horizon_years": "nan"}, "years of operation"),
                                         ({"horizon_years": "inf"}, "years of operation"), ({"cod_date": "31.12.2030"}, "start of operation"), ({"construction_months": "0"}, "months of building"),
                                         ({"construction_months": "121"}, "months of building"), ({"cod_date": "0001-01-01"}, "These dates cannot be used"), ({"cod_date": "9999-12-31"}, "These dates cannot be used")])
def test_dates_that_cannot_be_used_are_refused_before_a_calendar_is_made(storage, typed, said):
    record = storage_project(storage, "Battery bad dates")
    reply = _plan_dates(storage, record, **typed)
    assert reply.status_code == 422 and reply.json()["code"] == "BESS_PLAN_DATES_INVALID" and said in reply.json()["message"]


def test_the_preview_of_dates_refuses_nothing_the_save_accepts(storage):
    record = storage_project(storage, "Battery long building")
    _dated(storage, record, 6)
    assert not _plan_dates(storage, record, construction_months="72").json()["changed"]
    reply = storage.client.post(URL, json=body(storage.client, record, {}, cells=[{"field_id": "project_setup.technical.construction_months", "value": "72"}]))
    assert reply.status_code == 200, reply.text[:400]


def test_dates_are_changed_from_base_and_a_scenario_with_its_own_plan_is_named(storage):
    from tests.model_mutation_csrf import post_valid_mutation
    from tests.test_n05_scenario_grid import select
    record = storage_project(storage, "Battery dates in a scenario")
    _dated(storage, record, 6)
    base = next((s.scenario_id for s in list_scenarios(BESS_USER, record.project_id) if s.is_base_case), "")
    assert post_valid_mutation(storage.client, "/v2/workbook/scenarios/create", data={"project": record.project_code, "scenario_name": "Case"}).status_code == 200
    plan = _plan_dates(storage, record, horizon_years="8").json()
    assert plan["changed"] and "Case is in use" in plan["blocked"] and "open Base" in plan["blocked"]
    assert not _plan_dates(storage, record).json()["changed"] and not _plan_dates(storage, record, horizon_years="6").json()["blocked"]
    page = _projection(storage, record)                                                  # the scenario gets a plan of its own
    contract = page["contract"]
    contract["configuration"]["battery"]["useful_life_years"] += 1
    reply = storage.client.post(URL, json=body(storage.client, record, {"bess_contract": (json.dumps(contract), page["save"]["contracts_base_token"])}))
    assert reply.status_code == 200, reply.text[:400]
    base = base or next(s.scenario_id for s in list_scenarios(BESS_USER, record.project_id) if s.is_base_case)
    select(storage.client, record, base)
    plan = _plan_dates(storage, record, horizon_years="8").json()
    assert plan["changed"] and not plan["blocked"] and plan["own_plans"] == ["Case"]


def test_a_plan_with_a_price_for_every_hour_is_not_moved_to_other_dates(storage, monkeypatch):
    """Its hours are never repeated, moved or cut in silence: the ones it does not have are counted, and the change is refused."""
    from app.v2 import react_bess
    record = storage_project(storage, "Battery hourly")
    contract = _dated(storage, record, 6)["contract"]
    config, first = contract["configuration"], datetime.fromisoformat(contract["configuration"]["start"])
    stamp = lambda i: (first + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    rows = [{k: v for k, v in row.items() if k != "utc_hour"} for row in config["dispatch"]]
    config.update(dispatch_mode="EXPLICIT_HOURLY", end=stamp(240), dispatch=[{**rows[i % 24], "timestamp": stamp(i)} for i in range(240)])
    monkeypatch.setattr(react_bess, "_effective_raw", lambda ws, owner: json.dumps(contract))
    plan = _plan_dates(storage, record).json()
    assert plan["mode"] == "hourly" and plan["changed"] and plan["hours"]["kept"] == 240 and plan["added"][0]["start"] == stamp(240)
    assert plan["hours"]["kept"] + plan["added"][0]["hours"] == plan["hours"]["required"] and "It has 240 of the" in plan["blocked"]


def test_planned_stops_outside_the_new_dates_are_not_moved(storage, monkeypatch):
    from app.v2 import react_bess
    record = storage_project(storage, "Battery stops")
    contract = _dated(storage, record, 6)["contract"]
    end = datetime.fromisoformat(contract["configuration"]["end"])
    contract["configuration"]["outages"] = [{"start": (end - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%SZ"), "end": (end - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ"), "source_ref": "service"}]
    monkeypatch.setattr(react_bess, "_effective_raw", lambda ws, owner: json.dumps(contract))
    assert "planned stops" in _plan_dates(storage, record, horizon_years="4").json()["blocked"]
    assert not _plan_dates(storage, record, horizon_years="8").json()["blocked"]


# ── 552-01, 552-05: the grid of scenarios is part of the new workspace only, and its own route still compares the whole project ──

@pytest.fixture(autouse=True)
def new_workspace(monkeypatch):
    monkeypatch.setenv("FINCO_WORKSPACE_B1", "1")
    return monkeypatch


def test_without_the_new_workspace_the_scenario_document_is_not_offered_and_not_accepted(client, new_workspace):
    record = project()
    scenario(client, record, "Case")
    request = body(client, record, documents(client, record, "scenarios", "capacity"))
    assert "scenarios" in workspace(client, record.project_code)["save_all"]["workspace_documents"]
    new_workspace.delenv("FINCO_WORKSPACE_B1")
    offered = workspace(client, record.project_code)["save_all"]["workspace_documents"]
    assert "scenarios" not in offered and "capacity" in offered
    before = everything()
    reply = client.post(URL, json=request)
    assert reply.status_code == 422 and reply.json()["code"] == "SAVE_ALL_DOCUMENT_NOT_APPLICABLE" and everything() == before


def test_the_scenario_part_is_checked_against_the_project_before_this_save_not_after_its_own_first_writes(client):
    """The capacity of the same Save changes the project; that is not somebody else's change."""
    record = project()
    scenario(client, record, "Case", active=True)
    old = body(client, record, documents(client, record, "scenarios", "capacity"))
    assert client.post(URL, json=old).status_code == 200
    grid = read(client, "/v2/model-react/scenario-grid", record.project_code)
    assert next(c for c in grid["columns"] if c["name"] == "Case")["cells"]["price"]["value"] == "41"
    before = everything()
    assert client.post(URL, json={**old, "request_id": "b2-" + uuid.uuid4().hex[:16]}).status_code == 409 and everything() == before


# ── 552-03: what one request stored stays what it stored ──

OUTCOME = URL + "/outcome"


def _later_change(client, record, kind):
    if kind == "project":
        assert client.post(URL, json=body(client, record, documents(client, record, "capacity", capacity={"value": "19"}))).status_code == 200
    else:
        scenario(client, record, "Somebody's", active=True)


@pytest.mark.parametrize("later", ["project", "scenario"])
def test_the_same_request_again_after_somebody_elses_change_gives_what_it_stored_then(client, later):
    record = project()
    request = body(client, record, documents(client, record, "capacity", "interest_tax"), cells=CELLS)
    first = client.post(URL, json=request).json()
    assert first["ok"] and first["content_hash"] == first["current"]["content_hash"] == workspace(client, record.project_code)["workbook"]["composite_hash"]
    _later_change(client, record, later)
    now, before = workspace(client, record.project_code)["workbook"], everything()
    again = client.post(URL, json=request).json()
    assert again["replayed"] is True and (again["content_hash"], again["scenario_id"], again["saved"]) == (first["content_hash"], first["scenario_id"], first["saved"])
    assert again["current"] == {"content_hash": now["composite_hash"], "scenario_id": now["scenario_id"]}
    assert (again["content_hash"], again["scenario_id"]) != (now["composite_hash"], now["scenario_id"])
    asked = client.post(OUTCOME, json=request).json()
    assert asked["state"] == "STORED" and {k: asked[k] for k in ("content_hash", "scenario_id", "saved", "current")} == {k: again[k] for k in ("content_hash", "scenario_id", "saved", "current")}
    assert everything() == before


def _agree(client, request, first, before):
    """The repeated request and the read-only question give the same record, and nothing is written."""
    again, asked = client.post(URL, json=request), client.post(OUTCOME, json=request)
    assert (again.status_code, asked.status_code) == (200, 200), again.text[:300]
    again, asked = again.json(), asked.json()
    assert again["replayed"] is True and asked["state"] == "STORED"
    for reply in (again, asked):
        assert (reply["content_hash"], reply["scenario_id"], reply["saved"]) == (first["content_hash"], first["scenario_id"], first["saved"])
    assert again["current"] == asked["current"] and everything() == before


def test_a_stored_plan_by_month_is_still_confirmed_after_its_release_was_closed(client, monkeypatch):
    """Whether it may be saved today does not change what was saved then."""
    record = project()
    request = body(client, record, documents(client, record, "capacity"), **first_save(client, record))
    first = client.post(URL, json=request).json()
    assert first["ok"] and first["saved"]["profile"] == 1
    monkeypatch.setenv("FINCO_SAVE_ALL_PROFILE_ENABLED", "0")
    before = everything()
    _agree(client, request, first, before)
    new = client.post(URL, json={**request, "request_id": "b2-" + uuid.uuid4().hex[:16]})
    assert new.status_code == 422 and new.json()["code"] == "SAVE_ALL_PROFILE_NOT_ENABLED"
    changed = client.post(URL, json={**request, "profile_json": request["profile_json"] + " "})
    assert changed.status_code == 409 and changed.json()["code"] == "SAVE_ALL_REQUEST_ID_REUSED"
    assert everything() == before


@pytest.mark.parametrize("closed", ["workspace", "workbook"])
def test_a_stored_save_is_confirmed_whatever_was_closed_or_changed_since(client, new_workspace, monkeypatch, closed):
    record = project()
    scenario(client, record, "Case")
    request = body(client, record, documents(client, record, "scenarios", "capacity"))
    first = client.post(URL, json=request).json()
    assert first["ok"], first
    if closed == "workspace":
        monkeypatch.delenv("FINCO_WORKSPACE_B1", raising=False)
    elif closed == "workbook":
        from app.v2 import save_all_commands
        from app.workbook.update_service import VersionMismatchError

        def newer(version):
            raise VersionMismatchError("another version")
        monkeypatch.setattr(save_all_commands, "_check_workbook_version", newer)
    before = everything()
    _agree(client, request, first, before)
    new = client.post(URL, json={**request, "request_id": "b2-" + uuid.uuid4().hex[:16]})
    assert new.status_code in (403, 409, 422) and everything() == before


def _another_worker_in_between(monkeypatch, client, request, rule, first_look):
    """Worker B looks for the record and finds none. Only then worker A stores the same request. After that the rule is closed for B."""
    from app.v2 import save_all_commands as commands
    looked, stored, replies, real = threading.Event(), threading.Event(), {}, getattr(commands, rule)
    is_b = threading.local()

    def slow_b(*args, **kwargs):
        if not getattr(is_b, "yes", False):
            return real(*args, **kwargs)
        looked.set()
        assert stored.wait(30)
        return first_look(*args, **kwargs)
    monkeypatch.setattr(commands, rule, slow_b)

    def worker_b():
        is_b.yes = True
        try:
            data, record = request
            replies["b"] = commands.save_all(project_record=record, user_id=USER, data=data)
        except Exception as exc:  # noqa: BLE001
            replies["b"] = exc
        finally:
            looked.set()
    b = threading.Thread(target=worker_b)
    b.start()
    assert looked.wait(30)
    data, record = request
    replies["a"] = commands.save_all(project_record=record, user_id=USER, data=data)
    stored.set()
    b.join(60)
    assert not b.is_alive()
    return replies


def _refused(*_args, **_kwargs):
    from app.workbook.update_service import VersionMismatchError
    raise VersionMismatchError("another version")


@pytest.mark.parametrize("rule", ["_check_workbook_version", "read_documents"])
def test_a_refusal_never_says_not_stored_when_another_worker_stored_the_same_request_meanwhile(client, monkeypatch, rule):
    from app.v2.grid_router import SaveAllBody, _save_all_input
    record = project()
    data = _save_all_input(SaveAllBody(**body(client, record, documents(client, record, "capacity"))))
    replies = _another_worker_in_between(monkeypatch, client, (data, record), rule, _refused)
    a, b = replies["a"], replies["b"]
    assert not isinstance(b, Exception), b
    assert (a.replayed, b.replayed) == (False, True) and (b.content_hash, b.counts, b.scenario_id) == (a.content_hash, a.counts, a.scenario_id)
    assert len(everything()["save_all_requests"]) == 1


def test_a_rule_closed_after_the_first_check_stores_nothing_and_says_so(client, monkeypatch):
    from app.v2 import save_all_commands as commands
    record, calls, real = project(), [], commands._check_workbook_version
    request, before = body(client, record, documents(client, record, "capacity")), everything()

    def closes(version):
        calls.append(version)
        return real(version) if len(calls) == 1 else _refused()
    monkeypatch.setattr(commands, "_check_workbook_version", closes)
    reply = client.post(URL, json=request)
    assert len(calls) == 2 and 400 <= reply.status_code < 500 and reply.json()["not_stored"] is True and everything() == before


def test_a_plan_by_month_whose_release_closes_under_way_stores_nothing_of_the_request(client, monkeypatch):
    """The release is open at the first check and closed when the write lock is held."""
    from app.v2 import save_all_commands as commands
    record, real, looks = project(), commands.profile_enabled, []
    stored = body(client, record, documents(client, record, "capacity"), **first_save(client, record))
    first = client.post(URL, json=stored).json()
    assert first["ok"] and first["saved"]["profile"] == 1
    # The same plan again beside another capacity, against the versions that are saved now.
    request = body(client, record, documents(client, record, "capacity", capacity={"value": "19"}), profile_json=stored["profile_json"],
                   profile_base_token=read(client, "/v2/model-react/capex/profiles", record.project_code)["save"]["save_all_combined"]["profile_base_token"])
    before = everything()

    def closes():
        looks.append(1)
        return real() if len(looks) == 1 else False
    monkeypatch.setattr(commands, "profile_enabled", closes)
    reply = client.post(URL, json=request)
    assert len(looks) == 2 and reply.status_code == 422, reply.text[:300]
    assert reply.json()["code"] == "SAVE_ALL_PROFILE_NOT_ENABLED" and reply.json()["not_stored"] is True
    assert everything() == before
    _agree(client, stored, first, before)                       # what was stored earlier is still confirmed while the release is closed
    monkeypatch.setattr(commands, "profile_enabled", real)
    assert client.post(URL, json=request).json()["saved"]["profile"] == 1


def test_a_refusal_says_not_stored_only_after_the_record_was_looked_for_a_last_time(client, monkeypatch):
    from app.v2 import save_all_commands as commands
    record = project()
    request = body(client, record, documents(client, record, "capacity"))
    monkeypatch.setattr(commands, "_check_workbook_version", _refused)
    assert client.post(URL, json=request).json()["not_stored"] is True
    looks, real = [], commands.recorded_outcome

    def second_look_fails(**kwargs):
        looks.append(1)
        if len(looks) > 1:
            raise ValueError("the record could not be read")
        return real(**kwargs)
    monkeypatch.setattr(commands, "recorded_outcome", second_look_fails)
    reply = client.post(URL, json=request)
    assert len(looks) == 2 and "not_stored" not in reply.json()


def test_the_question_what_became_of_a_save_refuses_the_same_solar_document_twice(client):
    """The Save refuses it, so an answer about the first of the two would be about a request that nobody could send."""
    from app.workbook.solar_financing_draft import FIELD_ID
    record = project()
    page = workspace(client, record.project_code)
    one = {"field_id": FIELD_ID, "value": "", "base": ""}
    base, before = body(client, record, {}), everything()
    for cells, code in (([one, {**one, "value": "{}"}], "SAVE_ALL_DUPLICATE_CELL"), ([{"field_id": FIELD_ID, "base": ""}], "SOLAR_DRAFT_EXPLICIT_VALUE_REQUIRED")):
        replies = [client.post(url, json={**base, "document_cells": cells}) for url in (URL, OUTCOME)]
        assert [(r.status_code, r.json()["code"]) for r in replies] == [(422, code)] * 2 and "not_stored" not in replies[0].json()
    assert page and everything() == before


def test_a_project_closed_for_editing_answers_both_questions_with_the_same_refusal(client):
    """Access comes before the record: a project nobody may edit any more says so on both addresses."""
    record = project()
    request = body(client, record, documents(client, record, "capacity"))
    assert client.post(URL, json=request).status_code == 200
    with db.get_connection() as conn:
        conn.execute("UPDATE projects SET project_role='reference', is_protected=1, project_origin='factory_template' WHERE project_id=?", (record.project_id,))
        conn.commit()
    before = everything()
    assert [client.post(url, json=request).json()["code"] for url in (URL, OUTCOME)] == ["PROTECTED_REFERENCE"] * 2 and everything() == before


def test_a_stored_save_is_never_shown_to_another_user_or_without_the_token(client):
    record = project()
    request = body(client, record, documents(client, record, "capacity"))
    assert client.post(URL, json=request).status_code == 200
    before = everything()
    stranger = TestClient(client.app, cookies={COOKIE_NAME: create_session_token(user_id="somebody-else", username="x")})
    for url in (URL, OUTCOME):
        assert client.post(url, json={**request, "csrf_token": "x"}).status_code == 403
        assert stranger.post(url, json=request).status_code in (403, 404)
    assert {k: v for k, v in everything().items() if k == "save_all_requests"} == {"save_all_requests": before["save_all_requests"]}


def test_a_request_that_arrives_late_after_a_newer_save_changes_nothing(client):
    """The answer "not stored" came first, the user saved another value, then the first request still arrived."""
    record = project()
    scenario(client, record, "Case")
    late = body(client, record, documents(client, record, "scenarios"))
    assert client.post(OUTCOME, json=late).json()["state"] == "NOT_STORED"
    parts = documents(client, record, "scenarios")
    parts["scenarios"][0]["edits"][0]["values"] = {"price": 55}
    newer = body(client, record, parts)
    assert newer["content_hash"] == late["content_hash"]                       # the scenario is not in use: the project version cannot tell
    assert client.post(URL, json=newer).status_code == 200
    before = everything()
    reply = client.post(URL, json=late)
    assert reply.status_code == 409 and reply.json()["reload"] is True and everything() == before


def test_a_change_of_a_scenario_not_in_use_is_known_although_the_project_version_is_the_same(client):
    record = project()
    scenario(client, record, "Case")
    request = body(client, record, documents(client, record, "scenarios"))
    before = everything()
    asked = client.post(OUTCOME, json=request)
    assert asked.status_code == 200 and asked.json()["state"] == "NOT_STORED" and "content_hash" not in asked.json() and everything() == before
    stored = client.post(URL, json=request).json()
    assert stored["content_hash"] == request["content_hash"]                     # the project itself did not change
    after = everything()
    assert after["scenarios"] != before["scenarios"] and len(after["save_all_requests"]) == len(before["save_all_requests"]) + 1
    asked = client.post(OUTCOME, json=request).json()
    assert asked["state"] == "STORED" and asked["content_hash"] == request["content_hash"]
    assert client.post(URL, json=request).json()["replayed"] is True and everything() == after


def test_a_change_in_a_scenario_that_is_not_in_use_leaves_the_results_up_to_date_and_a_change_in_use_does_not(client):
    """The figures on the page belong to the case that was run. Another case does not make them older; the versions of that case still guard it."""
    from tests.run_clone_csrf import post_valid_csrf
    record = project()
    scenario(client, record, "Case")
    page = workspace(client, record.project_code)["workbook"]
    post_valid_csrf(client, "/v2/workbook/run", headers={"HX-Request": "true"}, data={
        "project": record.project_code, "workbook_version": page["version"], "content_hash": page["composite_hash"], "scenario_id": page["scenario_id"] or ""})
    state = lambda: workspace(client, record.project_code)["freshness"]["state"]  # noqa: E731
    assert state() == "CURRENT"
    old = body(client, record, documents(client, record, "scenarios"))
    assert client.post(URL, json=old).json()["run_state"] == state() == "CURRENT"
    late = client.post(URL, json={**old, "request_id": "b2-" + uuid.uuid4().hex[:16]})
    assert late.status_code == 409 and late.json()["reload"] is True              # the version of the scenario itself still refuses an older page
    assert client.post(URL, json=body(client, record, documents(client, record, "capacity"))).json()["run_state"] == state() == "STALE"


def test_asking_what_became_of_a_save_needs_the_same_request_token_and_owner_and_never_writes(client):
    record = project()
    request = body(client, record, documents(client, record, "capacity"))
    assert client.post(URL, json=request).status_code == 200
    before = everything()
    other = {**request, "workspace_documents": [{"key": "capacity", "value": json.dumps({"value": "21"})}]}
    for url in (URL, OUTCOME):
        reply = client.post(url, json=other)
        assert reply.status_code == 409 and reply.json()["code"] == "SAVE_ALL_REQUEST_ID_REUSED"
    assert client.post(OUTCOME, json={**request, "csrf_token": "x"}).status_code == 403
    assert client.post(OUTCOME, json={**request, "request_id": "bad id!!"}).status_code == 422
    stranger = TestClient(client.app, cookies={COOKIE_NAME: create_session_token(user_id="somebody-else", username="x")})
    assert stranger.post(OUTCOME, json=request).status_code in (403, 404)
    visitor = TestClient(client.app)
    assert visitor.post(OUTCOME, json=request, follow_redirects=False).status_code in (302, 303, 401, 403)
    elsewhere = project()                                                      # the same id in another project is another request
    mine = body(client, elsewhere, documents(client, elsewhere, "capacity"), request_id=request["request_id"])
    asked = client.post(OUTCOME, json=mine).json()
    assert asked["state"] == "NOT_STORED"
    assert {k: v for k, v in everything().items() if k != "projects"}["save_all_requests"] == before["save_all_requests"]


def test_a_request_stored_before_the_scenario_was_kept_is_answered_with_the_scenario_it_named(client):
    record = project()
    request = body(client, record, documents(client, record, "capacity"))
    first = client.post(URL, json=request).json()
    with db.get_connection() as conn:
        conn.execute("UPDATE save_all_requests SET outcome_json=?", (json.dumps({"content_hash": first["content_hash"], "counts": first["saved"]}),))
        conn.commit()
    _later_change(client, record, "scenario")
    again = client.post(URL, json=request).json()
    assert (again["content_hash"], again["scenario_id"]) == (first["content_hash"], request["scenario_id"])


# ── 552-04: every version is compared before the first write ──

@pytest.fixture
def writes_seen(monkeypatch):
    """Every changing statement on the ledger of the connection a Save uses."""
    from app.v2 import save_all_commands as module
    seen, real = [], module.get_connection

    def traced():
        conn = real()
        conn.set_trace_callback(lambda sql: seen.append(sql.split()[0].upper() + " " + " ".join(sql.split()[1:4])) if sql.split()[0].upper() in ("INSERT", "UPDATE", "DELETE", "REPLACE") else None)
        return conn
    monkeypatch.setattr(module, "get_connection", traced)
    return seen


@pytest.mark.parametrize("earlier", ["valid", "invalid"])
def test_an_old_cost_line_stops_the_save_before_anything_is_written(client, writes_seen, earlier):
    record = project()
    lines = cost_lines(record)
    lines[1] = {**lines[1], "row_version": "2001-01-01T00:00:00"}
    parts = documents(client, record, "interest_tax", "capacity", "merchant_curve", **({"capacity": {"value": "-5"}} if earlier == "invalid" else {}))
    request, before = body(client, record, parts, cells=CELLS, cost_lines=lines, equity_shl=equity(client, record)), everything()
    reply = client.post(URL, json=request)
    assert reply.status_code == 409 and reply.json()["section"] == "cost_lines", reply.text[:300]
    assert [line["ok"] for line in reply.json()["lines"]] == [True, False] and [p["document"] for p in reply.json()["problems"]] == ["cost_lines"]
    assert writes_seen == [] and everything() == before
    # the same Save with the present line is stored, so the refusal was about that line only
    if earlier == "valid":
        assert client.post(URL, json={**request, "cost_lines": cost_lines(record), "request_id": "b2-" + uuid.uuid4().hex[:16]}).status_code == 200
        assert writes_seen


def test_a_line_of_another_project_and_an_old_document_are_both_named_before_any_write(client, writes_seen):
    record, other = project(), project()
    parts = documents(client, record, "interest_tax", "capacity")
    parts["interest_tax"] = (parts["interest_tax"][0], "0" * 64)
    request, before = body(client, record, parts, cost_lines=cost_lines(other, 1)), everything()
    reply = client.post(URL, json=request)
    assert reply.status_code == 409 and {p["document"] for p in reply.json()["problems"]} == {"cost_lines", "interest_tax"}
    assert reply.json()["lines"][0]["code"] == "ROW_NOT_FOUND" and writes_seen == [] and everything() == before


# ── 552-05: a fault after each part of the first combined save leaves nothing either ──

PARTS_OF_THE_FIRST_SAVE = {
    "cells": ("app.persistence.workspace_repository", "v2_apply_batch_draft_update_in_tx"),
    "equity_shl": ("app.v2.react_equity_shl", "apply_equity_shl_in_tx"),
    "contracts": ("app.workbook.revenue_contracts_service", "save_contracts_in_tx"),
    "profile": ("app.capex_profiles.service", "save_profiles_in_tx"),
    "opex_annual_exceptions": ("app.opex_annual_exceptions", "validate_and_canonicalize"),
}


def first_save(client, record):
    """Every part of the first combined save, from the reads its pages use."""
    from datetime import date, timedelta

    from tests.test_d7_save_all_profile_atomic import _doc, _edits
    code = record.project_code
    years, lines = (read(client, f"/v2/model-react/opex-projection/{part}", code) for part in ("annual-exceptions/editor", "lines"))
    line = next(l["business_code"] for g in lines["groups"] for l in g["lines"])
    revenue = read(client, "/v2/model-react/revenue", code)
    window = revenue["contracts"]["operating_window"]
    book = {"version": 2, "technology": "solar", "indexation_basis": "OPERATING_YEAR", "streams": [{
        "id": "ppa", "type": "ppa", "volume_share": 1, "price_eur_mwh": 71, "start_date": window["start"], "end_date": (date.fromisoformat(window["end"]) + timedelta(days=1)).isoformat(),
        "indexation_rate": 0, "settlement": "SAME_PERIOD", "source_ref": "synthetic"}]}
    plan = read(client, "/v2/model-react/capex/profiles", code)
    return {"cells": CELLS, "equity_shl": equity(client, record), "cost_lines": _edits(record),
            "contracts_json": json.dumps(book), "contracts_base_token": revenue["contracts"]["base_token"],
            "profile_json": _doc(plan["items"][0]["item_key"]), "profile_base_token": plan["save"]["save_all_combined"]["profile_base_token"],
            "opex_annual_exceptions_json": json.dumps({"schema_version": years["document_schema"], "overrides": [{"line_key": line, "year": 2, "amount_keur": 44}], "active_years": []}),
            "opex_annual_exceptions_base_token": years["base_token"]}


def test_the_plan_by_month_is_saved_in_the_same_request_as_every_other_part(client):
    """552-02: the server writes the plan inside the one Save; its release switch is on unless an operator turns it off."""
    record = project()
    parts = first_save(client, record)
    reply = client.post(URL, json=body(client, record, documents(client, record, "interest_tax", "capacity"), **parts))
    assert reply.status_code == 200, reply.text[:600]
    assert set(reply.json()["saved"]) >= {"cells", "contracts", "cost_lines", "profile", "opex_annual_exceptions", "equity_shl", "interest_tax", "capacity"}
    assert read(client, "/v2/model-react/capex/profiles", record.project_code)["saved"]["rows"]
    stale = body(client, record, documents(client, record, "interest_tax", "capacity"), profile_json=parts["profile_json"], profile_base_token=parts["profile_base_token"])
    before = everything()
    refused = client.post(URL, json=stale)
    assert refused.status_code == 409 and refused.json()["code"] == "STALE_PROFILE_DOCUMENT" and everything() == before


@pytest.mark.parametrize("part", sorted(PARTS_OF_THE_FIRST_SAVE))
def test_a_fault_after_each_part_of_the_first_save_leaves_nothing(client, monkeypatch, part):
    import importlib
    record = project()
    request = body(client, record, documents(client, record, "interest_tax", "capacity"), **first_save(client, record))
    where, name = PARTS_OF_THE_FIRST_SAVE[part]
    module, called = importlib.import_module(where), []
    real, before = getattr(module, name), everything()

    def broken(*args, **kwargs):
        real(*args, **kwargs)
        called.append(1)
        raise RuntimeError("disk")
    with monkeypatch.context() as m:
        m.setattr(module, name, broken)
        assert client.post(URL, json=request).status_code == 500
    assert called == [1] and everything() == before
    again = client.post(URL, json=request)
    assert again.status_code == 200, again.text[:300]                             # the refused attempt did not use up its request id


def test_two_browsers_with_every_part_one_is_stored_whole_and_the_other_not_at_all(client):
    """The request that loses may be sent again: it is refused again and its id is still free."""
    record, untouched = project(), project()
    parts = first_save(client, record)
    requests = [body(client, record, documents(client, record, "interest_tax", "capacity", capacity={"value": v}), **parts) for v in ("18", "19")]
    alone = lambda: {t: [r for r in rows if untouched.project_id in r] for t, rows in everything().items()}  # noqa: E731
    before, history = alone(), get_run_history(USER, record.project_id)
    answers, gate = [None, None], threading.Barrier(2)

    def send(i):
        mine = TestClient(client.app, cookies=dict(client.cookies))
        gate.wait()
        answers[i] = mine.post(URL, json=requests[i])
    threads = [threading.Thread(target=send, args=(i,)) for i in range(2)]
    [t.start() for t in threads]; [t.join(90) for t in threads]
    assert sorted(a.status_code for a in answers) == [200, 409], [a.text[:200] for a in answers]
    won = next(i for i, a in enumerate(answers) if a.status_code == 200)
    stored = everything()
    assert float(get_workspace_state(USER, record.project_id).draft_snapshot["capacity_mw"]) == (18, 19)[won]
    assert len(stored["save_all_requests"]) == 1 and get_run_history(USER, record.project_id) == history and alone() == before
    assert client.post(URL, json=requests[1 - won]).status_code == 409 and client.post(OUTCOME, json=requests[1 - won]).json()["state"] == "NOT_STORED"
    assert client.post(URL, json=requests[won]).json()["replayed"] is True and everything() == stored


def test_a_save_that_changes_no_value_is_still_recorded_once(client):
    record = project()
    code = record.project_code
    same = str(get_workspace_state(USER, record.project_id).draft_snapshot.get("capacity_mw") or 16)
    request = body(client, record, {"capacity": ({"value": same}, None)})
    first = client.post(URL, json=request)
    assert first.status_code == 200, first.text[:300]
    assert first.json()["content_hash"] == workspace(client, code)["workbook"]["composite_hash"]
    stored = everything()
    assert len(stored["save_all_requests"]) == 1 and client.post(OUTCOME, json=request).json()["state"] == "STORED"
    assert client.post(URL, json=request).json()["content_hash"] == first.json()["content_hash"] and everything() == stored


def test_a_part_of_the_scenario_in_use_is_not_changed_and_let_go_in_one_save(client):
    """Tax is typed on its page for the scenario in use while the table of scenarios takes the scenario's own tax away: nobody decides for the user."""
    from tests.test_n05_scenario_grid import _interest
    record = project()
    scenario(client, record, "Case", active=True)
    _interest(client, record)
    grid = read(client, "/v2/model-react/scenario-grid", record.project_code)
    column = next(c for c in grid["columns"] if c["name"] == "Case")
    assert column["active"] and column["cells"]["interest"]["own"]
    sent = documents(client, record, "interest_tax", "scenarios")
    sent["scenarios"] = ({"edits": [{"scenario_id": column["id"], "version": column["version"], "values": {"interest": None}}]}, None)
    before = everything()
    reply = client.post(URL, json=body(client, record, sent))
    assert reply.status_code == 422 and [(p["document"], p["code"]) for p in reply.json()["problems"]] == [("scenarios", "SAVE_ALL_SAME_VALUE_TWICE")], reply.text[:400]
    assert everything() == before
    del sent["interest_tax"]
    assert client.post(URL, json=body(client, record, sent)).status_code == 200
    assert "interest_tax_config_json" not in next(s for s in list_scenarios(USER, record.project_id) if s.scenario_name == "Case").overrides


def test_owner_money_is_checked_once_with_the_contracts_of_the_same_save(client, monkeypatch):
    """A price too low for the shareholder loan refuses its terms; the same terms are saved together with a better price, and the other way round."""
    import app.workbook.equity_shl_config as money
    record, checks, check = project(), [], money.validate_effective_financing_stack
    monkeypatch.setattr("app.v2.react_equity_shl.validate_effective_financing_stack", lambda pi: (checks.append(1), check(pi))[1])

    def contracts(price):
        parts = first_save(client, record)
        book = json.loads(parts["contracts_json"])
        book["streams"][0]["price_eur_mwh"] = price
        return {"contracts_json": json.dumps(book), "contracts_base_token": parts["contracts_base_token"]}

    def send(**parts):
        checks.clear()
        return client.post(URL, json=body(client, record, {}, **parts))

    assert send(**contracts(38)).status_code == 200 and checks == []
    before = everything()
    alone = send(equity_shl=equity(client, record))
    assert alone.status_code == 422 and alone.json()["code"] == "SHL_MATURITY_RESIDUAL_FAILS_CLOSED" and everything() == before, alone.text[:400]
    together = send(equity_shl=equity(client, record), **contracts(71))
    assert together.status_code == 200 and checks == [1], together.text[:400]
    before = everything()
    worse = send(equity_shl=equity(client, record, 10.0), **contracts(38))
    assert worse.status_code == 422 and worse.json()["code"] == "SHL_MATURITY_RESIDUAL_FAILS_CLOSED" and everything() == before, worse.text[:400]


def _own_money(client, record, capital, lines=(), contract_years=None):
    part = equity(client, record)
    part["config_json"] = json.dumps({**json.loads(part["config_json"]), "share_capital_keur": capital})
    over = {}
    if contract_years:
        parts = first_save(client, record)
        book = json.loads(parts["contracts_json"])
        stream = book["streams"][0]
        stream["end_date"] = f"{int(stream['start_date'][:4]) + contract_years}{stream['start_date'][4:]}"
        over = {"contracts_json": json.dumps(book), "contracts_base_token": parts["contracts_base_token"], "cells": CELLS}
    return client.post(URL, json=body(client, record, {}, equity_shl=part, cost_lines=list(lines), **over))


def test_a_loan_the_income_does_not_cover_never_hides_too_much_owner_money(client):
    """Contracts that end before the loan are left to the Run; share capital above every cost is still refused in the same Save."""
    record = project()
    before = everything()
    refused = _own_money(client, record, 49000, contract_years=12)
    assert refused.status_code == 422 and refused.json()["code"] == "EQUITY_SHL_EXCESS_FUNDING" and everything() == before, refused.text[:400]
    assert _own_money(client, record, 900, contract_years=12).status_code == 200


def test_owner_money_is_compared_with_the_cost_lines_before_it_is_refused(client):
    """The total beside the lines does not follow them: money that fits the lines is saved, money that fits neither is refused."""
    record = project()
    lines = [{**line, "amount_keur": repr((float(line["amount_keur"]) - 7) * 2)} for line in cost_lines(record, 99)]
    before = everything()
    assert _own_money(client, record, 4900).json()["code"] == "EQUITY_SHL_EXCESS_FUNDING" and everything() == before
    assert _own_money(client, record, 49000, lines).json()["code"] == "EQUITY_SHL_EXCESS_FUNDING" and everything() == before
    saved = _own_money(client, record, 4900, lines)
    assert saved.status_code == 200, saved.text[:400]


def test_saved_money_above_the_cost_lines_is_named_before_the_run(client, monkeypatch):
    """The total (13,000) is above the lines (8,250). Between the two the values are saved, and the page says what a Run may do."""
    from app.services import capex_sub_lines_integration as folding
    from app.services.production_financial_authority import run_clean_production
    from app.v2 import react_equity_shl as page
    from app.workbook.input_set import ProjectInputSet

    record = project()
    note = lambda: read(client, "/v2/model-react/financing/equity-shl", record.project_code)["equity_shl"].get("run_note")  # noqa: E731
    assert note() is None                                                                    # nothing entered: nothing to say
    assert _own_money(client, record, 900).status_code == 200 and note() is None
    assert _own_money(client, record, 3500).status_code == 200
    unchanged = everything()
    with monkeypatch.context() as m:
        m.setattr(page, "validate_effective_financing_stack", lambda *_: pytest.fail("reading the page calculates nothing"))
        assert "The project total (13,000 k€) is higher than its cost lines (8,250 k€)" in note()
    assert everything() == unchanged                                                         # and writes nothing
    with db.get_cursor() as cur:
        snapshot = json.loads(cur.execute("SELECT draft_snapshot_json FROM workspace_states WHERE project_id=?", (record.project_id,)).fetchone()[0])
    inputs = ProjectInputSet.from_snapshot(snapshot).to_projectinputs()
    by_lines = dataclasses.replace(inputs, capex=folding.apply_user_sub_lines_replacing_base(inputs.capex, project_id=record.project_id))
    with pytest.raises(Exception, match="FIXED_SOURCES_EXCEED_TOTAL_PROJECT_USES"):
        run_clean_production(by_lines, project_type=record.project_type)                     # what the note is about, in the calculation of a Run
    with monkeypatch.context() as m:
        m.setattr(folding, "apply_user_sub_lines_replacing_base", lambda *a, **k: 1 / 0)
        assert note() is None                                                                # a note that fails does not close the page
    with db.get_cursor() as cur:                                                             # two loans have fixed amounts of their own: no note
        cur.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE project_id=?", (json.dumps({**snapshot, "financing_instruments_json": "{}"}), record.project_id))
    assert page.money_near_the_cost_lines(owner=record.user_id, project_id=record.project_id) is None
    with db.get_cursor() as cur:
        cur.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE project_id=?", (json.dumps(snapshot), record.project_id))
    lines = [{**line, "amount_keur": repr((float(line["amount_keur"]) - 7) * 2)} for line in cost_lines(record, 99)]
    assert _own_money(client, record, 3500, lines).status_code == 200 and note() is None     # the lines now need that money


def test_money_that_fits_the_cost_lines_is_saved_also_when_the_loan_is_not_covered(client):
    record = project()
    lines = [{**line, "amount_keur": repr((float(line["amount_keur"]) - 7) * 2)} for line in cost_lines(record, 99)]
    before = everything()
    assert _own_money(client, record, 50000, lines, contract_years=12).json()["code"] == "EQUITY_SHL_EXCESS_FUNDING" and everything() == before
    saved = _own_money(client, record, 5000, lines, contract_years=12)
    assert saved.status_code == 200, saved.text[:400]


def test_owner_money_is_compared_with_the_lines_in_their_saved_payment_months(client, monkeypatch):
    """The months of payment set the interest while building, so they are part of the costs the money is compared with."""
    from app.capex_profiles import runtime
    from app.v2 import react_equity_shl
    from tests.test_d7_save_all_profile_atomic import _doc
    record = project()
    lines = [{**line, "amount_keur": repr((float(line["amount_keur"]) - 7) * 2)} for line in cost_lines(record, 99)]
    plan = read(client, "/v2/model-react/capex/profiles", record.project_code)
    months = {"profile_json": _doc(plan["items"][0]["item_key"], "BACK_LOADED"), "profile_base_token": plan["save"]["save_all_combined"]["profile_base_token"]}
    checked, check = [], react_equity_shl.validate_effective_financing_stack
    monkeypatch.setattr(react_equity_shl, "validate_effective_financing_stack", lambda pi: (checked.append(pi), check(pi))[1])
    request = lambda capital: body(client, record, {}, cost_lines=lines, **months, equity_shl={                    # noqa: E731
        **(part := equity(client, record)), "config_json": json.dumps({**json.loads(part["config_json"]), "share_capital_keur": capital})})
    before = everything()
    assert client.post(URL, json=request(50000)).json()["code"] == "EQUITY_SHL_EXCESS_FUNDING" and everything() == before
    total, by_lines = checked
    assert total.financing.construction_financing is None and by_lines.financing.construction_financing is not None
    first = {i.code: i.payment_weights for i in by_lines.financing.construction_financing.capex_items}
    assert any(w[-1] > w[0] for w in first.values())                                      # the late payments are in the check
    # months that cannot be bound show nothing about the money: it stays refused
    with monkeypatch.context() as m:
        def unbound(*a, **k):
            raise runtime.CapexProfileBindingError("CAPEX_PROFILE_LEAF_UNKNOWN", "x")
        m.setattr(runtime, "apply_snapshot_profiles", unbound)
        assert client.post(URL, json=request(4900)).json()["code"] == "EQUITY_SHL_EXCESS_FUNDING" and everything() == before
    saved = client.post(URL, json=request(4900))
    assert saved.status_code == 200, saved.text[:400]


def test_a_run_with_owner_money_above_the_cost_lines_says_so(client):
    """The new example has lines below its total: such money is saved, and the Run names the reason."""
    from tests.run_clone_csrf import post_valid_csrf
    from tests.model_react_test_helpers import react_workbook_tokens
    from tests.test_finco58_http_save_run_export import _run_model
    record = project()
    assert _own_money(client, record, 3500).status_code == 200
    reply = post_valid_csrf(client, "/v2/workbook/run", data={"project": record.project_code, **react_workbook_tokens(client, record.project_code)}, headers={"HX-Request": "true"})
    assert "are more than the project costs" in reply.text and not get_run_history(USER, record.project_id), reply.text[:600]
    status, answer = _run_model(client, record.project_code)                             # the workspace asks with a run id
    assert status == 409 and "are more than the project costs" in json.dumps(answer), answer


@pytest.mark.parametrize("times", [12, 30])
def test_running_costs_that_leave_no_room_for_a_loan_do_not_break_the_check_of_owner_money(client, times):
    """The loan calculation gives up; the answer is still about the owners' money, on both routes, and never a server error."""
    record = project()
    with db.get_cursor() as cur:
        cur.execute("UPDATE opex_sub_lines SET amount_keur=amount_keur*? WHERE project_id=?", (times, record.project_id))
    before = everything()
    refused = _own_money(client, record, 50000)
    assert refused.status_code == 422 and refused.json()["code"] == "EQUITY_SHL_EXCESS_FUNDING" and everything() == before, refused.text[:400]
    page = read(client, "/v2/model-react/financing/equity-shl", record.project_code)
    part = equity(client, record)
    part["config_json"] = json.dumps({**json.loads(part["config_json"]), "share_capital_keur": 50000})
    alone = client.post("/v2/model-react/financing/equity-shl", json={**part, "project": record.project_code, "csrf_token": page["save"]["csrf_token"],
                        "content_hash": page["save"].get("content_hash"), "workbook_version": page["save"].get("workbook_version")})
    assert alone.status_code == 422 and everything() == before, alone.text[:400]
    assert _own_money(client, record, 900).status_code == 200
