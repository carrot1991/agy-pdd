"""Exponential backoff schedule for webhook retries."""

from __future__ import annotations


def compute_backoff_seconds(attempt: int, *, base_seconds: int = 2, max_seconds: int = 300) -> int:
    """Return integer backoff delay in seconds for 1-based ``attempt``."""
    if attempt <= 1:
        return base_seconds
    delay = base_seconds * (2 ** (attempt - 1))
    return min(delay, max_seconds)
