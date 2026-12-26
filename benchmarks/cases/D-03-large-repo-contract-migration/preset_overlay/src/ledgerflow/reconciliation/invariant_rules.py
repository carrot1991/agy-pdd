"""Reusable numerical invariants for reconciliation."""

from __future__ import annotations

from ledgerflow.models import Account


def has_non_negative_balances(accounts: list[Account]) -> bool:
    """Return True when every account carries a non-negative integer balance."""
    return all(acct.balance >= 0 for acct in accounts)
