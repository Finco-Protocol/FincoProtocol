"""FINCO53D - Storage itemized CAPEX / fixed OPEX cost lines (closed-flag candidate; release switch stays literal False).

The switch is opened only inside these tests (``released`` fixture, as in FINCO53/53A/53C). Saves go through the gated cost
endpoint (operation-bound CSRF, composite CAS, conversion preview + acknowledgment); Runs go through the production route with
the real executor and the explicit cost/tax confirmation. Every economic assertion compares committed Run evidence with an
independent Decimal oracle or with a twin Run whose only difference is the one input under test. Synthetic data only.
"""
from __future__ import annotations

import copy
import json
from decimal import Decimal

import pytest

from tests.test_finco53_bess_creator_lifecycle import released, _projection, _save, USER  # noqa: F401
from tests.test_finco53a_bess_export import _project
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.bess_run_confirmation import run_storage as run, post_storage_run

COSTS_URL = "/v2/workbook/bess/costs"


# ---------------------------------------------------------------------------------------------------------------- helpers

def _prepare(env, name, *, horizon="6", construction="12", gearing="60", price_multiplier=3.0, cit="25"):  # D2-M: explicit CIT
    record = _project(env, name)
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state(USER, record.project_id)
    snap = dict(ws.draft_snapshot)
    snap.update(cod_date="2028-01-01", construction_months=construction, horizon_years=horizon, tariff_eur_mwh="0",
                ppa_term_years="0", p50_hours="0", opex_y1_keur="20", gearing_pct=gearing, interest_rate_pct="5.5",
                tenor_years="5", target_dscr="1.3")
    if cit is not None:
        snap["tax_corporate_rate_pct"] = cit
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=snap,
                         saved_snapshot=snap, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    p = _projection(env, record)
    for row in p["contract"]["configuration"]["dispatch"]:
        row["sell_price_eur_mwh"] = float(row["sell_price_eur_mwh"]) * price_multiplier
    p["contract"]["variable_om_eur_per_dc_mwh"] = 0.25
    assert _save(env, record, p["contract"], p).status_code == 303
    return record


def _all_equity(env, record):
    from tests.test_finco53c_bess_all_equity import _all_equity as switch
    switch(env, record)


def _costs(env, record):
    p = _projection(env, record)
    assert p.get("ok") is True, p
    return p, p["costs"]


def _post_costs(env, record, doc, *, acknowledge=None, projection=None, csrf=None, content_hash=None):
    p = projection or _projection(env, record)
    s = p["costs"]["save"]
    data = {"project": record.project_code, "csrf_token": csrf if csrf is not None else s["csrf_token"],
            "content_hash": content_hash or s["content_hash"], "workbook_version": s["workbook_version"],
            "document": json.dumps(doc)}
    if acknowledge is not None:
        data["acknowledge"] = acknowledge
    return env.client.post(COSTS_URL, data=data, headers={"Accept": "application/json"}, follow_redirects=False)


def _save_costs(env, record, doc):
    """Save through the gated endpoint; a mode conversion is acknowledged exactly as previewed (the UI's two steps)."""
    first = _post_costs(env, record, doc)
    if first.status_code == 409 and first.json().get("error") == "BESS_COST_CONVERSION_ACK_REQUIRED":
        first = _post_costs(env, record, doc, acknowledge=first.json()["acknowledge"])
    assert first.status_code == 200 and first.json()["saved"] is True, first.text[:800]
    return first.json()


def _doc(capex=None, opex=None, mode="ITEMIZED"):
    """Itemized document: every row explicitly 0 unless given ({id: (amount, class, life, profile_pct)} / {id: (y1, index_pct)})."""
    from app.workbook.bess_costs import starting_document
    doc = starting_document()
    doc["mode"] = mode
    for row in doc["capex"]:
        amount, klass, life, profile = (capex or {}).get(row["id"], (0, None, None, None))
        row.update(amount_keur=amount, treatment="DEPRECIABLE" if amount else None, asset_class=klass,
                   book_life_years=life, payment_profile_pct=profile)
    for row in doc["fixed_opex"]:
        amount, index = (opex or {}).get(row["id"], (0, None))
        row.update(y1_amount_keur=amount, indexation_pct=index)
    return doc


def _mirror_total_only(costs):
    """An itemized document reproducing the total-only lines exactly (same amounts, classes, class-table lives, timing)."""
    from finco_core.inputs._models import ASSET_CLASS_USEFUL_LIFE, AssetClass
    lines = costs["effective"]
    assert lines and len(lines["capex"]) <= 6, lines
    ids = [rid for rid, _ in __import__("app.workbook.bess_costs", fromlist=["CAPEX_ROWS"]).CAPEX_ROWS]
    capex = {}
    for rid, line in zip(ids, lines["capex"]):
        life = line["book_life_years"] or ASSET_CLASS_USEFUL_LIFE[AssetClass(line["asset_class"])]
        capex[rid] = (line["amount_keur"], line["asset_class"], life, line["payment_weights_pct"])
    opex_ids = [rid for rid, _ in __import__("app.workbook.bess_costs", fromlist=["OPEX_ROWS"]).OPEX_ROWS]
    opex = {rid: (line["y1_amount_keur"], line["indexation_pct"]) for rid, line in zip(opex_ids, lines["fixed_opex"])}
    return _doc(capex, opex)


def _series(ws, statement, key):
    rows = ws.last_financial_statements[statement]["periods"]
    return [Decimal(str(r.get(key) or 0)) for r in rows]


def _history(record):
    from app.persistence.run_history_repository import get_run_history
    return len(get_run_history(USER, record.project_id))


def _ws(record):
    from app.persistence.workspace_repository import get_workspace_state
    return get_workspace_state(USER, record.project_id)


# Persisted statements round every period to 0.01 kEUR (presentation rounding of the committed Run), so an independent oracle is
# compared within 0.005 kEUR per period, and a horizon sum within 0.005 kEUR x the number of periods summed (per twin Run).
CENT = Decimal("0.005")


def _within(total_diff, oracle, periods, runs=1):
    return abs(total_diff - oracle) <= CENT * periods * runs


KPIS = ("project_irr", "total_capex_keur", "total_ebitda_keur", "senior_debt_keur", "total_project_uses_keur",
        "sponsor_equity_sources_keur", "total_revenue_keur")


# ------------------------------------------------------------------------------------- equivalence (same total, same timing)

@pytest.mark.parametrize("structure", ["senior", "all_equity"])
def test_itemized_mirror_of_total_only_gives_identical_results(released, structure):
    env = released
    total = _prepare(env, f"Total-only {structure}")
    itemized = _prepare(env, f"Itemized {structure}")
    if structure == "all_equity":
        _all_equity(env, total)
        _all_equity(env, itemized)
    _, costs = _costs(env, total)
    assert costs["mode"] == "TOTAL_ONLY" and costs["explicit"] is False
    _save_costs(env, itemized, _mirror_total_only(costs))
    _, itemized_costs = _costs(env, itemized)
    assert itemized_costs["mode"] == "ITEMIZED"
    assert itemized_costs["effective"]["hard_capex_total_keur"] == costs["effective"]["hard_capex_total_keur"]

    ws_t, _ = run(env, total)
    ws_i, _ = run(env, itemized)
    a, b = ws_t.last_runtime_summary, ws_i.last_runtime_summary
    for key in KPIS:
        assert a.get(key) == pytest.approx(b.get(key), abs=1e-6), key
    for statement, key in (("pnl", "depreciation_keur"), ("pnl", "cit_accrual_keur"), ("pnl", "net_income_keur"),
                           ("pnl", "operating_expenses_keur"), ("balance_sheet", "net_fixed_assets_keur"),
                           ("balance_sheet", "cash_keur"), ("pf_cash_waterfall", "opex_cash_keur"),
                           ("pf_cash_waterfall", "cash_tax_keur")):
        sa, sb = _series(ws_t, statement, key), _series(ws_i, statement, key)
        assert len(sa) == len(sb) and all(abs(x - y) <= Decimal("1e-6") for x, y in zip(sa, sb)), (statement, key)
        if key in ("depreciation_keur", "operating_expenses_keur", "net_fixed_assets_keur"):
            assert any(x != 0 for x in sa), (statement, key)            # non-vacuous comparison
    assert b["bess_cost_authority"]["mode"] == "ITEMIZED" and a["bess_cost_authority"]["mode"] == "TOTAL_ONLY"
    assert a["bess_run_confirmation"]["cost_mode"] == "TOTAL_ONLY" and b["bess_run_confirmation"]["cost_mode"] == "ITEMIZED"


# ---------------------------------------------------------------------------------- economic effects of lines, lives, timing

def _construction_uses(ws):
    bridge = ws.last_financial_statements.get("construction_bridge") or {}
    return [Decimal(str(r["hard_capex_uses_keur"] or 0)) for r in bridge.get("periods") or []]


def _n_periods(env, record):
    return len(_costs(env, record)[1]["construction_periods"])


def test_mixed_classes_lives_and_timing_flow_once_into_uses_depreciation_and_statements(released):
    env = released
    record = _prepare(env, "Mixed lines", cit="25")
    _all_equity(env, record)
    n = _n_periods(env, record)
    assert n >= 2
    first, last = [100] + [0] * (n - 1), [0] * (n - 1) + [100]
    split = [50, 50] + [0] * (n - 2)
    capex = {"battery": (8000.5, "bess_cells", 8, first), "pcs": (1500, "bess_pe", 12, last),
             "bop_grid": (900.25, "civil_grid", 30, split), "development": (300, "soft_costs", 5, first)}
    _save_costs(env, record, _doc(capex, {"fixed_om": (30, 2), "insurance": (10, 0)}))
    ws, _ = run(env, record)
    rs = ws.last_runtime_summary
    total = Decimal("8000.5") + 1500 + Decimal("900.25") + 300
    assert Decimal(str(rs["total_capex_keur"])) == total
    # Independent oracle of the construction uses per period: sum(amount x share), nothing else (all equity: no IDC/fees).
    oracle = [Decimal(0)] * n
    for amount, _k, _l, profile in capex.values():
        for i, pct in enumerate(profile):
            oracle[i] += Decimal(str(amount)) * Decimal(pct) / 100
    uses = _construction_uses(ws)
    assert len(uses) == n and all(abs(u - o) <= CENT for u, o in zip(uses, oracle)), (uses, oracle)
    assert Decimal(str(rs["total_project_uses_keur"])) == pytest.approx(total, abs=Decimal("1e-6"))   # no balancing plug
    # Run-bound record: exactly the lines, classes, lives and weights of this Run.
    record_lines = {r["name"]: r for r in rs["bess_cost_authority"]["capex"]}
    assert record_lines["Battery cells / modules / racks"]["book_life_years"] == 8
    assert record_lines["PCS / inverters / transformers"]["payment_weights_pct"] == pytest.approx([float(x) for x in last])
    assert {r["name"] for r in rs["bess_cost_authority"]["fixed_opex"]} == {"Fixed O&M", "Insurance"}   # zero rows inject nothing
    for row in ws.last_financial_statements["balance_sheet"]["periods"]:
        assert abs(float(row["balance_check_keur"] or 0)) <= 0.006
    # P&L / BS identity: accumulated depreciation equals the P&L depreciation, net fixed assets = gross - accumulated.
    dep = sum(_series(ws, "pnl", "depreciation_keur"), Decimal(0))
    last_bs = ws.last_financial_statements["balance_sheet"]["periods"][-1]
    assert _within(Decimal(str(last_bs["accumulated_book_depreciation_keur"])), dep, len(_series(ws, "pnl", "depreciation_keur")))
    assert Decimal(str(last_bs["gross_fixed_assets_keur"])) == pytest.approx(total, abs=Decimal("1e-6"))


def _equity_run(env, name, capex, opex=None, *, horizon="6", cit="25"):
    record = _prepare(env, name, horizon=horizon, cit=cit)
    _all_equity(env, record)
    n = _n_periods(env, record)
    profile = [100] + [0] * (n - 1)
    built = {k: (a, c, life, profile) for k, (a, c, life) in capex.items()}
    _save_costs(env, record, _doc(built, opex or {"fixed_om": (30, 2)}))
    ws, _ = run(env, record)
    return ws


def test_book_life_changes_depreciation_by_the_independent_straight_line_oracle(released):
    env = released
    a = Decimal("600")       # small enough that the project is taxable in every year (25 % CIT binds)
    ws10 = _equity_run(env, "Life 10", {"battery": (600, "bess_cells", 10), "civil": (200, "civil_grid", 30)})
    ws8 = _equity_run(env, "Life 8", {"battery": (600, "bess_cells", 8), "civil": (200, "civil_grid", 30)})
    d10 = sum(_series(ws10, "pnl", "depreciation_keur"), Decimal(0))
    d8 = sum(_series(ws8, "pnl", "depreciation_keur"), Decimal(0))
    horizon = Decimal(6)
    # Straight line from COD over the full 6-year horizon (life >= horizon): only the battery line differs.
    expected = a * horizon * (Decimal(1) / 8 - Decimal(1) / 10)
    periods = len(_series(ws10, "pnl", "depreciation_keur"))
    assert _within(d8 - d10, expected, periods, runs=2), (d8 - d10, expected)
    # Same total, same timing: uses, revenue and EBITDA are identical; taxable profit and tax timing move by depreciation only.
    r10, r8 = ws10.last_runtime_summary, ws8.last_runtime_summary
    for key in ("total_capex_keur", "total_project_uses_keur", "total_ebitda_keur", "total_revenue_keur"):
        assert r10[key] == pytest.approx(r8[key], abs=1e-6), key
    tax10, tax8 = sum(_series(ws10, "pnl", "cit_accrual_keur"), Decimal(0)), sum(_series(ws8, "pnl", "cit_accrual_keur"), Decimal(0))
    assert tax8 < tax10                                                   # more depreciation -> less tax (25 % CIT, profitable)
    # Tax depreciation follows the book life (generic template; disclosed): the tax effect of the extra depreciation is <= 25 %.
    assert Decimal(0) < (tax10 - tax8) <= expected * Decimal("0.25") + CENT * periods * 2


def test_payment_timing_changes_idc_and_uses_under_senior_debt(released):
    env = released
    early, late = _prepare(env, "Early payments"), _prepare(env, "Late payments")
    n = _n_periods(env, early)
    first, last = [100] + [0] * (n - 1), [0] * (n - 1) + [100]
    _save_costs(env, early, _doc({"battery": (20000, "bess_cells", 10, first)}, {"fixed_om": (20, 2)}))
    _save_costs(env, late, _doc({"battery": (20000, "bess_cells", 10, last)}, {"fixed_om": (20, 2)}))
    ws_e, _ = run(env, early)
    ws_l, _ = run(env, late)
    e, l = ws_e.last_runtime_summary, ws_l.last_runtime_summary
    assert e["total_capex_keur"] == l["total_capex_keur"] == 20000
    assert e["senior_debt_keur"] > 0 and l["senior_debt_keur"] > 0
    ue, ul = _construction_uses(ws_e), _construction_uses(ws_l)
    assert ue[0] == 20000 and ul[-1] == 20000                            # the explicit weights, not a default profile
    idc_e = ws_e.last_financial_statements["construction_bridge"]["summary"]["total_capitalized_financing_keur"]
    idc_l = ws_l.last_financial_statements["construction_bridge"]["summary"]["total_capitalized_financing_keur"]
    assert idc_e > idc_l >= 0                                            # paid earlier -> drawn earlier -> more IDC
    assert e["total_project_uses_keur"] > l["total_project_uses_keur"]   # the difference is capitalised financing, explained
    for ws in (ws_e, ws_l):
        for row in ws.last_financial_statements["balance_sheet"]["periods"]:
            assert abs(float(row["balance_check_keur"] or 0)) <= 0.006


def test_fixed_opex_lines_and_indexation_flow_once_into_ebitda(released):
    env = released
    capex = {"battery": (6000, "bess_cells", 10)}
    base = _equity_run(env, "Opex base", capex, {"fixed_om": (30, 2)})
    plus = _equity_run(env, "Opex plus", capex, {"fixed_om": (30, 2), "insurance": (10, 0)})
    indexed = _equity_run(env, "Opex indexed", capex, {"fixed_om": (30, 2), "insurance": (10, 5)})
    ob, op, oi = (_series(w, "pnl", "operating_expenses_keur") for w in (base, plus, indexed))
    added = [abs(y - x) for x, y in zip(ob, op)]
    # A flat 10 kEUR/year line adds exactly 10 kEUR per operating year over the 6-year horizon (no double count / escalation).
    periods = len(ob)
    assert _within(sum(added, Decimal(0)), Decimal(60), periods, runs=2), sum(added, Decimal(0))
    # Indexed at 5 %: independent annual oracle sum_{y=1..6} 10 x 1.05^(y-1).
    oracle = sum((Decimal(10) * Decimal("1.05") ** (y - 1) for y in range(1, 7)), Decimal(0))
    assert _within(sum((abs(y - x) for x, y in zip(ob, oi)), Decimal(0)), oracle, periods, runs=2)
    eb = Decimal(str(base.last_runtime_summary["total_ebitda_keur"]))
    ep = Decimal(str(plus.last_runtime_summary["total_ebitda_keur"]))
    assert abs((eb - ep) - Decimal(60)) <= Decimal("1e-6")              # unrounded Run totals: exact
    # Variable O&M stays in the dispatch contract and is unchanged by fixed OPEX lines.
    assert base.last_runtime_summary["bess_run_confirmation"]["variable_om_eur_per_dc_mwh"] == 0.25
    assert plus.last_runtime_summary["bess_run_confirmation"]["variable_om_eur_per_dc_mwh"] == 0.25


@pytest.mark.parametrize("horizon,construction", [("6", "12"), ("10", "18")])
def test_two_horizons_and_construction_calendars_and_axis_mismatch_refusal(released, horizon, construction):
    env = released
    record = _prepare(env, f"Calendar {horizon}/{construction}", horizon=horizon, construction=construction)
    n = _n_periods(env, record)
    profile = [round(100 / n, 6)] * (n - 1)
    profile.append(round(100 - sum(profile), 6))
    wrong = profile + [0]
    response = _post_costs(env, record, _doc({"battery": (9000, "bess_cells", 10, wrong)}, {"fixed_om": (20, 2)}))
    assert response.status_code == 409 and "BESS_COST_PAYMENT_PROFILE_AXIS_MISMATCH" in response.json()["error"]
    assert _costs(env, record)[1]["explicit"] is False                    # nothing was saved
    _save_costs(env, record, _doc({"battery": (9000, "bess_cells", 10, profile)}, {"fixed_om": (20, 2)}))
    ws, _ = run(env, record)
    assert len(_construction_uses(ws)) == n
    assert ws.last_runtime_summary["bess_cost_authority"]["construction_periods"] == n
    # The calendar changes after Save: the profile is never rescaled; the Run is a typed refusal and history is unchanged.
    before = _history(record)
    from app.persistence.workspace_repository import save_workspace_state
    w = _ws(record)
    snap = dict(w.draft_snapshot)
    snap["construction_months"] = "24" if construction == "12" else "12"
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=snap,
                         saved_snapshot=snap, last_runtime_snapshot=w.last_runtime_snapshot,
                         last_runtime_summary=w.last_runtime_summary, governance_state={})
    response = post_storage_run(env, record.project_code)
    assert "BESS_COST_PAYMENT_PROFILE_AXIS_MISMATCH" in response.text or "BESS_" in response.text, response.text[:500]
    assert _history(record) == before


# ----------------------------------------------------------------------- write safety: CSRF, CAS, scope, gate, conversion

def _stored(record):
    return (_ws(record).draft_snapshot or {}).get("bess_cost_items_json")


def _simple(n, amount=5000):
    return _doc({"battery": (amount, "bess_cells", 10, [100] + [0] * (n - 1))}, {"fixed_om": (20, 2)})


def test_conversion_needs_the_exact_acknowledged_preview_and_never_resurrects_silently(released):
    env = released
    record = _prepare(env, "Conversion")
    p, costs = _costs(env, record)
    old_total = costs["effective"]["hard_capex_total_keur"]
    doc = _simple(len(costs["construction_periods"]))
    first = _post_costs(env, record, doc)
    body = first.json()
    assert first.status_code == 409 and body["error"] == "BESS_COST_CONVERSION_ACK_REQUIRED" and _stored(record) is None
    preview = body["preview"]
    assert preview["from_mode"] == "TOTAL_ONLY" and preview["to_mode"] == "ITEMIZED"
    assert preview["old"]["hard_capex_total_keur"] == old_total and preview["new"]["hard_capex_total_keur"] == 5000
    assert preview["difference"]["hard_capex_keur"] == pytest.approx(5000 - old_total, abs=1e-9)
    assert preview["new"]["lines"]["capex"][0]["book_life_years"] == 10
    # A forged / stale acknowledgment is refused; the exact one is accepted. A replay of the same document is idempotent.
    assert _post_costs(env, record, doc, acknowledge="0" * 64).status_code == 409 and _stored(record) is None
    saved = _post_costs(env, record, doc, acknowledge=body["acknowledge"])
    assert saved.status_code == 200 and saved.json()["mode"] == "ITEMIZED"
    replay = _post_costs(env, record, doc, projection=p)                      # old CAS token: a lost-response retry
    assert replay.status_code == 200 and replay.json()["unchanged"] is True
    # Switching back is a conversion too: the inactive total-only amount is shown, and needs its own acknowledgment.
    back = copy.deepcopy(doc)
    back["mode"] = "TOTAL_ONLY"
    refusal = _post_costs(env, record, back)
    assert refusal.status_code == 409 and refusal.json()["preview"]["new"]["hard_capex_total_keur"] == old_total
    assert json.loads(_stored(record))["mode"] == "ITEMIZED"
    _post_costs(env, record, back, acknowledge=refusal.json()["acknowledge"])
    _, after = _costs(env, record)
    assert after["mode"] == "TOTAL_ONLY" and after["effective"]["hard_capex_total_keur"] == old_total
    assert after["document"]["capex"][0]["amount_keur"] == 5000          # stored, inactive, not deleted


def test_csrf_cas_scope_gate_foreign_user_and_closed_switch(released, monkeypatch):
    env = released
    record = _prepare(env, "Cost safety")
    p, costs = _costs(env, record)
    n = len(costs["construction_periods"])
    doc = _simple(n)
    # The generic page CSRF token (not bound to this operation / project) is refused.
    from app.auth import generate_csrf_token
    assert _post_costs(env, record, doc, csrf=generate_csrf_token()).status_code == 403
    # Stale composite CAS: refused, nothing written (after an acknowledged preview, so only the CAS can refuse it).
    ack = _post_costs(env, record, doc).json()["acknowledge"]
    stale = _post_costs(env, record, doc, acknowledge=ack, content_hash="0" * 64)
    assert stale.status_code == 409 and "Stale" in stale.json()["error"] and _stored(record) is None
    # Generic writers cannot write the field around the endpoint.
    from tests.test_model_financing_f2 import save as save_any
    generic = save_any(env, record, json.dumps(doc), field="project_setup.bess.cost_items")
    assert generic.status_code != 200 and "BESS_COST_ITEMS_GATED_WRITE_ONLY" in generic.text and _stored(record) is None
    # Malformed / unbounded / unknown form fields.
    s = p["costs"]["save"]
    extra = env.client.post(COSTS_URL, data={"project": record.project_code, "csrf_token": s["csrf_token"], "content_hash": s["content_hash"],
                                            "workbook_version": s["workbook_version"], "document": json.dumps(doc), "x": "1"})
    assert extra.status_code == 409 and extra.json()["error"] == "BESS_FORM_SCHEMA"
    huge = env.client.post(COSTS_URL, data={"project": record.project_code, "document": "x" * 70_000})
    assert huge.status_code == 413
    # Foreign user.
    from app.auth import COOKIE_NAME, create_session_token
    env.client.cookies.set(COOKIE_NAME, create_session_token(user_id="intruder", username="intruder"))
    foreign = _post_costs(env, record, doc, acknowledge=ack, projection=p)
    assert foreign.status_code in (403, 404) and _stored(record) is None
    env.client.cookies.set(COOKIE_NAME, create_session_token(user_id=USER, username=USER))
    # Closed switch: the endpoint and the projection answer a typed closed refusal.
    from app.workbook import bess_config
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)
    closed = _post_costs(env, record, doc, acknowledge=ack, projection=p)
    assert closed.status_code == 404 and closed.json() == {"error": "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED"}
    assert _stored(record) is None


@pytest.mark.parametrize("mutate,code", [
    (lambda r: r.update(asset_class=None), "BESS_COST_ASSET_CLASS_REQUIRED"),
    (lambda r: r.update(book_life_years=None), "BESS_COST_LIFE_REQUIRED"),
    (lambda r: r.update(payment_profile_pct=None), "BESS_COST_PAYMENT_PROFILE_REQUIRED"),
    (lambda r: r.update(treatment=None), "BESS_COST_TREATMENT_REQUIRED"),
    (lambda r: r.update(treatment="NON_DEPRECIABLE"), "BESS_COST_NON_DEPRECIABLE_UNSUPPORTED"),
    (lambda r: r.update(asset_class="solar_panels"), "BESS_COST_ASSET_CLASS_INVALID"),
    (lambda r: r.update(asset_class="financial_costs"), "BESS_COST_ASSET_CLASS_INVALID"),
    (lambda r: r.update(book_life_years=0), "BESS_COST_LIFE_INVALID"),
    (lambda r: r.update(book_life_years=7.5), "BESS_COST_LIFE_INVALID"),
    (lambda r: r.update(amount_keur=None), "BESS_COST_AMOUNT_NOT_ENTERED"),
    (lambda r: r.update(amount_keur=-1), "BESS_COST_NUMBER"),
    (lambda r: r.update(amount_keur="5000"), "BESS_COST_NUMBER"),
    (lambda r: r.update(amount_keur=True), "BESS_COST_NUMBER"),
    (lambda r: r.update(payment_profile_pct=[60, 30]), "BESS_COST_PAYMENT_PROFILE_INVALID"),
    (lambda r: r.update(label="Unused"), "BESS_COST_LABEL_DUPLICATE"),
    (lambda r: r.update(label="Civil works"), "BESS_COST_LABEL_DUPLICATE"),
    (lambda r: r.update(extra=1), "BESS_COST_SCHEMA"),
])
def test_incomplete_or_unsupported_lines_are_refused_by_the_parser(mutate, code):
    from app.workbook.bess_costs import BessCostError, parse
    doc = _simple(2)
    mutate(doc["capex"][0])
    with pytest.raises(BessCostError, match=code):
        parse(json.dumps(doc))


def test_explicit_zero_rows_inject_nothing_and_total_only_is_the_same_object():
    from app.project_factories import create_default_bess_project
    from app.workbook.bess_costs import apply_document, parse, starting_document
    project = create_default_bess_project()
    assert apply_document(project, None) is project
    assert apply_document(project, parse(json.dumps(starting_document()))) is project      # TOTAL_ONLY: same object
    out = apply_document(project, parse(json.dumps(_simple(2, amount=123.456))))
    items = out.capex.capex_items()
    assert [(i.name, i.amount_keur, i.useful_life_override, i.spending_profile) for i in items] == [
        ("Battery cells / modules / racks", 123.456, 10, (1.0, 0.0))]
    assert [(o.name, o.y1_amount_keur, o.annual_inflation) for o in out.opex] == [("Fixed O&M", 20.0, 0.02)]
    assert out.capex.hard_capex_keur == 123.456 and out.capex.idc_keur == project.capex.idc_keur
    # Total-only confirmations keep their exact digest: no new key is added unless the document is ITEMIZED.
    from app.workbook import bess_config
    assert bess_config.run_confirmation_values(project) == bess_config.run_confirmation_values(project, cost_mode="TOTAL_ONLY")
    assert "cost_authority" not in bess_config.run_confirmation_values(project)
    assert bess_config.run_confirmation_values(project, cost_mode="ITEMIZED")["cost_authority"]


def test_container_slots_carry_no_field_specific_engine_semantics():
    """The six slots hold Storage lines only as containers; no engine/core code reads them by field name."""
    import pathlib
    import re
    from app.workbook.bess_costs import CAPEX_SLOT
    pattern = re.compile(r"capex\.(" + "|".join(CAPEX_SLOT.values()) + r")\b")
    root = pathlib.Path(__file__).resolve().parents[1]
    hits = []
    for folder in ("financial_engine", "finco_core", "app/model_v2", "app/api"):
        for path in (root / folder).rglob("*.py"):
            if path.name != "_models.py" and pattern.search(path.read_text(encoding="utf-8")):
                hits.append(str(path.relative_to(root)))
    assert hits == []


# ------------------------------------------------------------------ Run gates: single authority, confirmation, history, XLSX

def test_coexisting_cost_authority_is_a_typed_run_refusal(released):
    env = released
    record = _prepare(env, "Duplicate authority")
    n = _n_periods(env, record)
    _save_costs(env, record, _simple(n))
    from app.persistence.workspace_repository import save_workspace_state
    w = _ws(record)
    snap = dict(w.draft_snapshot)
    from app.v2.opex_assembly import SNAPSHOT_KEY_TO_OPEX_CODE
    snap[next(iter(SNAPSHOT_KEY_TO_OPEX_CODE))] = "15"        # a per-line OPEX override beside the itemized lines
    # FINCO53N: each side keeps the rate lineage exactly as stored (the draft holds it JSON-encoded by input_set,
    # the saved snapshot as a dict); a raw copy of one into the other is a lineage replacement and is refused.
    saved_snap = dict(snap)
    if "_finval_interest_rate_origin" in w.saved_snapshot:
        saved_snap["_finval_interest_rate_origin"] = w.saved_snapshot["_finval_interest_rate_origin"]
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=snap,
                         saved_snapshot=saved_snap, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    from app.workbook.bess_costs import other_cost_authorities
    assert other_cost_authorities(snap, record.project_id, None) == ["OPEX_PER_LINE_OVERRIDES"]
    response = post_storage_run(env, record.project_code)
    assert "BESS_COST_DUPLICATE_AUTHORITY" in response.text, response.text[:600]
    assert _history(record) == 0


def test_coexisting_authority_is_refused_on_every_engine_path_not_only_the_run_route(released):
    """Review M1: the single-authority rule lives in the shared adapter and the shared sub-line/contingency folds."""
    env = released
    record = _prepare(env, "Shared guard")
    n = _n_periods(env, record)
    w = _ws(record)
    from app.input_adapter import build_projectinputs_from_snapshot, SnapshotInputError
    from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
    from app.services.opex_sub_lines_integration import apply_user_sub_lines_to_opex
    from app.contingency_authority import SCENARIO_OVERRIDE_KEY
    from app.workbook.bess_costs import BessCostError
    total_only = build_projectinputs_from_snapshot(dict(w.draft_snapshot))
    contingency = {SCENARIO_OVERRIDE_KEY: {"capex": 5.0, "opex": 5.0}}
    # Total-only: the shared folds behave exactly as before (contingency applies, nothing refused).
    assert apply_user_sub_lines_replacing_base(total_only.capex, project_id=record.project_id,
                                               scenario_overrides=contingency) is not total_only.capex
    apply_user_sub_lines_to_opex(total_only.opex, project_id=record.project_id, scenario_overrides=contingency)
    _save_costs(env, record, _simple(n))
    snap = dict(_ws(record).draft_snapshot)
    itemized = build_projectinputs_from_snapshot(snap)
    # No other authority: the folds are identity (nothing stacked, nothing refused).
    assert apply_user_sub_lines_replacing_base(itemized.capex, project_id=record.project_id) is itemized.capex
    assert apply_user_sub_lines_to_opex(itemized.opex, project_id=record.project_id) is itemized.opex
    for fold, part in ((apply_user_sub_lines_replacing_base, itemized.capex), (apply_user_sub_lines_to_opex, itemized.opex)):
        with pytest.raises(BessCostError, match="BESS_COST_DUPLICATE_AUTHORITY"):
            fold(part, project_id=record.project_id, scenario_overrides=contingency)
    # Snapshot-level authority: refused by the adapter itself (compare / export / save-run callers included).
    from app.v2.opex_assembly import SNAPSHOT_KEY_TO_OPEX_CODE
    with pytest.raises(SnapshotInputError, match="BESS_COST_DUPLICATE_AUTHORITY"):
        build_projectinputs_from_snapshot(dict(snap, **{next(iter(SNAPSHOT_KEY_TO_OPEX_CODE)): "15"}))


def test_material_edit_invalidates_confirmation_and_history_and_xlsx_stay_immutable(released):
    env = released
    record = _prepare(env, "Immutable costs", gearing="60")
    n = _n_periods(env, record)
    doc = _simple(n, amount=9000)
    _save_costs(env, record, doc)
    ws1, _ = run(env, record)
    first = copy.deepcopy(ws1.last_runtime_summary["bess_cost_authority"])
    digest1 = ws1.last_runtime_summary["bess_run_confirmation"]["digest"]
    assert first["capex"][0]["book_life_years"] == 10 and first["mode"] == "ITEMIZED"
    # Edit the life only: the saved confirmation no longer matches (typed refusal, nothing committed).
    edited = copy.deepcopy(doc)
    edited["capex"][0]["book_life_years"] = 12
    _save_costs(env, record, edited)
    before = _history(record)
    refused = post_storage_run(env, record.project_code)
    assert "BESS_RUN_CONFIRMATION_STALE" in refused.text and _history(record) == before
    # The committed Last Run and its export are the Run's own record, never today's draft.
    assert _ws(record).last_runtime_summary["bess_cost_authority"] == first
    from tests.test_finco53a_bess_export import _book, _export
    book = _book(_export(env, record))
    text = " ".join(str(c) for row in book["BESS_Assumptions"].iter_rows(values_only=True) for c in row if c is not None)
    assert "Battery cells / modules / racks" in text and "ITEMIZED" in text
    ws2, _ = run(env, record)
    assert ws2.last_runtime_summary["bess_cost_authority"]["capex"][0]["book_life_years"] == 12
    assert ws2.last_runtime_summary["bess_run_confirmation"]["digest"] != digest1
    assert _history(record) == before + 1


def test_scenario_cost_override_and_non_base_editing_are_refused(released):
    env = released
    record = _prepare(env, "Scenario costs")
    n = _n_periods(env, record)
    _save_costs(env, record, _simple(n))
    from app.persistence.scenarios_repository import list_scenarios
    from tests.model_mutation_csrf import post_valid_mutation
    project = {"project": record.project_code}
    assert post_valid_mutation(env.client, "/v2/workbook/scenarios/create", data={**project, "scenario_name": "Costly"}).status_code == 200
    scenario = next(s for s in list_scenarios(USER, record.project_id) if not s.is_base_case)
    assert post_valid_mutation(env.client, "/v2/workbook/scenarios/select", data={**project, "scenario_id": scenario.scenario_id}).status_code == 200
    edit = _post_costs(env, record, _simple(n, amount=7000))
    assert edit.status_code == 409 and "BESS_COST_BASE_CASE_ONLY" in edit.json()["error"]
    from app.workbook.bess_costs import other_cost_authorities
    assert other_cost_authorities({}, None, {"total_capex_keur": "9999"}) == ["SCENARIO_OVERRIDE:total_capex_keur"]
    assert other_cost_authorities({}, None, {"tax_corporate_rate_pct": "10"}) == []
