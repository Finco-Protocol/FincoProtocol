"""B-10: the total of the cost page counts every line once, the percentage line once over them, and equals what the Run uses."""
from __future__ import annotations

import pytest

from tests.test_batch_e2_contingency_derived import _run_base_capex, _set_pct
from tests.test_pr394_staging_corrections_v1 import costlines, env  # noqa: F401


def page_total(env, record, sheet):
    return costlines(env, record, sheet)["contingency"]["page_total"]


def hand_sum(env, record, sheet):
    """Lines of the page and the group amounts that a Run uses, added by hand."""
    payload = costlines(env, record, sheet)
    lines = sum(float(line["amount_keur"]) for line in payload["lines"] if line["active"])
    return lines + sum(float(b["value"] or 0) for b in payload["projection"].get("bases", []) if b["used_by_run"])


def first_year_of_run(env, record):
    """The reference starts on 1 March 2031, so the Run shows 306 of the 365 days of the first year in 2031."""
    body = env.client.get(f"/v2/model-react/statements?project={record.project_code}").json()
    row = next(r for r in body["snapshot"]["sheets"][0]["rows"] if r["id"] == "operating_expenses_keur")
    return next(v for v in row["annual_v"] if v) * 365 / 306


@pytest.mark.parametrize("pct", [None, 0, 7.5])
def test_building_costs_total_is_lines_plus_reserve_once_and_equals_the_run(env, pct):  # noqa: F811
    record = env.create("solar")
    if pct is not None:
        assert _set_pct(env, record, pct).status_code == 200
    total = page_total(env, record, "capex")
    assert total["lines_keur"] == pytest.approx(8250.0)
    if pct is not None:
        assert total["reserve_keur"] == pytest.approx(8250.0 * pct / 100)
    assert total["total_keur"] == pytest.approx(total["lines_keur"] + total["reserve_keur"])
    assert _run_base_capex(env, record) == pytest.approx(total["total_keur"], abs=1e-6)


@pytest.mark.parametrize("pct", [None, 0, 10])
def test_running_costs_total_is_the_first_year_the_run_uses(env, pct):  # noqa: F811
    record = env.create("solar")
    if pct is not None:
        assert _set_pct(env, record, pct, kind="opex").status_code == 200
    total = page_total(env, record, "opex")
    if pct is not None:
        assert total["reserve_keur"] == pytest.approx(total["lines_keur"] * pct / 100)      # over the lines, never over itself
    assert total["lines_keur"] == pytest.approx(hand_sum(env, record, "opex"))
    _run_base_capex(env, record)
    assert first_year_of_run(env, record) == pytest.approx(total["total_keur"], abs=0.02)            # statements show two decimals


# 551-02: the total is there for the scenario in use too, and it is what that scenario's Run uses.

def _use(env, record, scenario_id):
    from types import SimpleNamespace
    from app.workbook.mutation_csrf import mutation_token
    token = mutation_token(SimpleNamespace(cookies=env.client.cookies, state=SimpleNamespace()), record.project_code, "scenario-select")
    reply = env.client.post("/v2/workbook/scenarios/select", follow_redirects=False, data={
        "project": record.project_code, "scenario_id": scenario_id, "csrf_token": token})
    assert reply.status_code in (200, 303), reply.text[:300]


def _new_scenario(env, record, name):
    from app.persistence.scenarios_repository import list_scenarios
    from tests.model_mutation_csrf import post_valid_mutation
    assert post_valid_mutation(env.client, "/v2/workbook/scenarios/create", data={"project": record.project_code, "scenario_name": name}).status_code == 200
    found = {s.scenario_name: s for s in list_scenarios(record.user_id, record.project_id)}
    return found[name], next((s for s in found.values() if s.is_base_case), None)


def _exception(env, record, year, amount):
    """One year of one running-cost line gets its own amount, through the real editor."""
    import uuid
    meta = env.client.get("/v2/model-react/opex-projection/annual-exceptions/editor", params={"project": record.project_code}).json()
    lines = env.client.get("/v2/model-react/opex-projection/lines", params={"project": record.project_code}).json()
    code = next(line["business_code"] for g in lines["groups"] for line in g["lines"])
    reply = env.client.post(meta["endpoint"], json={"project": record.project_code, "request_id": uuid.uuid4().hex, "overrides": [
        {"line_key": code, "year": year, "amount_keur": amount}],
        **{k: meta[k] for k in ("csrf_token", "workbook_version", "content_hash", "scenario_id", "base_token")}})
    assert reply.status_code == 200, reply.text[:400]


@pytest.mark.parametrize("frame", ["", "1"])
@pytest.mark.parametrize("which", ["Base", "Case"])
def test_running_costs_total_of_the_selected_scenario_is_what_its_run_uses(env, monkeypatch, which, frame):  # noqa: F811
    monkeypatch.setenv("FINCO_WORKSPACE_B1", frame)
    record = env.create("solar")
    assert _set_pct(env, record, 10, kind="opex").status_code == 200
    plain = page_total(env, record, "opex")
    case, base = _new_scenario(env, record, "Case")
    _use(env, record, base.scenario_id if which == "Base" else case.scenario_id)
    total = page_total(env, record, "opex")
    assert total == plain                                                          # nothing of its own yet: the same as the project
    _exception(env, record, 1, 500.0)                                              # belongs to the scenario in use
    total = page_total(env, record, "opex")
    assert total["lines_keur"] != pytest.approx(plain["lines_keur"])
    assert total["reserve_keur"] == pytest.approx(total["lines_keur"] * 0.10)
    _run_base_capex(env, record)
    assert first_year_of_run(env, record) == pytest.approx(total["total_keur"], abs=0.02)
    if which == "Case":
        _use(env, record, base.scenario_id)
        assert page_total(env, record, "opex") == plain
    assert page_total(env, record, "capex")["total_keur"] == pytest.approx(8250.0)


@pytest.mark.parametrize("why", ["archived", "deleted", "of another project"])
def test_no_total_when_the_scenario_in_use_is_not_a_scenario_of_this_project(env, why):  # noqa: F811
    from app.persistence.db import get_connection
    record, other = env.create("solar"), env.create("wind")
    case, _base = _new_scenario(env, record, "Case")
    foreign, _base = _new_scenario(env, other, "Foreign")
    _use(env, record, case.scenario_id)
    with get_connection() as conn:
        if why == "archived":
            conn.execute("UPDATE scenarios SET archived=1 WHERE scenario_id=?", (case.scenario_id,))
        else:
            conn.execute("UPDATE workspace_states SET active_scenario_id=? WHERE project_id=?",
                         (foreign.scenario_id if why == "of another project" else "gone", record.project_id))
        conn.commit()
    for sheet in ("opex", "capex"):
        info = costlines(env, record, sheet)["contingency"]
        assert info["page_total"] is None and info["scenario_error"]
