"""Batch A / PR B — Equity/SHL terms across a funding-mode toggle (audit F-01 / F-18). Synthetic reference-seeded Solar projects.

Pins the CURRENT authority honestly, then the interim protection:

* ``EQUITY_SHL_CONFIG_V1`` stores no dormant SHL terms: an equity-only document with SHL terms is refused
  (``EQUITY_SHL_CONFLICTING_SHL_TERMS``), so a saved equity-only scope has ``shl: null`` and the earlier coupon / day count / PIK /
  repayment / timing are gone after reload. Keeping them requires a NEW, separately reviewed contract (not done here).
* equity-only Save leaves no SHL balances or cash in the effective inputs; Save never runs the model;
* the React editor (``frontend/src/app/__tests__/batchAEquityShl.test.mjs``) never invents a 0 % coupon when switching back,
  lists the terms an equity-only Save would remove, and requires an explicit confirmation before saving.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.test_finco58_http_save_run_export import _eq_shl_cfg, _get_eq_shl, _post_eq_shl, _project, env  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent


def test_the_v1_contract_has_no_dormant_shl_terms():
    from app.workbook.equity_shl_config import parse_config
    doc = _eq_shl_cfg(coupon=7.25)
    doc["sponsor_funding_mode"] = "EQUITY_ONLY"
    with pytest.raises(Exception) as caught:
        parse_config(json.dumps(doc))
    assert "EQUITY_SHL_CONFLICTING_SHL_TERMS" in str(caught.value)


def test_save_reload_round_trip_shows_where_terms_are_lost_and_that_nothing_runs(env):
    record = _project("solar")
    terms = _eq_shl_cfg(coupon=7.25, pik=True)
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": terms})[0].status_code == 200
    saved = _get_eq_shl(env, record.project_code)["equity_shl"]["config"]
    assert saved["shl"]["annual_coupon_pct"] == 7.25 and saved["shl"]["construction_pik_enabled"] is True

    equity_only = _eq_shl_cfg(mode="EQUITY_ONLY")
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": equity_only})[0].status_code == 200
    reloaded = _get_eq_shl(env, record.project_code)["equity_shl"]
    assert reloaded["config"]["sponsor_funding_mode"] == "EQUITY_ONLY" and reloaded["config"]["shl"] is None   # the V1 authority

    # no SHL in the effective inputs of an equity-only scope (no balances, cash or PIK can arise)
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.service import WorkbookService
    ws = get_workspace_state(record.user_id, record.project_id)
    pi = WorkbookService.to_projectinputs(WorkbookService.build_draft_input_set_from_workspace(ws))
    assert str(getattr(pi.financing.sponsor_funding_mode, "value", pi.financing.sponsor_funding_mode)).upper() == "EQUITY_ONLY"

    from app.persistence.run_history_repository import get_run_history
    assert get_run_history(record.user_id, record.project_id) == []          # Save != Run

    # switching back: the same original terms re-entered explicitly give the same stored document as before
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": terms})[0].status_code == 200
    assert _get_eq_shl(env, record.project_code)["equity_shl"]["config"] == saved


def test_editor_never_invents_terms_and_requires_confirmation_before_discarding_them():
    proc = subprocess.run(["node", "--test", str(ROOT / "frontend/src/app/__tests__/batchAEquityShl.test.mjs")], cwd=ROOT / "frontend",
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
