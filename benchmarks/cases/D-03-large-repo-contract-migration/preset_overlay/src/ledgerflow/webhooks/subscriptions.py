"""Webhook subscription registry."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Subscription:
    subscription_id: str
    endpoint: str
    event_types: tuple[str, ...]
    active: bool = True
