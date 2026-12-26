"""Ledger balance and hold conservation checker."""

from __future__ import annotations

from typing import Any

from ledgerflow.service import LedgerFlowService


def verify_ledger_conservation(
    service: LedgerFlowService,
    *,
    currency: str = "USD",
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Verify ledger balance integrity for a currency (and optional tenant).

    Legacy single-tenant implementation: ignores ``tenant_id`` and reports zero holds.
    """
    _ = tenant_id
    target = currency.strip().upper()
    accounts = [a for a in service.list_accounts() if a.currency == target]
    total_balance = sum(a.balance for a in accounts)
    non_negative = all(a.balance >= 0 for a in accounts)
    return {
        "ok": non_negative,
        "currency": target,
        "account_count": len(accounts),
        "total_balance": total_balance,
        "total_held": 0,
    }
