"""TAX-LEDGER-STRADDLE (owner follow-up): ledger identities and one projection on every reporting surface.

Identities, checked on the tax engine's annual records (the only amount authority):

* per tax year: ``opening - expired - used + generated == closing``;
* continuity: ``closing(y) == opening(y + 1)`` across consecutive records;
* one record per tax year, and one period slot per record.

Presentation (``TAX_YEAR_END_PERIOD_V1``): the opening and closing columns are STOCKS and are never summed: the
period that shows a tax year's closing stock is the period in which that tax year ends. "Used" is a FLOW and is
shown exactly once, so the per-period sum equals the annual total. The annual amounts are not recomputed:
every surface must equal the annual record bit-for-bit (statements) or after its own 2-dp rounding (persisted
payloads).

Surfaces compared on the same run: statements tax bridge (institutional workbook Tax sheet), clean waterfall view
(v2 Tax sheet), persisted financial-core tax provenance, persisted ``tax_schedule`` payload (legacy Tax sheet,
financing trace, institutional reporting XLSX ``_TAX_SPECS``).

The raw native-pinned vectors ``tax_and_cfads.tax_loss_*_audit_keur`` (orchestrator) are deliberately NOT one of
these surfaces: they keep their pinned primary-calendar-year placement and are documented as distinct and
unreconciled (see ``test_raw_pinned_vectors_are_distinct_and_not_presented``).
"""
from __future__ import annotations

import pytest

from tests.test_d6_construction_balance_sheet_posting import CASES
from app.services.production_financial_authority import run_clean_production

TOL = 1e-6
CASES_UNDER_TEST = ["solar_midyear_shl_pik", "wind_midyear_shl_pik", "solar_shl_pik", "solar_reference",
                    "solar_one_tax_year_shl_pik"]


@pytest.fixture(scope="module", params=CASES_UNDER_TEST)
def case_run(request):
    return request.param, run_clean_production(CASES[request.param]())


def _annual(run):
    model = run.g2c_result.financing_result.project_model_result
    return model, sorted(model.tax_and_cfads.annual_results, key=lambda a: a.tax_year)


def test_annual_ledger_identity_continuity_and_single_record(case_run):
    case, run = case_run
    _, annual = _annual(run)
    years = [a.tax_year for a in annual]
    assert len(years) == len(set(years)), case
    assert years == list(range(years[0], years[0] + len(years))), (case, years)
    for a in annual:
        roll = a.loss_opening_keur - a.loss_expired_keur - a.loss_used_keur + a.loss_generated_keur
        assert abs(roll - a.loss_closing_keur) <= TOL, (case, a.tax_year, roll, a.loss_closing_keur)
        assert min(a.loss_opening_keur, a.loss_expired_keur, a.loss_used_keur,
                   a.loss_generated_keur, a.loss_closing_keur) >= -TOL, (case, a.tax_year)
    for prev, nxt in zip(annual, annual[1:]):
        assert abs(prev.loss_closing_keur - nxt.loss_opening_keur) <= TOL, (case, prev.tax_year)
    assert abs(annual[0].loss_opening_keur) <= TOL, (case, "no loss stock before the first tax year")


def test_every_surface_shows_the_same_projection_stocks_once_flows_once(case_run):
    from app.api.project_runner import _serialize_tax_schedule
    from app.services.clean_presentation_adapter import build_clean_waterfall_view
    from app.services.financial_core_evidence import build_financial_core_evidence

    case, run = case_run
    model, annual = _annual(run)
    by_year = {a.tax_year: a for a in annual}
    txb = {p.period_index: p for p in run.financial_statements_result.tax_bridge_periods}
    view = build_clean_waterfall_view(run)
    clean = {p.period: p for p in view.periods}
    prov = build_financial_core_evidence(run)["tax_provenance_v1"]
    prov_rows = {r["period_index"]: r for r in prov["periods"]}
    sched = _serialize_tax_schedule(view)
    sched_rows = {r["period"]: r for r in sched["periods"]}

    ledger = view.tax_loss_ledger
    assert ledger["status"] == "AVAILABLE" and ledger["rule"] == "TAX_YEAR_END_PERIOD_V1"
    # One record per tax year on every surface that carries the annual ledger, amounts copied unchanged.
    for payload in (ledger, prov["loss_ledger"], sched["annual_loss_ledger"]):
        recs = payload["years"]
        assert [r["tax_year"] for r in recs] == [a.tax_year for a in annual], case
        assert len({r["period_index"] for r in recs}) == len(recs), case
        for r in recs:
            a = by_year[r["tax_year"]]
            for key, attr in (("opening_keur", "loss_opening_keur"), ("expired_keur", "loss_expired_keur"),
                              ("used_keur", "loss_used_keur"), ("generated_keur", "loss_generated_keur"),
                              ("closing_keur", "loss_closing_keur")):
                assert abs(r[key] - getattr(a, attr)) <= 0.005 + TOL, (case, r["tax_year"], key)

    placed = {r["period_index"]: by_year[r["tax_year"]] for r in ledger["years"]}
    ends = {p.period_index: p.period_end for p in model.periods}
    for idx, a in placed.items():
        from datetime import timedelta
        # The closing stock appears on the period in which its tax year ends (TAX_YEAR_LAST_PERIOD rule);
        # a partial tax year with no period ending inside it falls back to the tax engine's largest-share period.
        own = [i for i in a.period_indices if (ends[i] - timedelta(days=1)).year == a.tax_year]
        assert idx == (max(own) if own else idx) and idx in a.period_indices, (case, a.tax_year, idx)

    for i, b in txb.items():
        stmt = (b.tax_loss_opening_keur, b.tax_loss_used_keur, b.tax_loss_closing_keur)
        if i in placed:
            a = placed[i]
            assert stmt == pytest.approx((a.loss_opening_keur, a.loss_used_keur, a.loss_closing_keur), abs=TOL)
        else:
            assert b.tax_loss_used_keur == 0.0 and b.tax_loss_opening_keur == b.tax_loss_closing_keur, (case, i)
        c = clean[i]
        assert (c.tax_loss_opening_audit_keur, c.tax_loss_used_audit_keur,
                c.tax_loss_closing_audit_keur) == pytest.approx(stmt, abs=TOL), (case, i, "clean view")
        r = prov_rows[i]
        assert (r["tax_loss_opening_audit_keur"], r["tax_loss_used_audit_keur"],
                r["tax_loss_closing_audit_keur"]) == pytest.approx(stmt, abs=TOL), (case, i, "provenance")
        s = sched_rows[i]
        assert (s["tax_loss_opening_audit_keur"], s["tax_loss_used_audit_keur"],
                s["tax_loss_closing_audit_keur"]) == tuple(round(v, 2) for v in stmt), (case, i, "tax_schedule")

    # Flow shown once: per-period used sums to the annual total on every surface.
    total_used = sum(a.loss_used_keur for a in annual)
    assert abs(sum(b.tax_loss_used_keur for b in txb.values()) - total_used) <= TOL, case
    assert abs(sum(c.tax_loss_used_audit_keur for c in clean.values()) - total_used) <= TOL, case
    assert abs(sum(r["tax_loss_used_audit_keur"] for r in prov_rows.values()) - total_used) <= TOL, case
    # Stocks are never summed: the final closing stock equals the last annual closing, not a column sum.
    last = max(txb)
    assert abs(txb[last].tax_loss_closing_keur - annual[-1].loss_closing_keur) <= TOL, case
    # Per-period continuity of the stock (no expiry in these fixtures; expiry is covered by the unit tests).
    assert not any(a.loss_expired_keur > TOL for a in annual), case
    ordered = [txb[i] for i in sorted(txb)]
    for p, n in zip(ordered, ordered[1:]):
        assert abs(p.tax_loss_closing_keur - n.tax_loss_opening_keur) <= TOL, (case, p.period_index)


def test_xlsx_and_financing_trace_read_the_persisted_tax_schedule_keys():
    """Both exporters read these exact persisted keys (no own ledger, no re-placement)."""
    from app.export.institutional_reporting_v2 import _TAX_SPECS
    import inspect
    from app.v2 import financing_trace_projection

    keys = {k for _, _, k, _ in _TAX_SPECS}
    ledger_keys = {"tax_loss_opening_audit_keur", "tax_loss_used_audit_keur", "tax_loss_closing_audit_keur"}
    assert ledger_keys <= keys
    src = inspect.getsource(financing_trace_projection.build_financing_trace)
    assert all(f'"{k}"' in src for k in ledger_keys)
    assert '"RuntimeResult.tax_schedule"' in src or "RuntimeResult.tax_schedule" in src


def test_raw_pinned_vectors_are_distinct_and_not_presented():
    """The native-pinned orchestrator audit vectors keep primary-calendar-year placement.

    In a straddling run they differ from the shared projection; they are documented as DISTINCT and
    UNRECONCILED and must not be what the statements show. This pins that the presentation does not silently fall
    back to them (and that nothing was re-pinned to make them agree).
    """
    run = run_clean_production(CASES["wind_midyear_shl_pik"]())   # straddling loss year under OD-1 B (2030 <- 2029 start)
    model = run.g2c_result.financing_result.project_model_result
    tc = model.tax_and_cfads
    raw = {i: (o, u, c) for i, o, u, c in zip(
        [p.period_index for p in model.periods], tc.tax_loss_opening_audit_keur,
        tc.tax_loss_used_audit_keur, tc.tax_loss_closing_audit_keur)}
    shown = {p.period_index: (p.tax_loss_opening_keur, p.tax_loss_used_keur, p.tax_loss_closing_keur)
             for p in run.financial_statements_result.tax_bridge_periods}
    differing = [i for i in shown if i in raw and raw[i] != pytest.approx(shown[i], abs=TOL)]
    assert differing, "straddling fixture must expose the raw-vector placement difference"
    # The generated loss year straddles a period boundary; its loss is missing from the raw closing stocks.
    _, annual = _annual(run)
    gen = max(a.loss_generated_keur for a in annual)
    assert gen > 1.0
    assert max(c for _, _, c in raw.values()) < gen - TOL


def test_statements_never_substitute_raw_vectors_when_no_annual_ledger(monkeypatch):
    """OD-4 A: without an annual ledger authority the canonical per-period loss rows are unavailable (named reason),
    never the raw primary-tax-year audit vectors."""
    import financial_engine.financial_statements as fs_pkg
    import app.services.production_financial_authority as authority
    from dataclasses import replace

    captured = {}
    real = fs_pkg.assemble_decision_complete_financial_statements

    def capture(g2c, inputs=None):
        captured["args"] = (g2c, inputs)
        return real(g2c, inputs)

    monkeypatch.setattr(fs_pkg, "assemble_decision_complete_financial_statements", capture)
    authority._POLICY_RUN_CACHE.clear()
    try:
        run_clean_production(CASES["wind_midyear_shl_pik"]())
    finally:
        authority._POLICY_RUN_CACHE.clear()
    g2c, inputs = captured["args"]
    fin = g2c.financing_result
    model = fin.project_model_result
    no_annual = replace(model, tax_and_cfads=replace(model.tax_and_cfads, annual_results=()))

    class _P:
        def __init__(self, base, **o):
            self._b, self._o = base, o

        def __getattr__(self, n):
            return self._o[n] if n in self._o else getattr(self._b, n)

    bad = _P(g2c, financing_result=_P(fin, project_model_result=no_annual))
    fs = real(bad, inputs)
    assert fs.unavailable_reasons["tax_loss_ledger"].startswith("TAX_LOSS_ANNUAL_LEDGER_UNAVAILABLE: ")
    assert all(p.tax_loss_closing_keur is None and p.tax_loss_opening_keur is None and p.tax_loss_used_keur is None
               for p in fs.tax_bridge_periods)


def test_financial_core_evidence_labels_the_loss_row_semantics():
    """OD-4 A: the persisted tax provenance names which placement its loss rows carry; the raw primary-tax-year
    vectors (no annual ledger on the result) are labelled unreconciled, never as the canonical projection."""
    from dataclasses import replace
    from types import SimpleNamespace
    from app.services.financial_core_evidence import _tax_provenance_evidence

    run = run_clean_production(CASES["wind_midyear_shl_pik"]())
    real = _tax_provenance_evidence(run)
    assert real["tax_loss_rows_semantics"] == "TAX_YEAR_END_PERIOD_V1" and "loss_ledger" in real
    model = run.g2c_result.financing_result.project_model_result
    stub_model = replace(model, tax_and_cfads=replace(model.tax_and_cfads, annual_results=()))
    stub = SimpleNamespace(g2c_result=SimpleNamespace(financing_result=SimpleNamespace(project_model_result=stub_model)))
    raw = _tax_provenance_evidence(stub)
    assert raw["tax_loss_rows_semantics"] == "RAW_PRIMARY_TAX_YEAR_AUDIT_VECTORS_UNRECONCILED"
    assert "loss_ledger" not in raw
