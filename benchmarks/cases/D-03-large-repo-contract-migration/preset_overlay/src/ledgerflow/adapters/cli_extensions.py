"""Auxiliary formatting helpers for CLI extensions."""

from __future__ import annotations

from ledgerflow.models import Account


def format_account_line(account: Account) -> str:
    return f"{account.account_id} ({account.currency}): balance={account.balance} status={account.status}"
