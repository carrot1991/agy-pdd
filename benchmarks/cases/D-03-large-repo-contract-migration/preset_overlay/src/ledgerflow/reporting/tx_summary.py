"""Transaction volume and count summaries."""

from __future__ import annotations

from typing import Any

from ledgerflow.service import LedgerFlowService


def summarize_transactions(
    service: LedgerFlowService,
    *,
    account_id: str | None = None,
) -> dict[str, Any]:
    """Aggregate transaction counts and gross volume by type."""
    txs = service.ledger.list_transactions(account_id=account_id)
    by_type: dict[str, int] = {}
    volume_by_type: dict[str, int] = {}
    for tx in txs:
        by_type[tx.tx_type] = by_type.get(tx.tx_type, 0) + 1
        volume_by_type[tx.tx_type] = volume_by_type.get(tx.tx_type, 0) + tx.amount
    return {
        "total_count": len(txs),
        "counts": by_type,
        "volumes": volume_by_type,
    }
