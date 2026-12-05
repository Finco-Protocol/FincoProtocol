"""FINCO53C-A - Storage Run confirmation Save safety (closed release; switch opened only inside these tests).

The typed JSON Run refusal carries a structured offer (scope, composite-hash CAS, digest, values, bound token). The
confirmation endpoint accepts only that exact offer, CAS-bound to the composite hash the values were computed at:
stale/tampered/foreign/cross-scope/malformed requests are typed refusals that write nothing. Save is never a Run.
"""
import json

import pytest

from tests.test_finco53_bess_creator_lifecycle import released, USER  # noqa: F401
from tests.test_finco53c_bess_all_equity import _prepare, _history, _draft
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_model_financing_f2 import _workbook_tokens

URL = "/v2/workbook/bess/run-confirmation"


def _json_run(env, record):
    from tests.run_clone_csrf import post_valid_csrf
    return post_valid_csrf(env.client, "/v2/workbook/run", headers={"Accept": "application/json"},
                           data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code)),
                           follow_redirects=False)


def _offer(env, record):
    response = _json_run(env, record)
    assert response.status_code == 409, response.text[:500]
    body = response.json()
    assert body["outcome"] == "REFUSED" and body["error_code"].startswith("BESS_RUN_CONFIRMATION_")
    return body["bess_run_confirmation"]


def _confirm(env, record, offer, **changes):
    form = {"project": record.project_code, "scope": offer["scope"], "content_hash": offer["content_hash"],
            "csrf_token": offer["csrf_token"], "workbook_version": offer["workbook_version"], "digest": offer["digest"]}
    form.update(changes)
    form = {k: v for k, v in form.items() if v is not None}
    return env.client.post(URL, data=form, headers={"Accept": "application/json"}, follow_redirects=False)


def _saved_scopes(record):
    from app.workbook import bess_config
    return bess_config.confirmation_map(_draft(record).get(bess_config.RUN_CONFIRMATION_KEY))


def test_typed_offer_then_exact_confirmation_then_run(released):
    env = released
    record = _prepare(env, "Offer battery")
    offer = _offer(env, record)
    assert offer["scope"] == "base" and len(offer["digest"]) == 64 and offer["csrf_token"]
    assert offer["values"]["effective_cit_rate_pct"] == 25 and offer["values"]["variable_om_eur_per_dc_mwh"] == 0.25
    assert offer["values"]["hard_capex_total_keur"] == pytest.approx(5000.0) and offer["capex_lines"]
    assert _history(record) == 0 and _saved_scopes(record) == {}
    saved = _confirm(env, record, offer)
    assert saved.status_code == 200 and saved.json() == {"ok": True, "saved": True, "scope": "base", "digest": offer["digest"]}
    assert _saved_scopes(record) == {"base": offer["digest"]} and _history(record) == 0          # Save != Run
    projection = env.client.get("/v2/model-react/bess", params={"project": record.project_code}).json()
    assert projection["run_inputs"]["confirmation"] == {"scope": "base", "digest": offer["digest"], "readable": True}
    replay = _confirm(env, record, offer)                     # the offer's CAS is consumed by the first Save
    assert replay.status_code == 409 and "StaleContentError" in replay.json()["error"]
    from tests.bess_run_confirmation import run_storage
    ws, _ = run_storage(env, record)
    assert ws.last_runtime_summary["bess_run_confirmation"]["digest"] == offer["digest"]


def test_stale_tampered_and_malformed_requests_write_nothing(released):
    env = released
    record = _prepare(env, "Tamper battery")
    offer = _offer(env, record)
    before = dict(_draft(record))
    cases = {
        "tampered digest": (_confirm(env, record, offer, digest="0" * 64), 403),
        "tampered scope": (_confirm(env, record, offer, scope="sc-other"), 403),
        "tampered cas": (_confirm(env, record, offer, content_hash="x" * 64), 403),
        "plain csrf": (_confirm(env, record, offer, csrf_token=_workbook_tokens(env, record.project_code).get("csrf_token", "x")), 403),
        "missing field": (_confirm(env, record, offer, scope=None), 409),
        "bad digest shape": (_confirm(env, record, offer, digest="ABC"), 409),
        "wrong workbook version": (_confirm(env, record, offer, workbook_version="0"), 409),
    }
    for name, (response, status) in cases.items():
        assert response.status_code == status, (name, response.status_code, response.text[:300])
        assert set(response.json()) == {"error"} and offer["csrf_token"] not in response.text, name
    duplicate = env.client.post(URL, content=("project=%s&project=%s" % (record.project_code, record.project_code)).encode(),
                                headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert duplicate.status_code == 409 and duplicate.json() == {"error": "BESS_FORM_SCHEMA"}
    big = env.client.post(URL, content=b"a=" + b"x" * 5000, headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert big.status_code == 413
    as_json = env.client.post(URL, json={"project": record.project_code})
    assert as_json.status_code == 415
    assert _draft(record) == before and _history(record) == 0
    # A cost/tax change after the refusal: the old offer cannot confirm the new values (CAS), nothing is written.
    from tests.test_model_financing_f2 import save as save_any
    assert save_any(env, record, "17", field="tax.assumptions.cit_rate_pct").status_code == 200
    changed = _draft(record)
    stale = _confirm(env, record, offer)
    assert stale.status_code == 409 and "StaleContentError" in stale.json()["error"]
    assert _draft(record) == changed and _saved_scopes(record) == {}
    fresh = _offer(env, record)
    assert fresh["digest"] != offer["digest"] and fresh["values"]["effective_cit_rate_pct"] == 17


def test_foreign_user_and_closed_switch_cannot_confirm(released, monkeypatch):
    env = released
    record = _prepare(env, "Foreign battery")
    offer = _offer(env, record)
    from app.auth import COOKIE_NAME, create_session_token
    env.client.cookies.set(COOKIE_NAME, create_session_token(user_id="intruder", username="intruder"))
    foreign = _confirm(env, record, offer)
    assert foreign.status_code in (403, 404) and _saved_scopes(record) == {}
    env.client.cookies.set(COOKIE_NAME, create_session_token(user_id=USER, username=USER))
    from app.workbook import bess_config
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)
    closed = _confirm(env, record, offer)
    assert closed.status_code == 404 and closed.json() == {"error": "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED"}
    assert _saved_scopes(record) == {}


def test_scenario_scope_is_separate_and_a_scope_switch_refuses_the_offer(released):
    env = released
    record = _prepare(env, "Scenario battery")
    from app.persistence.workspace_repository import get_workspace_state
    from app.persistence.scenarios_repository import list_scenarios
    from tests.model_mutation_csrf import post_valid_mutation
    base_offer = _offer(env, record)
    assert base_offer["scope"] == "base"
    project = {"project": record.project_code}
    assert post_valid_mutation(env.client, "/v2/workbook/scenarios/create", data={**project, "scenario_name": "Upside"}).status_code == 200
    scenario = next(s for s in list_scenarios(USER, record.project_id) if not s.is_base_case)
    assert post_valid_mutation(env.client, "/v2/workbook/scenarios/select", data={**project, "scenario_id": scenario.scenario_id}).status_code == 200
    # The base offer was issued for the base scope at the old CAS: refused (scope changed / CAS), nothing written.
    refused = _confirm(env, record, base_offer)
    assert refused.status_code in (403, 409) and _saved_scopes(record) == {}
    sc_offer = _offer(env, record)
    assert sc_offer["scope"] == scenario.scenario_id
    assert _confirm(env, record, sc_offer).status_code == 200
    assert _saved_scopes(record) == {scenario.scenario_id: sc_offer["digest"]}       # the base scope stays unconfirmed
    assert get_workspace_state(USER, record.project_id).active_scenario_id == scenario.scenario_id


def test_numeric_zero_gearing_is_not_read_as_missing_and_missing_kpi_is_not_zero():
    """Red before FINCO53C-A: ``str(0 or "")`` turned a numeric 0 into "" (refused), and a missing Senior KPI read as 0."""
    from app.workbook import bess_config
    from app.workbook.update_service import FieldValidationError
    snap = {"project_type": "Storage", "bess_financing_mode": "ALL_EQUITY", "gearing_pct": 0}
    original = bess_config.ACTIVATION_ENABLED
    try:
        bess_config.ACTIVATION_ENABLED = True
        bess_config.validate_proposed_storage_financing(snap)                     # numeric 0 is an explicit zero
        with pytest.raises(FieldValidationError):
            bess_config.validate_proposed_storage_financing(dict(snap, gearing_pct=None))
        # Red before FINCO53C-A: Save All accepted a Storage 0 % gearing under the Senior structure (UI test reproduced 200).
        with pytest.raises(FieldValidationError, match="ZERO_SENIOR_GEARING_NOT_SUPPORTED"):
            bess_config.validate_proposed_storage_financing(dict(snap, bess_financing_mode="SENIOR_DEBT"))
        bess_config.validate_proposed_storage_financing(dict(snap, bess_financing_mode="", gearing_pct="60"))
        bess_config.validate_proposed_storage_financing({"project_type": "Wind", "gearing_pct": 0})     # other verticals unchanged
    finally:
        bess_config.ACTIVATION_ENABLED = original
    from types import SimpleNamespace
    from finco_core.inputs._models import DebtSizingMode
    project = SimpleNamespace(financing=SimpleNamespace(debt_sizing_mode=DebtSizingMode.NO_SENIOR_FACILITY))
    with pytest.raises(ValueError, match="NOT_ZERO:senior_debt_keur"):
        bess_config.run_financing_structure(project, {"total_senior_ds_keur": 0.0})
    with pytest.raises(ValueError, match="NOT_ZERO:total_senior_ds_keur"):
        bess_config.run_financing_structure(project, {"senior_debt_keur": 0.0, "total_senior_ds_keur": float("nan")})
    assert bess_config.run_financing_structure(project, {"senior_debt_keur": 0.0, "total_senior_ds_keur": 0})[
        "bess_financing_structure"]["mode"] == "ALL_EQUITY"


def test_cit_source_template_default_vs_entered_is_part_of_the_reviewed_offer(released):
    """D2 / D2-M (owner decision 2026-12-05): a blank CIT (template default) is refused before Run with a typed, actionable
    error and NO confirmation offer; typing the SAME number is an entered value with its own reviewed digest; 0 is valid."""
    env = released
    record = _prepare(env, "CIT source battery")
    from app.workbook import bess_config
    assert bess_config.cit_rate_source({"tax_corporate_rate_pct": 0}) == bess_config.CIT_SOURCE_ENTERED      # numeric 0
    assert bess_config.cit_rate_source({"tax_corporate_rate_pct": " "}) == bess_config.CIT_SOURCE_TEMPLATE
    assert bess_config.cit_rate_source({}, {"tax_corporate_rate_pct": "0"}) == bess_config.CIT_SOURCE_ENTERED
    from tests.test_model_financing_f2 import save as save_any
    assert save_any(env, record, "", field="tax.assumptions.cit_rate_pct").status_code == 200     # blank = template default
    assert bess_config.cit_rate_source(_draft(record)) == bess_config.CIT_SOURCE_TEMPLATE
    before = _draft(record)
    refused = _json_run(env, record)
    assert refused.status_code == 409
    body = refused.json()
    assert body["error_code"] == bess_config.CIT_NOT_ENTERED == "BESS_RUN_CIT_RATE_NOT_ENTERED"
    assert "bess_run_confirmation" not in body                       # nothing to confirm: a default can never Run
    assert "Inputs > Tax" in body["message"] and "0 % is valid" in body["message"]
    assert _history(record) == 0 and _draft(record) == before        # typed refusal, nothing written
    same_number = "25"                                               # the template default value, now typed by the user
    assert save_any(env, record, same_number, field="tax.assumptions.cit_rate_pct").status_code == 200
    entered = _offer(env, record)
    assert entered["values"]["cit_rate_source"] == "ENTERED_BY_USER" and entered["values"]["effective_cit_rate_pct"] == 25
    assert save_any(env, record, "0", field="tax.assumptions.cit_rate_pct").status_code == 200
    zero = _offer(env, record)
    assert zero["values"]["effective_cit_rate_pct"] == 0 and zero["values"]["cit_rate_source"] == "ENTERED_BY_USER"
    assert zero["digest"] != entered["digest"]


def test_a_confirmed_entered_rate_cleared_back_to_the_template_default_is_refused_even_with_a_saved_digest(released):
    """D2-M: clearing the rate after a valid confirmation is refused at Run (CIT gate first), even if a digest exists for
    the scope; re-entering it requires a fresh confirmation (different digest because the source is part of the digest)."""
    env = released
    record = _prepare(env, "CIT cleared battery")
    from app.workbook import bess_config
    from tests.test_model_financing_f2 import save as save_any
    offer = _offer(env, record)
    assert _confirm(env, record, offer).status_code == 200
    assert save_any(env, record, "", field="tax.assumptions.cit_rate_pct").status_code == 200
    # Forge the saved digest to the template-default digest so only the CIT gate can stop the Run.
    from tests.bess_run_confirmation import save_confirmation
    from app.input_adapter import build_projectinputs_from_snapshot
    values = bess_config.run_confirmation_values(build_projectinputs_from_snapshot(dict(_draft(record))),
                                                 bess_config.CIT_SOURCE_TEMPLATE)
    template_digest = bess_config.run_confirmation_digest(values)
    assert save_confirmation(env, record.project_code, template_digest) is not None
    assert _saved_scopes(record) == {"base": template_digest}
    with pytest.raises(bess_config.StorageRunConfirmationRequired) as direct:        # direct call: same gate
        bess_config.require_run_confirmation(build_projectinputs_from_snapshot(dict(_draft(record))),
                                             bess_config.confirmation_json({"base": template_digest}),
                                             cit_source=bess_config.CIT_SOURCE_TEMPLATE)
    assert direct.value.code == "BESS_RUN_CIT_RATE_NOT_ENTERED"
    before = _draft(record)
    for accept in ({"Accept": "application/json"}, {"HX-Request": "true"}):
        from tests.run_clone_csrf import post_valid_csrf
        from tests.test_model_financing_f2 import _workbook_tokens
        response = post_valid_csrf(env.client, "/v2/workbook/run", headers=accept,
                                   data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code)),
                                   follow_redirects=False)
        assert "BESS_RUN_CIT_RATE_NOT_ENTERED" in response.text
    assert _history(record) == 0 and _draft(record) == before
    assert save_any(env, record, "25", field="tax.assumptions.cit_rate_pct").status_code == 200
    stale = _json_run(env, record).json()
    assert stale["error_code"] == "BESS_RUN_CONFIRMATION_STALE"          # the template-source digest never carries over
    assert stale["bess_run_confirmation"]["digest"] != template_digest


def test_generic_writers_cannot_save_the_confirmation_around_the_offer(released):
    """Independent review finding (reproduced 200 before): the digest printed in a refusal could be saved through the
    generic field update or Save All, skipping the bound offer. Only the gated endpoint writes the field now."""
    env = released
    record = _prepare(env, "Gate battery")
    offer = _offer(env, record)
    from tests.test_model_financing_f2 import save as save_any
    raw = json.dumps({"version": 2, "scopes": {"base": offer["digest"]}})
    generic = save_any(env, record, raw, field="project_setup.bess.run_confirmation")
    assert generic.status_code != 200 and "BESS_RUN_CONFIRMATION_GATED_WRITE_ONLY" in generic.text
    from app.v2.save_all_commands import SaveAllInput, save_all
    from app.workbook.update_service import FieldValidationError
    from tests.test_model_financing_f2 import _workbook_tokens
    tokens = _workbook_tokens(env, record.project_code)
    with pytest.raises(FieldValidationError, match="GATED_WRITE_ONLY"):
        save_all(project_record=record, user_id=USER, data=SaveAllInput(
            request_id="gate-test-0001", workbook_version=tokens["workbook_version"], content_hash=tokens["content_hash"],
            scenario_id=None, cells=(("project_setup.bess.run_confirmation", raw),), contracts_json=None,
            contracts_base_token=None, profile_json=None, profile_base_token=None, opex_annual_exceptions_json=None,
            opex_annual_exceptions_base_token=None, cost_lines=()))
    assert _saved_scopes(record) == {} and _history(record) == 0
    assert _confirm(env, record, offer).status_code == 200 and _saved_scopes(record) == {"base": offer["digest"]}
