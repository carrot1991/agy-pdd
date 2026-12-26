"""HMAC-SHA256 webhook payload signing."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any


def sign_webhook_payload(payload: dict[str, Any], signing_key: str) -> str:
    """Compute a deterministic hex HMAC-SHA256 digest for a webhook payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hmac.new(signing_key.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
