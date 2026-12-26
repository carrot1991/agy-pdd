"""Deterministic integer risk scoring for outbound transfers."""

from __future__ import annotations

from ledgerflow.models import Account


def score_transfer_risk(account: Account, amount: int) -> int:
    """Return an integer risk score in [0, 100] based on balance ratio."""
    if account.balance <= 0 or amount >= account.balance:
        return 90
    if amount * 2 >= account.balance:
        return 60
    return 15
