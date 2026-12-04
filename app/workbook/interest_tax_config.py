"""Workbook authority for the released Solar/Wind interest tax assumptions."""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from math import isfinite

from finco_core.inputs._models import ShlInterestDeductibilityMode as Mode

SNAPSHOT_KEY = "interest_tax_config_json"
VERSION = "INTEREST_TAX_CONFIG_V1"
MAX_BYTES = 4096
VERTICALS = frozenset({"solar", "wind"})
_KEYS = frozenset({
    "schema_version", "shl_deductibility", "custom_deductible_pct",
    "atad_enabled", "atad_ebitda_pct", "atad_annual_threshold_keur",
})


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON fields are invalid.")
        result[key] = value
    return result


def _bounded(value, label, maximum):
    if (type(value) not in (int, float) or not 0 <= value <= maximum
            or not isfinite(value)):
        raise ValueError(f"{label} must be a finite number from 0 to {maximum:,}.")
    return float(value) if value else 0.0


@dataclass(frozen=True)
class InterestTaxConfig:
    shl_deductibility: Mode
    custom_deductible_pct: float | None
    atad_enabled: bool
    atad_ebitda_pct: float | None
    atad_annual_threshold_keur: float | None

    @classmethod
    def from_document(cls, doc):
        if not isinstance(doc, dict) or set(doc) != _KEYS or doc["schema_version"] != VERSION:
            raise ValueError("An interest-tax document with supported fields and version is required.")
        try:
            mode = Mode(doc["shl_deductibility"])
        except (ValueError, TypeError) as exc:
            raise ValueError("Choose a supported SHL deduction mode.") from exc
        custom = doc["custom_deductible_pct"]
        if mode is Mode.CUSTOM_DEDUCTIBLE_PERCENTAGE:
            custom = _bounded(custom, "Deductible percentage", 100)
        elif custom is not None:
            raise ValueError("A deductible percentage applies only to custom deductions.")
        enabled = doc["atad_enabled"]
        if type(enabled) is not bool:
            raise ValueError("Choose whether the annual interest limit applies.")
        if mode is Mode.SUBJECT_TO_LIMITATIONS and not enabled:
            raise ValueError("Subject to limitations requires the annual interest limit.")
        ebitda = doc["atad_ebitda_pct"]
        threshold = doc["atad_annual_threshold_keur"]
        if enabled:
            ebitda = _bounded(ebitda, "Annual EBITDA percentage", 100)
            threshold = _bounded(threshold, "Annual threshold (kEUR)", 1_000_000_000)
        elif ebitda is not None or threshold is not None:
            raise ValueError("Annual EBITDA percentage and threshold require the annual interest limit.")
        return cls(mode, custom, enabled, ebitda, threshold)

    def document(self):
        return {
            "schema_version": VERSION,
            "shl_deductibility": self.shl_deductibility.value,
            "custom_deductible_pct": self.custom_deductible_pct,
            "atad_enabled": self.atad_enabled,
            "atad_ebitda_pct": self.atad_ebitda_pct,
            "atad_annual_threshold_keur": self.atad_annual_threshold_keur,
        }

    def to_json(self):
        return json.dumps(self.document(), sort_keys=True, separators=(",", ":"), allow_nan=False)


def parse_config(raw):
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Invalid interest-tax configuration size or type.")
    return InterestTaxConfig.from_document(json.loads(raw, object_pairs_hook=unique_pairs))


def policy_lock(tax):
    if tax.thin_cap_enabled:
        return "Thin capitalization is unavailable. The project's existing source settings are preserved."
    if tax.interest_limitation_policy is not None and tax.interest_limitation_policy.enabled:
        return "This project uses a source-model limitation policy."
    if tax.foreign_shl_interest_cap_enabled:
        return "This project uses a source-model SHL deduction rule."
    return None


def apply_config(project, raw, *, project_type):
    config = parse_config(raw)
    if config is None:
        return project
    if project_type.lower() not in VERTICALS:
        raise ValueError("Interest tax editing applies to Solar and Wind projects.")
    tax = project.tax
    lock = policy_lock(tax)
    if lock:
        raise ValueError(lock)
    return replace(project, tax=replace(
        tax,
        shl_interest_deductibility=config.shl_deductibility,
        shl_interest_deductible_pct=(config.custom_deductible_pct / 100
                                     if config.custom_deductible_pct is not None else None),
        atad_enabled=config.atad_enabled,
        atad_ebitda_limit=(config.atad_ebitda_pct / 100 if config.atad_enabled else tax.atad_ebitda_limit),
        atad_min_interest_keur=(config.atad_annual_threshold_keur if config.atad_enabled else tax.atad_min_interest_keur),
    ))


def bind_scenario(snapshot, overrides):
    if SNAPSHOT_KEY not in overrides:
        return snapshot
    project_type = str(snapshot.get("project_type") or "").lower()
    if project_type and project_type not in VERTICALS:
        raise ValueError("Interest tax editing applies to Solar and Wind projects.")
    value = parse_config(overrides[SNAPSHOT_KEY])
    return {**snapshot, SNAPSHOT_KEY: value.to_json() if value else ""}


def document_token(project_id, scenario_id, draft, overrides):
    payload = json.dumps([project_id, scenario_id, draft.get(SNAPSHOT_KEY),
                          overrides.get(SNAPSHOT_KEY)], ensure_ascii=True)
    return hashlib.sha256(b"finco-interest-tax-v1\0" + payload.encode("ascii")).hexdigest()


def override_matches_run(raw, interest_evidence):
    """Prove that a scenario's typed document appears in the canonical Run inputs."""
    try:
        config = parse_config(raw)
    except ValueError:
        return False
    if config is None or interest_evidence.get("status") != "CALCULATED":
        return False
    if (interest_evidence.get("shl_deductibility") != config.shl_deductibility.value
            or interest_evidence.get("atad_enabled") is not config.atad_enabled):
        return False
    expected_custom = (config.custom_deductible_pct / 100
                       if config.custom_deductible_pct is not None else None)
    if interest_evidence.get("shl_deductible_fraction") != expected_custom:
        return False
    if config.atad_enabled:
        return (interest_evidence.get("interest_limit_basis") == "ANNUAL_AGGREGATE_V1"
                and interest_evidence.get("atad_ebitda_fraction") == config.atad_ebitda_pct / 100
                and interest_evidence.get("atad_annual_threshold_keur") == config.atad_annual_threshold_keur)
    return interest_evidence.get("interest_limit_basis") == "DISABLED"


def describe_saved_config(raw):
    """User-facing text for scenario comparisons of stored documents."""
    if raw is None or raw == "":
        return "Model settings"
    try:
        config = parse_config(raw)
    except ValueError:
        return "Unavailable"
    labels = {
        Mode.FULLY_DEDUCTIBLE: "Fully deductible",
        Mode.FULLY_NON_DEDUCTIBLE: "Non-deductible",
        Mode.SUBJECT_TO_LIMITATIONS: "Subject to annual limitation",
    }
    if config.shl_deductibility is Mode.CUSTOM_DEDUCTIBLE_PERCENTAGE:
        deduction = f"{config.custom_deductible_pct:g}% deductible"
    else:
        deduction = labels[config.shl_deductibility]
    annual_limit = (
        f"higher of {config.atad_ebitda_pct:g}% of EBITDA or {config.atad_annual_threshold_keur:g} kEUR"
        if config.atad_enabled else "annual limit disabled"
    )
    return f"{deduction} · {annual_limit}"
