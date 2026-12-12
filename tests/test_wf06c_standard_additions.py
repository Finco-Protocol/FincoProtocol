"""WF06C — explicit, user-confirmed addition of missing STANDARD cost lines (Solar / Wind), planner + real HTTP.

Strict synthetic cases only. Proves: the planner classifies every catalogue row (nothing guessed), the preview writes nothing, the apply
creates only the intended zero-amount lines, repeats are idempotent, existing rows/UUIDs/versions/amounts/custom lines are untouched, CSRF
/ CAS / scope / protected-reference guards hold, and the engine-facing OPEX fold is numerically identical before and after.
"""
from __future__ import annotations

import math

import pytest

from app.cost_line_ledger import ledger_rows, ledger_sha256, LEDGER_SHA256, RowKind
from app.cost_line_ledger.standard_additions import (
    ADD, BLOCKED_FIELD_BASE_RETAINED, LABEL_EXISTS_IN_GROUP, PRESENT, SUPPORTED_TECHNOLOGIES, plan_standard_additions,
)
from app.persistence import db
from tests.model_mutation_csrf import post_valid_mutation
from tests.test_model_react_wf2_projections_v1 import OWNER, cas, costlines, env, make_scenario, overrides  # noqa: F401  (shared real-app fixture)

#: Groups the Solar/Wind reference seed never materialises (no reference OPEX item exists for them).
EMPTY_SEED_OPEX_GROUPS = {"B.03", "B.04", "B.05", "B.08", "B.09", "B.10", "B.11", "B.12"}
URL = "/v2/model-react/costlines/standard-additions"


def _rows(table, project_id):
    with db.get_cursor() as cur:
        cur.execute(f"SELECT * FROM {table} WHERE project_id=? ORDER BY id", (project_id,))
        return [dict(r) for r in cur.fetchall()]


def _preview(env, record, sheet="opex", client=None):
    r = (client or env.client).get(URL, params={"project": record.project_code, "sheet": sheet})
    return r


def _apply(env, record, codes, *, sheet="opex", payload=None, client=None, **over):
    pv = _preview(env, record, sheet, client).json()
    body = {"project": record.project_code, "sheet": sheet, "codes": codes, "confirm": "1",
            "csrf_token": pv["apply"]["csrf_token"], "content_hash": pv["apply"]["content_hash"],
            "workbook_version": pv["apply"]["workbook_version"]}
    body.update(over)
    return (client or env.client).post(URL, json=body)


def _opex_fold_total(record):
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.opex_sub_lines_integration import apply_user_sub_lines_to_opex
    from app.workbook.service import WorkbookService

    ws = get_workspace_state(OWNER, record.project_id)
    pi = WorkbookService.to_projectinputs(WorkbookService.build_draft_input_set_from_workspace(ws))
    folded = apply_user_sub_lines_to_opex(pi.opex, project_id=record.project_id, scenario_overrides=None)
    return tuple((i.name, float(i.y1_amount_keur), float(i.annual_inflation)) for i in folded)


def _capex_fold_total(record):
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
    from app.workbook.service import WorkbookService

    ws = get_workspace_state(OWNER, record.project_id)
    pi = WorkbookService.to_projectinputs(WorkbookService.build_draft_input_set_from_workspace(ws))
    return float(apply_user_sub_lines_replacing_base(pi.capex, project_id=record.project_id, scenario_overrides=None).total_capex)


# ── catalogue / planner (pure) ──────────────────────────────────────────────────────────────────────────────────────


def test_ledger_pin_is_untouched_and_offered_rows_are_signed_off_stable_codes():
    assert ledger_sha256() == LEDGER_SHA256
    for tech in SUPPORTED_TECHNOLOGIES:
        for sheet in ("capex", "opex"):
            plan = plan_standard_additions(tech, sheet, [])
            ledger = {r.finco_display_code: r for r in ledger_rows(tech) if r.sheet == sheet}
            for row in plan["rows"]:
                led = ledger[row["code"]]
                assert led.row_kind == RowKind.EDITABLE_RUN_BOUND.value and led.taxonomy_signed_off
                assert row["template_line_id"] == led.template_line_id and row["amount_keur"] == 0.0
                assert ".U" not in row["code"], "the user-line namespace is never used"
            codes = [r["code"] for r in plan["rows"]]
            assert len(codes) == len(set(codes))
    # unresolved / derived / contingency groups are never offered
    all_codes = {r["code"] for t in SUPPORTED_TECHNOLOGIES for s in ("capex", "opex") for r in plan_standard_additions(t, s, [])["rows"]}
    for forbidden in ("C.04.01", "C.05.01", "C.08.01", "C.11.01", "C.13.01", "B.13.01", "C.17", "C.18"):
        assert forbidden not in all_codes


def test_planner_statuses_exact_label_and_blocked_field_rules():
    existing = [
        {"business_code": "B.03.01", "category": "B.03", "label": "Vegetation Management", "active": False},   # inactive: still PRESENT
        {"business_code": "B.03.U001", "category": "B.03", "label": "  pest  CONTROL ", "active": True},     # custom line, same label
    ]
    rows = {r["code"]: r for r in plan_standard_additions("solar", "opex", existing)["rows"]}
    assert rows["B.03.01"]["status"] == PRESENT and not rows["B.03.01"]["addable"]
    assert rows["B.03.03"]["status"] == LABEL_EXISTS_IN_GROUP and not rows["B.03.03"]["addable"]
    assert rows["B.03.02"]["status"] == ADD and rows["B.03.02"]["addable"]
    # CAPEX: a field with no ACTIVE line would have its base replaced by the first (even zero) line -> blocked, never added
    capex = {r["code"]: r for r in plan_standard_additions("wind", "capex", [])["rows"]}
    assert capex and all(r["status"] == BLOCKED_FIELD_BASE_RETAINED and not r["addable"] for r in capex.values())
    seeded = [{"business_code": "C.02.01", "category": "C.02", "label": "Engineering, Procurement and Construction", "active": True}]
    capex2 = {r["code"]: r for r in plan_standard_additions("wind", "capex", seeded)["rows"]}
    assert capex2["C.02.02"]["status"] == ADD and capex2["C.03.01"]["status"] == BLOCKED_FIELD_BASE_RETAINED


def test_cross_group_same_label_is_flagged_not_merged():
    rows = {r["code"]: r for r in plan_standard_additions("solar", "opex", [])["rows"]}
    assert rows["B.09.01"]["label"] == "Regulatory Inspections" and "B.02" in (rows["B.09.01"]["overlap_note"] or "")
    assert rows["B.05.02"]["label"] == "HSE Prevention Plan" and "B.02" in (rows["B.05.02"]["overlap_note"] or "")
    assert rows["B.09.01"]["addable"], "an overlap warning never silently drops or merges the line"


def test_unsupported_technology_yields_an_empty_unsupported_plan():
    plan = plan_standard_additions("storage", "opex", [])
    assert plan["supported"] is False and plan["rows"] == []


# ── seeded Solar / Wind projects: the real gap, read-only preview ───────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_preview_lists_exactly_the_empty_seed_groups_and_writes_nothing(env, kind):
    record = env.create(kind)
    before = {t: _rows(t, record.project_id) for t in ("opex_sub_lines", "capex_sub_lines")}
    ws_before = db.get_connection().execute("SELECT draft_content_hash, dirty FROM workspace_states WHERE project_id=?", (record.project_id,)).fetchone()
    pv = _preview(env, record).json()
    assert pv["ok"] and pv["can_apply"] and pv["refusal"] is None
    adds = [r for r in pv["plan"]["rows"] if r["status"] == ADD]
    assert {r["parent_group"] for r in adds} == EMPTY_SEED_OPEX_GROUPS and len(adds) == 18
    assert all(r["amount_keur"] == 0.0 and r["inflation_pct"] == 0.0 for r in adds)
    # every other OPEX catalogue row the seed did create is PRESENT; B.13 (contingency) is never offered
    assert {r["status"] for r in pv["plan"]["rows"]} == {ADD, PRESENT}
    cap = _preview(env, record, "capex").json()
    assert cap["plan"]["counts"][ADD] == 0 and not cap["can_apply"]
    assert before == {t: _rows(t, record.project_id) for t in before}, "preview is read-only"
    ws_after = db.get_connection().execute("SELECT draft_content_hash, dirty FROM workspace_states WHERE project_id=?", (record.project_id,)).fetchone()
    assert tuple(ws_before) == tuple(ws_after)
    assert pv["apply"]["url"] == URL and "csrf_token" in pv["apply"] and "STAGED" not in str(pv).upper().replace("STAGED SAVE", "")


# ── apply: creates only the intended zero lines, preserves everything else ─────────────────────────────────────────


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_apply_adds_only_requested_zero_lines_and_preserves_everything_else(env, kind):
    record = env.create(kind)
    # a custom user line must survive untouched and keep its code
    pre = costlines(env, record, "opex")
    add = post_valid_mutation(env.client, "/v2/opex/line/add", data={
        "project": record.project_code, "parent_group_code": "B.03", "label": "Custom site line", "amount_keur": "12.5",
        "inflation_pct": "2", "notes": "", **cas(pre)}, follow_redirects=False)
    assert add.status_code == 303
    before_rows = _rows("opex_sub_lines", record.project_id)
    capex_before = _rows("capex_sub_lines", record.project_id)
    fold_before, capex_fold_before = _opex_fold_total(record), _capex_fold_total(record)

    res = _apply(env, record, ["B.03.01", "B.08.02", "B.12.01"])
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] and body["changed"] and [c["code"] for c in body["created"]] == ["B.03.01", "B.08.02", "B.12.01"]

    after_rows = _rows("opex_sub_lines", record.project_id)
    assert after_rows[:len(before_rows)] == before_rows, "no existing row (UUID, version, label, amount, source) changes"
    new = after_rows[len(before_rows):]
    assert [r["business_code"] for r in new] == ["B.03.01", "B.08.02", "B.12.01"]
    assert all(r["amount_keur"] == 0.0 and r["inflation_pct"] == 0.0 and r["is_active"] == 1 and r["source"] == "standard_addition" for r in new)
    assert _rows("capex_sub_lines", record.project_id) == capex_before
    # engine-facing fold: the same items/amounts/inflation plus exactly the three explicit zero items
    fold_after = _opex_fold_total(record)
    from collections import Counter
    extra = Counter(fold_after) - Counter(fold_before)
    assert not (Counter(fold_before) - Counter(fold_after)), "every engine-facing item is unchanged"
    assert sorted(extra) == [("B.03.01", 0.0, 0.0), ("B.08.02", 0.0, 0.0), ("B.12.01", 0.0, 0.0)] and sum(extra.values()) == 3
    assert math.fsum(a for _, a, _ in fold_after) == math.fsum(a for _, a, _ in fold_before)
    assert _capex_fold_total(record) == capex_fold_before
    # the Add-line projection recognises them as ledger template rows (stable id), not as user or unverified lines
    proj = {l["finco_display_code"]: l for l in costlines(env, record, "opex")["projection"]["lines"]}
    assert proj["B.03.01"]["lineage"] == "template" and proj["B.03.01"]["template_line_id"].endswith(":B.03.01")
    assert proj["B.03.U001"]["lineage"] == "user"


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_repeat_is_idempotent_and_does_not_dirty_or_rotate_the_hash(env, kind):
    record = env.create(kind)
    first = _apply(env, record, ["B.04.01", "B.04.02"]).json()
    assert first["changed"] and len(first["created"]) == 2
    rows_after_first = _rows("opex_sub_lines", record.project_id)
    h = first["save"]["content_hash"]
    second = _apply(env, record, ["B.04.01", "B.04.02"]).json()      # fresh tokens, same request
    assert second["ok"] and second["changed"] is False and second["created"] == []
    assert sorted(second["already_present"]) == ["B.04.01", "B.04.02"]
    assert second["save"]["content_hash"] == h
    assert _rows("opex_sub_lines", record.project_id) == rows_after_first
    # the preview now reports them present and the count of ADD rows dropped by exactly two
    pv = _preview(env, record).json()
    assert pv["plan"]["counts"][ADD] == 16 and pv["plan"]["counts"][PRESENT] == 19 + 2


def test_lost_response_replay_with_the_old_hash_is_refused_without_a_duplicate(env):
    record = env.create("solar")
    pv = _preview(env, record).json()["apply"]
    body = {"project": record.project_code, "sheet": "opex", "codes": ["B.05.01"], "confirm": "1", **{
        "csrf_token": pv["csrf_token"], "content_hash": pv["content_hash"], "workbook_version": pv["workbook_version"]}}
    assert env.client.post(URL, json=body).status_code == 200
    n = len(_rows("opex_sub_lines", record.project_id))
    replay = env.client.post(URL, json=body)
    assert replay.status_code == 409 and replay.json()["code"] == "STALE_WORKBOOK"
    assert len(_rows("opex_sub_lines", record.project_id)) == n


def test_a_deactivated_standard_line_is_never_re_added_or_reactivated(env):
    record = env.create("solar")
    assert _apply(env, record, ["B.10.01"]).status_code == 200
    line = next(l for l in costlines(env, record, "opex")["lines"] if l["category"] == "B.10")
    pre = costlines(env, record, "opex")
    off = post_valid_mutation(env.client, "/v2/opex/line/deactivate", data={
        "project": record.project_code, "sub_line_id": line["sub_line_id"], "row_version": line["row_version"], **cas(pre)}, follow_redirects=False)
    assert off.status_code == 303
    rows = {r["code"]: r for r in _preview(env, record).json()["plan"]["rows"]}
    assert rows["B.10.01"]["status"] == PRESENT
    again = _apply(env, record, ["B.10.01"]).json()
    assert again["changed"] is False and again["created"] == []
    assert next(r for r in _rows("opex_sub_lines", record.project_id) if r["business_code"] == "B.10.01")["is_active"] == 0


# ── refusals: nothing is written ────────────────────────────────────────────────────────────────────────────────────


def test_refusals_change_nothing(env):
    record = env.create("solar")
    snapshot = _rows("opex_sub_lines", record.project_id)
    pv = _preview(env, record).json()["apply"]
    good = {"project": record.project_code, "sheet": "opex", "codes": ["B.03.01"], "confirm": "1",
            "csrf_token": pv["csrf_token"], "content_hash": pv["content_hash"], "workbook_version": pv["workbook_version"]}

    def code_of(resp):
        return resp.status_code, resp.json().get("code")

    assert code_of(env.client.post(URL, json={**good, "csrf_token": "forged"})) == (403, "CSRF_INVALID")
    assert code_of(env.client.post(URL, json={k: v for k, v in good.items() if k != "csrf_token"})) == (403, "CSRF_INVALID")
    assert code_of(env.client.post(URL, json={**good, "confirm": ""})) == (422, "CONFIRMATION_REQUIRED")
    assert code_of(env.client.post(URL, json={**good, "content_hash": "0" * 64})) == (409, "STALE_WORKBOOK")
    assert code_of(env.client.post(URL, json={**good, "workbook_version": "stale"})) == (409, "STALE_WORKBOOK")
    assert code_of(env.client.post(URL, json={**good, "codes": []})) == (422, "NO_LINES_SELECTED")
    assert code_of(env.client.post(URL, json={**good, "codes": [1, 2]})) == (422, "INVALID_CODES")
    assert _rows("opex_sub_lines", record.project_id) == snapshot
    for bad in (["B.03.U001"], ["B.13.01"], ["C.01.01"], ["B.99.01"], ["B.03.01; DROP TABLE"], ["B.03.01", "B.04.99"]):
        fresh = _preview(env, record).json()["apply"]
        resp = env.client.post(URL, json={**good, "codes": bad, "csrf_token": fresh["csrf_token"], "content_hash": fresh["content_hash"]})
        assert resp.status_code in (409, 422) and resp.json()["ok"] is False, bad
    assert _rows("opex_sub_lines", record.project_id) == snapshot
    assert env.client.post(URL, json={**good, "sheet": "bogus"}).status_code == 404
    too_many = env.client.post(URL, json={**good, "codes": [f"B.03.{i:02d}" for i in range(65)]})
    assert (too_many.status_code, too_many.json()["code"]) == (422, "TOO_MANY_LINES")
    # a token minted for ANOTHER operation (or another project) never authorises this command
    other_op = env.client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": record.project_code}).json()["line_management"]["csrf_tokens"]["add"]
    assert code_of(env.client.post(URL, json={**good, "csrf_token": other_op})) == (403, "CSRF_INVALID")
    other = env.create("wind")
    foreign = _preview(env, other).json()["apply"]["csrf_token"]
    assert code_of(env.client.post(URL, json={**good, "csrf_token": foreign})) == (403, "CSRF_INVALID")


def test_scenario_overrides_are_untouched_and_the_lines_are_base_project_rows(env):
    record = env.create("solar")
    child, _ = make_scenario(env, record)
    before = overrides(env.client, record, child["scenario_id"]).json()
    res = _apply(env, record, ["B.03.04", "B.11.01"])
    assert res.status_code == 200 and len(res.json()["created"]) == 2
    after = overrides(env.client, record, child["scenario_id"]).json()
    assert after["fields"] == before["fields"] and after["unsupported_override_keys"] == before["unsupported_override_keys"]


def test_form_encoded_post_with_repeated_codes_is_equivalent_to_json(env):
    record = env.create("wind")
    pv = _preview(env, record).json()["apply"]
    res = env.client.post(URL, data={"project": record.project_code, "sheet": "opex", "confirm": "1", "codes": ["B.09.01", "B.09.02"],
                                     "csrf_token": pv["csrf_token"], "content_hash": pv["content_hash"], "workbook_version": pv["workbook_version"]})
    assert res.status_code == 200 and [c["code"] for c in res.json()["created"]] == ["B.09.01", "B.09.02"]


def test_wrong_scope_stranger_and_unauthenticated_cannot_preview_or_apply(env):
    record = env.create("solar")
    pv = _preview(env, record).json()["apply"]
    body = {"project": record.project_code, "sheet": "opex", "codes": ["B.03.01"], "confirm": "1", **{
        k: pv[k] for k in ("csrf_token", "content_hash", "workbook_version")}}
    assert env.stranger.get(URL, params={"project": record.project_code, "sheet": "opex"}).status_code == 404
    assert env.stranger.post(URL, json=body).status_code == 404
    from fastapi.testclient import TestClient
    anon = TestClient(env.client.app)
    assert anon.get(URL, params={"project": record.project_code, "sheet": "opex"}).status_code == 401
    assert anon.post(URL, json=body).status_code == 401
    assert len(_rows("opex_sub_lines", record.project_id)) == 19


def test_protected_reference_is_read_only_for_everyone(env):
    from app.services.reference_seed_service import get_reference_by_template_source

    reference = get_reference_by_template_source("generic_solar_reference")
    if reference is None:
        from app.services.reference_seed_service import ensure_reference_models
        ensure_reference_models()
        reference = get_reference_by_template_source("generic_solar_reference")
    r = env.client.get(URL, params={"project": reference.project_code, "sheet": "opex"})
    assert r.status_code == 200 and r.json()["can_apply"] is False and "read-only" in r.json()["refusal"].lower()
    assert r.json()["apply"]["csrf_token"] == ""
    before = _rows("opex_sub_lines", reference.project_id)
    forged = env.client.post(URL, json={"project": reference.project_code, "sheet": "opex", "codes": ["B.03.01"], "confirm": "1",
                                        "csrf_token": "x", "content_hash": "x", "workbook_version": "x"})
    assert forged.status_code in (403, 409) and _rows("opex_sub_lines", reference.project_id) == before


def test_storage_and_other_verticals_are_unsupported(env):
    from app.services.reference_seed_service import create_reference_seeded_project

    dc = create_reference_seeded_project(user_id=OWNER, requested_name="DC", template_source="generic_data_center_reference", capacity_mw=16)
    r = env.client.get(URL, params={"project": dc.project_code, "sheet": "opex"})
    assert r.status_code == 200 and r.json()["can_apply"] is False and r.json()["plan"]["supported"] is False
    blocked = _apply(env, dc, ["B.03.01"]) if r.json()["apply"]["csrf_token"] else None
    assert blocked is None, "no token is issued where the action is unavailable"


def test_capex_apply_refuses_a_block_that_would_replace_a_saved_base(env):
    record = env.create("wind")
    # the seed carries every signed-off CAPEX line, so there is nothing to add; a code that is not ADD is refused as a whole
    pv = _preview(env, record, "capex").json()
    assert pv["plan"]["counts"][ADD] == 0 and all(r["status"] == PRESENT for r in pv["plan"]["rows"])
    resp = env.client.post(URL, json={"project": record.project_code, "sheet": "capex", "codes": ["C.11.01"], "confirm": "1",
                                      "csrf_token": pv["apply"]["csrf_token"], "content_hash": pv["apply"]["content_hash"],
                                      "workbook_version": pv["apply"]["workbook_version"]})
    assert resp.status_code == 422 and resp.json()["code"] == "UNKNOWN_STANDARD_LINE"


# Run identity/timestamps plus EXACTLY the three INPUT-IDENTITY leaves: adding lines legitimately rotates the composite workbook hash (the saved
# line set changed) and the digest bound to it. Every other number is compared with exact equality; any other differing leaf fails the test.
_VOLATILE = {"snapshot_id", "run_id", "timestamp", "executed_at", "computed_at"}
_IDENTITY_PATHS = frozenset({
    ("acquisition_source_candidate_v1", "binding", "composite_hash"),
    ("acquisition_source_candidate_v1", "digest"),
    ("financing_evidence", "run_binding", "composite_hash"),
})


def _economic(value, path=()):
    """Drop run identity/timestamps and the three named identity paths only."""
    if isinstance(value, dict):
        return {k: _economic(v, path + (k,)) for k, v in value.items()
                if k not in _VOLATILE and not k.endswith("_at") and (path + (k,)) not in _IDENTITY_PATHS}
    if isinstance(value, list):
        return [_economic(v, path) for v in value]
    return value


def _login(user_id):
    from app.auth import COOKIE_NAME, create_session_token
    from fastapi.testclient import TestClient
    import main_web

    client = TestClient(main_web.app, raise_server_exceptions=True)
    client.cookies.set(COOKIE_NAME, create_session_token(user_id=user_id, username="admin"))
    return client


# ── the real model: Last Run untouched by the addition, identical inputs reproduce identical results ─────────────────


@pytest.mark.parametrize("template", ["generic_solar_reference", "generic_wind_reference"])
def test_real_run_before_and_after_standard_additions_is_economically_identical(tmp_path, monkeypatch, template):
    from app.persistence.workspace_repository import get_workspace_state
    from tests.model_react_test_helpers import react_workspace_payload
    from tests.run_clone_csrf import post_valid_csrf

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "wf06c.db"))
    db.init_db()
    from app.services.reference_seed_service import create_reference_seeded_project

    uid = "wf06c-run-owner"
    record = create_reference_seeded_project(user_id=uid, template_source=template, requested_name="WF06C run", capacity_mw=40.0)
    client = _login(uid)
    try:
        def tokens():
            ws = react_workspace_payload(client, record.project_code)
            return ws["workbook"]["composite_hash"], str(ws["workbook"]["version"])

        def run():
            h, v = tokens()
            r = post_valid_csrf(client, "/v2/workbook/run", headers={"HX-Request": "true"},
                                data={"project": record.project_code, "content_hash": h, "workbook_version": v})
            assert r.status_code == 200
            ws = get_workspace_state(uid, record.project_id)
            return ws.last_runtime_snapshot_id, _economic(ws.last_runtime_summary)

        run_id_1, summary_1 = run()
        assert react_workspace_payload(client, record.project_code)["freshness"]["state"] == "CURRENT"
        pv = client.get(URL, params={"project": record.project_code, "sheet": "opex"}).json()
        codes = [r["code"] for r in pv["plan"]["rows"] if r["addable"]]
        assert len(codes) == 18
        res = client.post(URL, json={"project": record.project_code, "sheet": "opex", "codes": codes, "confirm": "1",
                                     **{k: pv["apply"][k] for k in ("csrf_token", "content_hash", "workbook_version")}})
        assert res.status_code == 200 and len(res.json()["created"]) == 18
        ws = get_workspace_state(uid, record.project_id)
        assert ws.last_runtime_snapshot_id == run_id_1, "adding lines never changes or replaces the Last Run"
        assert react_workspace_payload(client, record.project_code)["freshness"]["state"] == "STALE"
        run_id_2, summary_2 = run()
        assert run_id_2 != run_id_1
        assert summary_2 == summary_1, "zero standard lines change no engine-facing number (exact equality, no tolerance)"
    finally:
        from app.runtime import model_execution as me
        me.reset_model_executor_for_tests(None)


# ── C.01 / C.02 / C.05 scope advisory: guidance only, never an amount change ────────────────────────────────────────


def test_scope_advisory_rules_are_deterministic_and_only_guidance():
    from app.cost_line_ledger.advisories import capex_scope_advisories

    def groups(c01, c02, c05):
        return [{"code": c, "saved_total_keur": v, "counts_toward_sheet_total": True} for c, v in (("C.01", c01), ("C.02", c02), ("C.05", c05), ("C.03", 10.0))]

    assert capex_scope_advisories(groups(0.0, 0.0, 0.0)) == []
    assert capex_scope_advisories(groups(50.0, 0.0, 0.0)) == [], "equipment alone is not an overlap"
    assert capex_scope_advisories(groups(0.0, 50.0, 0.0)) == [], "an EPC contract alone is not an overlap"
    (adv,) = capex_scope_advisories(groups(40.0, 50.0, 0.0))
    assert adv["code"] == "CAPEX_SCOPE_OVERLAP_POSSIBLE" and adv["groups"] == ["C.01", "C.02"] and adv["severity"] == "info"
    assert "Production Units 40.0%" in adv["message"] and "EPC Contract 50.0%" in adv["message"]
    assert "has not changed, merged or rescaled" in adv["message"]
    assert capex_scope_advisories([]) == []


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_costlines_payload_carries_the_advisory_for_capex_only_and_amounts_are_unchanged(env, kind):
    record = env.create(kind)
    capex = costlines(env, record, "capex")
    assert [a["code"] for a in capex["advisories"]] == ["CAPEX_SCOPE_OVERLAP_POSSIBLE"]
    groups = {g["code"]: g for g in capex["projection"]["groups"]}
    total = math.fsum(g["saved_total_keur"] for g in groups.values() if g["counts_toward_sheet_total"])
    pct01 = f"{100.0 * groups['C.01']['saved_total_keur'] / total:.1f}%"
    assert f"Production Units {pct01}" in capex["advisories"][0]["message"]
    assert costlines(env, record, "opex")["advisories"] == []
    # the advisory is read-only: the saved line amounts equal the seed's, fetched twice
    assert [l["amount_keur"] for l in capex["lines"]] == [l["amount_keur"] for l in costlines(env, record, "capex")["lines"]]


def test_preview_names_a_non_zero_group_base_the_run_adds_to_the_group_lines(env):
    record = env.create("solar")
    assert _preview(env, record).json()["group_bases"] == [], "no base carries an amount in the generic seed: nothing is claimed"
    with db.get_cursor() as cur:
        cur.execute("UPDATE workspace_states SET draft_snapshot_json=json_set(draft_snapshot_json, '$.opex_security_y1_keur', '12.5') WHERE project_id=?",
                    (record.project_id,))
    pv = _preview(env, record).json()
    assert pv["group_bases"] == [{"group": "B.05", "field_id": "opex.lines.security", "value": "12.5"}]
    # the new line is still added at 0 and the base is neither touched nor shadowed: the Run sums base + lines
    before = _opex_fold_total(record)
    assert _apply(env, record, ["B.05.01"]).status_code == 200
    after = _opex_fold_total(record)
    from collections import Counter
    assert not (Counter(before) - Counter(after)) and sum(a for _, a, _ in after) == sum(a for _, a, _ in before)


def test_unreadable_group_base_is_unavailable_never_read_as_none(env, monkeypatch):
    record = env.create("solar")
    from app.cost_line_ledger import opex_bases as ob
    real = ob.opex_bases
    def garbled(*a, **kw):
        rows = real(*a, **kw)
        rows[0] = {**rows[0], "value": "not-a-number"}
        return rows
    monkeypatch.setattr(ob, "opex_bases", garbled)
    pv = _preview(env, record).json()
    assert pv["group_bases"] == [] and pv["group_bases_unavailable"] is True


def test_archived_project_is_refused_without_a_write(env):
    record = env.create("solar")
    pv = _preview(env, record).json()["apply"]
    with db.get_cursor() as cur:
        cur.connection.create_function("wf03_lifecycle_command", 0, lambda: 1)       # the repository's own lifecycle-command hook
        cur.execute("UPDATE projects SET archived=1, lifecycle_version=lifecycle_version+1 WHERE project_id=?", (record.project_id,))
    before = _rows("opex_sub_lines", record.project_id)
    r = env.client.post(URL, json={"project": record.project_code, "sheet": "opex", "codes": ["B.03.01"], "confirm": "1", **{
        k: pv[k] for k in ("csrf_token", "content_hash", "workbook_version")}})
    assert r.status_code == 409 and r.json()["code"] == "PROJECT_ARCHIVED"
    assert _rows("opex_sub_lines", record.project_id) == before


def test_capex_add_path_end_to_end_on_a_legacy_style_project_and_blocked_base_rule(env):
    """A project that lacks a signed-off CAPEX line (e.g. created before a seed version): the line is added at 0 with no change to the CAPEX fold;
    a field with no ACTIVE line is never offered (it would replace the saved base)."""
    record = env.create("wind")
    with db.get_cursor() as cur:
        cur.execute("DELETE FROM capex_sub_lines WHERE project_id=? AND business_code='C.03.02'", (record.project_id,))
        cur.execute("DELETE FROM capex_sub_lines WHERE project_id=? AND business_code='C.06.01'", (record.project_id,))
        cur.execute("UPDATE capex_sub_lines SET is_active=0 WHERE project_id=? AND parent_category_code='C.06'", (record.project_id,))
    fold_before = _capex_fold_total(record)
    rows = {r["code"]: r for r in _preview(env, record, "capex").json()["plan"]["rows"]}
    assert rows["C.03.02"]["status"] == ADD and rows["C.06.01"]["status"] == BLOCKED_FIELD_BASE_RETAINED
    refused = _apply(env, record, ["C.06.01"], sheet="capex")
    assert refused.status_code == 409 and refused.json()["code"] == "STANDARD_LINE_NOT_ADDABLE"
    res = _apply(env, record, ["C.03.02"], sheet="capex")
    assert res.status_code == 200 and [c["code"] for c in res.json()["created"]] == ["C.03.02"]
    new = next(r for r in _rows("capex_sub_lines", record.project_id) if r["business_code"] == "C.03.02")
    assert new["amount_keur"] == 0.0 and new["is_active"] == 1 and new["source"] == "standard_addition" and new["parent_category_code"] == "C.03"
    assert _capex_fold_total(record) == fold_before, "a zero line under a field that already has active lines changes no CAPEX total"
    again = _apply(env, record, ["C.03.02"], sheet="capex").json()
    assert again["changed"] is False and again["created"] == []


def test_a_standard_code_must_belong_to_its_parent_group(env):
    from app.persistence.opex_sub_lines import create_sub_line

    record = env.create("solar")
    with db.get_connection() as conn:
        cur = conn.cursor()
        with pytest.raises(ValueError):
            create_sub_line(cur, project_id=record.project_id, parent_group_code="B.03", label="x", business_code="B.04.01", source="standard_addition")
        with pytest.raises(ValueError):
            create_sub_line(cur, project_id=record.project_id, parent_group_code="B.03", label="x", business_code="B.03.01", source="user")
