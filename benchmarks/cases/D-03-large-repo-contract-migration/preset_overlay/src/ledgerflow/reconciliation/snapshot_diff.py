"""Balance delta diffing between two account snapshots."""

from __future__ import annotations

from ledgerflow.models import Account


def diff_account_balances(before: list[Account], after: list[Account]) -> dict[str, int]:
    """Return per-account non-zero balance deltas between two snapshots."""
    b_map = {a.account_id: a.balance for a in before}
    a_map = {a.account_id: a.balance for a in after}
    deltas: dict[str, int] = {}
    for aid in sorted(set(b_map) | set(a_map)):
        delta = a_map.get(aid, 0) - b_map.get(aid, 0)
        if delta != 0:
            deltas[aid] = delta
    return deltas
