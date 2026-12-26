"""Message queue envelope wrapper."""

from __future__ import annotations

from typing import Any


def wrap_mq_message(topic: str, body: dict[str, Any], *, correlation_id: str = "") -> dict[str, Any]:
    return {"topic": topic, "correlation_id": correlation_id, "body": dict(body)}
