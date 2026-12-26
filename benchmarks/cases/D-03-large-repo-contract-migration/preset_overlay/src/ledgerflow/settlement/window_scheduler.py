"""Settlement cutoff window calculation."""

from __future__ import annotations

import math


def compute_settlement_bucket(timestamp: float, window_seconds: int = 3600) -> int:
    """Map an epoch timestamp to the start of its settlement window."""
    return int(math.floor(timestamp / window_seconds)) * window_seconds
