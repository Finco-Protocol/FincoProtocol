"""Batch E (E1) — a SAVED monthly CAPEX profile that can no longer be bound is a typed, actionable, fail-closed refusal.

Synthetic reference-seeded Solar projects; the real canonical routes, engine and SQLite. Proven here:

* an explicit-percentage profile (14 entries) or a month-14 milestone no longer fits after the construction duration is saved as 12 months:
  the Run is refused BEFORE any reservation, engine call or write; a JSON client receives the allow-listed ``CAPEX_PROFILE_NOT_BINDABLE`` code,
  a bounded reason and the existing profile editor (before: an opaque 303 redirect to a legacy page carrying the raw, doubled exception code);
* nothing is rescaled, re-timed, defaulted or saved: history, the run ledger and the draft snapshot (profile document included) are unchanged;
* removing the profile (the editor's own Reset) lets the SAME inputs run; a shape-defined profile (front-loaded) follows the duration and still runs;
* an independent hand calculation shows the profile is applied exactly once: 8,250 kEUR of hard CAPEX at 7 % x 13 months + 9 % x 1 month is
  577.5 x 13 + 742.5, each leaf's weights sum to 1 and the month weights are not multiplied by the category's default timing again.
"""
from __future__ import annotations

import json

import pytest

from tests.model_mutation_csrf import post_valid_mutation
from tests.model_react_test_helpers import react_workbook_tokens
from tests.test_pr394_staging_corrections_v1 import env, history, run_json  # noqa: F401

LEAK_PROBES = ("Traceback", "/opt/", "/root/", "/home/", "ValueError", "CapexProfileBindingError", "weights for", "payment_weights")


def _doc(record, spec):
    from app.capex_profiles.runtime import leaves_for
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
    from app.workbook.service import WorkbookService
    ws = get_workspace_state(record.user_id, record.project_id)
    pi = WorkbookService.to_projectinputs(WorkbookService.build_draft_input_set_from_workspace(ws))
    capex = apply_user_sub_lines_replacing_base(pi.capex, project_id=record.project_id)
    leaves = [leaf for leaf in leaves_for(capex, record.project_id) if leaf.amount_keur > 0]
    return json.dumps({"version": 1, "profiles": [dict(item_key=leaf.item_key, **spec) for leaf in leaves]}), leaves


def _save(record, raw):
    from app.capex_profiles.service import save_profiles
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.registry import WORKBOOK
    from app.workbook.workbook_identity import assemble_consistent_for_get
    ws = get_workspace_state(record.user_id, record.project_id)
    identity = assemble_consistent_for_get(record.user_id, record.project_id, WORKBOOK.version).composite_hash
    save_profiles(owner=record.user_id, project_id=record.project_id, expected_hash=identity,
                  expected_scenario_id=ws.active_scenario_id or "", raw=raw)


def _set_months(env, record, months):
    tokens = react_workbook_tokens(env.client, record.project_code)
    response = post_valid_mutation(env.client, "/v2/workbook/update", headers={"HX-Request": "true"}, data={
        "project": record.project_code, "sheet_id": "project_setup", "field_id": "project_setup.technical.construction_months",
        "value": str(months), **tokens})
    assert response.status_code == 200, response.text[:200]


def _ledger(record):
    from app.persistence import db
    with db.get_connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM model_run_intents WHERE project_id=?", (record.project_id,)).fetchone()[0]


EXPLICIT = dict(shape="EXPLICIT", explicit_percent=["7"] * 13 + ["9"], milestone_month=None)
MILESTONE = dict(shape="MILESTONE", explicit_percent=[], milestone_month=14)


@pytest.mark.parametrize("spec,detail", [(EXPLICIT, "CAPEX_PROFILE_PERIOD_COUNT_MISMATCH"), (MILESTONE, "CAPEX_PROFILE_MILESTONE_MONTH_INVALID")])
def test_unbindable_saved_profile_is_a_typed_refusal_with_the_profile_editor_and_changes_nothing(env, spec, detail):
    from app.persistence.workspace_repository import get_workspace_state
    record = env.create("solar")
    raw, _ = _doc(record, spec)
    _save(record, raw)
    assert run_json(env, record).json()["outcome"] == "COMMITTED"            # 14 months: it binds and runs
    _set_months(env, record, 12)
    before_history, before_ledger = len(history(env, record)), _ledger(record)
    snapshot = get_workspace_state(record.user_id, record.project_id).draft_snapshot

    response = run_json(env, record)
    body = response.json()
    assert response.status_code == 409 and body["outcome"] == "REFUSED" and body["ok"] is False
    assert body["error_code"] == body["reason_code"] == "CAPEX_PROFILE_NOT_BINDABLE"
    assert body["message"].endswith("(Reference: CAPEX_PROFILE_NOT_BINDABLE)")
    assert "Monthly schedule" in body["message"] and "Nothing was changed, re-timed or rescaled" in body["message"]
    assert body["locator"]["kind"] == "CAPEX_PROFILE" and body["locator"]["editor"]["href"] == "#inputs/capex/monthly"
    assert body["locator"]["detail_code"] == detail and body["locator"]["label"]
    blob = json.dumps(body)
    for probe in LEAK_PROBES:
        assert probe not in blob, probe
    # nothing reserved, committed or repaired; the profile document itself is untouched
    assert len(history(env, record)) == before_history and _ledger(record) == before_ledger
    assert get_workspace_state(record.user_id, record.project_id).draft_snapshot == snapshot


def test_browser_form_and_htmx_clients_get_the_reviewed_wording_not_the_raw_exception(env):
    from urllib.parse import unquote_plus
    from app.workbook.financing_csrf import issue_token
    from types import SimpleNamespace
    import uuid
    record = env.create("solar")
    raw, _ = _doc(record, EXPLICIT)
    _save(record, raw)
    _set_months(env, record, 12)
    req = SimpleNamespace(cookies=env.client.cookies, state=SimpleNamespace())
    data = {"project": record.project_code, **react_workbook_tokens(env.client, record.project_code),
            "csrf_token": issue_token(req, record.project_code, purpose="workbook-run-v1"), "run_intent_id": str(uuid.uuid4())}
    form = env.client.post("/v2/workbook/run", data=data, follow_redirects=False)
    assert form.status_code == 303
    flash = unquote_plus(form.headers["location"])
    assert "(Reference: CAPEX_PROFILE_NOT_BINDABLE)" in flash and "weights for" not in flash
    htmx = env.client.post("/v2/workbook/run", data=data, headers={"HX-Request": "true"})
    assert "(Reference: CAPEX_PROFILE_NOT_BINDABLE)" in htmx.text and "weights for" not in htmx.text


def test_removing_the_profile_or_using_a_shape_profile_lets_the_same_inputs_run(env):
    record = env.create("solar")
    raw, _ = _doc(record, EXPLICIT)
    _save(record, raw)
    _set_months(env, record, 12)
    assert run_json(env, record).json()["outcome"] == "REFUSED"
    _save(record, json.dumps({"version": 1, "profiles": []}))               # the editor's own Remove
    assert run_json(env, record).json()["outcome"] == "COMMITTED"
    shaped = env.create("solar")
    raw, _ = _doc(shaped, dict(shape="FRONT_LOADED", explicit_percent=[], milestone_month=None))
    _save(shaped, raw)
    _set_months(env, shaped, 12)
    assert run_json(env, shaped).json()["outcome"] == "COMMITTED"           # shapes are defined over the saved duration


def test_hand_calculated_profile_is_applied_exactly_once(env):
    """Independent oracle (arithmetic done by hand, not by the code under test): 8,250 kEUR x (7 % x 13 + 9 %) month by month."""
    from app.capex_profiles.service import materialize
    from app.persistence.workspace_repository import get_workspace_state
    record = env.create("solar")
    raw, leaves = _doc(record, EXPLICIT)
    assert sum(leaf.amount_keur for leaf in leaves) == pytest.approx(8250.0)
    _save(record, raw)
    bound = materialize(dict(get_workspace_state(record.user_id, record.project_id).draft_snapshot), record.project_id, raw).bound
    from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
    from app.workbook.service import WorkbookService
    ws = get_workspace_state(record.user_id, record.project_id)
    pi = WorkbookService.to_projectinputs(WorkbookService.build_draft_input_set_from_workspace(ws))
    capex = apply_user_sub_lines_replacing_base(pi.capex, project_id=record.project_id)
    items = [item for item in bound.construction.capex_items if float(getattr(capex, item.code).amount_keur) > 0.0]
    amount = {item.code: float(getattr(capex, item.code).amount_keur) for item in items}
    assert items and all(len(item.payment_weights) == 14 for item in items)
    for item in items:                                                       # every profiled category: exactly the typed weights, once
        assert sum(item.payment_weights) == pytest.approx(1.0, abs=1e-12)
        assert list(item.payment_weights) == pytest.approx([0.07] * 13 + [0.09], abs=1e-12)
    monthly = [sum(amount[item.code] * item.payment_weights[m] for item in items) for m in range(14)]
    assert monthly[:13] == pytest.approx([577.5] * 13, abs=1e-9) and monthly[13] == pytest.approx(742.5, abs=1e-9)
    assert sum(monthly) == pytest.approx(8250.0, abs=1e-9)                   # not 16,500: the default timing is not applied on top
