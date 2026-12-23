"""N-05: the scenario grid. Real HTTP saves and real Runs on synthetic projects; every row must change a result, and only its own scenario."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.persistence.run_history_repository import get_run_history
from app.persistence.scenarios_repository import get_scenario, list_scenarios
from app.persistence.workspace_repository import get_workspace_state
from app.workbook.mutation_csrf import mutation_token
from tests.matched_operating_controls import set_flat_contract
from tests.model_mutation_csrf import post_valid_mutation
from tests.model_react_test_helpers import react_workbook_tokens
from tests.test_finco57_revenue_curves_http import URL as CURVES_URL
from tests.test_finco58_http_save_run_export import USER, _eq_shl_cfg, _post_eq_shl, _project, _run_model, env  # noqa: F401
from tests.test_finco59_interest_tax_http import URL as TAX_URL, _body as tax_body, _config as tax_config, _get as tax_get

URL = "/v2/model-react/scenario-grid"


@pytest.fixture(autouse=True)
def new_workspace(monkeypatch):
    """The grid belongs to the new workspace only."""
    monkeypatch.setenv("FINCO_WORKSPACE_B1", "1")
    return monkeypatch


def grid(client, code):
    reply = client.get(URL, params={"project": code})
    assert reply.status_code == 200, reply.text[:400]
    return reply.json()


def column(body, name):
    return next(c for c in body["columns"] if c["name"] == name)


def save(client, body, edits, **changes):
    payload = {"project": body["project"]["code"], "csrf_token": body["save"]["csrf_token"], "workbook_version": body["save"]["workbook_version"],
               "content_hash": body["content_hash"], "edits": edits if isinstance(edits, list) else [{"scenario_id": column(body, n)["id"], "version": column(body, n)["version"], "values": v} for n, v in edits.items()], **changes}
    return client.post(URL, json=payload)


def create(client, record, *names):
    for name in names:
        assert post_valid_mutation(client, "/v2/workbook/scenarios/create", data={"project": record.project_code, "scenario_name": name}).status_code == 200


def select(client, record, scenario_id):
    request = SimpleNamespace(cookies=client.cookies, state=SimpleNamespace())
    reply = client.post("/v2/workbook/scenarios/select", follow_redirects=False, data={
        "project": record.project_code, "scenario_id": scenario_id, "csrf_token": mutation_token(request, record.project_code, "scenario-select")})
    assert reply.status_code in (200, 303), reply.text[:300]


def run(client, record):
    status, data = _run_model(client, record.project_code)
    assert status == 200 and data["outcome"] == "COMMITTED", data


def overrides(record, name):
    return next(s for s in list_scenarios(USER, record.project_id) if s.scenario_name == name).overrides


def test_empty_zero_and_a_price_are_three_different_things_and_one_save_writes_all_scenarios(env):  # noqa: F811
    record = _project("solar")
    create(env, record, "Low price", "Free power", "Same")
    body, runs = grid(env, record.project_code), get_run_history(USER, record.project_id)
    draft = dict(get_workspace_state(USER, record.project_id).draft_snapshot)
    assert [c["name"] for c in body["columns"]] == ["Base", "Low price", "Free power", "Same"]
    assert not any(r["label"].lower().startswith(("building", "running", "capex", "opex")) for r in body["rows"])
    assert all(not cell["own"] for c in body["columns"] for cell in c["cells"].values())

    reply = save(env, body, {"Low price": {"price": 41.5, "co2": 3}, "Free power": {"price": 0, "co2": 0}})
    assert reply.status_code == 200, reply.text
    after = grid(env, record.project_code)
    assert overrides(record, "Low price") == {"tariff_eur_mwh": 41.5, "rev_co2_enabled": "true", "rev_co2_price_eur_mwh": "3.0"}
    assert overrides(record, "Free power") == {"tariff_eur_mwh": 0, "rev_co2_enabled": "false", "rev_co2_price_eur_mwh": "0.0"}
    assert overrides(record, "Same") == {}
    assert {k: column(after, "Free power")["cells"]["price"][k] for k in ("own", "value", "text")} == {"own": True, "value": "0", "text": "0"}
    assert column(after, "Same")["cells"]["price"]["own"] is False
    assert column(after, "Same")["cells"]["price"]["text"] == column(after, "Base")["cells"]["price"]["text"]
    assert get_workspace_state(USER, record.project_id).draft_snapshot == draft and get_run_history(USER, record.project_id) == runs    # Save is not Run

    assert save(env, after, {"Free power": {"price": None}}).status_code == 200                      # empty again: the project's price
    assert "tariff_eur_mwh" not in overrides(record, "Free power") and overrides(record, "Free power")["rev_co2_enabled"] == "false"


def test_one_scenario_changed_elsewhere_stops_the_whole_save(env):  # noqa: F811
    record = _project("solar")
    create(env, record, "A", "B", "In use")
    old = grid(env, record.project_code)
    assert save(env, old, {"B": {"price": 50}}).status_code == 200
    assert grid(env, record.project_code)["content_hash"] == old["content_hash"]                     # neither is in use: only the version tells
    reply = save(env, old, {"A": {"price": 40}, "B": {"price": 45}})
    assert reply.status_code == 409 and reply.json()["code"] == "SCENARIO_CHANGED" and "B was changed elsewhere" in reply.json()["message"]
    assert overrides(record, "A") == {} and overrides(record, "B") == {"tariff_eur_mwh": 50}
    for bad in ({"price": -1}, {"price": "40"}, {"price": True}, {"capex": 1}, {}):
        assert save(env, grid(env, record.project_code), {"A": bad}).status_code == 422, bad
    now = grid(env, record.project_code)
    assert save(env, now, {"A": {"price": 40}}, csrf_token="x").status_code == 403
    assert save(env, now, {"A": {"price": 40}}, workbook_version="x").status_code == 409
    base = {"scenario_id": column(now, "Base")["id"], "version": "x", "values": {"price": 40}}
    assert save(env, now, [base]).status_code == 409                                       # base is changed on its own pages
    assert overrides(record, "A") == {} and overrides(record, "B") == {"tariff_eur_mwh": 50}


def test_a_failure_after_the_first_write_leaves_every_scenario_as_it_was(env, monkeypatch):  # noqa: F811
    from app.v2 import react_scenario_grid as module

    record = _project("solar")
    create(env, record, "A", "B")
    body = grid(env, record.project_code)

    def broken(*args, **kwargs):
        raise RuntimeError("disk")
    with monkeypatch.context() as m:
        m.setattr(module, "_hash", broken)                                                           # runs after both UPDATE statements
        with pytest.raises(RuntimeError):
            save(env, body, {"A": {"price": 40}, "B": {"price": 45}})
    assert overrides(record, "A") == overrides(record, "B") == {}


def _merchant(client, record):
    page = client.get(CURVES_URL, params={"project": record.project_code}).json()
    years = [r["year"] for r in page["curves"]["rows"] if r["merchant_required"]]
    reply = client.post(CURVES_URL, json={"project": record.project_code, **{k: page["save"][k] for k in ("csrf_token", "content_hash", "workbook_version", "base_token")},
                                          "target": "merchant", "action": "save", "points": [{"year": y, "price_eur_mwh": 95.0} for y in years]})
    assert reply.status_code == 200, reply.text


def _interest(client, record):
    page = tax_get(client, record.project_code)
    assert client.post(TAX_URL, json=tax_body(page, tax_config("fully_non_deductible", cap=False))).status_code == 200


def _loan(client, record):
    reply, _ = _post_eq_shl(client, record.project_code, {"action": "save", "config": _eq_shl_cfg(sc=900, sp=0, oe=0, coupon=11.0)})
    assert reply.status_code == 200, reply.text


def _contracts(client, record):
    set_flat_contract(SimpleNamespace(client=client), record.project_code, "solar", 110)


ROWS = {"contracts": _contracts, "price": lambda c, r: save(c, grid(c, r.project_code), {"Case": {"price": 30}}), "co2": lambda c, r: save(c, grid(c, r.project_code), {"Case": {"co2": 9}}),
        "market": _merchant, "interest": _interest, "shareholder-loan": _loan}


@pytest.mark.parametrize("row", sorted(ROWS))
def test_every_row_changes_the_result_of_its_own_scenario_only(env, row):  # noqa: F811
    record = _project("solar")
    run(env, record)
    first = column(grid(env, record.project_code), "Base")["result"]
    assert first["state"] == "CURRENT"
    create(env, record, "Case")
    ROWS[row](env, record)
    body = grid(env, record.project_code)
    case = column(body, "Case")
    assert [k for k, c in case["cells"].items() if c["own"]] == [row] and case["active"] and case["result"]["state"] == "NOT_RUN"
    assert case["result"]["metrics"] == {}                                                           # nothing is shown before its own run
    run(env, record)
    body = grid(env, record.project_code)
    case, base = column(body, "Case")["result"], column(body, "Base")["result"]
    assert case["state"] == base["state"] == "CURRENT" and base == first
    changed = {k for k, m in case["metrics"].items() if m["raw"] != base["metrics"][k]["raw"]}
    assert changed, case
    irr = case["metrics"]["equity_irr"]
    assert irr["change"].endswith(" pp") and (irr["raw"] != base["metrics"]["equity_irr"]["raw"]) == (irr["change"].strip("+-0. p") != "")
    if row == "price":
        assert case["metrics"]["project_irr"]["raw"] < base["metrics"]["project_irr"]["raw"]
    if row == "co2":
        assert case["metrics"]["project_irr"]["raw"] > base["metrics"]["project_irr"]["raw"]


def test_after_a_change_the_old_result_is_named_older_and_no_difference_is_shown(env):  # noqa: F811
    record = _project("solar")
    run(env, record)
    create(env, record, "Case")
    save(env, grid(env, record.project_code), {"Case": {"price": 30}})
    run(env, record)
    save(env, grid(env, record.project_code), {"Case": {"price": 35}})
    result = column(grid(env, record.project_code), "Case")["result"]
    assert result["state"] == "OLDER_INPUTS" and all(m["change"] is None for m in result["metrics"].values())


def test_contracts_own_the_price_and_an_old_unused_change_locks_the_column(env):  # noqa: F811
    from app.persistence.db import get_connection

    record = _project("wind")
    create(env, record, "Case", "Old")
    old = next(s for s in list_scenarios(USER, record.project_id) if s.scenario_name == "Old")
    with get_connection() as conn:
        conn.execute("UPDATE scenarios SET overrides_json=? WHERE scenario_id=?", (json.dumps({"tenor_years": 9}), old.scenario_id))
        conn.commit()
    body = grid(env, record.project_code)
    assert "does not use" in column(body, "Old")["locked"]
    assert save(env, body, {"Old": {"price": 30}}).json()["code"] == "SCENARIO_LOCKED"
    with get_connection() as conn:
        draft = dict(get_workspace_state(USER, record.project_id).draft_snapshot, rev_multistream_config_json="{}")
        conn.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE project_id=?", (json.dumps(draft), record.project_id))
        conn.commit()
    body = grid(env, record.project_code)
    assert column(body, "Case")["cells"]["price"] == {"own": False, "value": None, "text": "In the contracts", "typed": False}
    reply = save(env, body, {"Case": {"price": 30}})
    assert reply.status_code == 422 and "The price is in the contracts" in reply.json()["message"]
    assert get_scenario(old.scenario_id, USER).overrides == {"tenor_years": 9} and overrides(record, "Case") == {}


def test_the_comparison_of_inputs_never_calls_a_scenario_run_the_same_inputs(env):  # noqa: F811
    record = _project("solar")
    ask = lambda: env.get("/v2/model-react/analysis/sensitivity/tornado", params={"project": record.project_code},  # noqa: E731
                          headers={"X-Finco-React-Request": "1"}).json()
    run(env, record)
    own = ask()
    assert own["base"]["same_inputs_as_last_run"] is True and own["base"]["other_scenario_in_use"] is None
    create(env, record, "Low")
    save(env, grid(env, record.project_code), {"Low": {"price": 30}})
    select(env, record, column(grid(env, record.project_code), "Low")["id"])
    run(env, record)
    other = ask()
    assert other["base"]["same_inputs_as_last_run"] is False and other["base"]["other_scenario_in_use"] == "Low"
    assert other["metrics"][0]["base"] == own["metrics"][0]["base"]                  # it is the base case, and the page says so


def test_a_scenario_keeps_the_years_of_a_cost_when_a_page_does_not_send_them(env):  # noqa: F811
    import uuid
    record = _project("solar")
    create(env, record, "Case")
    select(env, record, column(grid(env, record.project_code), "Case")["id"])
    editor, lines = (lambda: env.get("/v2/model-react/opex-projection/annual-exceptions/editor", params={"project": record.project_code}).json(),
                     env.get("/v2/model-react/opex-projection/lines", params={"project": record.project_code}).json())
    first, second = [line["business_code"] for g in lines["groups"] for line in g["lines"]][:2]

    def send(**document):
        meta = editor()
        reply = env.post(meta["endpoint"], json={"project": record.project_code, **{k: meta[k] for k in (
            "csrf_token", "workbook_version", "content_hash", "scenario_id", "base_token")}, "request_id": uuid.uuid4().hex, **document})
        assert reply.status_code == 200, reply.text[:400]
    years = [{"line_key": first, "first_year": 1, "last_year": 5}]
    send(overrides=[], active_years=years)
    send(overrides=[{"line_key": second, "year": 2, "amount_keur": 7}])
    assert editor()["active_years"] == years and editor()["overrides"][0]["amount_keur"] == 7


def test_a_certificate_price_that_was_never_entered_is_not_shown_as_zero_and_a_huge_number_is_refused(env):  # noqa: F811
    from app.v2.react_scenario_grid import _co2, _price
    assert _co2({"rev_co2_enabled": "true", "rev_co2_price_eur_mwh": ""}) == (None, "Not entered")
    assert _co2({"rev_co2_enabled": "true", "rev_co2_price_eur_mwh": "0.0"}) == ("0", "0")
    assert _price({"tariff_eur_mwh": 65.12345}) == ("65.12345", "65.12345")
    record = _project("solar")
    create(env, record, "Case")
    refused = save(env, grid(env, record.project_code), {"Case": {"price": 10 ** 400}})
    assert refused.status_code == 422 and refused.json()["code"] == "SCENARIO_VALUE_INVALID" and overrides(record, "Case") == {}


# 551-01: the version of a scenario says nothing about the project it inherits from, so a save also names the exact saved project it read.

def stored_state(record):
    """Every stored thing a refused save must leave alone."""
    from app.persistence.db import get_connection
    with get_connection() as conn:
        return {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} WHERE project_id=? ORDER BY 1", (record.project_id,))]
                for table in ("scenarios", "workspace_states", "model_run_history", "projects")}


def _base_price(client, record, value):
    """Another editor saves the project's own price through the ordinary field route."""
    reply = post_valid_mutation(client, "/v2/workbook/update", follow_redirects=False, data={
        "project": record.project_code, "field_id": "revenue.ppa.base_tariff", "value": str(value), **react_workbook_tokens(client, record.project_code)})
    assert reply.status_code in (200, 303), reply.text[:400]
    assert float(get_workspace_state(USER, record.project_id).draft_snapshot["rev_ppa_base_tariff"]) == value


@pytest.mark.parametrize("values", [{"co2": 3}, {"price": 0}, {"price": None}])
def test_a_save_read_before_the_project_changed_is_refused_although_the_scenario_did_not_change(env, values):  # noqa: F811
    record = _project("solar")
    create(env, record, "A")
    run(env, record)
    old = grid(env, record.project_code)
    _base_price(env, record, 77)
    now, before = grid(env, record.project_code), stored_state(record)
    assert column(now, "A")["version"] == column(old, "A")["version"] and now["content_hash"] != old["content_hash"]
    reply = save(env, old, {"A": values})
    assert reply.status_code == 409 and reply.json()["code"] == "PROJECT_CHANGED" and reply.json()["reload"] is True, reply.text
    assert "Nothing was saved" in reply.json()["message"] and stored_state(record) == before
    assert save(env, now, {"A": values}).status_code == 200


def test_another_scenario_taken_into_use_makes_an_older_page_unable_to_save(env):  # noqa: F811
    record = _project("solar")
    create(env, record, "A", "B")
    save(env, grid(env, record.project_code), {"B": {"price": 50}})
    old = grid(env, record.project_code)
    select(env, record, column(old, "A")["id"])
    before = stored_state(record)
    assert save(env, old, {"A": {"price": 40}}).json()["code"] == "PROJECT_CHANGED" and stored_state(record) == before


def test_the_saved_project_must_be_named_and_a_wrong_name_is_refused(env):  # noqa: F811
    record = _project("solar")
    create(env, record, "A")
    body, before = grid(env, record.project_code), stored_state(record)
    payload = {"project": record.project_code, "csrf_token": body["save"]["csrf_token"], "workbook_version": body["save"]["workbook_version"],
               "edits": [{"scenario_id": column(body, "A")["id"], "version": column(body, "A")["version"], "values": {"price": 40}}]}
    missing = env.post(URL, json=payload)
    assert missing.status_code == 422 and missing.json()["code"] == "PROJECT_VERSION_REQUIRED"
    for wrong in (None, "", 7, True, ["x"]):
        reply = env.post(URL, json={**payload, "content_hash": wrong})
        assert reply.status_code == 422 and reply.json()["code"] == "PROJECT_VERSION_REQUIRED", wrong
    for wrong in ("0" * 64, body["content_hash"].upper() + "x", "ž"):
        reply = env.post(URL, json={**payload, "content_hash": wrong})
        assert reply.status_code == 409 and reply.json()["code"] == "PROJECT_CHANGED", wrong
    half = env.post(URL, content=json.dumps({**payload, "content_hash": "\ud800"}), headers={"Content-Type": "application/json"})      # half a character
    assert half.status_code == 409 and half.json()["code"] == "PROJECT_CHANGED"
    assert stored_state(record) == before


def test_two_pages_saving_at_the_same_moment_store_one_of_them(env):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    record = _project("solar")
    create(env, record, "A")
    select(env, record, column(grid(env, record.project_code), "A")["id"])
    body = grid(env, record.project_code)
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda price: save(env, body, {"A": {"price": price}}), (41, 42)))
    assert sorted(r.status_code for r in replies) == [200, 409], [r.text for r in replies]
    won = 41 if replies[0].status_code == 200 else 42
    assert overrides(record, "A") == {"tariff_eur_mwh": won}


def test_only_the_owner_can_save(env, monkeypatch):  # noqa: F811
    from app.v2 import react_workspace_router as router
    record = _project("solar")
    create(env, record, "A")
    body, before = grid(env, record.project_code), stored_state(record)
    real = router._resolve_project

    def as_a_reader(request, project):
        _user, found, owner, failure = real(request, project)
        return SimpleNamespace(user_id="somebody-else"), found, owner, failure
    with monkeypatch.context() as m:
        m.setattr(router, "_resolve_project", as_a_reader)
        assert grid(env, record.project_code)["save"]["csrf_token"] == ""
        assert save(env, body, {"A": {"price": 40}}).json()["code"] == "READ_ONLY"
    other = _project("wind")
    assert save(env, body, {"A": {"price": 40}}, project=other.project_code).status_code == 403          # the token of one project is not a token of another
    assert stored_state(record) == before


def test_the_grid_is_part_of_the_new_workspace_for_reading_and_for_saving(env, new_workspace):  # noqa: F811
    record = _project("solar")
    create(env, record, "A")
    body, before = grid(env, record.project_code), stored_state(record)
    new_workspace.delenv("FINCO_WORKSPACE_B1")
    for reply in (env.get(URL, params={"project": record.project_code}), save(env, body, {"A": {"price": 40}})):
        assert reply.status_code == 404 and reply.json()["code"] == "NOT_AVAILABLE"
    assert stored_state(record) == before
    create(env, record, "B")                                                                         # today's scenario pages work as before
    assert {s.scenario_name for s in list_scenarios(USER, record.project_id)} >= {"A", "B"}


def test_a_project_that_cannot_be_read_back_is_told_and_nothing_is_written(env, monkeypatch):  # noqa: F811
    from app.v2 import react_scenario_grid as module
    from app.workbook.workbook_identity import WorkbookIdentityError
    record = _project("solar")
    create(env, record, "Case")
    body = grid(env, record.project_code)

    def damaged(*args, **kwargs):
        raise WorkbookIdentityError("damaged")
    before = overrides(record, "Case")
    monkeypatch.setattr(module, "assemble_transactional", damaged)
    reply = save(env, body, {"Case": {"price": 41}})
    assert reply.status_code == 422 and "Nothing was saved" in reply.json()["message"]
    assert overrides(record, "Case") == before


@pytest.mark.parametrize("row", ["contracts", "interest", "market", "shareholder-loan"])
def test_a_part_a_scenario_holds_for_itself_can_be_let_go_and_the_project_counts_again(env, row):  # noqa: F811
    """Null is the only value the table can send for a whole part: it never writes one. Nothing else of the scenario or the project moves."""
    record = _project("solar")
    base_draft = dict(get_workspace_state(USER, record.project_id).draft_snapshot)
    create(env, record, "Case")
    before = column(grid(env, record.project_code), "Case")["cells"]
    ROWS[row](env, record)
    if row != "contracts":
        assert save(env, grid(env, record.project_code), {"Case": {"co2": 9}}).status_code == 200
    held, body, history = overrides(record, "Case"), grid(env, record.project_code), get_run_history(USER, record.project_id)
    assert column(body, "Case")["cells"][row]["own"] and next(r for r in body["rows"] if r["id"] == row)["reset"]
    for value in (5, "own", False, []):
        assert save(env, body, {"Case": {row: value}}).status_code == 422 and overrides(record, "Case") == held
    assert save(env, body, {"Case": {row: None}}).status_code == 200
    after = column(grid(env, record.project_code), "Case")["cells"]
    assert after[row] == before[row] and not after[row]["own"]
    assert overrides(record, "Case") == ({} if row == "contracts" else {k: v for k, v in held.items() if "co2" in k})
    assert dict(get_workspace_state(USER, record.project_id).draft_snapshot) == base_draft and get_run_history(USER, record.project_id) == history
    assert save(env, body, {"Case": {row: None}}).status_code == 409                                 # an older page does not repeat it
