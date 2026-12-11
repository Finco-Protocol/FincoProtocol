"""Batch B / B1 — one Financing Save: the structured Equity & SHL document inside the atomic Save All.

Synthetic disposable working copies only.  Pins:
* the workspace capability publishes the server's own Save All exclusion list (the raw Equity & SHL cell is never offered);
* ``equity_shl`` rides the ONE Save All transaction through its one existing writer body: debt cells and the Equity & SHL document
  commit together or not at all (one CAS, one hash, one ledger row), never run the model, never touch Run history;
* the document token is verified before the first mutation of any section (stale token -> 409, nothing written);
* a refused document rolls the debt cells back; an unsupported vertical is refused before any transaction;
* the persisted document equals what the standalone Equity & SHL endpoint persists for the same config (writer parity);
* a non-base scenario writes its override only (the Base draft is untouched); idempotent replay by request id.
"""
from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.persistence import db
from app.persistence.scenarios_repository import list_scenarios
from app.persistence.workspace_repository import get_workspace_state
from app.workbook.financing_csrf import issue_token
from app.workbook.mutation_csrf import mutation_token
from app.workbook.registry import WORKBOOK
from app.workbook.workbook_identity import assemble_consistent_for_get
from tests.model_mutation_csrf import post_valid_mutation

OWNER = "b1-one-save-owner"
URL = "/v2/workbook/save-all"
EQ_URL = "/v2/model-react/financing/equity-shl"
SNAPSHOT_KEY = "equity_shl_config_json"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "b1.db"))
    db.init_db()
    import main_web
    from app.auth import COOKIE_NAME, create_session_token

    with TestClient(main_web.app, cookies={COOKIE_NAME: create_session_token(user_id=OWNER, username="admin")}) as c:
        yield c


def _project(kind="solar"):
    from app.services.reference_seed_service import create_reference_seeded_project
    return create_reference_seeded_project(user_id=OWNER, template_source=f"generic_{kind}_reference",
                                           requested_name=f"B1 {kind} {uuid.uuid4().hex[:6]}", capacity_mw=20.0)


def _cfg(mode="SHARE_CAPITAL_THEN_SHL", sc=1200.0, sp=300.0, coupon=7.25):
    return {
        "schema_version": "EQUITY_SHL_CONFIG_V1", "amount_unit": "kEUR", "rate_unit": "human_percent_v1",
        "sponsor_funding_mode": mode, "share_capital_keur": sc, "share_premium_keur": sp, "other_equity_before_shl_keur": 0.0,
        "sponsor_funding_timing_policy": "PRO_RATA_CONSTRUCTION",
        "shl": None if mode == "EQUITY_ONLY" else {
            "annual_coupon_pct": coupon, "day_count_convention": "PERIOD_AXIS_ACTUAL_YEAR", "construction_pik_enabled": True,
            "construction_interest_method": "SIMPLE", "repayment_method": "CASH_SWEEP", "priority": "SUBORDINATED_AFTER_SENIOR",
            "timing_basis": "COD_RELATIVE", "principal_eligibility_start_period": None, "maturity_period_index": None,
        },
    }


def _eq_read(client, rec):
    r = client.get(EQ_URL, params={"project": rec.project_code})
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _state(rec):
    ws = get_workspace_state(OWNER, rec.project_id)
    ident = assemble_consistent_for_get(OWNER, rec.project_id, WORKBOOK.version)
    return dict(ws.draft_snapshot), ident.composite_hash, ws.active_scenario_id, ws.last_runtime_snapshot_id


def _ledger_rows(rec):
    conn = db.get_connection()
    try:
        return conn.execute("SELECT COUNT(*) FROM save_all_requests WHERE project_id=?", (rec.project_id,)).fetchone()[0]
    finally:
        conn.close()


def _body(client, rec, *, cells=(), equity=None, request_id=None, documents=()):
    _draft, hash_, scenario, _ = _state(rec)
    cookies = {k: v for k, v in client.cookies.items()}
    body = {
        "project": rec.project_code, "workbook_version": WORKBOOK.version, "content_hash": hash_, "scenario_id": scenario,
        "csrf_token": issue_token(SimpleNamespace(cookies=cookies, state=SimpleNamespace()), rec.project_code, purpose="model-save-all-v1"),
        "request_id": request_id or f"b1-{uuid.uuid4().hex[:16]}", "cells": [{"field_id": f, "value": v} for f, v in cells],
        "contracts_json": None, "cost_lines": [],
    }
    if equity is not None:
        body["equity_shl"] = equity
    if documents:
        body["document_cells"] = [{"field_id": d[0], "value": d[1], "base": d[2] if len(d) > 2 else _stored(client, rec, d[0])}
                                  for d in documents]
    return body


def _stored(client, rec, field_id):
    """The stored text of a Financing document exactly as the fields endpoint serves it (what the editor stages against)."""
    sheet = "debt" if field_id.startswith("debt.bankability") else "project_setup"
    r = client.get(f"/v2/model-react/fields/{sheet}", params={"project": rec.project_code})
    assert r.status_code == 200, r.text[:300]
    value = next(f for f in r.json()["fields"] if f["field_id"] == field_id).get("value")
    return "" if value is None else str(value)


def _equity(client, rec, cfg, action="save", token=None):
    read = _eq_read(client, rec)
    return {"action": action, "config_json": json.dumps(cfg) if cfg is not None else None,
            "base_token": token if token is not None else read["save"]["base_token"]}


def test_capability_publishes_the_server_exclusion_list_and_the_equity_document(client):
    from app.v2.save_all_commands import EXCLUDED_FIELDS

    rec = _project("wind")
    cap = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["save_all"]
    assert cap["available"] is True
    assert cap["excluded"] == sorted(EXCLUDED_FIELDS)
    assert "debt.equity_shl.configuration" in cap["excluded"]
    assert cap["documents"] == ["equity_shl"]
    assert cap["sections"] == ["cells", "contracts", "cost_lines"]


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_debt_cells_and_equity_document_commit_together_and_never_run(client, kind):
    rec = _project(kind)
    _d0, hash0, _s, run0 = _state(rec)
    body = _body(client, rec, cells=[("debt.senior.target_dscr", "1.35"), ("debt.senior.tenor_years", "16")],
                 equity=_equity(client, rec, _cfg()))
    r = client.post(URL, json=body)
    assert r.status_code == 200, r.text[:500]
    out = r.json()
    assert out["model_executed"] is False and out["saved"]["equity_shl"] == 1 and out["saved"]["cells"] == 2
    draft, hash1, _s, run1 = _state(rec)
    assert hash1 == out["content_hash"] != hash0
    assert run1 == run0                                             # Save != Run: no Run created, history untouched
    assert str(draft["target_dscr"]) in ("1.35",) or float(draft["target_dscr"]) == 1.35
    stored = json.loads(draft[SNAPSHOT_KEY])
    assert stored["shl"]["annual_coupon_pct"] == 7.25 and stored["share_capital_keur"] == 1200.0
    assert _ledger_rows(rec) == 1
    # Idempotent: the identical body under the same request id replays the stored outcome without writing again.
    replay = client.post(URL, json={**body, "csrf_token": body["csrf_token"]})
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert _state(rec)[1] == hash1 and _ledger_rows(rec) == 1


def test_document_parity_with_the_standalone_writer(client):
    one, two = _project("solar"), _project("solar")
    cfg = _cfg(sc=900.0, sp=100.0, coupon=5.5)
    assert client.post(URL, json=_body(client, one, equity=_equity(client, one, cfg))).status_code == 200
    read = _eq_read(client, two)
    standalone = client.post(EQ_URL, json={
        "project": two.project_code, "csrf_token": read["save"]["csrf_token"], "content_hash": read["save"]["content_hash"],
        "workbook_version": read["save"]["workbook_version"], "base_token": read["save"]["base_token"],
        "scenario_id": (read["equity_shl"].get("scope") or {}).get("scenario_id"), "action": "save", "config": cfg})
    assert standalone.status_code == 200, standalone.text[:300]
    assert _state(one)[0][SNAPSHOT_KEY] == _state(two)[0][SNAPSHOT_KEY]


def test_stale_document_token_refuses_everything_before_any_write(client):
    rec = _project("solar")
    d0, hash0, _s, _r = _state(rec)
    body = _body(client, rec, cells=[("debt.senior.target_dscr", "1.40")], equity=_equity(client, rec, _cfg(), token="stale-token"))
    r = client.post(URL, json=body)
    assert r.status_code == 409, r.text[:300]
    assert r.json()["section"] == "equity_shl" and r.json()["reload"] is True
    d1, hash1, _s, _r = _state(rec)
    assert hash1 == hash0 and d1.get("target_dscr") == d0.get("target_dscr") and d1.get(SNAPSHOT_KEY) == d0.get(SNAPSHOT_KEY)
    assert _ledger_rows(rec) == 0


def test_refused_document_rolls_back_the_debt_cells(client):
    rec = _project("wind")
    d0, hash0, _s, _r = _state(rec)
    bad = _cfg()
    bad["shl"]["annual_coupon_pct"] = -3                            # the writer's own validator refuses it
    r = client.post(URL, json=_body(client, rec, cells=[("debt.senior.tenor_years", "17")], equity=_equity(client, rec, bad)))
    assert r.status_code == 422, r.text[:300]
    assert r.json().get("section") == "equity_shl"
    d1, hash1, _s, _r = _state(rec)
    assert hash1 == hash0 and d1.get("tenor_years") == d0.get("tenor_years") and _ledger_rows(rec) == 0


def test_shape_guards_and_the_raw_cell_stays_excluded(client):
    rec = _project("solar")
    raw = client.post(URL, json=_body(client, rec, cells=[("debt.equity_shl.configuration", "{}")]))
    assert raw.status_code == 422 and raw.json()["code"] == "SAVE_ALL_SECTION_NOT_SUPPORTED"
    no_cfg = client.post(URL, json=_body(client, rec, equity=_equity(client, rec, None)))
    assert no_cfg.status_code == 422 and no_cfg.json()["code"] == "EQUITY_SHL_CONFIG_REQUIRED"
    dup = _equity(client, rec, None)
    dup["config_json"] = '{"a":1,"a":2}'
    dup_r = client.post(URL, json=_body(client, rec, equity=dup))
    assert dup_r.status_code == 422 and dup_r.json()["code"] == "EQUITY_SHL_INVALID_JSON"
    assert _ledger_rows(rec) == 0


def test_unsupported_vertical_is_refused_before_any_transaction(client):
    from app.services.reference_seed_service import create_reference_seeded_project
    rec = create_reference_seeded_project(user_id=OWNER, template_source="generic_data_center_reference", requested_name="B1 dc", capacity_mw=20.0)
    d0, hash0, _s, _r = _state(rec)
    r = client.post(URL, json=_body(client, rec, equity={"action": "save", "config_json": json.dumps(_cfg()), "base_token": "x"}))
    assert r.status_code == 422 and r.json()["code"] == "UNSUPPORTED_VERTICAL"
    assert _state(rec)[1] == hash0


def test_non_base_scenario_writes_its_override_only(client):
    rec = _project("solar")
    assert client.post(URL, json=_body(client, rec, equity=_equity(client, rec, _cfg(sc=600.0)))).status_code == 200
    base_doc = _state(rec)[0][SNAPSHOT_KEY]
    assert post_valid_mutation(client, "/v2/workbook/scenarios/create",
                               data={"project": rec.project_code, "scenario_name": "B1 equity only"}).status_code == 200
    alt = next(s for s in list_scenarios(OWNER, rec.project_id) if not s.is_base_case)
    req = SimpleNamespace(cookies={k: v for k, v in client.cookies.items()}, state=SimpleNamespace())
    sel = client.post("/v2/workbook/scenarios/select", follow_redirects=False, data={
        "project": rec.project_code, "scenario_id": alt.scenario_id, "csrf_token": mutation_token(req, rec.project_code, "scenario-select")})
    assert sel.status_code in (200, 303)
    r = client.post(URL, json=_body(client, rec, equity=_equity(client, rec, _cfg(mode="EQUITY_ONLY", sc=1500.0))))
    assert r.status_code == 200, r.text[:300]
    assert _state(rec)[0][SNAPSHOT_KEY] == base_doc                 # Base draft untouched
    projection = _eq_read(client, rec)["equity_shl"]
    assert projection["scope"]["overridden_in_scenario"] is True
    # Inherit through the same section restores the Base document for the scenario.
    inh = client.post(URL, json=_body(client, rec, equity=_equity(client, rec, None, action="inherit")))
    assert inh.status_code == 200, inh.text[:300]
    assert _eq_read(client, rec)["equity_shl"]["authority_state"] == "INHERITED_FROM_BASE"


BANK = "debt.bankability.configuration"
VALUATION = "debt.valuation.configuration"


def _policy_doc(project_rate):
    """Synthetic FIN_V2_3 valuation / coverage / SHL timing policy (same shape as the FINCO51B browser fixture)."""
    return json.dumps({
        "schema_version": "FIN_V2_3_POLICY_V1", "rate_unit": "human_percent_v1", "shl_timing_basis": "ABSOLUTE_INDEX",
        "project": {"authority_label": "FINANCIAL_OWNER:B1 synthetic", "discount_convention": "PERIODIC_COMPOUNDING",
                    "periodic_rate_conversion": "AS_QUOTED_PER_MODEL_PERIOD", "periods_per_year": 2,
                    "first_cashflow_timing": "END_OF_FIRST_PERIOD", "discount_rate_pct": project_rate,
                    "valuation_date_policy": "EXPLICIT_DATE", "explicit_valuation_date": "2030-01-15"},
        "coverage": {"authority_label": "FINANCIAL_OWNER:B1 synthetic", "discount_convention": "PERIODIC_COMPOUNDING",
                     "periodic_rate_conversion": "AS_QUOTED_PER_MODEL_PERIOD", "periods_per_year": 2,
                     "first_cashflow_timing": "END_OF_FIRST_PERIOD", "discount_rate_pct": 5.5, "cfads_case": "BANK",
                     "calculation_date_policy": "FIRST_SENIOR_PERIOD_OPENING", "llcr_cashflow_basis": "SENIOR_ELIGIBLE_CFADS",
                     "plcr_cashflow_basis": "RAW_SELECTED_CFADS", "denominator_basis": "SENIOR_OPENING_BALANCE",
                     "rolling_loan_life": "CONTRACTUAL_MATURITY"},
        "sponsor": {"authority_label": "FINANCIAL_OWNER:B1 synthetic", "discount_convention": "ACT_365_FIXED",
                    "discount_rate_pct": 11.25, "valuation_date_policy": "EXPLICIT_DATE", "explicit_valuation_date": "2029-06-30"},
    }, sort_keys=True)


def _bank_doc(target=1.3, commitment="0.4"):
    return json.dumps({"version": 1, "sizing_mode": "flat_dscr_sculpted", "targets": [], "target_scalar": target,
                       "fees": {"commitment_pct": float(commitment), "structuring_pct": 0.5, "arrangement_pct": 0.25}})


def test_bankability_document_and_equity_document_save_in_one_transaction(client):
    rec = _project("wind")
    r = client.post(URL, json=_body(client, rec, documents=[(BANK, _bank_doc())], equity=_equity(client, rec, _cfg(mode="EQUITY_ONLY"))))
    assert r.status_code == 200, r.text[:500]
    studio = client.get("/v2/model-react/financing/studio", params={"project": rec.project_code}).json()
    assert studio["bankability"]["config"]["target_scalar"] == 1.3
    assert studio["bankability"]["config"]["fees"]["commitment_pct"] == 0.4
    assert json.loads(_state(rec)[0][SNAPSHOT_KEY])["sponsor_funding_mode"] == "EQUITY_ONLY"


def test_a_refused_bankability_document_rolls_back_the_equity_document(client):
    rec = _project("solar")
    d0, hash0, _s, _r = _state(rec)
    bad = json.dumps({"version": 1, "sizing_mode": "flat_dscr_sculpted", "targets": [], "target_scalar": 1.3,
                      "reserve": {"mode": "not_a_policy", "months": 0, "requirement_keur": 0, "commitment_keur": 0, "fee_pct": 0}})
    r = client.post(URL, json=_body(client, rec, documents=[(BANK, bad)], equity=_equity(client, rec, _cfg(sc=4321.0))))
    assert r.status_code in (409, 422), r.text[:300]
    d1, hash1, _s, _r = _state(rec)
    assert hash1 == hash0 and d1.get(SNAPSHOT_KEY) == d0.get(SNAPSHOT_KEY) and d1.get("bankability_config_json") == d0.get("bankability_config_json")
    assert _ledger_rows(rec) == 0


def test_the_server_still_refuses_period_targets_without_sculpting_through_the_one_save(client):
    """The client stops this cross-field rule before any request; the canonical server validates it again (client checks are advisory)."""
    rec = _project("wind")
    d0, hash0, _s, _r = _state(rec)
    bad = json.dumps({"version": 1, "sizing_mode": "gearing_cap", "targets": [1.3] * 30, "target_scalar": None})
    r = client.post(URL, json=_body(client, rec, documents=[(BANK, bad)]))
    assert r.status_code in (409, 422), r.text[:300]
    assert "sculpt" in r.text.lower(), r.text[:300]
    d1, hash1, _s, _r = _state(rec)
    assert hash1 == hash0 and d1.get("bankability_config_json") == d0.get("bankability_config_json")
    assert _ledger_rows(rec) == 0


def test_document_cells_accept_only_the_two_financing_documents_and_no_duplicates(client):
    rec = _project("solar")
    other = client.post(URL, json=_body(client, rec, documents=[("debt.senior.target_dscr", "1.3", "")]))
    assert other.status_code == 422                                  # request validation: only the two document fields
    dup = client.post(URL, json=_body(client, rec, cells=[(BANK, "")], documents=[(BANK, _bank_doc())]))
    assert dup.status_code == 422 and dup.json()["code"] == "SAVE_ALL_DUPLICATE_CELL"
    assert _ledger_rows(rec) == 0


def test_a_document_saved_elsewhere_is_refused_even_with_a_fresh_composite_token(client):
    """Lost-update guard: the composite CAS token alone is not enough for a whole document. A page that re-read the workspace
    identity (fresh content_hash) but still holds the OLD stored text of the policy / bankability document is refused before
    any write, so a policy saved elsewhere is never overwritten silently."""
    rec = _project("wind")
    for field_id, first, second in (
        (VALUATION, _policy_doc(6.5), _policy_doc(9.9)),
        (BANK, _bank_doc(1.3), _bank_doc(1.45)),
    ):
        old_base = _stored(client, rec, field_id)
        ok = client.post(URL, json=_body(client, rec, documents=[(field_id, first, old_base)]))
        assert ok.status_code == 200, ok.text[:300]
        d0, hash0, _s, _r = _state(rec)
        n0 = _ledger_rows(rec)
        stale = client.post(URL, json=_body(client, rec, cells=[("debt.senior.gearing_pct", "61")],
                                            documents=[(field_id, second, old_base)]))      # fresh content_hash, stale document base
        assert stale.status_code == 409, stale.text[:300]
        body = stale.json()
        assert body["code"] == "DOCUMENT_BASE_STALE" and body["reload"] is True and body["field_id"] == field_id
        assert "authority_label" not in stale.text and "sizing_mode" not in stale.text          # no other writer's document in the answer
        d1, hash1, _s, _r = _state(rec)
        assert hash1 == hash0 and d1 == d0 and _ledger_rows(rec) == n0                           # nothing written, not even the cell
        assert json.loads(_stored(client, rec, field_id)) == json.loads(first)
        fresh = client.post(URL, json=_body(client, rec, documents=[(field_id, second)]))       # re-read base -> accepted
        assert fresh.status_code == 200, fresh.text[:300]
        assert json.loads(_stored(client, rec, field_id)) == json.loads(second)


def test_a_document_without_its_base_is_refused(client):
    rec = _project("solar")
    body = _body(client, rec, documents=[(BANK, _bank_doc())])
    del body["document_cells"][0]["base"]
    assert client.post(URL, json=body).status_code == 422                                      # request validation: base is required
    assert _ledger_rows(rec) == 0


def test_document_bases_are_strict_when_supplied_and_plain_cells_keep_the_existing_contract(client):
    """Existing supported internal callers (a Financing document sent as a plain cell, guarded by the composite CAS as before B1) keep
    working; a supplied base must be unique and must name a document of the same Save; nothing is written when refused."""
    from app.v2.save_all_commands import SaveAllInput, SaveAllInvalid, save_all
    rec = _project("solar")
    d0, hash0, scenario, _r = _state(rec)
    def data(cells, bases):
        return SaveAllInput(request_id=f"b1-{uuid.uuid4().hex[:16]}", workbook_version=WORKBOOK.version, content_hash=hash0,
                            scenario_id=scenario, cells=cells, document_bases=bases)
    for cells, bases in ((((BANK, _bank_doc()),), ((BANK, ""), (BANK, ""))),             # duplicate base
                         (((BANK, _bank_doc()),), ((VALUATION, ""),)),                     # base for a document not in the Save
                         ((("debt.senior.target_dscr", "1.3"),), ((BANK, ""),))):          # base without any document
        with pytest.raises(SaveAllInvalid) as refused:
            save_all(project_record=rec, user_id=OWNER, data=data(cells, bases))
        assert refused.value.code == "SAVE_ALL_DOCUMENT_BASE_INVALID"
        assert _state(rec)[:2] == (d0, hash0) and _ledger_rows(rec) == 0
    save_all(project_record=rec, user_id=OWNER, data=data(((BANK, _bank_doc(target=1.25)),), ()))  # pre-B1 internal caller contract
    assert json.loads(_stored(client, rec, BANK))["target_scalar"] == 1.25 and _ledger_rows(rec) == 1


def test_document_base_is_part_of_the_idempotency_fingerprint(client):
    from app.v2.save_all_commands import SaveAllInput
    a = SaveAllInput(request_id="b1-fp-000001", workbook_version="v", content_hash="h", scenario_id=None,
                     cells=((BANK, "x"),), document_bases=((BANK, "old"),))
    b = SaveAllInput(request_id="b1-fp-000001", workbook_version="v", content_hash="h", scenario_id=None,
                     cells=((BANK, "x"),), document_bases=((BANK, "older"),))
    plain = SaveAllInput(request_id="b1-fp-000001", workbook_version="v", content_hash="h", scenario_id=None, cells=(("f", "1"),))
    assert a.canonical_body() != b.canonical_body()
    assert "document_bases" not in plain.canonical_body()                                      # earlier bodies keep their fingerprint


def test_client_staging_rules_cannot_bypass_the_discard_confirmation_or_default_the_coupon():
    """B1 client rules on the real sources (node): the global Save cannot bypass the #518 acknowledgement or send a blank required
    coupon, document cells carry their base, and a moved policy is a conflict (frontend/src/app/__tests__/b1OneSave.test.mjs)."""
    root = Path(__file__).resolve().parent.parent
    proc = subprocess.run(["node", "--test", str(root / "frontend/src/app/__tests__/b1OneSave.test.mjs")], cwd=root / "frontend",
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
