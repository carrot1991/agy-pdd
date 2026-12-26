"""Net position calculation for settlement clearing."""

from __future__ import annotations

from typing import Sequence


def compute_net_positions(legs: Sequence[tuple[str, str, int]]) -> dict[str, int]:
    """Compute signed net integer delta per account across settlement legs."""
    net: dict[str, int] = {}
    for src_id, dst_id, amount in legs:
        net[src_id] = net.get(src_id, 0) - amount
        net[dst_id] = net.get(dst_id, 0) + amount
    return dict(sorted(net.items()))
