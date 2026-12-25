"""Fixed-window outbound quota enforcement for LedgerFlow."""

from __future__ import annotations

import math
import threading

from ledgerflow.config import LedgerFlowConfig
from ledgerflow.errors import QuotaExceededError
from ledgerflow.models import Account, QuotaRule, require_int_amount
from ledgerflow.storage import StorageBackend


class QuotaManager:
    """Enforces per-account outbound transaction count and amount limits.

    Evolution seam (M-01): ``_resolve_rule`` currently returns the single
    default rule for all accounts regardless of ``account.tier``.
    """

    def __init__(
        self,
        storage: StorageBackend,
        config: LedgerFlowConfig,
        *,
        default_rule: QuotaRule | None = None,
    ) -> None:
        self._storage = storage
        self._config = config
        self._lock = threading.RLock()
        self._default_rule = (
            default_rule
            if default_rule is not None
            else QuotaRule(
                name="default",
                window_seconds=config.quota_window_seconds,
                max_count=config.quota_max_count,
                max_amount=config.quota_max_amount,
            )
        )

    @property
    def default_rule(self) -> QuotaRule:
        return QuotaRule.from_dict(self._default_rule.to_dict())

    def _window_start(self, now: float, window_seconds: int) -> int:
        return int(math.floor(now / window_seconds)) * window_seconds

    def _resolve_rule(self, account: Account) -> QuotaRule:
        """Resolve the effective quota rule for ``account``.

        The base engine applies one shared default rule across all tiers.
        """
        _ = account.tier
        return self._default_rule

    def get_usage(self, account: Account, *, now: float | None = None) -> dict[str, int | str]:
        """Return current window usage and effective limits for ``account``."""
        effective_now = self._config.now() if now is None else float(now)
        rule = self._resolve_rule(account)
        win_start = self._window_start(effective_now, rule.window_seconds)
        with self._lock:
            used_count, used_amount = self._storage.get_quota_usage(account.account_id, win_start)
        return {
            "account_id": account.account_id,
            "tier": account.tier,
            "rule_name": rule.name,
            "window_start": win_start,
            "window_seconds": rule.window_seconds,
            "used_count": used_count,
            "max_count": rule.max_count,
            "used_amount": used_amount,
            "max_amount": rule.max_amount,
        }

    def check_available(
        self,
        account: Account,
        amount: int,
        *,
        now: float | None = None,
    ) -> tuple[QuotaRule, int, int, int]:
        """Validate outbound quota capacity without consuming usage.

        Returns ``(rule, window_start, used_count, used_amount)``.
        """
        require_int_amount(amount, "amount")
        effective_now = self._config.now() if now is None else float(now)
        rule = self._resolve_rule(account)
        win_start = self._window_start(effective_now, rule.window_seconds)

        with self._lock:
            used_count, used_amount = self._storage.get_quota_usage(account.account_id, win_start)
            if used_count + 1 > rule.max_count:
                raise QuotaExceededError(
                    f"Account '{account.account_id}' exceeded outbound count limit ({rule.max_count})",
                    details={
                        "account_id": account.account_id,
                        "limit_type": "count",
                        "rule_name": rule.name,
                        "used_count": used_count,
                        "max_count": rule.max_count,
                        "window_start": win_start,
                    },
                )
            if used_amount + amount > rule.max_amount:
                raise QuotaExceededError(
                    f"Account '{account.account_id}' exceeded outbound amount limit ({rule.max_amount})",
                    details={
                        "account_id": account.account_id,
                        "limit_type": "amount",
                        "rule_name": rule.name,
                        "used_amount": used_amount,
                        "requested_amount": amount,
                        "max_amount": rule.max_amount,
                        "window_start": win_start,
                    },
                )
            return rule, win_start, used_count, used_amount

    def consume(
        self,
        account: Account,
        amount: int,
        *,
        now: float | None = None,
    ) -> dict[str, int | str]:
        """Atomically verify capacity and consume one outbound quota slot."""
        with self._lock:
            rule, win_start, used_count, used_amount = self.check_available(
                account,
                amount,
                now=now,
            )
            new_count = used_count + 1
            new_amount = used_amount + amount
            self._storage.set_quota_usage(account.account_id, win_start, new_count, new_amount)
            return {
                "account_id": account.account_id,
                "rule_name": rule.name,
                "window_start": win_start,
                "used_count": new_count,
                "used_amount": new_amount,
            }
