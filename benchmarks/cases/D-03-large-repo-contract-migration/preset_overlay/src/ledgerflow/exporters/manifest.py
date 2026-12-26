"""SHA-256 export manifest builder."""

from __future__ import annotations

import hashlib


def compute_content_digest(content: str) -> str:
    """Compute SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()
