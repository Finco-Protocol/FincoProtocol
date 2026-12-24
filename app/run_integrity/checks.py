"""Run Integrity Checks: deterministic recomputation over committed Last Run evidence.

Every check recomputes its identity from the recorded facts and compares it with what
the run reported. There is no model call, no market data, no LLM and no fuzzy matching.
Missing or malformed evidence is UNAVAILABLE (never PASS); a broken identity is FAIL.
"""
from __future__ import annotations

from datetime import date
import math
from typing import Any, Callable, Mapping

from app.run_integrity.contracts import (
    EVIDENCE_SCHEMA,
    TOL_KEUR,
    TOL_RATIO,
    TOL_XIRR,
    CheckStatus,
    IntegrityCheck,
    RunIntegrityReport,
)
from app.run_integrity.evidence import evidence_digest
from app.run_integrity.storage_statement_use import (
    STORAGE_EQUITY_AUTHORITY, STORAGE_STATEMENT_USE, storage_operating_periods, storage_statement_use,
)


#: Report key: earliest unfunded cash deficit of a Run that fails NO_UNFUNDED_CASH_DEFICIT.
FIRST_UNFUNDED_CASH = "first_unfunded_cash"


def _unavailable(check_id: str, title: str, reason: str, detail: str = "") -> IntegrityCheck:
    return IntegrityCheck(check_id, title, CheckStatus.UNAVAILABLE, reason, detail=detail)


def _verdict(check_id, title, deviations, tolerance, fail_reason, *, evaluated, detail="") -> IntegrityCheck:
    worst = max(deviations, default=0.0)
    if any(not math.isfinite(d) for d in deviations):
        # A non-finite deviation can never pass (NaN compares False against any tolerance). It has no magnitude to
        # report: the payload carries None plus a named reason, never a NaN/Infinity token (invalid JSON).
        return IntegrityCheck(check_id, title, CheckStatus.FAIL, fail_reason, evaluated, None, tolerance,
                              (detail + "; " if detail else "") + "NON_FINITE_DEVIATION")
    if worst > tolerance:
        return IntegrityCheck(check_id, title, CheckStatus.FAIL, fail_reason, evaluated,
                              worst, tolerance, detail)
    return IntegrityCheck(check_id, title, CheckStatus.PASS, None, evaluated, worst, tolerance, detail)


def _section(evidence: Mapping[str, Any], *path: str) -> Any:
    node: Any = evidence
    for key in path:
        if not isinstance(node, Mapping) or key not in node:
            return None
        node = node[key]
    return node


def _complete(row: Mapping[str, Any], *keys: str) -> bool:
    return all(isinstance(row.get(k), (int, float)) and not isinstance(row.get(k), bool)
               and math.isfinite(row.get(k)) for k in keys)


# ── EVIDENCE: digest of what was recorded at commit ─────────────────────────

def check_evidence_digest(evidence: Mapping[str, Any]) -> IntegrityCheck:
    cid, title = "EVIDENCE_DIGEST", "Committed evidence is unaltered since commit"
    if evidence.get("schema") != EVIDENCE_SCHEMA:
        return _unavailable(cid, title, "EVIDENCE_SCHEMA_UNSUPPORTED")
    recorded = evidence.get("digest")
    if not recorded:
        return _unavailable(cid, title, "EVIDENCE_DIGEST_MISSING")
    if recorded != evidence_digest(dict(evidence)):
        return IntegrityCheck(cid, title, CheckStatus.FAIL, "EVIDENCE_DIGEST_MISMATCH",
                              detail="The recorded evidence no longer matches its commit-time digest.")
    return IntegrityCheck(cid, title, CheckStatus.PASS, evaluated=1)


# ── 1. Sources = Uses ───────────────────────────────────────────────────────

_USE_KEYS = ("base_project_capex_keur", "capitalized_idc_keur", "commitment_fee_keur",
             "structuring_fee_keur", "other_financing_costs_keur", "initial_dsra_funding_keur",
             "other_uses_keur", "development_cost_reimbursement_keur", "developer_fee_keur")
_DEVELOPER_USE_KEYS = ("development_cost_reimbursement_keur", "developer_fee_keur")
_SOURCE_KEYS = ("senior_debt_keur", "junior_or_other_keur", "share_capital_and_other_equity_keur",
                "shareholder_loan_cash_keur")


def check_sources_equal_uses(evidence: Mapping[str, Any]) -> IntegrityCheck:
    cid, title = "SOURCES_EQUAL_USES", "Sources equal Uses (no plug)"
    su = _section(evidence, "sources_uses", "summary")
    if not isinstance(su, Mapping):
        return _unavailable(cid, title, "SOURCES_USES_EVIDENCE_MISSING")
    # RUN_INTEGRITY_EVIDENCE_V1 may be missing separately itemised developer
    # uses in old persisted runs.  Neither a matching digest nor missing values
    # prove that Developer Economics was inactive.  Never default them to zero
    # or modify the historical evidence; report the unverifiable check.
    if any(key not in su for key in _DEVELOPER_USE_KEYS):
        return _unavailable(cid, title, "DEVELOPER_USES_EVIDENCE_MISSING")
    if any(
        not isinstance(su[key], (int, float))
        or isinstance(su[key], bool)
        or not math.isfinite(su[key])
        or su[key] < 0.0
        for key in _DEVELOPER_USE_KEYS
    ):
        return _unavailable(cid, title, "DEVELOPER_USES_EVIDENCE_INVALID")
    if not _complete(su, "total_uses_keur", "total_sources_keur",
                     *_USE_KEYS, *_SOURCE_KEYS):
        return _unavailable(cid, title, "SOURCES_USES_EVIDENCE_MISSING")
    uses = sum(su[k] for k in _USE_KEYS)
    sources = sum(su[k] for k in _SOURCE_KEYS)
    deviations = [abs(uses - su["total_uses_keur"]), abs(sources - su["total_sources_keur"]),
                  abs(sources - uses)]
    periods = _section(evidence, "sources_uses", "construction_periods") or []
    for p in periods:
        if not _complete(p, "uses", "sources"):
            return _unavailable(cid, title, "SOURCES_USES_PERIOD_EVIDENCE_MISSING")
        deviations.append(abs(p["sources"] - p["uses"]))
    return _verdict(cid, title, deviations, TOL_KEUR, "SOURCES_USES_MISMATCH",
                    evaluated=1 + len(periods),
                    detail="components sum to totals, Sources equal Uses in total and per construction period")


# ── 2. Balance sheet ────────────────────────────────────────────────────────

_BS_KEYS = ("gross_fixed_assets", "accumulated_depreciation", "unrestricted_cash", "dsra_balance",
            "distribution_account", "senior_debt", "shl", "share_capital", "share_premium",
            "legal_reserve", "retained_earnings", "net_cit_payable")


def check_balance_sheet(evidence: Mapping[str, Any], *, require_storage_operating_coverage: bool = True) -> IntegrityCheck:
    cid, title = "BALANCE_SHEET_BALANCES", "Assets = Liabilities + Equity"
    rows = _section(evidence, "balance_sheet")
    debt_periods = _section(evidence, "senior_debt", "periods")
    if not isinstance(rows, list) or not rows:
        return _unavailable(cid, title, "BALANCE_SHEET_EVIDENCE_MISSING")
    deviations, evaluated, evaluated_indices = [], 0, set()
    # D-6 schema: evidence written before the prefunding line has the key on no row (historical, valid);
    # evidence written since has it on EVERY row (None where not applicable). A mix is an incomplete
    # new-style record and is never read as the historical schema.
    _with_prefunding_key = sum(1 for row in rows if isinstance(row, Mapping) and "construction_prefunding_cash" in row)
    if 0 < _with_prefunding_key < len(rows):
        return _unavailable(cid, title, "BALANCE_SHEET_PREFUNDING_SCHEMA_INCOMPLETE")
    f3 = evidence.get("financing_authority") in ("F3_TWO_SENIOR_EXPLICIT_COMMITMENTS_V1", "F3_SINGLE_SENIOR_JUNIOR_EXPLICIT_V1")
    junior = evidence.get("financing_authority") == "F3_SINGLE_SENIOR_JUNIOR_EXPLICIT_V1"
    native_equity = evidence.get("accounting_equity_authority") == STORAGE_EQUITY_AUTHORITY
    with_days = "payment_days" in evidence or any("receivables" in row or "payables" in row for row in rows)
    for row in rows:
        if any(isinstance(row.get(k), float) and not math.isfinite(row.get(k)) for k in _BS_KEYS):
            return _unavailable(cid, title, "BALANCE_SHEET_NON_FINITE_COMPONENT")  # never skipped as construction
        if not _complete(row, *_BS_KEYS):
            continue  # construction / incomplete columns carry no balance identity
        assets = (row["gross_fixed_assets"] - row["accumulated_depreciation"]
                  + row["unrestricted_cash"] + row["dsra_balance"] + row["distribution_account"])
        # D-6 SHL prefunding cash: an asset only where the Run persisted a value (posted construction columns;
        # None on operating rows). A posted row that lost a non-zero value fails the identity below.
        prefunding = row.get("construction_prefunding_cash")
        if prefunding is not None:
            if not _complete(row, "construction_prefunding_cash"):
                return _unavailable(cid, title, "BALANCE_SHEET_COMPONENTS_MISSING")
            assets += row["construction_prefunding_cash"]
        liabilities_equity = (row["senior_debt"] + row["shl"] + row["share_capital"]
                              + row["share_premium"] + row["legal_reserve"]
                              + row["retained_earnings"] + row["net_cit_payable"])
        if f3 or native_equity:
            if not _complete(row, "additional_equity"):
                return _unavailable(cid, title, "BESS_EQUITY_COMPONENTS_MISSING" if native_equity else "F3_EQUITY_COMPONENTS_MISSING")
            liabilities_equity += row["additional_equity"]
        elif "additional_equity" in row:
            # Evidence written since additional equity is recorded on every path (older evidence: key absent).
            # Present but missing on an evaluated row is not zero (missing != zero).
            if not _complete(row, "additional_equity"):
                return _unavailable(cid, title, "BALANCE_SHEET_COMPONENTS_MISSING")
            liabilities_equity += row["additional_equity"]
        if junior:
            if not _complete(row, "junior_debt"):
                return _unavailable(cid, title, "F35_JUNIOR_LIABILITY_MISSING")
            liabilities_equity += row["junior_debt"]
        if with_days:                          # money still to collect and to pay; a Run that has the method has both on every row
            if not _complete(row, "receivables", "payables"):
                return _unavailable(cid, title, "PAYMENT_DAYS_COMPONENTS_MISSING")
            assets += row["receivables"]
            liabilities_equity += row["payables"]
        deviations.append(abs(assets - liabilities_equity))
        evaluated += 1
        evaluated_indices.add(row["period_index"])
    if not evaluated:
        return _unavailable(cid, title, "BALANCE_SHEET_COMPONENTS_MISSING")
    verdict = _verdict(cid, title, deviations, TOL_KEUR, "BALANCE_SHEET_IMBALANCE", evaluated=evaluated,
                       detail="assets recomputed from components; net CIT payable on the liabilities side")
    if native_equity and verdict.status is CheckStatus.FAIL:
        return verdict  # incomplete Storage coverage must not hide a measured imbalance
    if isinstance(debt_periods, list):
        missing = [p["period_index"] for p in debt_periods if p.get("period_index") not in evaluated_indices]
        if missing:
            return _unavailable(cid, title, "BALANCE_SHEET_COVERAGE_INCOMPLETE",
                                f"{len(missing)} debt period(s) have no complete balance sheet column")
    if native_equity and require_storage_operating_coverage:
        operating = storage_operating_periods(evidence)
        balance_rows = [r["period_index"] for r in rows if r.get("period_index") in operating]
        reported = {r["period_index"] for r in rows if _complete(r, "reported_balance_check")}
        if not operating or len(balance_rows) != len(operating) or not operating.keys() <= (evaluated_indices & reported):
            return _unavailable(cid, title, "STORAGE_OPERATING_BALANCE_SHEET_COVERAGE_INCOMPLETE",
                                "a finite balance residual is required in every applicable operating period, including without Senior debt")
    return verdict


# ── 3. Senior debt roll-forward ─────────────────────────────────────────────

def _debt_rows(evidence):
    rows = _section(evidence, "senior_debt", "periods")
    return rows if isinstance(rows, list) else None


def check_senior_rollforward(evidence: Mapping[str, Any], *, terminal_boundary_is_present: bool = True) -> IntegrityCheck:
    """Canonical rule; a diagnostic prefix is not the schedule's maturity boundary.

    Full-run callers retain the original default and all original inputs/rules.
    The read-only period adapter alone may omit the final-maturity test for an
    incomplete prefix, without fabricating a permit_terminal_balloon policy.
    """
    cid, title = "SENIOR_DEBT_ROLLFORWARD", "Opening + draws - principal = closing"
    rows = _debt_rows(evidence)
    su = _section(evidence, "sources_uses", "summary")
    if rows is None or not isinstance(su, Mapping) or not _complete(su, "senior_debt_keur"):
        return _unavailable(cid, title, "SENIOR_DEBT_EVIDENCE_MISSING")
    if not rows:
        if abs(su["senior_debt_keur"]) <= TOL_KEUR:
            return IntegrityCheck(cid, title, CheckStatus.NOT_APPLICABLE, "NO_SENIOR_DEBT")
        return IntegrityCheck(cid, title, CheckStatus.FAIL, "SENIOR_DEBT_SCHEDULE_MISSING",
                              detail="senior debt is committed but the schedule is empty")
    if not all(_complete(r, "opening", "principal", "closing") for r in rows):
        return _unavailable(cid, title, "SENIOR_DEBT_EVIDENCE_MISSING")
    deviations = []
    for row in rows:  # operating periods draw nothing: draws are committed before COD
        deviations.append(abs(row["opening"] - row["principal"] - row["closing"]))
        if row["principal"] < -TOL_KEUR or row["closing"] < -TOL_KEUR:
            deviations.append(abs(min(row["principal"], row["closing"])))
    for previous, current in zip(rows, rows[1:]):
        deviations.append(abs(current["opening"] - previous["closing"]))
    deviations.append(abs(rows[0]["opening"] - su["senior_debt_keur"]))  # draws sum to the commitment
    result = _verdict(cid, title, deviations, TOL_KEUR, "SENIOR_ROLLFORWARD_BREAK", evaluated=len(rows),
                      detail="period roll-forward, opening-to-closing chain, and first opening = committed senior debt")
    if terminal_boundary_is_present and result.status is CheckStatus.PASS and not _section(evidence, "senior_debt", "permit_terminal_balloon"):
        if rows[-1]["closing"] > TOL_KEUR:
            return IntegrityCheck(cid, title, CheckStatus.FAIL, "SENIOR_TERMINAL_BALANCE_UNREPAID",
                                  len(rows), rows[-1]["closing"], TOL_KEUR)
    return result


# ── 4. Interest and debt service ────────────────────────────────────────────

def check_interest_and_debt_service(evidence: Mapping[str, Any]) -> IntegrityCheck:
    cid, title = "INTEREST_DEBT_SERVICE_CONSISTENCY", "Interest = opening x rate x day fraction; DS = interest + principal"
    rows = _debt_rows(evidence)
    if rows is None:
        return _unavailable(cid, title, "SENIOR_DEBT_EVIDENCE_MISSING")
    if not rows:
        return IntegrityCheck(cid, title, CheckStatus.NOT_APPLICABLE, "NO_SENIOR_DEBT")
    if not all(_complete(r, "opening", "interest", "principal", "debt_service", "annual_rate", "day_fraction")
               for r in rows):
        return _unavailable(cid, title, "INTEREST_INPUT_EVIDENCE_MISSING")
    deviations = []
    for row in rows:
        deviations.append(abs(row["interest"] - row["opening"] * row["annual_rate"] * row["day_fraction"]))
        deviations.append(abs(row["debt_service"] - row["interest"] - row["principal"]))
    return _verdict(cid, title, deviations, TOL_KEUR, "INTEREST_OR_DEBT_SERVICE_MISMATCH", evaluated=len(rows))


# ── 5. DSCR = CFADS / debt service ──────────────────────────────────────────

def check_dscr_identity(evidence: Mapping[str, Any]) -> IntegrityCheck:
    cid, title = "DSCR_EQUALS_CFADS_OVER_DEBT_SERVICE", "Reported DSCR = base CFADS / debt service"
    rows = _debt_rows(evidence)
    if rows is None:
        return _unavailable(cid, title, "SENIOR_DEBT_EVIDENCE_MISSING")
    if any(isinstance(r.get("debt_service"), float) and not math.isfinite(r["debt_service"]) for r in rows):
        # A non-finite debt service would otherwise compare False against "> TOL" and drop out as "not due".
        return _unavailable(cid, title, "DEBT_SERVICE_NON_FINITE")
    due = [r for r in rows if isinstance(r.get("debt_service"), (int, float)) and r["debt_service"] > TOL_KEUR]
    if not due:
        return IntegrityCheck(cid, title, CheckStatus.NOT_APPLICABLE, "NO_DEBT_SERVICE_DUE")
    if not all(_complete(r, "base_cfads", "reported_dscr") for r in due):
        return _unavailable(cid, title, "DSCR_INPUT_EVIDENCE_MISSING")
    deviations = [abs(r["reported_dscr"] - r["base_cfads"] / r["debt_service"]) for r in due]
    return _verdict(cid, title, deviations, TOL_RATIO * 100, "DSCR_MISMATCH", evaluated=len(due))


# ── 6. No unfunded cash deficit ─────────────────────────────────────────────

def _kept_cash_verdict(kept: Any, movement: Mapping[str, Any], pidx: int, bs_row: Mapping[str, Any],
                       bs_by_period: Mapping[int, Mapping[str, Any]]) -> str:
    """Recompute from both balance sheets whether cash kept earlier paid this period's deficit."""
    if not isinstance(kept, Mapping) or not _complete(kept, "opening", "net_cash", "released", "closing"):
        return "MISSING"
    before = bs_by_period.get(pidx - 1)
    opening = before.get("distribution_account") if before is not None else None
    if opening is None and abs(kept["opening"]) <= TOL_KEUR:
        opening = kept["opening"]                     # no earlier balance recorded and none claimed
    if (
        opening is None or abs(kept["opening"] - opening) > TOL_KEUR
        or abs(bs_row["distribution_account"] - kept["closing"]) > TOL_KEUR
        or abs(kept["opening"] + kept["net_cash"] - kept["released"] - kept["closing"]) > TOL_KEUR
        or kept["net_cash"] > movement["cash_after"] + TOL_KEUR   # fees can lower it, nothing can raise it
        or kept["released"] < -TOL_KEUR
    ):
        return "CONTRADICTORY"
    return "SHORT" if kept["closing"] < -TOL_KEUR else "FUNDED"


def _last_operating_date(evidence: Mapping[str, Any]) -> str:
    """Last dated operating row of the sponsor cash flows; empty when none is recorded."""
    rows = _section(evidence, "sponsor", "periods")
    return max((r["date"] for r in (rows if isinstance(rows, list) else ())
                if isinstance(r, Mapping) and not r.get("is_construction") and isinstance(r.get("date"), str)), default="")


def _later_payments(rows: Any, last_bs: Mapping[str, Any], last_day: str,
                    unfunded_later: dict[str, float] | None) -> float | None:
    """Worst unfunded amount of the payments after operation; ``None`` when unreadable.

    ``-1`` when the rows do not add up: they must start from the last balance sheet's cash, be dated after operation,
    and pay exactly the tax that balance sheet still owes, so a dropped or reduced payment cannot pass.
    """
    if not isinstance(rows, list) or not all(isinstance(r, Mapping) and _complete(r, "opening", "payment", "closing")
                                            and isinstance(r.get("date"), str) for r in rows):
        return None
    owed = last_bs.get("net_cit_payable")
    if not isinstance(owed, (int, float)) or not last_day:
        return None
    if abs(sum(r["payment"] for r in rows) - owed) > TOL_KEUR:
        return -1.0
    cash, worst, day = last_bs.get("distribution_account"), 0.0, last_day
    for r in rows:
        if (not isinstance(cash, (int, float)) or abs(r["opening"] - cash) > TOL_KEUR or r["payment"] < -TOL_KEUR
                or abs(r["opening"] - r["payment"] - r["closing"]) > TOL_KEUR or r["date"] <= day):
            return -1.0
        cash, day = r["closing"], r["date"]
        if cash < -TOL_KEUR:
            worst = max(worst, -cash)
            if unfunded_later is not None:
                unfunded_later[day] = -cash
    return worst


def check_no_unfunded_deficit(evidence: Mapping[str, Any], *,
                              unfunded: dict[int, float] | None = None,
                              unfunded_later: dict[str, float] | None = None) -> IntegrityCheck:
    """``unfunded`` optionally receives period index -> unfunded kEUR for each deficit this check measures;
    ``unfunded_later`` receives payment date -> unfunded kEUR for payments after operation."""
    unfunded = {} if unfunded is None else unfunded

    def measured(pidx: Any, amount: float) -> None:
        if type(pidx) is int and amount > TOL_KEUR:
            unfunded[pidx] = max(unfunded.get(pidx, 0.0), amount)

    cid, title = "NO_UNFUNDED_CASH_DEFICIT", "No negative cash or reserve without a funding source"
    cash = _section(evidence, "cash")
    bs = _section(evidence, "balance_sheet")
    if not isinstance(cash, list) or not cash or not isinstance(bs, list):
        return _unavailable(cid, title, "CASH_EVIDENCE_MISSING")
    if not all(_complete(c, "cash_after_senior_before_reserves") for c in cash):
        return _unavailable(cid, title, "CASH_EVIDENCE_MISSING")

    # Map post-reserve balance sheet rows by period_index so pre-reserve shortfalls
    # can be verified against actual post-reserve balances (OD-INTEGRITY-01).
    bs_by_period: dict[int, Mapping[str, Any]] = {}
    worst_post, evaluated = 0.0, 0
    for row in bs:
        pidx = row.get("period_index")
        if isinstance(pidx, int) and not isinstance(pidx, bool):
            bs_by_period[pidx] = row
        for key in ("unrestricted_cash", "dsra_balance", "distribution_account"):
            value = row.get(key)
            if isinstance(value, float) and not math.isfinite(value):
                # max(0.0, nan) stays 0.0: a non-finite balance would silently read as funded.
                return _unavailable(cid, title, "CASH_BALANCE_NON_FINITE")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                worst_post = max(worst_post, -value)
                measured(pidx, -value)
                evaluated += 1

    debt_rows = _debt_rows(evidence) or []
    service_by_period = {row["period_index"]: row["debt_service"] for row in debt_rows
                         if _complete(row, "period_index", "debt_service")}
    funded_shortfalls: list[tuple[int, float]] = []
    funded_by_kept = 0
    missing_funding = False
    contradictory_funding = False
    worst_unfunded = worst_post
    for c in cash:
        evaluated += 1
        pre_val = c["cash_after_senior_before_reserves"]
        if pre_val >= -TOL_KEUR:
            continue
        pidx = c.get("period_index")
        bs_row = bs_by_period.get(pidx) if type(pidx) is int else None
        if bs_row is None or not _complete(bs_row, "unrestricted_cash", "dsra_balance", "distribution_account"):
            # A known deficit with no usable same-period post-reserve Balance Sheet has
            # always been a hard failure. Do not downgrade it to missing historic trace.
            worst_unfunded = max(worst_unfunded, -pre_val)
            measured(pidx, -pre_val)
            continue
        movement = c.get("reserve_funding")
        if (not isinstance(movement, Mapping)
                or not _complete(movement, "opening", "cash_before", "draw", "release", "top_up", "closing", "cash_after")
                or movement.get("mode") not in ("none", "cash_dsra", "dsrf")):
            missing_funding = True
            continue

        opening, draw, release, top_up, closing = (movement[k] for k in ("opening", "draw", "release", "top_up", "closing"))
        if (
            min(opening, draw, release, top_up, closing) < -TOL_KEUR
            or top_up > TOL_KEUR  # already a deficit; no operating cash to replenish the reserve
            or draw + release > opening + TOL_KEUR
            or abs(movement["cash_before"] - pre_val) > TOL_KEUR
            or abs(opening + top_up - draw - release - closing) > TOL_KEUR
            or abs(movement["cash_after"] - (pre_val - top_up + draw + release)) > TOL_KEUR
            or abs(bs_row["dsra_balance"] - closing) > TOL_KEUR
            or (draw + release > TOL_KEUR and movement["mode"] != "cash_dsra")
        ):
            contradictory_funding = True
            continue

        kept = c.get("kept_cash")
        if kept is not None and movement["cash_after"] < -TOL_KEUR:
            verdict = _kept_cash_verdict(kept, movement, pidx, bs_row, bs_by_period)
            if verdict == "FUNDED":
                funded_by_kept += 1
                continue
            if verdict == "CONTRADICTORY":
                contradictory_funding = True
                continue
            if verdict == "SHORT":
                worst_unfunded = max(worst_unfunded, -kept["closing"])
                measured(pidx, -kept["closing"])
                continue
        # Known remaining debt-service or operating shortfall is never erased by a floored BS cash balance.
        if movement["cash_after"] < -TOL_KEUR:
            worst_unfunded = max(worst_unfunded, -movement["cash_after"])
            measured(pidx, -movement["cash_after"])
            continue
        # A deficit funded by a draw/release only earns the *debt service* label with
        # actual same-period Senior debt service. Older evidence can't infer it from a balance.
        if service_by_period.get(pidx, 0.0) <= TOL_KEUR:
            missing_funding = True
            continue
        funded_shortfalls.append((pidx, -pre_val))

    if evidence.get("cash_for_coming_payments_method") or _section(evidence, "terminal_cash") is not None or any(c.get("kept_cash") is not None for c in cash):
        later = _section(evidence, "terminal_cash", "after_operation")
        last_bs = bs_by_period.get(max(bs_by_period, default=-1), {})
        problem = _later_payments(later, last_bs, _last_operating_date(evidence), unfunded_later)
        if problem is None:
            return _unavailable(cid, title, "PAYMENTS_AFTER_OPERATION_MALFORMED")
        contradictory_funding = contradictory_funding or problem < 0.0
        worst_unfunded = max(worst_unfunded, problem)
        evaluated += len(later)

    if worst_unfunded > TOL_KEUR:
        return IntegrityCheck(cid, title, CheckStatus.FAIL, "NEGATIVE_CASH_WITHOUT_FUNDING_SOURCE",
                              evaluated, worst_unfunded, TOL_KEUR,
                              "negative post-reserve cash or balance without an evidenced funding source")
    if contradictory_funding:
        return IntegrityCheck(cid, title, CheckStatus.FAIL, "RESERVE_FUNDING_MOVEMENTS_INCONSISTENT",
                              evaluated, None, TOL_KEUR,
                              "recorded reserve opening, movement, closing, and cash do not reconcile")
    if missing_funding:
        return _unavailable(cid, title, "CASH_DEFICIT_FUNDING_EVIDENCE_MISSING",
                            "a nonnegative closing balance alone does not establish how the deficit was funded")
    if funded_by_kept and not funded_shortfalls:
        return IntegrityCheck(cid, title, CheckStatus.PASS, "PAID_FROM_CASH_KEPT_EARLIER", evaluated,
                              max(worst_post, 0.0), TOL_KEUR,
                              f"{funded_by_kept} period(s) paid from cash kept on earlier dates; every balance >= 0")
    if funded_shortfalls:
        summary = ", ".join(
            f"P{p}:{amt:.2f} kEUR"
            for p, amt in funded_shortfalls[:5]
        )
        if len(funded_shortfalls) > 5:
            summary += f" (+{len(funded_shortfalls) - 5} more)"
        return IntegrityCheck(
            cid,
            title,
            CheckStatus.PASS,
            "RESERVE_FUNDED_PRE_RESERVE_DEFICIT",
            evaluated,
            max(worst_post, 0.0),
            TOL_KEUR,
            f"pre-reserve shortfall covered by cash reserve in {len(funded_shortfalls)} period(s): {summary} with Senior debt service; all post-reserve balances >= 0",
        )
    return IntegrityCheck(cid, title, CheckStatus.PASS, None, evaluated, max(worst_post, 0.0), TOL_KEUR)


# ── 7. DSCR sculpting feasibility ───────────────────────────────────────────

def check_dscr_feasibility(evidence: Mapping[str, Any]) -> IntegrityCheck:
    cid, title = "DSCR_SCULPTING_FEASIBLE", "Sculpted debt service fits inside CFADS / target DSCR"
    diagnostics = _section(evidence, "senior_debt", "diagnostics")
    rows = _debt_rows(evidence)
    if not isinstance(diagnostics, Mapping) or rows is None:
        return _unavailable(cid, title, "SENIOR_DEBT_EVIDENCE_MISSING")
    if not rows:
        return IntegrityCheck(cid, title, CheckStatus.NOT_APPLICABLE, "NO_SENIOR_DEBT")
    repayment_method = _section(evidence, "senior_debt", "repayment_method")
    sizing_mode = _section(evidence, "senior_debt", "debt_sizing_mode")
    if repayment_method is not None and repayment_method != "dscr_sculpted":
        return IntegrityCheck(
            cid,
            title,
            CheckStatus.NOT_APPLICABLE,
            "NOT_SCULPTED_REPAYMENT_METHOD",
            evaluated=len(rows),
            detail=(
                f"repayment_method={repayment_method!r} (debt_sizing_mode={sizing_mode!r}); "
                "DSCR sculpting feasibility applies only to sculpted repayment schedules"
            ),
        )
    if diagnostics.get("termination_reason") != "CONVERGED" or diagnostics.get("is_authoritative") is not True:
        return IntegrityCheck(cid, title, CheckStatus.FAIL, "DSCR_SCULPTING_NOT_AUTHORITATIVE",
                              detail=f"termination_reason={diagnostics.get('termination_reason')!r}")
    if not all(_complete(r, "debt_service", "bank_cfads", "target_dscr", "availability") for r in rows):
        return _unavailable(cid, title, "DSCR_FEASIBILITY_EVIDENCE_MISSING")
    excess = []
    for r in rows:
        allowed = max(0.0, r["bank_cfads"] / r["target_dscr"]) * r["availability"]
        excess.append(max(0.0, r["debt_service"] - allowed))
    return _verdict(cid, title, excess, TOL_KEUR, "DSCR_SCULPTING_INFEASIBLE_SCHEDULE", evaluated=len(rows),
                    detail="scheduled debt service <= allowed debt service in every period; result is authoritative")


# ── 8. Sponsor-return inputs ────────────────────────────────────────────────

def _xirr(cashflows: list[float], dates: list[date]) -> float | None:
    from finco_core.sponsor.xirr import xirr

    try:
        return xirr(cashflows, dates)
    except Exception:  # noqa: BLE001 - a non-converging recomputation is reported, not raised
        return None


def check_sponsor_return_inputs(evidence: Mapping[str, Any]) -> IntegrityCheck:
    cid, title = "SPONSOR_RETURN_INPUTS_RECONCILE", "XIRR flows reconcile with committed sponsor cash flows"
    sponsor = _section(evidence, "sponsor")
    if not isinstance(sponsor, Mapping) or not sponsor.get("periods"):
        return _unavailable(cid, title, "SPONSOR_EVIDENCE_MISSING")
    rows = sponsor["periods"]
    parts = ("share_capital", "share_premium", "other_committed_equity", "additional_equity",
             "shl_contribution", "shl_cash_interest", "shl_principal", "legal_equity_distribution",
             "pure_equity_net", "total_sponsor_net")
    if not all(_complete(r, *parts) and r.get("date") for r in rows):
        return _unavailable(cid, title, "SPONSOR_EVIDENCE_MISSING")
    deviations = []
    for r in rows:
        contributions = r["share_capital"] + r["share_premium"] + r["other_committed_equity"] + r["additional_equity"]
        pure = r["legal_equity_distribution"] - contributions
        total = pure - r["shl_contribution"] + r["shl_cash_interest"] + r["shl_principal"]
        deviations.append(abs(pure - r["pure_equity_net"]))
        deviations.append(abs(total - r["total_sponsor_net"]))
    result = _verdict(cid, title, deviations, TOL_KEUR, "SPONSOR_FLOW_COMPONENT_MISMATCH", evaluated=len(rows),
                      detail="each sponsor flow is built once from its equity and shareholder-loan components")
    if result.status is not CheckStatus.PASS:
        return result

    reported = sponsor.get("reported") or {}
    if (evidence.get("accounting_equity_authority") == "BESS_NATIVE_ADDITIONAL_EQUITY_V1"
            and evidence.get("return_calculation_authority") != "CANONICAL_G2B_ROBUST_XIRR_V1"):
        return _unavailable(cid, title, "BESS_RETURN_CALCULATION_AUTHORITY_MISSING")
    dates = [date.fromisoformat(r["date"]) for r in rows]
    if dates != sorted(dates):
        return IntegrityCheck(cid, title, CheckStatus.FAIL, "SPONSOR_FLOW_DATES_NOT_CHRONOLOGICAL",
                              len(rows))
    reasons: list[str] = []
    worst = result.max_abs_deviation or 0.0
    for key, series in (("pure_equity_xirr", "pure_equity_net"), ("total_sponsor_xirr", "total_sponsor_net")):
        published = reported.get(key)
        status = reported.get(key + "_status")
        if status != "OK" or published is None:
            reasons.append(f"{key}:{status}")
            continue
        if evidence.get("return_calculation_authority") == "CANONICAL_G2B_ROBUST_XIRR_V1":
            from finco_core.sponsor.xirr import robust_xirr
            try:
                recomputed = robust_xirr([r[series] for r in rows], dates)
            except Exception:
                recomputed = None
        else:
            recomputed = _xirr([r[series] for r in rows], dates)
        if (isinstance(published, bool) or not isinstance(published, (int, float))
                or not math.isfinite(published)):
            # Published with status OK but not a finite number: it cannot reproduce from any flows (NaN would
            # otherwise compare False against the tolerance and read as a PASS).
            return IntegrityCheck(cid, title, CheckStatus.FAIL, "XIRR_RECOMPUTATION_MISMATCH", len(rows), None,
                                  TOL_XIRR, f"{key} is published as a non-finite or non-numeric value "
                                  "(NON_FINITE_PUBLISHED_VALUE)")
        if recomputed is None or not math.isfinite(recomputed) or abs(recomputed - published) > TOL_XIRR:
            return IntegrityCheck(cid, title, CheckStatus.FAIL, "XIRR_RECOMPUTATION_MISMATCH", len(rows),
                                  None if recomputed is None or not math.isfinite(recomputed)
                                  else abs(recomputed - published), TOL_XIRR,
                                  f"{key} does not reproduce from the committed flows")
        worst = max(worst, abs(recomputed - published))
    if reasons and len(reasons) == 2:
        return IntegrityCheck(cid, title, CheckStatus.NOT_APPLICABLE,
                              "RETURN_METRICS_NOT_PUBLISHED", len(rows), worst, TOL_KEUR,
                              "flows reconcile; no return was published to recompute: " + ", ".join(reasons))
    return IntegrityCheck(cid, title, CheckStatus.PASS, None, len(rows), worst, TOL_KEUR,
                          "flows reconcile and published XIRR values reproduce" + (
                              f" (not published: {', '.join(reasons)})" if reasons else ""))


def check_junior_debt(evidence: Mapping[str, Any]) -> IntegrityCheck:
    cid, title = "JUNIOR_DEBT_CONSERVATION", "Junior liability and contractual cash service"
    debt = evidence.get("junior_debt")
    rows = debt.get("periods") if isinstance(debt, Mapping) else None
    if not isinstance(rows, list) or not rows or not _complete(debt, "commitment"):
        return _unavailable(cid, title, "F35_JUNIOR_EVIDENCE_MISSING")
    keys = ("period_index", "opening", "interest", "principal", "debt_service", "closing", "annual_rate",
            "day_fraction", "post_senior_cash", "post_junior_cash")
    if not all(_complete(row, *keys) for row in rows):
        return _unavailable(cid, title, "F35_JUNIOR_COMPONENTS_MISSING")
    indices = [r["period_index"] for r in rows]
    if indices != sorted(set(indices)) or indices[-1] != debt.get("maturity_period_index"):
        return _unavailable(cid, title, "F35_JUNIOR_AXIS_INVALID")
    deviations = [abs(rows[0]["opening"] - debt["commitment"]), abs(rows[-1]["closing"])]
    for row in rows:
        deviations.extend((abs(row["opening"] - row["principal"] - row["closing"]),
            abs(row["interest"] - row["opening"] * row["annual_rate"] * row["day_fraction"]),
            abs(row["debt_service"] - row["interest"] - row["principal"]),
            abs(row["post_junior_cash"] - row["post_senior_cash"] + row["debt_service"]),
            max(0., -row["post_junior_cash"]), max(0., -row["closing"])))
    for previous, current in zip(rows, rows[1:]):
        deviations.append(abs(previous["closing"] - current["opening"]))
    return _verdict(cid, title, deviations, TOL_KEUR, "F35_JUNIOR_CONSERVATION_BREAK", evaluated=len(rows))


CHECKS: tuple[Callable[[Mapping[str, Any]], IntegrityCheck], ...] = (
    check_evidence_digest,
    check_sources_equal_uses,
    check_balance_sheet,
    check_senior_rollforward,
    check_interest_and_debt_service,
    check_dscr_identity,
    check_no_unfunded_deficit,
    check_dscr_feasibility,
    check_sponsor_return_inputs,
)


def _identity(check: Callable[[Mapping[str, Any]], IntegrityCheck]) -> tuple[str, str]:
    """A check's own id and title (every check answers empty evidence with UNAVAILABLE)."""
    probe = check({})
    return probe.check_id, probe.title


def first_unfunded_cash(evidence: Mapping[str, Any]) -> dict[str, Any] | None:
    """Earliest period whose measured cash deficit fails the check above; ``None`` when that check does not fail for it.

    A presentation of the recorded evidence. It never chooses a funding source and never changes a cash flow.
    """
    periods: dict[int, float] = {}
    later: dict[str, float] = {}
    if check_no_unfunded_deficit(evidence, unfunded=periods, unfunded_later=later
                                 ).reason_code != "NEGATIVE_CASH_WITHOUT_FUNDING_SOURCE" or not (periods or later):
        return None
    if not periods:      # the first shortfall is a payment after operation, which has a date but no model period
        day = min(later)
        return {"period_index": None, "amount_keur": later[day], "periods": len(later), "period_end": day}
    first = min(periods)
    return {"period_index": first, "amount_keur": periods[first], "periods": len(periods) + len(later)}


def dated_unfunded_cash(item: Any, financial_statements: Any) -> dict[str, Any] | None:
    """The same item with the period end the SAME Run's cash statement recorded (``None`` when it recorded none)."""
    if not isinstance(item, Mapping):
        return None
    if item.get("period_index") is None and item.get("period_end"):
        return dict(item)
    rows = _section(financial_statements, "pf_cash_waterfall", "periods") if isinstance(financial_statements, Mapping) else None
    dates = [r.get("date") for r in (rows if isinstance(rows, (list, tuple)) else ())
             if isinstance(r, Mapping) and r.get("period_index") == item.get("period_index")]
    return {**item, "period_end": str(dates[0]) if len(dates) == 1 and dates[0] else None}


def run_integrity_checks(evidence: Mapping[str, Any] | None) -> RunIntegrityReport:
    """Evaluate every check over committed evidence. Never raises; never re-runs the model."""
    if not isinstance(evidence, Mapping) or not evidence:
        return RunIntegrityReport(tuple(
            _unavailable(*_identity(check), "INTEGRITY_EVIDENCE_NOT_PERSISTED",
                         "this Last Run was committed before integrity evidence was recorded; "
                         "run and commit again")
            for check in CHECKS
        ))
    results = []
    checks = CHECKS + ((check_junior_debt,) if evidence.get("financing_authority") == "F3_SINGLE_SENIOR_JUNIOR_EXPLICIT_V1" else ())
    for check in checks:
        try:
            results.append(check(evidence))
        except Exception:  # noqa: BLE001 - malformed evidence must not become PASS or crash the surface
            results.append(_unavailable(*_identity(check), "CHECK_EVIDENCE_MALFORMED"))
    use = storage_statement_use(evidence, results)
    extras: dict[str, Any] = {STORAGE_STATEMENT_USE: use} if use else {}
    try:
        shortfall = first_unfunded_cash(evidence)
    except Exception:  # noqa: BLE001 - the check itself already reported the malformed evidence
        shortfall = None
    if shortfall:
        extras[FIRST_UNFUNDED_CASH] = shortfall
    return RunIntegrityReport(tuple(results), evidence.get("digest"), extras=extras)
