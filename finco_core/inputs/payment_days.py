"""Days until revenue is collected and operating cost is paid, as a project input."""
from __future__ import annotations

from dataclasses import dataclass

PAYMENT_DAYS_METHOD_ID = "COLLECTION_PAYMENT_DAYS_V1"
MAX_DAYS = 365


@dataclass(frozen=True)
class PaymentDays:
    collect: int
    pay: int
    resolved: bool = False            # set by the calculation that also sizes the loan with these days, never by a user

    def __post_init__(self) -> None:
        for name in ("collect", "pay"):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= MAX_DAYS:
                raise ValueError(f"PAYMENT_DAYS_INVALID: {name} must be a whole number of days from 0 to {MAX_DAYS}")


__all__ = ["MAX_DAYS", "PAYMENT_DAYS_METHOD_ID", "PaymentDays"]
