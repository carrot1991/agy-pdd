"""Integer basis-point settlement fee schedule."""

from __future__ import annotations

from ledgerflow.errors import ValidationError
from ledgerflow.models import require_int_amount


def calculate_bps_fee(amount: int, fee_bps: int) -> int:
    """Compute integer settlement fee using floor integer division."""
    clean_amount = require_int_amount(amount, "amount")
    if isinstance(fee_bps, bool) or not isinstance(fee_bps, int) or fee_bps < 0 or fee_bps > 10_000:
        raise ValidationError("fee_bps must be in [0, 10000]", details={"fee_bps": fee_bps})
    return (clean_amount * fee_bps) // 10_000
