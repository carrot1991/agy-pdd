"""In-memory webhook delivery dispatcher."""

from __future__ import annotations

from typing import Any, Callable


class WebhookDispatcher:
    """Delivers mapped webhook payloads to registered handlers."""

    def __init__(self) -> None:
        self._handlers: list[Callable[[dict[str, Any]], None]] = []

    def register(self, handler: Callable[[dict[str, Any]], None]) -> None:
        self._handlers.append(handler)

    def dispatch(self, payload: dict[str, Any]) -> int:
        delivered = 0
        for handler in self._handlers:
            handler(dict(payload))
            delivered += 1
        return delivered
