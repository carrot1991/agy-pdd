"""Configuration container and deterministic helpers for LedgerFlow."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from ledgerflow.errors import ValidationError

NowFn = Callable[[], float]


def default_now() -> float:
    """Return current Unix timestamp in seconds."""
    return time.time()


def _validate_positive_int(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError(
            f"{field_name} must be a positive integer",
            details={"field": field_name, "value": repr(value)},
        )


def _validate_non_negative_int(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError(
            f"{field_name} must be a non-negative integer",
            details={"field": field_name, "value": repr(value)},
        )


@dataclass
class LedgerFlowConfig:
    """Runtime settings for LedgerFlowService and its collaborating modules.

    All monetary values are integer minor units (cents).
    """

    default_currency: str = "USD"
    idempotency_ttl_seconds: float = 3600.0
    quota_window_seconds: int = 86400
    quota_max_count: int = 100
    quota_max_amount: int = 1_000_000
    approval_threshold: int = 100_000
    max_audit_events: int = 10_000
    now_fn: NowFn = field(default=default_now, repr=False, compare=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.default_currency, str)
            or len(self.default_currency.strip()) != 3
            or not self.default_currency.strip().isalpha()
        ):
            raise ValidationError(
                "default_currency must be a 3-letter currency code",
                details={"default_currency": self.default_currency},
            )
        self.default_currency = self.default_currency.strip().upper()
        if (
            isinstance(self.idempotency_ttl_seconds, bool)
            or not isinstance(self.idempotency_ttl_seconds, (int, float))
            or self.idempotency_ttl_seconds <= 0
        ):
            raise ValidationError(
                "idempotency_ttl_seconds must be a positive number",
                details={"idempotency_ttl_seconds": self.idempotency_ttl_seconds},
            )
        _validate_positive_int(self.quota_window_seconds, "quota_window_seconds")
        _validate_positive_int(self.quota_max_count, "quota_max_count")
        _validate_positive_int(self.quota_max_amount, "quota_max_amount")
        _validate_non_negative_int(self.approval_threshold, "approval_threshold")
        _validate_positive_int(self.max_audit_events, "max_audit_events")
        if not callable(self.now_fn):
            raise ValidationError("now_fn must be callable")

    def now(self) -> float:
        """Read the current epoch timestamp using the configured clock."""
        return float(self.now_fn())
