"""In-memory deterministic payout queue."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PayoutOrder:
    order_id: str
    source_account_id: str
    target_account_id: str
    amount: int


class PayoutQueue:
    """FIFO payout queue with deterministic inspection."""

    def __init__(self) -> None:
        self._items: list[PayoutOrder] = []

    def enqueue(self, order: PayoutOrder) -> None:
        self._items.append(order)

    def drain(self) -> list[PayoutOrder]:
        items = list(self._items)
        self._items.clear()
        return items

    def size(self) -> int:
        return len(self._items)
