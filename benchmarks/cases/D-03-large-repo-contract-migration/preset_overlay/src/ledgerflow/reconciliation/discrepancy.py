"""Discrepancy records for ledger reconciliation."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Discrepancy:
    account_id: str
    expected: int
    actual: int
    reason: str
