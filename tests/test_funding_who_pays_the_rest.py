"""B1c: who pays the rest of the building costs. Synthetic solar projects through the real Save and Run routes.

* removing the shareholder loan keeps its terms, and they never touch a Run;
* "nobody" shows the exact missing amount (the same calculation as a Run) and refuses the Run until somebody pays;
* documents without the two new keys keep their stored bytes.
"""
from __future__ import annotations

import json

import pytest

from app.workbook.equity_shl_config import GAP_CODE, canonical_json, funding_gap, gap_refusal, nobody_pays, parse_config
from app.workbook.financing_csrf import issue_token
from tests.model_react_test_helpers import react_workbook_tokens
from tests.test_finco58_http_save_run_export import _eq_shl_cfg, _get_eq_shl, _post_eq_shl, _project, _run_model, env  # noqa: F401


SMALL = {"mode": "EQUITY_ONLY", "sc": 600.0, "sp": 400.0, "oe": 100.0}


def _nobody() -> dict:
    return {**_eq_shl_cfg(**SMALL), "remainder_payer": "NOBODY"}


def _history(record):
    from app.persistence.run_history_repository import get_run_history
    return get_run_history(record.user_id, record.project_id)


def test_old_documents_keep_their_bytes_and_new_keys_have_one_place():
    for doc in (_eq_shl_cfg(coupon=7.25), _eq_shl_cfg(mode="EQUITY_ONLY")):
        text = canonical_json(json.dumps(doc))
        assert "kept_shl" not in text and "remainder_payer" not in text
    terms = parse_config(json.dumps(_eq_shl_cfg(coupon=7.25)))["shl"]
    kept = {**_eq_shl_cfg(mode="EQUITY_ONLY"), "kept_shl": terms}
    assert parse_config(json.dumps(kept))["kept_shl"] == terms
    for bad, code in (
        ({**_eq_shl_cfg(), "kept_shl": terms}, "EQUITY_SHL_KEYS_INVALID"),
        ({**_eq_shl_cfg(), "remainder_payer": "NOBODY"}, "EQUITY_SHL_KEYS_INVALID"),
        ({**kept, "remainder_payer": "SOMEBODY"}, "EQUITY_SHL_REMAINDER_PAYER_INVALID"),
        ({**kept, "kept_shl": {**terms, "annual_coupon_pct": -1}}, "EQUITY_SHL_INVALID_NUMBER"),
        ({**kept, "kept_shl": None}, "EQUITY_SHL_TERMS_REQUIRED"),
        ({**kept, "something": 1}, "EQUITY_SHL_KEYS_INVALID"),
    ):
        with pytest.raises(ValueError, match=code):
            parse_config(json.dumps(bad))


def test_a_removed_shareholder_loan_keeps_its_terms_and_changes_no_result(env):
    record = _project("solar")
    terms = _eq_shl_cfg(coupon=7.25, pik=True)
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": terms})[0].status_code == 200
    saved = _get_eq_shl(env, record.project_code)["equity_shl"]["config"]
    plain = _eq_shl_cfg(mode="EQUITY_ONLY")
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": {**plain, "kept_shl": saved["shl"]}})[0].status_code == 200
    now = _get_eq_shl(env, record.project_code)["equity_shl"]
    assert now["config"]["shl"] is None and now["config"]["kept_shl"] == saved["shl"]

    from app.input_adapter import SnapshotInputError  # noqa: F401
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.input_set import ProjectInputSet
    draft = dict(get_workspace_state(record.user_id, record.project_id).draft_snapshot)
    with_kept = ProjectInputSet.from_snapshot(draft).to_projectinputs()
    without = ProjectInputSet.from_snapshot({**draft, "equity_shl_config_json": canonical_json(json.dumps(plain))}).to_projectinputs()
    assert with_kept == without

    # back again: the very same document as before
    back = {**plain, "sponsor_funding_mode": "SHARE_CAPITAL_THEN_SHL", "shl": now["config"]["kept_shl"]}
    for key in ("share_capital_keur", "share_premium_keur", "other_equity_before_shl_keur", "sponsor_funding_timing_policy"):
        back[key] = saved[key]
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": back})[0].status_code == 200
    assert _get_eq_shl(env, record.project_code)["equity_shl"]["config"] == saved


def test_nobody_pays_shows_the_gap_and_refuses_the_run_until_somebody_pays(env):
    record = _project("solar")
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": _eq_shl_cfg(**SMALL)})[0].status_code == 200
    assert _run_model(env, record.project_code)[0] < 400
    runs = _history(record)
    assert len(runs) == 1
    rest = _get_eq_shl(env, record.project_code)["equity_shl"]["last_run"]["additional_equity_keur"]
    assert rest > 0

    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": _nobody()})[0].status_code == 200
    status, gap = _run_model(env, record.project_code)
    assert status == 409 and gap["error_code"] == GAP_CODE and gap["section"] == "financing"
    assert gap["gap_keur"] == pytest.approx(rest, abs=1e-6)                      # exactly what capital paid in the Run
    assert f"{rest:,.1f} k€ is missing" in gap["message"]
    assert [run.history_id for run in _history(record)] == [runs[0].history_id]

    # capital pays the rest again: the same project runs again
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": _eq_shl_cfg(**SMALL)})[0].status_code == 200
    assert _run_model(env, record.project_code)[0] < 400 and len(_history(record)) == 2

    doc = _nobody()                                                              # more fixed money than the project needs
    doc["share_capital_keur"] += rest + 5000.0
    refused = _post_eq_shl(env, record.project_code, {"action": "save", "config": doc})[0]
    assert refused.status_code == 422 and "EQUITY_SHL_EXCESS_FUNDING" in refused.text
    assert len(_history(record)) == 2


def test_nothing_missing_is_not_a_gap():
    for missing, refused in ((None, False), (0.0, False), (5e-7, False), (0.01, True)):
        assert (gap_refusal(missing) is not None) is refused


def test_a_choice_nobody_made_is_never_read_as_nobody():
    result = {"financing_evidence": {"equity_shl_credit_v1": {"equity_shl_terms_evidence": {"additional_equity_keur": 50.0}}}}
    for raw in (None, "", canonical_json(json.dumps(_eq_shl_cfg(mode="EQUITY_ONLY"))), "{broken"):
        assert not nobody_pays(raw) and funding_gap(raw, result) is None
    chosen = canonical_json(json.dumps(_nobody()))
    assert funding_gap(chosen, result)["gap_keur"] == 50.0
    for unknown in ({}, {"financing_evidence": None}):                             # not known is not "nothing is missing"
        assert funding_gap(chosen, unknown)["code"] == "FUNDING_CHECK_NOT_FINISHED"


def test_the_choice_adds_no_calculation_and_analysis_says_what_it_assumes(env, monkeypatch):  # noqa: F811
    from app.runtime import model_execution
    record = _project("solar")
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": _nobody()})[0].status_code == 200
    params, header = {"project": record.project_code, "driver": "opex", "levels": "0,10,20"}, {"X-Finco-React-Request": "1"}
    text = env.get("/v2/model-react/analysis/sensitivity/strip", params=params, headers=header).json()["debt_basis"]["text"]
    assert "as if share capital paid whatever is missing" in text
    assert "nobody pays" not in env.get("/v2/model-react/analysis/sensitivity/strip", headers=header, params={
        **params, "project": _project("solar").project_code}).json()["debt_basis"]["text"]

    real, calls = model_execution.run_model_process, []

    async def counted(fn, *args, **kwargs):
        calls.append(1)
        return await real(fn, *args, **kwargs)
    monkeypatch.setattr(model_execution, "run_model_process", counted)
    status, answer = _run_model(env, record.project_code)
    assert (status, answer["error_code"], len(calls)) == (409, GAP_CODE, 1) and _history(record) == []

    async def times_out(*args, **kwargs):
        raise model_execution.ModelExecutionTimeout()
    monkeypatch.setattr(model_execution, "run_model_process", times_out)
    status, answer = _run_model(env, record.project_code)
    assert status == 409 and answer["outcome"] == "FAILED" and _history(record) == []


def _send_run(client, code, intent, accept="application/json", htmx=False):
    from types import SimpleNamespace
    request = SimpleNamespace(cookies=client.cookies, state=SimpleNamespace())
    return client.post("/v2/workbook/run", headers={"Accept": accept, **({"HX-Request": "true"} if htmx else {})}, follow_redirects=False, data={
        "project": code, **intent, "csrf_token": issue_token(request, code, purpose="workbook-run-v1")})


@pytest.mark.parametrize("lost_in", ["the same process", "a restarted server"])
def test_the_same_run_sent_again_after_a_lost_answer_gives_the_same_reason_and_amount(env, monkeypatch, lost_in):  # noqa: F811
    """551-03: the ledger keeps why this Run was refused; asking again never becomes a general failure and never calculates again."""
    import uuid
    from app.runtime import model_execution
    from app.services import run_intent_service
    record = _project("solar")
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": _nobody()})[0].status_code == 200
    intent = {**react_workbook_tokens(env, record.project_code), "run_intent_id": str(uuid.uuid4())}
    first = _send_run(env, record.project_code, intent)
    assert first.status_code == 409 and first.json()["error_code"] == GAP_CODE and first.json()["outcome"] == "REFUSED"

    async def never(*args, **kwargs):
        raise AssertionError("a repeated Run must not calculate")
    monkeypatch.setattr(model_execution, "run_model_process", never)
    if lost_in == "a restarted server":
        run_intent_service._FAILURE_REASONS.clear()
    again = _send_run(env, record.project_code, intent)
    assert (again.status_code, again.json()) == (first.status_code, first.json())
    assert again.json()["gap_keur"] == first.json()["gap_keur"] > 0 and again.json()["section"] == "financing"
    # money added since then does not change what was refused then
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": _eq_shl_cfg(**SMALL)})[0].status_code == 200
    assert _send_run(env, record.project_code, intent).json() == first.json()
    page = _send_run(env, record.project_code, intent, accept="text/html", htmx=True)
    assert page.status_code == 200 and "nobody pays the rest" in page.text and page.headers["X-Finco-Run-Outcome"] == "REFUSED"
    other = _send_run(env, record.project_code, {**intent, "content_hash": "0" * 64})
    assert other.json()["outcome"] == "CONFLICT" and _history(record) == []


def test_a_result_that_could_not_be_checked_is_never_an_amount():
    result = lambda value: {"financing_evidence": {"equity_shl_credit_v1": {"equity_shl_terms_evidence": {"additional_equity_keur": value}}}}  # noqa: E731
    chosen = canonical_json(json.dumps(_nobody()))
    for unknown in (float("nan"), float("inf"), "x", True):
        assert funding_gap(chosen, result(unknown)) == funding_gap(chosen, {})


def test_a_damaged_amount_in_the_ledger_is_a_general_refusal_and_never_a_figure():
    from app.persistence.run_intent_repository import _decode
    row = {"reservation_id": "r", "state": "FAILED", "generation": 1, "owner_nonce": "n", "request_fingerprint": "f", "lease_until_ms": 0, "history_id": None}
    assert (_decode({**row, "error_code": f"{GAP_CODE}:12.5"}).error_code, _decode({**row, "error_code": f"{GAP_CODE}:12.5"}).gap_keur) == (GAP_CODE, 12.5)
    for amount in ("abc", "", "nan", "inf", "-inf"):
        read = _decode({**row, "error_code": f"{GAP_CODE}:{amount}"})
        assert (read.error_code, read.gap_keur) == ("FINANCIAL_REFUSED", None)
