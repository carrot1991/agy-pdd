"""Event-type webhook routing table."""

from __future__ import annotations


class WebhookRouter:
    """Maps event type prefixes to destination endpoint URLs."""

    def __init__(self) -> None:
        self._routes: dict[str, list[str]] = {}

    def add_route(self, event_prefix: str, endpoint: str) -> None:
        self._routes.setdefault(event_prefix, []).append(endpoint)

    def match(self, event_type: str) -> list[str]:
        matched: list[str] = []
        for prefix, endpoints in sorted(self._routes.items()):
            if event_type.startswith(prefix):
                matched.extend(endpoints)
        return matched
