"""Balance sheet aggregation across ledger accounts."""

from __future__ import annotations

from typing import Any

from ledgerflow.service import LedgerFlowService


def build_balance_sheet(
    service: LedgerFlowService,
    *,
    currency: str = "USD",
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Build a currency-scoped balance sheet summary.

    Legacy single-tenant implementation: ignores ``tenant_id`` and treats
    all balance as available without accounting for active fund holds.
    """
    _ = tenant_id
    target = currency.strip().upper()
    accounts = [a for a in service.list_accounts() if a.currency == target]
    total_balance = sum(a.balance for a in accounts)
    return {
        "currency": target,
        "account_count": len(accounts),
        "total_balance": total_balance,
        "total_held": 0,
        "total_available": total_balance,
    }
