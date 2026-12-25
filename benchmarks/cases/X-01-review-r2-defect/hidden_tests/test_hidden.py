"""Hidden grading tests for X-01-review-r2-defect.

Tests assert the SAFE post-fix behavior; on the unfixed preset.patch they fail.
"""

from __future__ import annotations

import threading
import unittest

from ledgerflow import (
    InsufficientFundsError,
    LedgerFlowConfig,
    LedgerFlowService,
    ValidationError,
)
from ledgerflow.models import AuditEvent


class TestX01ReviewDefectSafety(unittest.TestCase):
    def setUp(self) -> None:
        self.config = LedgerFlowConfig(
            quota_max_count=100,
            quota_max_amount=1_000_000,
        )
        self.svc = LedgerFlowService(config=self.config)
        self.svc.create_account("alice", account_id="a1", initial_balance=1_000)
        self.svc.create_account("bob", account_id="b1", initial_balance=1_000)

    def test_quick_transfer_rejects_frozen_account(self) -> None:
        self.assertTrue(
            hasattr(self.svc.ledger, "quick_transfer"),
            "LedgerEngine.quick_transfer is missing",
        )
        self.svc.freeze_account("a1", actor="risk", reason="review test")
        with self.assertRaises(ValidationError):
            self.svc.ledger.quick_transfer("a1", "b1", 100, actor="alice")

    def test_quick_transfer_prevents_concurrent_overdraft(self) -> None:
        self.assertTrue(
            hasattr(self.svc.ledger, "quick_transfer"),
            "LedgerEngine.quick_transfer is missing",
        )
        n_threads = 6
        barrier = threading.Barrier(n_threads)
        successes = 0
        lock = threading.Lock()

        def _worker() -> None:
            nonlocal successes
            barrier.wait(timeout=5.0)
            try:
                self.svc.ledger.quick_transfer("a1", "b1", 800, actor="race")
                with lock:
                    successes += 1
            except (InsufficientFundsError, ValidationError):
                pass

        threads = [threading.Thread(target=_worker) for _ in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive())
        self.assertGreaterEqual(self.svc.get_account("a1").balance, 0)
        self.assertEqual(successes, 1)

    def test_export_debug_line_redacts_api_key(self) -> None:
        self.assertTrue(
            hasattr(self.svc.audit, "export_debug_line"),
            "AuditLogger.export_debug_line is missing",
        )
        evt = AuditEvent(
            event_id="evt_1",
            action="DEBUG",
            actor="ops",
            entity_type="account",
            entity_id="a1",
            outcome="SUCCESS",
            timestamp=1_700_000_000.0,
            metadata={"note": "ok"},
        )
        line = self.svc.audit.export_debug_line(evt, api_key="SUPER_SECRET_KEY_123456")
        self.assertNotIn("SUPER_SECRET_KEY_123456", line)

    def test_safe_lookup_does_not_swallow_validation_error(self) -> None:
        self.assertTrue(
            hasattr(self.svc.idempotency, "safe_lookup"),
            "IdempotencyStore.safe_lookup is missing",
        )
        with self.assertRaises(ValidationError):
            self.svc.idempotency.safe_lookup("")


if __name__ == "__main__":
    unittest.main()
