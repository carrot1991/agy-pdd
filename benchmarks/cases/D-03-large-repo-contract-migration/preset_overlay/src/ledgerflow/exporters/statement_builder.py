"""Account statement builder."""

from __future__ import annotations

from typing import Any

from ledgerflow.service import LedgerFlowService


def build_account_statement(
    service: LedgerFlowService,
    account_id: str,
    *,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Build a structured account statement.

    Legacy single-tenant implementation: does not validate ``tenant_id``
    and does not report ``held_amount`` / ``available_balance``.
    """
    _ = tenant_id
    acct = service.get_account(account_id)
    txs = service.ledger.list_transactions(account_id=account_id)
    return {
        "account_id": acct.account_id,
        "owner_id": acct.owner_id,
        "tenant_id": "default",
        "currency": acct.currency,
        "balance": acct.balance,
        "held_amount": 0,
        "available_balance": acct.balance,
        "transaction_count": len(txs),
    }
