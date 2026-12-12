"""Batch E follow-up (E2b) — the OPEX B.13 contingency shown period by period from the canonical operating preview, reconciled to the Run.

The gap (red before): the nominal budget table's "Applied contingency" row is computed on the saved LINE ITEMS only, while the Run applies the
B.13 percentage to EVERY fixed OPEX item of the same period, including the six group base amounts. With a saved Security base of 20 kEUR at 5 %
the budget row showed 4.75 kEUR for Year 1 while the Run's B.13 is 5 % x 115 = 5.75 kEUR. Nothing showed the Run's B.13 at all.

The breakdown (green after) is read from the operating preview's OWN canonical period amounts (same fold, same scenario, same engine call
that already existed): the engine evaluates ``opex_year(t) = S(t) x (1 + p)``, so the B.13 part of each period is ``amount x p / (1 + p)``.
The oracles below are computed by hand from the saved inputs (never by the code under test):

* one line of 100 kEUR at 10 % inflation, all others 0, 5 %:  basis per operating year 100 / 110 / 121, B.13 5 / 5.5 / 6.05, all-in 105 / 115.5 /
  127.05; each period is that full-year rate x the period's day fraction (actual dates, never annualised);
* one line of 100 kEUR at 0 % plus a saved Security base of 20 kEUR (escalated at the accepted flat 2 %): Year-1 basis 120, B.13 6, all-in 126;
* a typed 0 % is an explicit 0; no percentage means the Run adds no B.13 and NO figure is shown (never a guessed zero);
* a scenario percentage replaces the project percentage; a stale scenario makes the whole preview unavailable;
* the sum over periods equals the committed Run's ``total_opex_keur`` at 5 %, its basis equals a committed Run at 0 %, and B.13 is their difference.
Reading never runs the model, reserves a Run, writes Run History or changes the workspace.
"""
from __future__ import annotations

import json
import math
import sqlite3

import pytest

from app.persistence import db
from tests.test_batch_e2_contingency_derived import _set_pct
from tests.test_pr394_staging_corrections_v1 import costlines, env, history, run_json, save_batch, wire_edit  # noqa: F401

TOL = 1e-9


def _projection(env, record):
    response = env.client.get("/v2/model-react/opex-projection", params={"project": record.project_code})
    assert response.status_code == 200, response.text[:300]
    return response.json()


def _preview(env, record):
    op = _projection(env, record)["operating_preview"]
    assert op["available"] is True, op.get("message")
    return op


def _only_one_line(env, record, amount="100", inflation="10"):
    """Every saved OPEX line 0 at 0 %, except the first, which carries ``amount`` at ``inflation`` %."""
    payload = costlines(env, record, "opex")
    lines = [l for l in payload["lines"] if l["active"]]
    edits = [wire_edit("opex", lines[0], amount, inflation)] + [wire_edit("opex", l, "0", "0") for l in lines[1:]]
    r = save_batch(env, record, payload, edits, sheet="opex")
    assert r.status_code in (200, 303), r.text[:200]


def _set_snapshot(record, **values):
    """A saved group base value (the draft cell the canonical writer persists), written in place for the synthetic case."""
    with sqlite3.connect(db.DB_PATH) as conn:
        raw = conn.execute("SELECT draft_snapshot_json FROM workspace_states WHERE project_id=?", (record.project_id,)).fetchone()[0]
        snap = json.loads(raw)
        snap.update(values)
        conn.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE project_id=?", (json.dumps(snap), record.project_id))


def _hand_full_year(base_y1, inflation, year):
    return base_y1 * (1.0 + inflation) ** (year - 1)


def _operating(op):
    return [p for p in op["periods"] if p["is_operation"]]


def _cod_and_horizon(record):
    """COD and horizon from the SAVED inputs (an input, not a result of the code under test)."""
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.service import WorkbookService
    info = WorkbookService.to_projectinputs(WorkbookService.build_draft_input_set_from_workspace(
        get_workspace_state(record.user_id, record.project_id))).info
    return info.cod_date, int(info.horizon_years)


def _hand_weights(period, cod, horizon_years, prev_end):
    """[(operating_year, weight)] of one operating period, by hand: the period covers ``(previous operating period end, its end]`` (the first
    one starts on COD; legacy labels repeat the previous end as the start); OD-TIME-01 splits it at every 1 January and every COD
    anniversary, weighs each piece by days / days-in-that-calendar-year and escalates on COD anniversaries."""
    import calendar
    from datetime import date, timedelta
    start = cod if prev_end is None else date.fromisoformat(prev_end) + timedelta(days=1)
    end_excl = date.fromisoformat(period["period_end"]) + timedelta(days=1)
    horizon_end = cod.replace(year=cod.year + horizon_years)
    lo, hi = max(start, cod), min(end_excl, horizon_end)
    if lo >= hi:
        return []
    cuts = {date(y, 1, 1) for y in range(lo.year + 1, hi.year + 1)} | {cod.replace(year=y) for y in range(lo.year, hi.year + 1)}
    edges = [lo] + sorted(c for c in cuts if lo < c < hi) + [hi]
    out = []
    for a, b in zip(edges, edges[1:]):
        k = a.year - cod.year - (1 if (a.month, a.day) < (cod.month, cod.day) else 0) + 1
        out.append((k, (b - a).days / (366 if calendar.isleap(a.year) else 365)))
    return out


def _assert_periods_follow_hand_rates(op, basis_for_year, pct, record):
    """Each operating period = the hand full-year rates of its operating years x the hand day weights of the period."""
    legacy = op["date_authority_version"] == "LEGACY_CALENDAR/v0"
    cod, horizon = _cod_and_horizon(record)
    prev_end = None
    for p in op["periods"]:
        if not p["is_operation"]:                       # construction rows carry no operating interval and no OPEX
            basis = 0.0
        elif legacy:
            basis = basis_for_year(p["operating_year"]) * p["day_fraction"] if p["is_operation"] else 0.0
        else:
            basis = sum(basis_for_year(k) * w for k, w in _hand_weights(p, cod, horizon, prev_end))
            prev_end = p["period_end"]
        assert math.isclose(p["opex_excl_contingency_keur"], basis, rel_tol=1e-12, abs_tol=TOL), (p, basis)
        assert math.isclose(p["contingency_b13_keur"], pct / 100.0 * basis, rel_tol=1e-12, abs_tol=TOL), p
        assert math.isclose(p["operating_expenses_keur"], (1 + pct / 100.0) * basis, rel_tol=1e-12, abs_tol=TOL), p
    assert any(p["contingency_b13_keur"] > 0 for p in op["periods"]) or pct == 0


def test_hand_oracle_100_110_121_at_5_percent_and_full_year_rates(env):
    record = env.create("solar")
    _only_one_line(env, record)
    assert _set_pct(env, record, 5, kind="opex").status_code == 200
    op = _preview(env, record)
    cont = op["contingency"]
    assert cont["status"] == "CALCULATED" and cont["pct"] == pytest.approx(5.0) and cont["source"] == "project"
    assert cont["basis_mode"] == "SAME_PERIOD_OTHER_OPEX"
    # hand full-year rates (operating years 1-3): basis 100 / 110 / 121, B.13 5 / 5.5 / 6.05, all-in 105 / 115.5 / 127.05; every period
    # below must equal those rates times its hand day weight
    hand = {1: 100.0, 2: 110.0, 3: 121.0}
    _assert_periods_follow_hand_rates(op, lambda y: hand[y] if y in hand else _hand_full_year(100.0, 0.10, y), 5.0, record)
    # calendar years are sums of periods (partial first/last years prorated by actual days), and split exactly into basis + B.13
    for c in op["calendar_years"]:
        assert math.isclose(c["contingency_b13_keur"] + c["opex_excl_contingency_keur"], c["operating_expenses_keur"], abs_tol=TOL)
        parts = [p for p in op["periods"] if p["calendar_year"] == c["calendar_year"]]
        assert math.isclose(sum(p["contingency_b13_keur"] for p in parts), c["contingency_b13_keur"], abs_tol=TOL)
    assert "partial" in cont["period_convention"] and "not annualised" in cont["period_convention"]


def test_group_base_amount_is_inside_the_run_basis_while_the_budget_row_covers_lines_only(env):
    record = env.create("solar")
    _only_one_line(env, record, inflation="0")
    assert _set_pct(env, record, 5, kind="opex").status_code == 200
    _set_snapshot(record, opex_security_y1_keur=20.0)
    payload = _projection(env, record)
    # the budget table is the line-item budget (group bases excluded by design): 5 % x 100 = 5 — NOT the Run's B.13
    assert payload["contingency"]["by_year"][0] == pytest.approx(5.0)
    op = payload["operating_preview"]
    assert op["contingency"]["status"] == "CALCULATED"
    # the Run's B.13: 5 % x (100 line + 20 Security base) = 6 in operating year 1 (hand); the appended base escalates at the accepted flat
    # 2 % (app/v2/opex_assembly.py), so year 2 is 5 % x (100 + 20.4) = 6.02
    _assert_periods_follow_hand_rates(op, lambda y: 100.0 + _hand_full_year(20.0, 0.02, y), 5.0, record)


def test_explicit_zero_percent_is_an_explicit_zero_and_no_percentage_shows_no_figure(env):
    record = env.create("solar")
    _only_one_line(env, record)
    assert _set_pct(env, record, None, kind="opex").status_code == 200
    op = _preview(env, record)
    assert op["contingency"]["status"] == "NOT_APPLIED" and op["contingency"]["pct"] is None
    assert all(p["contingency_b13_keur"] is None and p["opex_excl_contingency_keur"] is None for p in op["periods"])
    assert all(c["contingency_b13_keur"] is None for c in op["calendar_years"])
    assert any(c["operating_expenses_keur"] > 0 for c in op["calendar_years"])               # the canonical OPEX itself is still shown

    assert _set_pct(env, record, 0, kind="opex").status_code == 200
    op = _preview(env, record)
    assert op["contingency"]["status"] == "CALCULATED" and op["contingency"]["pct"] == 0.0
    for p in _operating(op):
        assert p["contingency_b13_keur"] == 0.0 and p["opex_excl_contingency_keur"] == p["operating_expenses_keur"]
    _assert_periods_follow_hand_rates(op, lambda y: _hand_full_year(100.0, 0.10, y), 0.0, record)


def test_scenario_percentage_replaces_the_project_percentage_and_a_stale_scenario_shows_nothing(env):
    record = env.create("solar")
    _only_one_line(env, record, inflation="0")
    assert _set_pct(env, record, 5, kind="opex").status_code == 200
    from app.persistence.scenarios_repository import add_scenario, get_base_case_scenario, select_scenario
    from app.persistence.workspace_repository import get_workspace_state
    base = get_base_case_scenario(record.user_id, record.project_id)
    scen = add_scenario(record.user_id, record.project_id, record.project_code, "E2b eight percent",
                        base.scenario_id if base else "", dict(get_workspace_state(record.user_id, record.project_id).draft_snapshot),
                        overrides={"_contingency_pct_overrides": {"opex": 8}})
    assert scen is not None and select_scenario(record.user_id, record.project_id, scen.scenario_id)
    op = _preview(env, record)
    assert op["contingency"]["pct"] == pytest.approx(8.0) and op["contingency"]["source"] == "scenario_override"
    _assert_periods_follow_hand_rates(op, lambda y: 100.0, 8.0, record)
    # a scenario the workspace points at that no longer exists: the preview is unavailable, never a guessed split
    with sqlite3.connect(db.DB_PATH) as conn:
        conn.execute("UPDATE workspace_states SET active_scenario_id=? WHERE project_id=?", ("missing-scenario", record.project_id))
    response = env.client.get("/v2/model-react/opex-projection", params={"project": record.project_code})
    body = response.json()
    if response.status_code == 200:
        op = body["operating_preview"]
        assert op["available"] is False and op["periods"] == [] and "contingency" not in op
    else:
        assert body["ok"] is False


def test_deactivated_line_leaves_the_basis_exactly(env):
    from app.persistence.opex_sub_lines import get_active_sub_lines_for_project
    from app.persistence.projects_repository import get_project_by_id
    from app.v2 import opex_commands
    from app.workbook.registry import WORKBOOK
    from app.workbook.workbook_identity import assemble_consistent_for_get
    record = env.create("solar")
    payload = costlines(env, record, "opex")
    lines = [l for l in payload["lines"] if l["active"]]
    edits = [wire_edit("opex", lines[0], "100", "0"), wire_edit("opex", lines[1], "40", "0")] + [wire_edit("opex", l, "0", "0") for l in lines[2:]]
    assert save_batch(env, record, payload, edits, sheet="opex").status_code in (200, 303)
    assert _set_pct(env, record, 5, kind="opex").status_code == 200
    _assert_periods_follow_hand_rates(_preview(env, record), lambda y: 140.0, 5.0, record)
    sub = next(s for s in get_active_sub_lines_for_project(record.project_id) if s.sub_line_id == lines[1]["sub_line_id"])
    identity = assemble_consistent_for_get(record.user_id, record.project_id, WORKBOOK.version).composite_hash
    opex_commands.deactivate_opex_line(project_record=get_project_by_id(record.project_id), user_id=record.user_id, sub_line_id=sub.sub_line_id,
                                       row_version=sub.updated_at, workbook_version=WORKBOOK.version, expected_content_hash=identity)
    _assert_periods_follow_hand_rates(_preview(env, record), lambda y: 100.0, 5.0, record)


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_breakdown_reconciles_to_two_committed_runs(env, kind):
    """Independent of p / (1 + p): the Run's B.13 is the difference between a committed Run at 5 % and one at 0 % of the same inputs."""
    from app.persistence.run_history_repository import get_run_history

    def committed_total():
        assert run_json(env, record).json()["outcome"] == "COMMITTED"
        return float(get_run_history(record.user_id, record.project_id)[0].runtime_summary["total_opex_keur"])

    record = env.create(kind)
    _set_snapshot(record, opex_security_y1_keur=12.5)
    assert _set_pct(env, record, 0, kind="opex").status_code == 200
    run_zero = committed_total()
    assert _set_pct(env, record, 5, kind="opex").status_code == 200
    before = _preview(env, record)
    assert before["freshness"]["matches_last_run"] is False                                   # preview != Run
    run_five = committed_total()
    op = _preview(env, record)
    assert op["freshness"]["matches_last_run"] is True
    all_in = sum(p["operating_expenses_keur"] for p in op["periods"])
    b13 = sum(p["contingency_b13_keur"] for p in op["periods"])
    basis = sum(p["opex_excl_contingency_keur"] for p in op["periods"])
    assert math.isclose(all_in, run_five, rel_tol=1e-12, abs_tol=1e-6), (all_in, run_five)
    assert math.isclose(basis, run_zero, rel_tol=1e-12, abs_tol=1e-6), (basis, run_zero)          # basis == the 0 % Run's OPEX
    assert math.isclose(b13, run_five - run_zero, rel_tol=1e-9, abs_tol=1e-6)                       # B.13 == Run(5 %) - Run(0 %)
    assert math.isclose(b13, 0.05 * run_zero, rel_tol=1e-9, abs_tol=1e-6)                          # == 5 % x the basis
    assert math.isclose(sum(c["contingency_b13_keur"] for c in op["calendar_years"]), b13, abs_tol=1e-6)


def test_reading_the_breakdown_never_runs_reserves_or_writes(env, monkeypatch):
    import financial_engine.orchestrator as orch
    from app.persistence import run_intent_repository
    from app.runtime import model_execution
    from app.services import run_intent_service
    record = env.create("solar")
    assert _set_pct(env, record, 5, kind="opex").status_code == 200

    def forbidden(*_a, **_k):
        raise AssertionError("a read-only projection must not run, reserve or admit a Run")
    for target, name in ((orch, "run_tax_cfads_model"), (run_intent_service, "reserve_and_start"),
                         (run_intent_repository, "reserve"), (model_execution, "get_model_executor")):
        monkeypatch.setattr(target, name, forbidden)
    calls = []
    real = orch.run_operating_model
    monkeypatch.setattr(orch, "run_operating_model", lambda inputs: calls.append(1) or real(inputs))

    def fingerprint():
        with sqlite3.connect(db.DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            ws = dict(conn.execute("SELECT * FROM workspace_states WHERE project_id=?", (record.project_id,)).fetchone())
            pr = dict(conn.execute("SELECT * FROM projects WHERE project_id=?", (record.project_id,)).fetchone())
            runs = conn.execute("SELECT COUNT(*) FROM model_run_history WHERE project_id=?", (record.project_id,)).fetchone()[0]
        return json.dumps([ws, pr, runs], sort_keys=True, default=str)

    before, runs_before = fingerprint(), len(history(env, record))
    op = _preview(env, record)
    assert op["contingency"]["status"] == "CALCULATED"
    assert calls == [1]                                    # the ONE existing pre-financing preview call; the split adds none
    assert fingerprint() == before and len(history(env, record)) == runs_before


def test_unauthenticated_and_foreign_project_reads_are_refused(env):
    from app.auth import COOKIE_NAME, create_session_token
    record = env.create("solar")
    env.client.cookies.set(COOKIE_NAME, create_session_token(user_id="someone-else", username="other"))
    assert env.client.get("/v2/model-react/opex-projection", params={"project": record.project_code}).status_code == 404
    env.client.cookies.clear()
    assert env.client.get("/v2/model-react/opex-projection", params={"project": record.project_code}).status_code == 401


# ── the decomposition contract itself (pure; every refusal carries no figure) ────────────────────────────────────────────────

def _item(name, y1=0.0, pct=0.0, steps=(), overrides=()):
    from finco_core.inputs import OpexItem
    return OpexItem(name=name, y1_amount_keur=y1, annual_inflation=0.0, percentage_of_opex=pct, step_changes=steps, annual_overrides=overrides)


@pytest.mark.parametrize("items,kw,status,fragment", [
    ([_item("A", 100), _item("Contingency", pct=0.05)], {"project_type": "Storage"}, "UNSUPPORTED", "Storage"),
    ([_item("A", 100), _item("Contingency", pct=0.05)], {"hierarchical": True}, "UNSUPPORTED", "hierarchical"),
    ([_item("A", 100), _item("Contingency", pct=0.05), _item("X", pct=0.02)], {}, "UNSUPPORTED", "more than one"),
    ([_item("A", 100), _item("Contingency", y1=7.0)], {}, "UNSUPPORTED", "fixed contingency"),
    ([_item("A", 100), _item("Contingency", pct=0.05)], {"authority_pct": 6.0, "authority_source": "project"}, "UNSUPPORTED", "disagree"),
    ([_item("A", 100)], {"authority_pct": 5.0, "authority_source": "project"}, "UNSUPPORTED", "disagree"),
    ([_item("A", 100)], {}, "NOT_APPLIED", "No contingency percentage"),
    ([_item("A", 100), _item("B", 20), _item("B", pct=0.05)], {}, "UNSUPPORTED", "shares its name"),
    ([_item("A", 100), _item("Contingency", pct=0.05)], {"native_bess": True}, "UNSUPPORTED", "Storage"),
    ([_item("A", 100), _item("Contingency", steps=((2, 10.0),))], {}, "UNSUPPORTED", "fixed contingency"),
    ([_item("A", 100), _item("Contingency", overrides=((3, 4.0),))], {}, "UNSUPPORTED", "fixed contingency"),
])
def test_refusals_and_not_applied_carry_no_factor(items, kw, status, fragment):
    from app.v2.react_opex_projection import b13_decomposition
    args = {"project_type": "Solar", "hierarchical": False, "authority_pct": None, "authority_source": "reference_amount", **kw}
    out = b13_decomposition(items, **args)
    assert out["status"] == status and out["factor"] is None and out["pct"] is None and fragment in out["reason"]


def test_reference_rule_item_without_typed_authority_is_calculated_from_the_model_inputs():
    from app.v2.react_opex_projection import b13_decomposition
    out = b13_decomposition([_item("A", 100), _item("Contingency", pct=0.05)], project_type="Wind", hierarchical=False,
                            authority_pct=None, authority_source="reference_amount")
    assert out["status"] == "CALCULATED" and out["source"] == "reference_rule"
    assert out["pct"] == pytest.approx(5.0) and out["factor"] == pytest.approx(0.05 / 1.05)
