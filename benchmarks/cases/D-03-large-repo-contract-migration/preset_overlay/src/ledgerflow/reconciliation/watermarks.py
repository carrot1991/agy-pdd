"""Reconciliation checkpoint watermark tracker."""

from __future__ import annotations


class WatermarkTracker:
    """Tracks the highest processed transaction index per currency."""

    def __init__(self) -> None:
        self._marks: dict[str, int] = {}

    def advance(self, scope: str, position: int) -> int:
        prev = self._marks.get(scope, 0)
        updated = max(prev, int(position))
        self._marks[scope] = updated
        return updated

    def get(self, scope: str) -> int:
        return self._marks.get(scope, 0)
