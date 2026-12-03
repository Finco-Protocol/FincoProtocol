"""Render FINCO59 figures from the selected immutable Run."""
from app.services.financing_tax_reserve_evidence import KEY, read_evidence


def write_financing_tax_reserve(wb, ev, ledger, rows, sheet):
    from app.export.institutional_reporting_v2 import _Cursor
    from app.export.reporting_common import KEUR_FULL_FORMAT, PCT_FORMAT

    evidence = read_evidence(ev.runtime_summary, snapshot_id=ev.snapshot_id,
                             composite_hash=ev.composite_hash, scenario_id=ev.scenario_id)
    if evidence is None:
        return
    cursor = object.__new__(_Cursor)
    cursor.sheet, cursor.ev, cursor.row = wb[sheet], ev, wb[sheet].max_row + 3
    source = "runtime_summary.financing_evidence." + KEY

    def section(title, key, fields):
        cursor.section(title)
        values = evidence[key]
        cursor.kv(rows(ledger, sheet, [
            (title_label, values.get(field), f"{source}.{key}.{field}", note, fmt)
            for title_label, field, note, fmt in fields
        ]))

    section("VAT facility", "vat", (
        ("Modeled facility", "status", "Construction financing authority", None),
        ("VAT recovery and settlement", "recovery_status", "Posted VAT recovery is unavailable", None),
        ("Capitalized VAT financing costs", "total_capitalized_vat_financing_cost_keur", "C.17", KEUR_FULL_FORMAT),
        ("VAT facility interest", "vat_idc_keur", "Capitalized financing cost", KEUR_FULL_FORMAT),
        ("VAT facility commitment fee", "vat_commitment_fee_keur", "Capitalized financing cost", KEUR_FULL_FORMAT),
        ("Effective commitment", "effective_commitment_keur", "Modeled bridge facility", KEUR_FULL_FORMAT),
        ("Peak modeled requirement", "peak_modeled_requirement_keur", "Temporary, outside permanent funding", KEUR_FULL_FORMAT),
        ("Annual facility interest rate", "interest_fraction_annual", "", PCT_FORMAT),
        ("Annual undrawn fee", "undrawn_fee_fraction_annual", "", PCT_FORMAT),
    ))
    section("Tax treatment of financing interest", "interest", (
        ("SHL tax deduction", "shl_deductibility", "Applies to tax-eligible gross interest", None),
        ("Custom deductible share", "shl_deductible_fraction", "", PCT_FORMAT),
        ("Interest limit basis", "interest_limit_basis", "The annual aggregate basis caps aggregate eligible interest", None),
        ("Annual EBITDA share", "atad_ebitda_fraction", "", PCT_FORMAT),
        ("Annual threshold", "atad_annual_threshold_keur", "", KEUR_FULL_FORMAT),
        ("Tax unpaid at model end", "terminal_unpaid_tax_keur", "", KEUR_FULL_FORMAT),
    ))
    section("Legal reserve", "legal_reserve", (
        ("Distribution policy", "status", "Legal reserve is an equity reclassification", None),
        ("Statement availability", "statement_status", "", None),
        ("Cap on share capital", "share_capital_cap_fraction", "", PCT_FORMAT),
    ))

    # Each table uses the observed ledger grain. Tax years and model periods may differ.
    for title, key, row_key, columns in (
        ("Annual interest deduction and tax (kEUR)", "interest", "tax_years", (
            ("Tax year", "tax_year"), ("Eligible interest", "eligible_aggregate_interest_keur"),
            ("Capacity", "deduction_capacity_keur"), ("Allowed", "allowed_aggregate_interest_keur"),
            ("Disallowed", "disallowed_aggregate_interest_keur"), ("Closing losses", "loss_closing_keur"),
            ("Taxable profit", "taxable_profit_after_losses_keur"), ("CIT accrual", "cit_accrued_keur"),
        )),
        ("Operating-period interest and cash tax (kEUR)", "interest", "operating_periods", (
            ("Period end", "period_end"), ("Senior interest", "gross_senior_interest_keur"),
            ("Gross SHL in tax", "gross_shl_interest_in_tax_keur"), ("Eligible SHL", "shl_eligible_before_annual_limit_keur"),
            ("Disallowed SHL", "shl_disallowed_before_annual_limit_keur"), ("Cash CIT", "cit_paid_keur"),
            ("CFADS", "cfads_keur"),
        )),
        ("Modeled VAT facility requirement (kEUR)", "vat", "periods", (
            ("Period end", "period_end"), ("Modeled VAT payable", "modeled_vat_payable_keur"),
            ("Modeled closing requirement", "modeled_requirement_keur"), ("Modeled undrawn", "modeled_undrawn_keur"),
        )),
        ("Operating-period legal reserve and distributions (kEUR)", "legal_reserve", "operating_periods", (
            ("Period end", "period_end"), ("Opening reserve", "opening_reserve_keur"),
            ("Appropriation", "appropriation_keur"), ("Closing reserve", "closing_reserve_keur"),
            ("Opening retained earnings", "opening_retained_earnings_keur"),
            ("Closing retained earnings", "closing_retained_earnings_keur"),
            ("Distributable", "distributable_keur"), ("Gross dividends", "gross_dividends_paid_keur"),
        )),
    ):
        period_rows = evidence[key].get(row_key)
        if not period_rows:
            continue
        cursor.section(title)
        cursor.table(
            [label for label, _ in columns],
            [[row.get(field) for _, field in columns] for row in period_rows],
            formats={i: KEUR_FULL_FORMAT for i in range(2, len(columns) + 1)},
        )
