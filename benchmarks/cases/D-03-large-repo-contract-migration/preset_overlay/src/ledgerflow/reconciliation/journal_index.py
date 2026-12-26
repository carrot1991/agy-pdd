"""In-memory transaction index by account."""

from __future__ import annotations

from ledgerflow.models import Transaction


def index_transactions_by_account(transactions: list[Transaction]) -> dict[str, list[Transaction]]:
    """Group transactions by participating source and target account IDs."""
    index: dict[str, list[Transaction]] = {}
    for tx in transactions:
        if tx.source_account_id:
            index.setdefault(tx.source_account_id, []).append(tx)
        if tx.target_account_id and tx.target_account_id != tx.source_account_id:
            index.setdefault(tx.target_account_id, []).append(tx)
    return index
