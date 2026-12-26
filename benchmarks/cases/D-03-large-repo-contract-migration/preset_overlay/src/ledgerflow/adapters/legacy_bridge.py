"""Legacy v1 snapshot field normalizer."""

from __future__ import annotations

from typing import Any


def normalize_legacy_account_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Ensure optional v1 account fields exist before hydration."""
    out = dict(raw)
    out.setdefault("currency", "USD")
    out.setdefault("metadata", {})
    return out
