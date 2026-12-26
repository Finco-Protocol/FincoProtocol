"""Unreleased financial candidates stay inactive (replaces the retired blob-pinned candidate-authority guards).

Every module-level ``*_ENABLED`` activation/UI switch under app/ and domain/ must be a literal ``False`` unless it
is listed in ``RELEASED`` below. Turning a candidate on (or adding a new switch as ``True``) therefore requires
editing this file, which is a protected CI path (CODEOWNERS) and is visible in review. Values are read with the
AST, so a switch computed at import time (env var, function call) is rejected as well.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCAN = ("app", "domain")
SWITCH_SUFFIXES = ("ACTIVATION_ENABLED", "CANDIDATE_UI_ENABLED", "FOR_NEW_PROJECTS")

# path -> switch name for switches that an owner has released (literal True expected).
# A RELEASED switch is still a literal: False, a computed value or a deletion is rejected (see the tamper tests below).
RELEASED = {
    ("app/workbook/multisenior_config.py", "ACTIVATION_ENABLED"),
    # FINCO53G: limited standalone grid-merchant Storage V1 (owner decision 2026-12-05, D1/D6).
    ("app/workbook/bess_config.py", "ACTIVATION_ENABLED"),
    # Offered as a choice of each project; a project that did not choose is calculated as before (owner decision 2026-12-26).
    ("app/workbook/calculation_methods.py", "TERMINAL_CASH_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "DATED_RETURNS_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "EXACT_DATES_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "NO_SENIOR_LOAN_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "TRIAL_BEFORE_SAVE_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "AGREED_LOAN_STRESS_ACTIVATION_ENABLED"),
}

# switches that existed when the retired guards were replaced: they must keep existing (a deletion would silently
# drop the control rather than close it).
KNOWN_CLOSED = {
    ("app/bess_commercial_candidate/contracts.py", "ACTIVATION_ENABLED"),
    ("app/services/m7_bess_authority.py", "ACTIVATION_ENABLED"),
    ("app/revenue_v4_candidate/contracts.py", "ACTIVATION_ENABLED"),
    ("app/model_v2/acquisition/economics.py", "ACTIVATION_ENABLED"),
    ("app/model_v2/costing_wf09b_candidate/contracts.py", "ACTIVATION_ENABLED"),
    ("app/model_v2/financing_wf07_candidate/contracts.py", "ACTIVATION_ENABLED"),
    ("app/model_v2/credit_wf06_candidate/__init__.py", "ACTIVATION_ENABLED"),
    ("app/model_v2/tax_wf10_candidate/contracts.py", "ACTIVATION_ENABLED"),
    ("app/generation_v2_candidate/contracts.py", "ACTIVATION_ENABLED"),
    ("app/v2/bess_candidate_router.py", "CANDIDATE_UI_ENABLED"),
    ("app/workbook/quarterly_frequency_config.py", "ACTIVATION_ENABLED"),
    ("app/workbook/junior_debt_config.py", "ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "BESS_CALENDAR_V2_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "BESS_CALENDAR_V2_FOR_NEW_PROJECTS"),
    ("app/workbook/calculation_methods.py", "BESS_HOURLY_PLAN_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "BANK_PRICES_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "COVER_BY_INCOME_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "PAYMENT_DAYS_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "TAX_RULES_BY_YEAR_ACTIVATION_ENABLED"),
    ("app/workbook/calculation_methods.py", "EXACT_DATES_FOR_NEW_PROJECTS"),
    ("domain/revenue/advanced_products.py", "ACTIVATION_ENABLED"),
}


def switches(root: Path = ROOT) -> dict[tuple[str, str], ast.AST]:
    found = {}
    for top in SCAN:
        for path in sorted((root / top).rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            for node in tree.body:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
                for t in targets:
                    if isinstance(t, ast.Name) and t.id.endswith(SWITCH_SUFFIXES) and getattr(node, "value", None) is not None:
                        found[(path.relative_to(root).as_posix(), t.id)] = node.value
    return found


def problems(root: Path = ROOT) -> list[str]:
    found = switches(root)
    bad = []
    for key, value in sorted(found.items()):
        literal = value.value if isinstance(value, ast.Constant) and isinstance(value.value, bool) else None
        expected = key in RELEASED
        if literal is not expected:
            bad.append("%s:%s must be the literal %s" % (key[0], key[1], expected))
    for key in sorted((KNOWN_CLOSED | RELEASED) - set(found)):
        bad.append("%s:%s disappeared (close it explicitly instead of deleting the switch)" % key)
    return bad


def test_every_unreleased_financial_candidate_is_literally_inactive():
    assert problems() == []


def _copy_tree(tmp_path, skip=()):
    for rel, _ in KNOWN_CLOSED | RELEASED:
        if rel not in skip:
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / rel).write_text((ROOT / rel).read_text(encoding="utf-8"), encoding="utf-8")


def test_the_copied_tree_is_clean(tmp_path):
    _copy_tree(tmp_path)
    assert problems(tmp_path) == []


@pytest.mark.parametrize("text", ["ACTIVATION_ENABLED = True\n", "import os\nACTIVATION_ENABLED = bool(os.environ.get('X'))\n",
                                  "ACTIVATION_ENABLED = 1\n", "ACTIVATION_ENABLED = not False\n"])
def test_an_opened_or_computed_switch_is_rejected(tmp_path, text):
    """A still-closed switch (junior debt) opened literally or computed at import time is rejected."""
    _copy_tree(tmp_path)
    (tmp_path / "app/workbook/junior_debt_config.py").write_text(text, encoding="utf-8")
    assert any("junior_debt_config.py:ACTIVATION_ENABLED must be the literal False" in p for p in problems(tmp_path))


@pytest.mark.parametrize("text", ["ACTIVATION_ENABLED = False\n", "import os\nACTIVATION_ENABLED = os.environ.get('X') == '1'\n",
                                  "ACTIVATION_ENABLED = bool(1)\n", "ACTIVATION_ENABLED = 1\n"])
def test_a_released_switch_must_stay_the_literal_true(tmp_path, text):
    """FINCO53G: the released Storage switch is the literal True; closing it silently, or computing it (env var, call,
    non-bool), is rejected. Closing it is a reviewed edit of RELEASED (the rollback commit), never a value change alone."""
    _copy_tree(tmp_path)
    (tmp_path / "app/workbook/bess_config.py").write_text(text, encoding="utf-8")
    assert any("bess_config.py:ACTIVATION_ENABLED must be the literal True" in p for p in problems(tmp_path))


def test_released_and_closed_sets_are_exact():
    assert RELEASED == {("app/workbook/multisenior_config.py", "ACTIVATION_ENABLED"),
                        ("app/workbook/bess_config.py", "ACTIVATION_ENABLED"),
                        ("app/workbook/calculation_methods.py", "TERMINAL_CASH_ACTIVATION_ENABLED"),
                        ("app/workbook/calculation_methods.py", "DATED_RETURNS_ACTIVATION_ENABLED"),
                        ("app/workbook/calculation_methods.py", "EXACT_DATES_ACTIVATION_ENABLED"),
                        ("app/workbook/calculation_methods.py", "NO_SENIOR_LOAN_ACTIVATION_ENABLED"),
                        ("app/workbook/calculation_methods.py", "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED"),
                        ("app/workbook/calculation_methods.py", "TRIAL_BEFORE_SAVE_ACTIVATION_ENABLED"),
                        ("app/workbook/calculation_methods.py", "AGREED_LOAN_STRESS_ACTIVATION_ENABLED")}
    assert not (RELEASED & KNOWN_CLOSED)
    # The other Storage switches (commercial candidate, M7 authority, candidate UI) stay closed.
    assert {("app/bess_commercial_candidate/contracts.py", "ACTIVATION_ENABLED"),
            ("app/services/m7_bess_authority.py", "ACTIVATION_ENABLED"),
            ("app/v2/bess_candidate_router.py", "CANDIDATE_UI_ENABLED")} <= KNOWN_CLOSED
    found = switches()
    assert set(found) == KNOWN_CLOSED | RELEASED, sorted(set(found) ^ (KNOWN_CLOSED | RELEASED))


@pytest.mark.parametrize("rel", ["app/workbook/junior_debt_config.py", "app/workbook/bess_config.py"])
def test_a_deleted_switch_is_rejected(tmp_path, rel):
    _copy_tree(tmp_path, skip=(rel,))
    assert any(f"{rel}:ACTIVATION_ENABLED disappeared" in p for p in problems(tmp_path))
