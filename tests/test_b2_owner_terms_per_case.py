"""B2: the owners' money and loan are judged against what one Save finally stores, for exactly the cases whose terms it changes.

Real HTTP on synthetic projects. The rule itself is the one of the Funding page (``react_equity_shl``); these tests compare every other
way to the same final state with it."""
from __future__ import annotations

import copy
import json

import pytest

from app.persistence.run_history_repository import get_run_history
from app.persistence.scenarios_repository import list_scenarios
from tests.test_b2_one_save import (  # noqa: F401
    URL, USER, body, client, cost_lines, equity, everything, first_save, new_workspace, project, read, scenario)
from tests.test_finco58_http_save_run_export import _eq_shl_cfg, _run_model
from tests.test_n05_scenario_grid import save as grid_post, select

OUTCOME = URL + "/outcome"
RESIDUAL = "SHL_MATURITY_RESIDUAL_FAILS_CLOSED"
GRID = "/v2/model-react/scenario-grid"


@pytest.fixture
def checks(monkeypatch):
    """How often the financing calculation behind the check runs."""
    import app.workbook.equity_shl_config as money
    seen, check = [], money.validate_effective_financing_stack
    monkeypatch.setattr("app.v2.react_equity_shl.validate_effective_financing_stack", lambda pi: (seen.append(pi), check(pi))[1])
    return seen


def contracts(client, record, price):
    from datetime import date, timedelta
    page = read(client, "/v2/model-react/revenue", record.project_code)["contracts"]
    window = page["operating_window"]
    book = {"version": 2, "technology": "solar", "indexation_basis": "OPERATING_YEAR", "streams": [{
        "id": "ppa", "type": "ppa", "volume_share": 1, "price_eur_mwh": price, "start_date": window["start"],
        "end_date": (date.fromisoformat(window["end"]) + timedelta(days=1)).isoformat(), "indexation_rate": 0, "settlement": "SAME_PERIOD", "source_ref": "synthetic"}]}
    return {"contracts_json": json.dumps(book), "contracts_base_token": page["base_token"]}


def send(client, record, parts=None, **over):
    return client.post(URL, json=body(client, record, parts or {}, **over))


def ok(reply):
    assert reply.status_code == 200, reply.text[:500]
    return reply


def edits(client, record, values):
    """The scenario part of a Save: {scenario name: {row: value}}."""
    columns = {c["name"]: c for c in read(client, GRID, record.project_code)["columns"]}
    return {"scenarios": ({"edits": [{"scenario_id": columns[n]["id"], "version": columns[n]["version"], "values": v} for n, v in values.items()]}, None)}


def grid_save(client, record, values):
    return grid_post(client, read(client, GRID, record.project_code), values)


def terms(client, record, config=None, action="save"):
    """The owners' terms through the Funding page's own route."""
    page = read(client, "/v2/model-react/financing/equity-shl", record.project_code)["save"]
    return client.post(page["url"], json={"project": record.project_code, **{k: page[k] for k in ("csrf_token", "content_hash", "workbook_version", "base_token")},
                                          "action": action, "config": config})


def own(record, name):
    return next(s for s in list_scenarios(USER, record.project_id) if s.scenario_name == name).overrides


def open_case(client, record, name):
    select(client, record, next(s.scenario_id for s in list_scenarios(USER, record.project_id) if s.scenario_name == name or (name == "Base" and s.is_base_case)))


def base_and_case(client, base, case, name="Case"):
    """Contracts at ``base`` in the project and at ``case`` in a scenario of its own, which is in use."""
    record = project()
    ok(send(client, record, **contracts(client, record, base)))
    scenario(client, record, name, active=True)
    ok(send(client, record, **contracts(client, record, case)))
    return record


# ── the open case: what the Save ends with, not what it started from ──

def test_terms_that_fit_only_the_contracts_let_go_in_the_same_save_are_refused(client, checks):
    record = base_and_case(client, base=38, case=71)
    _run_model(client, record.project_code)
    before = everything()
    checks.clear()
    request = body(client, record, edits(client, record, {"Case": {"contracts": None}}), equity_shl=equity(client, record), cost_lines=cost_lines(record))
    reply = client.post(URL, json=request)
    assert reply.status_code == 422 and reply.json()["code"] == RESIDUAL and reply.json()["section"] == "equity_shl", reply.text[:500]
    assert everything() == before and len(checks) == 1
    assert client.post(OUTCOME, json=request).json()["state"] == "NOT_STORED"


def test_terms_that_fit_only_after_the_contracts_are_let_go_are_saved(client, checks):
    record = base_and_case(client, base=71, case=38)
    before = everything()
    assert send(client, record, equity_shl=equity(client, record)).json()["code"] == RESIDUAL and everything() == before
    checks.clear()
    request = body(client, record, edits(client, record, {"Case": {"contracts": None}}), equity_shl=equity(client, record))
    first = ok(client.post(URL, json=request)).json()
    assert len(checks) == 1
    assert set(own(record, "Case")) == {"equity_shl_config_json"}
    stored = everything()
    again = client.post(URL, json=request).json()
    assert again["replayed"] and again["content_hash"] == first["content_hash"] == again["current"]["content_hash"] and everything() == stored
    status, run = _run_model(client, record.project_code)
    assert status == 200 and run["outcome"] == "COMMITTED", run
    assert len(get_run_history(USER, record.project_id)) == 1


@pytest.mark.parametrize("values, accepted", [({"price": 200}, True), ({"price": 5}, None), ({"price": 0}, None), ({"price": None}, None), ({"price": 45, "co2": 60}, None), ({"interest": None}, None)])
def test_one_save_gives_the_verdict_of_the_two_pages_one_after_the_other(client, values, accepted):
    """The scenario first and then the terms on the Funding page is the same final state, so it is the same answer."""
    verdicts = []
    for together in (False, True):
        record = project()
        scenario(client, record, "Case", active=True)
        if "interest" in values:
            from tests.test_n05_scenario_grid import _interest
            _interest(client, record)
        else:
            ok(grid_save(client, record, {"Case": {"price": 90}}))
        if together:
            before = everything()
            reply = send(client, record, edits(client, record, {"Case": values}), equity_shl=equity(client, record))
            if reply.status_code != 200:
                assert everything() == before
        else:
            ok(grid_save(client, record, {"Case": values}))
            reply = terms(client, record, json.loads(equity(client, record)["config_json"]))
        verdicts.append((reply.status_code, reply.json().get("code"), {k: v for k, v in own(record, "Case").items() if reply.status_code == 200}))
    assert verdicts[0] == verdicts[1] and (accepted is None or (verdicts[1][0] == 200) is accepted), verdicts


def test_another_case_never_decides_about_the_terms_of_the_open_one(client, checks):
    record = project()
    ok(send(client, record, **contracts(client, record, 71)))
    scenario(client, record, "Case")
    open_case(client, record, "Case")
    ok(send(client, record, **contracts(client, record, 38)))
    open_case(client, record, "Base")
    checks.clear()
    ok(send(client, record, edits(client, record, {"Case": {"co2": 9}}), equity_shl=equity(client, record)))
    assert len(checks) == 1 and "equity_shl_config_json" not in own(record, "Case")
    ok(send(client, record, edits(client, record, {"Case": {"co2": 0}})))                  # no terms changed anywhere: nothing to judge
    assert len(checks) == 1


def test_a_second_page_and_a_mixed_refusal_store_nothing_and_do_not_calculate(client, checks):
    record = base_and_case(client, base=71, case=38)
    old = body(client, record, edits(client, record, {"Case": {"contracts": None}}), equity_shl=equity(client, record))
    ok(grid_save(client, record, {"Case": {"co2": 9}}))
    before = everything()
    checks.clear()
    assert client.post(URL, json=old).status_code == 409 and everything() == before
    mixed = send(client, record, {**edits(client, record, {"Case": {"contracts": None}}), "capacity": ({"value": "-3"}, None)}, equity_shl=equity(client, record))
    assert mixed.status_code == 422 and [p["document"] for p in mixed.json()["problems"]] == ["capacity"] and everything() == before and checks == []


# ── a scenario takes the project's terms over ──

def _own_terms(client, record):
    """A scenario with low prices holds terms of its own that fit it: share capital only."""
    config = _eq_shl_cfg(mode="EQUITY_ONLY")
    return {"action": "save", "config_json": json.dumps(config), "base_token": equity(client, record)["base_token"]}


def cases_with_own_terms(client, prices):
    record = project()
    ok(send(client, record, equity_shl=equity(client, record), **contracts(client, record, 71)))
    for name, price in prices.items():
        scenario(client, record, name, active=True)
        ok(send(client, record, equity_shl=_own_terms(client, record), **contracts(client, record, price)))
        open_case(client, record, "Base")
    return record


@pytest.mark.parametrize("active", [True, False])
def test_letting_go_of_own_terms_follows_the_rule_of_the_funding_page_in_every_way(client, active):
    record = cases_with_own_terms(client, {"Low": 38, "High": 75})
    open_case(client, record, "Low")
    canonical = terms(client, record, action="inherit")
    assert canonical.status_code == 422 and canonical.json()["code"] == RESIDUAL, canonical.text[:400]
    if not active:
        open_case(client, record, "Base")
    before = everything()
    alone, together = grid_save(client, record, {"Low": {"shareholder-loan": None}}), send(client, record, edits(client, record, {"Low": {"shareholder-loan": None}}))
    for reply in (alone, together):
        assert reply.status_code == 422 and reply.json()["code"] == RESIDUAL and "Low" in reply.json()["message"], reply.text[:400]
    assert together.json()["section"] == "scenarios" and everything() == before
    both = {"High": {"shareholder-loan": None}, "Low": {"shareholder-loan": None}}         # one of two does not fit: neither is changed
    assert grid_save(client, record, both).json()["code"] == send(client, record, edits(client, record, both)).json()["code"] == RESIDUAL
    assert everything() == before
    ok(grid_save(client, record, {"High": {"shareholder-loan": None}}))
    assert "equity_shl_config_json" not in own(record, "High") and "equity_shl_config_json" in own(record, "Low")


def test_the_terms_taken_over_are_judged_with_everything_the_save_stores(client, checks):
    record = cases_with_own_terms(client, {"Low": 38})
    checks.clear()
    values = {"Low": {"shareholder-loan": None, "contracts": None}}                         # the contracts of the project carry the loan
    ok(send(client, record, edits(client, record, values)))
    assert own(record, "Low") == {} and len(checks) == 1
    record = cases_with_own_terms(client, {"High": 75})
    before = everything()
    worse = send(client, record, edits(client, record, {"High": {"shareholder-loan": None, "contracts": None}}), **contracts(client, record, 38))
    assert worse.status_code == 422 and worse.json()["code"] == RESIDUAL and everything() == before, worse.text[:400]


def test_a_stale_page_and_a_scenario_without_own_terms_do_not_reach_the_calculation(client, checks):
    record = cases_with_own_terms(client, {"High": 75})
    page = edits(client, record, {"High": {"shareholder-loan": None}})
    ok(grid_save(client, record, {"High": {"co2": 3}}))
    before = everything()
    checks.clear()
    stale = send(client, record, page)
    assert stale.status_code == 409 and stale.json()["code"] == "SCENARIO_CHANGED" and everything() == before and checks == []
    ok(grid_save(client, record, {"High": {"shareholder-loan": None}}))
    assert len(checks) == 1
    ok(grid_save(client, record, {"High": {"shareholder-loan": None, "co2": 4}}))           # nothing of its own left to let go
    assert len(checks) == 1


# ── the costs by year are part of the lines a Run uses ──

def test_costs_by_year_count_when_the_money_is_compared_with_the_cost_lines(client, checks):
    record = project()
    lines = [{**line, "amount_keur": repr((float(line["amount_keur"]) - 7) * 2)} for line in cost_lines(record, 99)]
    parts = first_save(client, record)
    document = json.loads(parts["opex_annual_exceptions_json"])
    key = document["overrides"][0]["line_key"]

    def request(amounts):
        part = equity(client, record)
        part["config_json"] = json.dumps({**json.loads(part["config_json"]), "share_capital_keur": 4900})
        text = json.dumps({**document, "overrides": [{"line_key": key, "year": y, "amount_keur": a} for y, a in amounts.items()]})
        return body(client, record, {}, equity_shl=part, cost_lines=lines, opex_annual_exceptions_json=text,
                    opex_annual_exceptions_base_token=parts["opex_annual_exceptions_base_token"])

    before = everything()
    checks.clear()
    heavy = client.post(URL, json=request({y: 700 for y in range(1, 26)}))
    total, by_lines = checks[0], checks[1]
    assert not any(i.annual_overrides for i in total.opex)
    assert [dict(i.annual_overrides) for i in by_lines.opex if i.annual_overrides] == [{y: 700.0 for y in range(1, 26)}]
    assert heavy.status_code == 422 and heavy.json()["code"] == RESIDUAL and everything() == before, heavy.text[:400]
    ok(client.post(URL, json=request({2: 0})))                                             # zero is a cost of its own, not "as every year"
    assert [dict(i.annual_overrides) for i in checks[-1].opex if i.annual_overrides] == [{2: 0.0}]
    status, run = _run_model(client, record.project_code)
    assert status == 200 and run["outcome"] == "COMMITTED", run


# ── a request that names one part twice ──

@pytest.mark.parametrize("tokens", [(None, "t"), ("t", None), (None, None), ("a", "b")])
def test_one_part_sent_twice_is_a_refusal_on_both_routes_never_a_fault(client, tokens):
    record = project()
    request = body(client, record, {})
    request["workspace_documents"] = [{"key": "capacity", "value": '{"value": "18"}', **({} if t is None else {"base_token": t})} for t in tokens]
    before = everything()
    for url in (URL, OUTCOME):
        reply = client.post(url, json=request)
        assert reply.status_code == 422 and reply.json()["code"] == "SAVE_ALL_DUPLICATE_DOCUMENT", (url, reply.text[:300])
    assert everything() == before
    stored = {**copy.deepcopy(request), "workspace_documents": request["workspace_documents"][:1]}
    ok(client.post(URL, json=stored))
    for url in (URL, OUTCOME):                                                             # the id now belongs to another content
        reply = client.post(url, json=request)
        assert reply.status_code == 409 and reply.json()["code"] == "SAVE_ALL_REQUEST_ID_REUSED", (url, reply.text[:300])
    assert client.post(url, json={**request, "csrf_token": "x"}).status_code == 403


def test_the_fingerprint_of_a_request_without_doubles_is_the_one_recorded_before(client):
    from app.v2.save_all_commands import SaveAllInput
    from app.v2.save_documents import WorkspaceDocument
    parts = [WorkspaceDocument("scenarios", "s"), WorkspaceDocument("capacity", "c", None), WorkspaceDocument("interest_tax", "t", "token")]
    data = SaveAllInput(request_id="r" * 8, workbook_version="v", content_hash="h", scenario_id=None, workspace_documents=parts)
    assert json.loads(data.canonical_body())["workspace_documents"] == [["capacity", "c", None], ["interest_tax", "t", "token"], ["scenarios", "s", None]]


# ── a refusal says whether it looked for this request ──

def test_only_a_refusal_after_the_record_was_read_proves_that_nothing_was_stored(client):
    record = project()
    refused = send(client, record, {"capacity": ({"value": "-3"}, None)})
    assert refused.status_code == 422 and refused.json()["not_stored"] is True
    request = body(client, record, {"capacity": ({"value": "19"}, None)})
    ok(client.post(URL, json=request))
    for wrong in ({"csrf_token": "x"}, {"project": "no-such-project"}):
        door = client.post(URL, json={**request, **wrong})
        assert door.status_code in (403, 404) and "not_stored" not in door.json(), door.text[:300]
    assert client.post(URL, json=request).json()["replayed"] is True
    reused = client.post(URL, json={**request, **body(client, record, {"capacity": ({"value": "20"}, None)}, request_id=request["request_id"])})
    assert reused.status_code == 409 and reused.json()["code"] == "SAVE_ALL_REQUEST_ID_REUSED" and "not_stored" not in reused.json()
    from app.persistence import db
    conn = db.get_connection()
    conn.execute("UPDATE save_all_requests SET outcome_json='{' WHERE request_id=?", (request["request_id"],))
    conn.commit(); conn.close()
    before = everything()                                                                 # stored, but its record is damaged: a fault, not "not stored"
    from starlette.testclient import TestClient
    damaged = TestClient(client.app, cookies=client.cookies, raise_server_exceptions=False)
    for url in (URL, OUTCOME):
        broken = damaged.post(url, json=request)
        assert broken.status_code == 500 and "not_stored" not in broken.text and everything() == before
