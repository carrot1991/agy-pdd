"""Allowed currency whitelist policy."""

from __future__ import annotations

from ledgerflow.errors import ValidationError

DEFAULT_ALLOWED_CURRENCIES: tuple[str, ...] = ("USD", "EUR", "GBP", "CNY")


def require_supported_currency(currency: str, allowed: tuple[str, ...] = DEFAULT_ALLOWED_CURRENCIES) -> str:
    """Validate that a currency code is enabled by policy."""
    norm = currency.strip().upper()
    if norm not in allowed:
        raise ValidationError(f"Unsupported currency {norm!r}", details={"currency": norm})
    return norm
