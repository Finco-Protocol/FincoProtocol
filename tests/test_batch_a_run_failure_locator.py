"""Batch A / PR A — safe, actionable Run refusals (allow-listed reason code, bounded line locator, pre-Run zero-senior refusal).

Synthetic projects only (reference-seeded Solar/Wind, creator-made Storage); the real canonical routes, engine and SQLite are used.
What is proven:

* CAPEX: a line with an amount but no construction payment timing is refused exactly as before (same ledger code, nothing saved,
  nothing spread or normalised), and the JSON outcome now names the allow-listed code, the exact line and the existing monthly
  profile editor; giving that line an explicit profile makes the same Working Copy run;
* zero Senior gearing persisted on Solar/Wind (older/imported state; every Save path already refuses it) is a typed pre-Run
  refusal: no reservation, no engine call, no write; a missing gearing is not zero and a positive gearing still runs;
* Storage: an infeasible dispatch (end-of-life state of health, state-of-charge closure, useful life) is reported as its real
  cause, never as the debt-tenor prefix the clean authority adds from the input shape;
* the exposed code is always one the reviewed wording publishes; unknown failures expose no code and no locator; nothing internal
  (engine tokens, paths, exception text, internal field names) reaches the browser.
"""
from __future__ import annotations

import copy
import json
import re
import uuid

import pytest

from tests.test_pr394_staging_corrections_v1 import costlines, env, history, run_json, save_batch, wire_edit  # noqa: F401

LEAK_PROBES = ("Traceback", "/opt/", "/root/", "/home/", "PR9_", "PR8_CLEAN", "capex_items[", "payment_weights", "ValueError",
               "BessInputError", "CleanProductionRunUnavailable", "SHL_MATURITY", "period_index", "category_field")


# ── pure allow-list / precedence ────────────────────────────────────────────────────────────────────────────────

def test_every_exposed_code_is_published_by_reviewed_wording_and_unknown_text_exposes_nothing():
    from app.v2 import router
    from app.v2.run_failure_locator import REASON_CODES, classify, reference_code
    import inspect
    published = set(re.findall(r"\(Reference: ([A-Z0-9_]+)\)", inspect.getsource(router._engine_failure_message)))
    published |= {m for _, text in router._ENGINE_FAIL_CLOSED_MESSAGES for m in re.findall(r"\(Reference: ([A-Z0-9_]+)\)", text)}
    published |= {m for text in router._PRECISE_CAUSE_MESSAGES.values() for m in re.findall(r"\(Reference: ([A-Z0-9_]+)\)", text)}
    assert REASON_CODES <= published, REASON_CODES - published
    for raw in ("boom /root/x.sqlite password=hunter2", "SHL_MATURITY_RESIDUAL_FAILS_CLOSED: closing balance 1 kEUR period_index=9", ""):
        assert reference_code(router._engine_failure_message(RuntimeError(raw))) is None
    assert reference_code("anything (Reference: NOT_ALLOWED_CODE)") is None
    # a precise typed cause wins over a shape-derived prefix
    shaped = "PR8_CLEAN_ENGINE_FAIL_CLOSED: DEBT_TENOR_EXCEEDS_HORIZON: project horizon (2 years) is not longer than the senior debt tenor (2 years). BessInputError: BESS_SOH: x"
    assert classify(shaped) == "BESS_MINIMUM_SOH_BREACHED"
    message = router._engine_failure_message(RuntimeError(shaped), storage=True)
    assert reference_code(message) == "BESS_MINIMUM_SOH_BREACHED" and "tenor" not in message.lower()


def test_labels_are_bounded_and_stripped_of_control_characters():
    from app.v2.run_failure_locator import _label
    assert _label("a\x00b\nc\x7f") == "a b c"
    assert len(_label("x" * 500)) == 80


# ── CAPEX line without construction timing (F-02) ──────────────────────────────────────────────────────────────

def _untimed_capex_line(env, kind):
    """A zero-amount template line whose category carries no default construction timing (found, not hard-coded)."""
    record = env.create(kind)
    payload = costlines(env, record, "capex")
    from app.persistence.capex_sub_lines import CAPEX_CATEGORY_TO_FIELD
    from app.services.capex_sub_lines_integration import _load_active_sub_lines
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.service import WorkbookService
    ws = get_workspace_state(record.user_id, record.project_id)
    capex = WorkbookService.to_projectinputs(WorkbookService.build_draft_input_set_from_workspace(ws)).capex
    by_id = {s.sub_line_id: s for s in _load_active_sub_lines(record.project_id)}
    for line in payload["lines"]:
        sub = by_id.get(line["sub_line_id"])
        if not line["active"] or float(line["amount_keur"] or 0) or sub is None:
            continue
        item = getattr(capex, CAPEX_CATEGORY_TO_FIELD[sub.parent_category_code])
        if float(item.y0_share) == 0.0 and not item.spending_profile:
            return record, payload, line, sub
    pytest.fail(f"{kind} template has no untimed CAPEX category; the CAPEX locator fixture must be rebuilt, not skipped")


@pytest.mark.parametrize("kind", ("solar", "wind"))
def test_capex_amount_without_timing_names_the_line_and_the_profile_editor(env, kind):
    record, payload, line, _sub = _untimed_capex_line(env, kind)
    assert save_batch(env, record, payload, [wire_edit("capex", line, "100")]).status_code == 200
    response = run_json(env, record)
    body = response.json()
    # Same decision and ledger contract as before.
    assert response.status_code == 409 and body["outcome"] == "FAILED" and body["error_code"] == "ENGINE_FAILED"
    assert re.fullmatch(r"[0-9a-f]{8}", body["reference"])
    # New: allow-listed code, the exact line and the existing editor.
    assert body["reason_code"] == "CAPEX_LINE_TIMING_REQUIRED"
    assert "Monthly schedule" in body["message"] and body["message"].endswith("(Reference: CAPEX_LINE_TIMING_REQUIRED)")
    locator = body["locator"]
    assert locator["kind"] == "CAPEX_LINES" and locator["editor"]["href"] == "#inputs/capex/monthly"
    named = [entry for category in locator["categories"] for entry in category["lines"]]
    assert {"line_id": line["sub_line_id"], "label": line["label"]} in named
    assert all(category["timing_total_pct"] == 0.0 for category in locator["categories"])
    blob = json.dumps(body)
    for probe in LEAK_PROBES:
        assert probe not in blob, probe
    # Nothing committed, nothing normalised: the saved amount is exactly what the user entered.
    assert history(env, record) == []
    after = {l["sub_line_id"]: l for l in costlines(env, record, "capex")["lines"]}[line["sub_line_id"]]
    assert float(after["amount_keur"]) == 100.0


def test_the_guidance_is_actionable_an_explicit_profile_on_that_line_lets_the_same_inputs_run(env):
    record, payload, line, sub = _untimed_capex_line(env, "solar")
    assert save_batch(env, record, payload, [wire_edit("capex", line, "100")]).status_code == 200
    assert run_json(env, record).json()["reason_code"] == "CAPEX_LINE_TIMING_REQUIRED"
    from app.capex_profiles.service import save_profiles
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.registry import WORKBOOK
    from app.workbook.workbook_identity import assemble_consistent_for_get
    ws = get_workspace_state(record.user_id, record.project_id)
    document = json.dumps({"version": 1, "profiles": [
        {"item_key": sub.business_code, "shape": "FRONT_LOADED", "explicit_percent": [], "milestone_month": None}]})
    identity = assemble_consistent_for_get(record.user_id, record.project_id, WORKBOOK.version).composite_hash
    save_profiles(owner=record.user_id, project_id=record.project_id, expected_hash=identity,
                  expected_scenario_id=ws.active_scenario_id or "", raw=document)
    body = run_json(env, record).json()
    assert body["outcome"] == "COMMITTED", body
    assert len(history(env, record)) == 1


def test_an_unrecognised_engine_failure_still_exposes_no_code_and_no_locator(env, monkeypatch):
    import app.runtime.model_execution as me

    async def failing(*args, **kwargs):
        raise me.ModelWorkerError("RuntimeError", "PR9_SOMETHING_ELSE at /root/x capex_items[3]", None, None)

    monkeypatch.setattr(me, "run_model_process", failing)
    record = env.create("solar")
    body = run_json(env, record).json()
    assert body["outcome"] == "FAILED" and "reason_code" not in body and "locator" not in body
    for probe in LEAK_PROBES:
        assert probe not in json.dumps(body), probe


# ── persisted zero Senior gearing (F-03) ────────────────────────────────────────────────────────────────────────

def _persist_gearing(record, value):
    """Simulate older/imported persisted state (every Save path refuses 0 %): same helper pattern as the Storage suites."""
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state(record.user_id, record.project_id)
    snapshot = dict(ws.draft_snapshot, gearing_pct=value)
    save_workspace_state(user_id=record.user_id, project_id=record.project_id, project_code=record.project_code,
                         draft_snapshot=snapshot, saved_snapshot=snapshot, last_runtime_snapshot={},
                         last_runtime_summary={}, governance_state={})
    return snapshot


def _ledger_rows(record):
    from app.persistence import db
    with db.get_connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM model_run_intents WHERE project_id=?", (record.project_id,)).fetchone()[0]


@pytest.mark.parametrize("kind", ("solar", "wind"))
@pytest.mark.parametrize("value", ("0", "0.0"))
def test_zero_senior_gearing_is_refused_before_any_reservation_engine_call_or_write(env, monkeypatch, kind, value):
    record = env.create(kind)
    snapshot = _persist_gearing(record, value)
    import app.runtime.model_execution as me

    async def never(*args, **kwargs):
        raise AssertionError("the engine must not be called for a pre-Run refusal")

    monkeypatch.setattr(me, "run_model_process", never)
    response = run_json(env, record)
    body = response.json()
    assert response.status_code == 409 and body["outcome"] == "REFUSED" and body["ok"] is False
    assert body["error_code"] == body["reason_code"] == "ZERO_SENIOR_GEARING_NOT_SUPPORTED"
    assert body["locator"] == {"kind": "FIELD", "field_id": "debt.senior.gearing_pct", "label": "Senior gearing",
                               "editor": {"href": "#financing", "label": "Financing"}}
    assert "Nothing was calculated or saved" in body["message"]
    assert history(env, record) == [] and _ledger_rows(record) == 0
    from app.persistence.workspace_repository import get_workspace_state
    assert get_workspace_state(record.user_id, record.project_id).draft_snapshot == snapshot   # no silent repair


def test_positive_or_missing_gearing_is_not_judged_by_the_pre_run_check(env):
    record = env.create("solar")
    _persist_gearing(record, "75")
    assert run_json(env, record).json()["outcome"] == "COMMITTED"
    from app.v2.router import _zero_senior_pre_run_refusal
    from types import SimpleNamespace
    assert _zero_senior_pre_run_refusal(SimpleNamespace(financing=SimpleNamespace(gearing_ratio=None)), "Wind") is None
    assert _zero_senior_pre_run_refusal(SimpleNamespace(financing=SimpleNamespace(gearing_ratio=0.0)), "Storage") is None
    assert _zero_senior_pre_run_refusal(SimpleNamespace(financing=SimpleNamespace(gearing_ratio=0.0)), "Solar") is not None


def test_zero_senior_htmx_and_form_clients_get_the_same_reviewed_message(env):
    from app.workbook.financing_csrf import issue_token
    from tests.model_react_test_helpers import react_workbook_tokens
    from types import SimpleNamespace
    record = env.create("solar")
    _persist_gearing(record, "0")
    req = SimpleNamespace(cookies=env.client.cookies, state=SimpleNamespace())
    data = {"project": record.project_code, **react_workbook_tokens(env.client, record.project_code),
            "csrf_token": issue_token(req, record.project_code, purpose="workbook-run-v1")}
    htmx = env.client.post("/v2/workbook/run", data=data, headers={"HX-Request": "true"})
    assert htmx.headers.get("X-Finco-Run-Outcome") == "FAILED" and "Senior gearing of 0" in htmx.text
    form = env.client.post("/v2/workbook/run", data=data, follow_redirects=False)
    assert form.status_code == 303 and "ZERO_SENIOR_GEARING_NOT_SUPPORTED" in form.headers["location"]
    assert history(env, record) == []
