"""Bilateral netting utilities."""

from __future__ import annotations

from typing import Sequence


def net_bilateral_flows(
    legs: Sequence[tuple[str, str, int]],
) -> list[tuple[str, str, int]]:
    """Collapse opposite flows between the same account pair into a single net leg."""
    pair_totals: dict[tuple[str, str], int] = {}
    for src_id, dst_id, amount in legs:
        lo, hi = (src_id, dst_id) if src_id < dst_id else (dst_id, src_id)
        sign = 1 if src_id == lo else -1
        pair_totals[(lo, hi)] = pair_totals.get((lo, hi), 0) + sign * amount
    out: list[tuple[str, str, int]] = []
    for (lo, hi), delta in sorted(pair_totals.items()):
        if delta > 0:
            out.append((lo, hi, delta))
        elif delta < 0:
            out.append((hi, lo, -delta))
    return out
