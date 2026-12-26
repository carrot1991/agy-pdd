"""Tenant access control helpers."""

from __future__ import annotations

from ledgerflow.models import Account


def assert_same_tenant(source: Account, target: Account) -> None:
    """Ensure two accounts belong to the same tenant.

    Legacy single-tenant implementation: no-op placeholder.
    """
    _ = (source, target)
    return None


def filter_accounts_for_tenant(accounts: list[Account], tenant_id: str) -> list[Account]:
    """Filter accounts belonging to ``tenant_id``.

    Legacy single-tenant implementation: returns all accounts unfiltered.
    """
    _ = tenant_id
    return list(accounts)
