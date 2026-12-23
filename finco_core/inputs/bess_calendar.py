"""The native battery contract of either method of battery hours; see ``domain/bess/calendar_v2.py``."""
import json
from dataclasses import replace

from domain.bess.calendar_v2 import (
    SETTLE_BEFORE_PERIOD_END_DAY, SETTLE_THROUGH_PERIOD_END_DAY, _dumps, _loads, parse_configuration,
)
from finco_core.inputs.bess_native import NativeBessContract, parse_native_contract as _parse


def _of_this_method(raw):
    """The document when it asks for the last day to be included, else None."""
    obj = _loads(raw) if isinstance(raw, str) and len(raw.encode()) <= 2_001_000 else None
    plan = obj.get("configuration") if isinstance(obj, dict) else None
    return obj if isinstance(plan, dict) and plan.get("settlement_policy") == SETTLE_THROUGH_PERIOD_END_DAY else None


def with_earlier_limits(raw: str) -> str:
    """The contract as the unchanged engine reads it. Its end is already the end of the last day."""
    obj = json.loads(raw)
    return _dumps({**obj, "configuration": {**obj["configuration"], "settlement_policy": SETTLE_BEFORE_PERIOD_END_DAY}})


def parse_native_contract(raw: str) -> NativeBessContract:
    obj = _of_this_method(raw)
    if obj is None:
        return _parse(raw)
    config = parse_configuration(json.dumps(obj["configuration"], separators=(",", ":"), allow_nan=False))
    checked = _parse(json.dumps({**obj, "configuration": {**obj["configuration"], "settlement_policy": SETTLE_BEFORE_PERIOD_END_DAY}},
                                allow_nan=False))
    document = {**json.loads(checked.canonical_json), "configuration": json.loads(config.canonical_json)}
    return replace(checked, configuration=config, canonical_json=_dumps(document))
