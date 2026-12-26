"""Tiered approval threshold resolver."""

from __future__ import annotations

from ledgerflow.models import ACCOUNT_TIER_ENTERPRISE, ACCOUNT_TIER_PREMIUM, Account


def effective_approval_threshold(account: Account, base_threshold: int) -> int:
    """Compute integer approval threshold scaled by account tier."""
    if account.tier == ACCOUNT_TIER_ENTERPRISE:
        return base_threshold * 5
    if account.tier == ACCOUNT_TIER_PREMIUM:
        return base_threshold * 2
    return base_threshold
