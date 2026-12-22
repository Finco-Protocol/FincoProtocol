"""N-03: every driver down and up against one shared base. Each bar must be the one-driver result for the same driver and level."""
from __future__ import annotations

import pytest

from tests.test_model_react_rcm_sensitivity_v1 import env, get  # noqa: F401

SEVEN = ["capex", "opex", "tariff", "merchant_price", "generation", "interest_rate", "gearing"]
METRICS = ("project_irr", "equity_irr", "sponsor_irr", "min_dscr")


def stored(user, project_id):
    from app.persistence.db import get_connection
    with get_connection() as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {t: [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}"')] for t in tables}


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_seven_drivers_fifteen_runs_and_every_bar_is_the_one_driver_result(env, kind):  # noqa: F811
    record = env.create(kind)
    before = stored(record.user_id, record.project_id)
    body = get(env.client, "tornado", project=record.project_code).json()
    assert stored(record.user_id, record.project_id) == before                      # nothing is written: no run, no history, no draft
    assert [d["key"] for d in body["drivers"]] == SEVEN and body["run"]["is_a_run"] is False
    # The wind example has no entered loan share: there is nothing to move, and that is said instead of a zero.
    refused = {d["key"]: d["cases"][0]["reason"] for d in body["drivers"] if d["cases"][0]["status"] != "OK"}
    assert refused == ({} if kind == "solar" else {"gearing": "BASE_VALUE_MISSING"})
    assert body["run"]["evaluations"] == (15 if kind == "solar" else 13)
    catalog = get(env.client, "catalog", project=record.project_code).json()
    assert body["run"]["evaluations"] <= catalog["limits"]["max_cells"] <= catalog["limits"]["max_evaluations"]

    for driver in body["drivers"]:
        single = get(env.client, "strip", project=record.project_code, driver=driver["key"],
                     levels=",".join(str(v) for v in (driver["cases"][0]["level"], 0, driver["cases"][1]["level"]))).json()
        assert single["run"]["basis_hash"] == body["run"]["basis_hash"]
        for case, row in zip(driver["cases"], (single["rows"][0], single["rows"][2])):
            assert (case["label"], case["status"], case["input"], case["debt"]) == (row["label"], row["status"], row["input"]["text"], row["debt"])
            for key in METRICS:
                assert case["values"][key] == row["values"][key], (driver["key"], case["label"], key)
    for metric in body["metrics"]:
        size = {d["key"]: max((abs(c["values"][metric["key"]]["delta"]) for c in d["cases"] if c["values"][metric["key"]]["delta"] is not None),
                              default=-1.0) for d in body["drivers"]}
        assert [size[k] for k in metric["order"]] == sorted(size.values(), reverse=True)
    irr = body["metrics"][0]
    tariff = next(d for d in body["drivers"] if d["key"] == "tariff")
    assert irr["unit"] == "pp" and tariff["cases"][0]["values"]["project_irr"]["delta"] < 0 < tariff["cases"][1]["values"]["project_irr"]["delta"]
    assert tariff["cases"][1]["values"]["project_irr"]["delta_display"].endswith(" pp")


def test_a_driver_that_cannot_be_changed_keeps_its_reason_and_is_ranked_last(env, monkeypatch):  # noqa: F811
    from app.services import sensitivity_matrix as svc
    from app.v2.sensitivity_matrix_projection import MatrixRequestError

    def owned(basis):
        raise MatrixRequestError("MATRIX_DRIVER_NOT_APPLICABLE", "The interest rate comes from the entered rate schedule.")
    monkeypatch.setattr(svc, "assert_interest_rate_shockable", owned)
    record = env.create()
    body = get(env.client, "tornado", project=record.project_code).json()
    rate = next(d for d in body["drivers"] if d["key"] == "interest_rate")
    assert {c["status"] for c in rate["cases"]} == {"FAILED"} and "rate schedule" in rate["cases"][0]["reason"]
    assert all(c["values"][k] == {"raw": None, "display": "—", "delta": None, "delta_display": "—"} for c in rate["cases"] for k in METRICS)
    assert all(m["order"][-1] == "interest_rate" for m in body["metrics"]) and body["run"]["evaluations"] == 13
    assert body["counts"] == {"OK": 12, "FAILED": 2}


def test_the_same_guards_as_every_other_sensitivity(env, monkeypatch):  # noqa: F811
    record = env.create()
    url = "/v2/model-react/analysis/sensitivity/tornado"
    assert env.client.get(url, params={"project": record.project_code}).json()["code"] == "REQUEST_HEADER_REQUIRED"
    assert get(env.anonymous, "tornado", project=record.project_code).status_code == 401
    assert get(env.stranger, "tornado", project=record.project_code).status_code == 404
    assert get(env.client, "tornado", project=record.project_code, scenario_id="none-such").status_code == 404

    from app.runtime import model_execution

    async def busy(*args, **kwargs):
        raise model_execution.ModelExecutionBusy()
    monkeypatch.setattr(model_execution, "run_model_process", busy)
    refused = get(env.client, "tornado", project=record.project_code)
    assert refused.status_code == 429 and refused.json()["code"] == "MODEL_BUSY" and refused.headers["Retry-After"] == "5"


def test_storage_is_refused_and_a_change_during_the_calculation_discards_the_result(env, monkeypatch):  # noqa: F811
    from app.persistence.db import get_connection
    from app.runtime import model_execution
    from app.v2 import post_run_context

    record = env.create()

    async def changed(fn, key, batch):
        monkeypatch.setattr(post_run_context.PostRunRequestContext, "validate_current",
                            lambda self: (_ for _ in ()).throw(post_run_context.PostRunContextChanged()))
        return [{"kpis": {}} for _ in batch]
    with monkeypatch.context() as m:
        m.setattr(model_execution, "run_model_process", changed)
        reply = get(env.client, "tornado", project=record.project_code)
    assert reply.status_code == 409 and reply.json()["code"] == "MATRIX_CONTEXT_CHANGED"

    with get_connection() as conn:
        conn.execute("UPDATE projects SET project_type='Storage' WHERE project_id=?", (record.project_id,))
        conn.commit()
    assert get(env.client, "tornado", project=record.project_code).json()["code"] == "MATRIX_VERTICAL_UNSUPPORTED"
