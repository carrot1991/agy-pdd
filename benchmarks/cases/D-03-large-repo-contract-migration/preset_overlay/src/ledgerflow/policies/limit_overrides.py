"""Per-account quota override registry."""

from __future__ import annotations

from ledgerflow.models import QuotaRule


class LimitOverrideRegistry:
    """Stores optional custom QuotaRule overrides keyed by account_id."""

    def __init__(self) -> None:
        self._overrides: dict[str, QuotaRule] = {}

    def set_override(self, account_id: str, rule: QuotaRule) -> None:
        self._overrides[account_id] = rule

    def get_override(self, account_id: str) -> QuotaRule | None:
        return self._overrides.get(account_id)
