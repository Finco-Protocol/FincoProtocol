# Model: open contracts after the yield-basis and unfunded-cash change

Status of this page: proposal for owner review. Nothing here is approved or active, and no feature switch changes with it.
All figures come from synthetic fixtures in `tests/`.

## 1. Tax payable at the end of the operating life

Fixture: `tests/test_wind_terminal_cash_statement_evidence.py` (mid-July COD, 25 % CIT, 13-day final period).

| Date | Event | kEUR |
|---|---|---:|
| 2052-06-30 | distribution of all available cash | 4,125.17 |
| 2052-06-30 | CIT accrued and unpaid | 423.98 |
| 2052-07-13 | CIT paid | 850.31 |
| 2052-07-13 | cash available before tax | 294.65 |
| 2052-07-13 | **first unfunded cash** | **555.65** |

The shortfall is the same with and without a shareholder loan. It is zero with zero CIT and with a 1 January COD.
It is a timing and cash-retention question; the fixture does not show a wrong tax charge.

| Option | Effect on this fixture |
|---|---|
| A. Keep cash back from the last full distribution | 2052-06-30 distribution 3,569.52 instead of 4,125.17 |
| B. Sponsor pays the amount in | 555.65 contribution on 2052-07-13 |
| C. Another contractual tax payment date | the date and the source of cash after operations must be specified |

Until one is approved the Run stays `FAIL`, and every selected-Run view shows the first unfunded date and amount.

## 2. Funding structures

Canonical means Run, saved history and export. Solar and Wind behave the same.

| Structure | State | What is missing |
|---|---|---|
| Senior + legal equity | canonical | - |
| Senior + legal equity + SHL | canonical | - |
| Legal equity + SHL, no Senior | refused: `ZERO_SENIOR_GEARING_NOT_SUPPORTED` | approved no-Senior mode; unlevered IDC, reserve, ratio and lock-up rules |
| Legal equity only | refused: `ZERO_SENIOR_GEARING_NOT_SUPPORTED` | same as above |
| Senior + Mezzanine + legal equity + SHL | preview only | approved canonical all-debt waterfall and coverage tests |

A no-Senior Run must report Senior ratios as not applicable, never zero, and must not create a nominal loan.

Acceptance for each new mode: sources equal uses on each funding date; every draw, service, tax and distribution reconciles
to cash; closing balance sheet within 0.01 kEUR; independent XIRR; late-funding and shortfall cases; archived Runs unchanged.

## 3. Assumptions that cannot be entered yet

| Topic | Today | Contract needed |
|---|---|---|
| Seasonal production | annual hours prorated by calendar days | 12 non-negative shares totalling 100 %, day-prorated in partial months, no silent renormalisation, flat default unchanged |
| Lender price case | the lender case changes yield (P50/P90), not price | separate saved lender price curve, used for sizing only |
| Cost step in a given year | one yearly inflation rate per OPEX line | dated amounts per line, with indexation base |
| Useful life per CAPEX line | life follows the asset class; a stored line-life attribute is not read by the Run | Run-bound life per line, with book and tax use stated |
| Draw order in construction | the released Senior and sponsor timing policies | sponsor-first drawdown with its own interest and commitment-fee test |
| Tax year and payment month | calendar tax year with the released payment timing | tax-year end and payment date as explicit inputs |

A comparison with another model is not like for like while one of these rows differs. The first differing row must be named.

## 4. Storage

FIN-002 remains a diagnostic. The Storage rollout gate and its reserve requirement are unchanged.
