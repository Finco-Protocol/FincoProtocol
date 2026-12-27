"""An analysis in several short requests is the analysis of one long request, for the same user, question and saved inputs only."""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.v2 import analysis_pieces as P
from tests.test_model_react_rcm_sensitivity_v1 import env  # noqa: F401
from tests.test_n03_tornado import stored

BASE = "/v2/model-react/analysis/"
HEADER = {"X-Finco-React-Request": "1"}
QUESTIONS = {
    "sensitivity/tornado": {},
    "sensitivity/strip": {"driver": "tariff", "levels": "-10,-5,0,5,10"},
    "sensitivity/matrix": {"driver_a": "tariff", "driver_b": "capex", "metric": "project_irr", "grid": "3"},
    "goal-seek/solve-typed": {"target_metric": "project_irr", "target_value": "12", "target_unit": "percent"},
    "goal-seek/solve-typed#cover": {"target_metric": "min_dscr", "target_value": "1.26", "target_unit": "multiple"},     # also checks its answer at more prices
}


def one(client, name, project, **params):
    return client.get(BASE + name.split("#")[0], params={"project": project, **QUESTIONS[name], **params}, headers=HEADER)


def more(client, name, project, known, headers=HEADER, **params):
    return client.post(BASE + name.split("#")[0], params={"project": project, **QUESTIONS[name], **params}, headers=headers, json={"known": known})


def without_time(body):
    body = {**body, "run": {k: v for k, v in body.get("run", {}).items() if k != "seconds"}}
    if body.get("apply"):
        body["apply"] = {k: v for k, v in body["apply"].items() if k != "csrf_token"}       # signed anew every time
    return body


@pytest.mark.parametrize("name", list(QUESTIONS))
def test_the_answer_in_pieces_is_the_answer_of_one_request_and_nothing_is_stored(env, monkeypatch, name):  # noqa: F811
    from app.runtime import model_execution
    record = env.create("solar")
    whole = one(env.client, name, record.project_code).json()
    assert whole["ok"] is True and whole.get("kind") != "partial"
    before = stored(record.user_id, record.project_id)
    monkeypatch.setattr(P, "BUDGET_SECONDS", 0.0)                          # as if every case took all the time there is: one case a request
    real, sizes = model_execution.run_model_process, []

    async def counted(call, key, batch):
        sizes.append(len(batch))
        return await real(call, key, batch)
    monkeypatch.setattr(model_execution, "run_model_process", counted)
    known, seen, answer = [], [], one(env.client, name, record.project_code, pieces="1").json()
    while answer.get("kind") == "partial":
        known.append(answer["piece"])
        seen.append((answer["done"], answer["total"]))
        answer = more(env.client, name, record.project_code, known).json()
    assert without_time(answer) == without_time(whole)
    cases = whole["run"]["evaluations"] if "run" in whole else whole["result"]["model_evaluations"]
    assert sizes == [1] * len(sizes) and len(sizes) <= cases and [d for d, _t in seen] == list(range(1, len(sizes)))
    assert {t for _d, t in seen} == ({None} if "goal" in name else {cases})
    assert stored(record.user_id, record.project_id) == before


def test_a_quick_project_needs_one_request(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(P, "BUDGET_SECONDS", 600.0)                        # whatever else this computer is doing
    record = env.create("solar")
    body = one(env.client, "sensitivity/tornado", record.project_code, pieces="1").json()
    assert body["kind"] == "tornado" and body["run"]["evaluations"] == 15


def test_a_piece_counts_only_for_its_own_question_inputs_and_user(env, monkeypatch):  # noqa: F811
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    record, other = env.create("solar"), env.create("solar")
    monkeypatch.setattr(P, "BUDGET_SECONDS", 0.0)
    name, code = "sensitivity/strip", record.project_code
    piece = one(env.client, name, code, pieces="1").json()["piece"]
    assert more(env.client, name, code, [piece]).json()["done"] == 2
    for reply in (more(env.client, name, code, [piece], levels="-20,-5,0,5,10"), more(env.client, name, other.project_code, [piece]),
                  more(env.client, name, code, [piece[:-3] + "abc"]), more(env.client, "sensitivity/tornado", code, [piece])):
        assert reply.status_code == 409 and reply.json()["code"] == "MATRIX_CONTEXT_CHANGED", reply.text
    ws = get_workspace_state(record.user_id, record.project_id)                              # saved inputs changed in between
    changed = {**ws.draft_snapshot, "opex_y1_keur": str(float(ws.draft_snapshot["opex_y1_keur"]) + 1)}
    save_workspace_state(user_id=record.user_id, project_id=record.project_id, project_code=code, draft_snapshot=changed, saved_snapshot=changed,
                         governance_state={})
    assert more(env.client, name, code, [piece]).json()["code"] == "MATRIX_CONTEXT_CHANGED"


def test_a_scenario_or_a_program_that_changed_in_between_drops_the_pieces(env, monkeypatch):  # noqa: F811
    from app.runtime import model_execution

    async def quick(_call, _key, batch):
        return [{"kpis": {"project_irr": 0.1}}] * len(batch)
    monkeypatch.setattr(model_execution, "run_model_process", quick)
    monkeypatch.setattr(P, "BUDGET_SECONDS", 0.0)
    record, name = env.create("solar"), "sensitivity/strip"
    ask = lambda known: more(env.client, name, record.project_code, known)  # noqa: E731
    piece = one(env.client, name, record.project_code, pieces="1").json()["piece"]
    assert ask([piece]).json()["done"] == 2
    with monkeypatch.context() as m:
        m.setattr(P, "_PROGRAM", "another version")
        assert ask([piece]).json()["code"] == "MATRIX_CONTEXT_CHANGED"
    with monkeypatch.context() as m:
        m.setenv("FINCO_NATIVE_V10_RUN", "candidate")
        assert ask([piece]).json()["code"] == "MATRIX_CONTEXT_CHANGED"
    with monkeypatch.context() as m:                                                         # inputs the saved version does not name, such as another scenario
        from app.services import sensitivity_matrix as svc
        real = svc.build_all

        def other(*args, **kwargs):
            work, *rest = real(*args, **kwargs)
            return ([(i, replace(pi, info=replace(pi.info, name="Changed"))) for i, pi in work], *rest)
        m.setattr(svc, "build_all", other)
        assert ask([piece]).json()["code"] == "MATRIX_CONTEXT_CHANGED"
    with monkeypatch.context() as m:
        m.setattr(P, "MAX_AGE_SECONDS", -1)
        assert ask([piece]).json()["code"] == "ANALYSIS_EXPIRED"


def test_the_guards_are_those_of_the_first_request(env):  # noqa: F811
    record = env.create("solar")
    name, code = "sensitivity/tornado", record.project_code
    assert more(env.client, name, code, ["x"], headers={}).json()["code"] == "REQUEST_HEADER_REQUIRED"
    assert more(env.anonymous, name, code, ["x"]).status_code == 401 and more(env.stranger, name, code, ["x"]).status_code == 404
    for body in ([], [1], "x", ["x"] * 65, None):
        assert more(env.client, name, code, body).json()["code"] == "ANALYSIS_PIECES_INVALID"
    deep = env.client.post(BASE + name, params={"project": code}, headers=HEADER, content="[" * 200_000)
    assert deep.json()["code"] == "ANALYSIS_PIECES_INVALID" and env.anonymous.post(BASE + name, params={"project": code}, headers=HEADER, content="[").status_code == 401
    odd = env.client.post(BASE + name, params={"project": code}, headers=HEADER, content='{"known": ["\\ud800"]}')
    assert odd.status_code == 409
    assert env.client.post(BASE + "sensitivity/other", params={"project": code}, headers=HEADER, json={"known": ["x"]}).status_code == 404


def test_a_busy_server_loses_nothing_and_a_case_out_of_time_is_named(env, monkeypatch):  # noqa: F811
    from app.runtime import model_execution
    record = env.create("solar")
    monkeypatch.setattr(P, "BUDGET_SECONDS", 0.0)
    real, name = model_execution.run_model_process, "sensitivity/strip"
    known = [one(env.client, name, record.project_code, pieces="1").json()["piece"]]

    def failing(error):
        async def fail(*_a, **_k):
            raise error
        return fail
    monkeypatch.setattr(model_execution, "run_model_process", failing(model_execution.ModelExecutionBusy()))
    assert more(env.client, name, record.project_code, known).status_code == 429
    monkeypatch.setattr(model_execution, "run_model_process", failing(model_execution.ModelExecutionTimeout()))
    known.append(more(env.client, name, record.project_code, known).json()["piece"])
    monkeypatch.setattr(model_execution, "run_model_process", real)
    answer = {"kind": "partial"}
    while answer["kind"] == "partial":
        answer = more(env.client, name, record.project_code, known).json()
        known.append(answer.get("piece"))
    assert [r["status"] for r in answer["rows"]] == ["OK", "FAILED", "OK", "OK", "OK"] and answer["rows"][1]["reason"] == "CALCULATION_TIMEOUT"


def test_repayment_until_the_last_date_is_compared_in_pieces(env, monkeypatch):  # noqa: F811
    """One long request of 15 slow cases is still refused; the page asks in pieces and gets all of them."""
    from app.runtime import model_execution
    from tests.test_full_term_repayment_app import FULL, save
    record = env.create("solar")
    assert save(env, record, FULL).status_code == 200
    sizes = []

    async def counted(_call, _key, batch):
        sizes.append(len(batch))
        return [{"error": "not calculated in this test"}] * len(batch)
    monkeypatch.setattr(model_execution, "run_model_process", counted)
    assert one(env.client, "sensitivity/tornado", record.project_code).json()["code"] == "ANALYSIS_TOO_LONG_FOR_REPAYMENT" and not sizes
    assert one(env.client, "sensitivity/tornado", record.project_code, pieces="1").json()["kind"] == "tornado" and sum(sizes) == 15
    large = env.client.get(BASE + "sensitivity/matrix", headers=HEADER, params={
        "project": record.project_code, "driver_a": "tariff", "driver_b": "capex", "metric": "project_irr", "grid": "5", "pieces": "1"})
    assert large.status_code == 422 and "at most 15 cases" in large.json()["message"] and sum(sizes) == 15
