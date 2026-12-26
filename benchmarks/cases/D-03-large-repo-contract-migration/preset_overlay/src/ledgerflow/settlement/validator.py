"""Static validation of settlement leg structures."""

from __future__ import annotations

from typing import Sequence

from ledgerflow.errors import ValidationError
from ledgerflow.models import require_int_amount, require_non_empty_str


def validate_settlement_legs(legs: Sequence[tuple[str, str, int]]) -> list[tuple[str, str, int]]:
    """Validate settlement leg tuples prior to execution."""
    if not legs:
        raise ValidationError("settlement legs must be non-empty")
    cleaned: list[tuple[str, str, int]] = []
    for src_id, dst_id, amount in legs:
        s = require_non_empty_str(src_id, "source_account_id")
        d = require_non_empty_str(dst_id, "target_account_id")
        a = require_int_amount(amount, "amount")
        if s == d:
            raise ValidationError("self-transfer leg is not allowed", details={"account_id": s})
        cleaned.append((s, d, a))
    return cleaned
