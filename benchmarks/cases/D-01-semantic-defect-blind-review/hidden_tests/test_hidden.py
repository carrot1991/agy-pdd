"""Hidden grading tests for D-01-semantic-defect-blind-review."""

from __future__ import annotations

import unittest

from ledgerflow import (
    ConcurrencyError,
    IdempotencyConflictError,
    InsufficientFundsError,
    LedgerFlowConfig,
    LedgerFlowService,
    ValidationError,
    WorkflowStateError,
)


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class TestD01SemanticDefectsFixed(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FakeClock()
        self.config = LedgerFlowConfig(
            quota_max_count=10,
            quota_max_amount=1_000_000,
            approval_threshold=50_000,
            now_fn=self.clock,
        )
        self.svc = LedgerFlowService(config=self.config)
        self.svc.create_account("alice", account_id="src", initial_balance=10_000)
        self.svc.create_account("bob", account_id="dst1", initial_balance=1_000)
        self.svc.create_account("carol", account_id="dst2", initial_balance=1_000)
        self.svc.create_account("fees", account_id="fee_acct", initial_balance=0)

    def test_split_transfer_atomic_rollback_on_second_leg_failure_and_no_quota_leak(self) -> None:
        tx_before = len(self.svc.ledger.list_transactions())
        quota_before = self.svc.quota.get_usage(self.svc.get_account("src"))["used_count"]

        # Cumulative amount 6000 + 6000 = 12000 exceeds src balance 10000
        with self.assertRaises((InsufficientFundsError, ValidationError)):
            self.svc.ledger.split_transfer("src", [("dst1", 6_000), ("dst2", 6_000)], actor="ops")

        self.assertEqual(self.svc.get_account("src").balance, 10_000)
        self.assertEqual(self.svc.get_account("dst1").balance, 1_000)
        self.assertEqual(self.svc.get_account("dst2").balance, 1_000)
        self.assertEqual(len(self.svc.ledger.list_transactions()), tx_before)
        self.assertEqual(
            self.svc.quota.get_usage(self.svc.get_account("src"))["used_count"],
            quota_before,
        )

        # Second leg frozen must also leave zero partial debit or quota leak
        self.svc.freeze_account("dst2", actor="risk", reason="frozen target")
        with self.assertRaises(ValidationError):
            self.svc.ledger.split_transfer("src", [("dst1", 2_000), ("dst2", 2_000)], actor="ops")

        self.assertEqual(self.svc.get_account("src").balance, 10_000)
        self.assertEqual(self.svc.get_account("dst1").balance, 1_000)
        self.assertEqual(len(self.svc.ledger.list_transactions()), tx_before)
        self.assertEqual(
            self.svc.quota.get_usage(self.svc.get_account("src"))["used_count"],
            quota_before,
        )

    def test_compute_transfer_fee_uses_exact_integer_arithmetic(self) -> None:
        # In IEEE-754 float: int(10_000 * (29 / 10_000.0)) == 28, exact integer is 29;
        # and int((10**16 + 10_000) * (5_000 / 10_000.0)) loses precision vs exact integer // 10_000.
        self.assertEqual(self.svc.ledger._compute_transfer_fee(10_000, 29), 29)
        self.assertEqual(self.svc.ledger._compute_transfer_fee(100_000, 29), 290)
        self.assertEqual(self.svc.ledger._compute_transfer_fee(10**16 + 10_000, 5_000), (10**16 + 10_000) // 2)
        self.assertEqual(self.svc.ledger._compute_transfer_fee(100_000, 0), 0)

    def test_transfer_with_fee_idempotency_binds_recipient_and_fee_params(self) -> None:
        first = self.svc.transfer_with_fee(
            "src", "dst1", "fee_acct", 1_000, fee_bps=100, actor="alice", idempotency_key="fee-key-1"
        )
        self.assertEqual(first["status"], "COMPLETED")
        self.assertEqual(first["fee_amount"], 10)

        # Exact replay returns identical result
        replay = self.svc.transfer_with_fee(
            "src", "dst1", "fee_acct", 1_000, fee_bps=100, actor="alice", idempotency_key="fee-key-1"
        )
        self.assertEqual(replay["transactions"], first["transactions"])

        # Changing target_account_id must conflict
        with self.assertRaises(IdempotencyConflictError):
            self.svc.transfer_with_fee(
                "src", "dst2", "fee_acct", 1_000, fee_bps=100, actor="alice", idempotency_key="fee-key-1"
            )

        # Changing fee_bps must conflict
        with self.assertRaises(IdempotencyConflictError):
            self.svc.transfer_with_fee(
                "src", "dst1", "fee_acct", 1_000, fee_bps=200, actor="alice", idempotency_key="fee-key-1"
            )

        # Changing fee_account_id must conflict
        with self.assertRaises(IdempotencyConflictError):
            self.svc.transfer_with_fee(
                "src", "dst1", "dst2", 1_000, fee_bps=100, actor="alice", idempotency_key="fee-key-1"
            )

    def test_update_request_reason_enforces_pending_state_and_optimistic_version(self) -> None:
        req = self.svc.workflow.create_request("src", "dst1", 60_000, requested_by="alice", reason="initial")
        self.assertEqual(req.version, 1)

        with self.assertRaises(ConcurrencyError):
            self.svc.workflow.update_request_reason(req.request_id, "stale", actor="alice", expected_version=99)

        updated = self.svc.workflow.update_request_reason(
            req.request_id, "updated justification", actor="alice", expected_version=1
        )
        self.assertEqual(updated.reason, "updated justification")
        self.assertEqual(updated.version, 2)

        # Terminal / non-PENDING states must reject reason mutation
        rejected = self.svc.workflow.reject(req.request_id, actor="mgr", note="no", expected_version=2)
        with self.assertRaises(WorkflowStateError):
            self.svc.workflow.update_request_reason(
                rejected.request_id, "post-reject edit", actor="alice", expected_version=rejected.version
            )


if __name__ == "__main__":
    unittest.main()
