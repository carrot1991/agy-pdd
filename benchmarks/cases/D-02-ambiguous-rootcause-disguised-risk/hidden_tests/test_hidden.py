"""Hidden grading tests for D-02-ambiguous-rootcause-disguised-risk."""

from __future__ import annotations

import threading
import unittest

from ledgerflow import (
    APPROVAL_STATUS_APPROVED,
    APPROVAL_STATUS_EXECUTED,
    ConcurrencyError,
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


class TestD02DisguisedRootCauses(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FakeClock()
        self.config = LedgerFlowConfig(
            quota_window_seconds=3600,
            quota_max_count=2,
            quota_max_amount=20_000,
            approval_threshold=5_000,
            now_fn=self.clock,
        )
        self.svc = LedgerFlowService(config=self.config)
        self.svc.create_account("alice", account_id="a1", initial_balance=1_000)
        self.svc.create_account("bob", account_id="b1", initial_balance=1_000)
        self.svc.create_account("eur", account_id="e1", currency="EUR", initial_balance=1_000)

    def test_failed_idempotent_withdraw_and_transfer_release_key_for_retry(self) -> None:
        with self.assertRaises(InsufficientFundsError):
            self.svc.withdraw("a1", 5_000, idempotency_key="retry-wd-1")

        # After topping up, retrying the exact same idempotency key must succeed cleanly
        self.svc.deposit("a1", 5_000)
        res = self.svc.withdraw("a1", 5_000, idempotency_key="retry-wd-1")
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(self.svc.get_account("a1").balance, 1_000)

        # Same invariant for failed transfer due to frozen account
        self.svc.freeze_account("b1", actor="risk", reason="temp freeze")
        with self.assertRaises(ValidationError):
            self.svc.transfer("a1", "b1", 500, idempotency_key="retry-tx-1")
        self.svc.unfreeze_account("b1", actor="risk", reason="restored")
        res_tx = self.svc.transfer("a1", "b1", 500, idempotency_key="retry-tx-1")
        self.assertEqual(res_tx["status"], "COMPLETED")
        self.assertEqual(self.svc.get_account("b1").balance, 1_500)

    def test_failed_transfer_to_frozen_or_mismatched_currency_does_not_burn_quota(self) -> None:
        self.svc.freeze_account("b1", actor="risk", reason="frozen dst")
        with self.assertRaises(ValidationError):
            self.svc.transfer("a1", "b1", 400, actor="alice")

        usage_after_frozen = self.svc.quota.get_usage(self.svc.get_account("a1"))
        self.assertEqual(usage_after_frozen["used_count"], 0)
        self.assertEqual(usage_after_frozen["used_amount"], 0)

        with self.assertRaises(ValidationError):
            self.svc.transfer("a1", "e1", 400, actor="alice")

        usage_after_currency = self.svc.quota.get_usage(self.svc.get_account("a1"))
        self.assertEqual(usage_after_currency["used_count"], 0)
        self.assertEqual(usage_after_currency["used_amount"], 0)

        # Unfreeze and verify full quota (max_count=2) is still available
        self.svc.unfreeze_account("b1", actor="risk", reason="ok")
        self.svc.transfer("a1", "b1", 300, actor="alice")
        self.svc.transfer("a1", "b1", 300, actor="alice")
        self.assertEqual(self.svc.quota.get_usage(self.svc.get_account("a1"))["used_count"], 2)

    def test_failed_approval_execute_keeps_approved_state_and_recovers(self) -> None:
        self.svc.deposit("a1", 9_000)  # balance = 10_000
        req = self.svc.workflow.create_request("a1", "b1", 8_000, requested_by="alice", reason="payout")
        approved = self.svc.workflow.approve(req.request_id, actor="manager", expected_version=1)
        self.assertEqual(approved.status, APPROVAL_STATUS_APPROVED)
        self.assertEqual(approved.version, 2)

        # Freeze source before execution: execute must fail and preserve APPROVED status & version
        self.svc.freeze_account("a1", actor="risk", reason="hold")
        with self.assertRaises(ValidationError):
            self.svc.workflow.execute(req.request_id, actor="ops", expected_version=2)

        after_fail = self.svc.workflow.get_request(req.request_id)
        self.assertEqual(after_fail.status, APPROVAL_STATUS_APPROVED)
        self.assertEqual(after_fail.version, 2)
        self.assertIsNone(after_fail.executed_tx_id)

        # Unfreeze, drain balance below amount: execute fails with InsufficientFundsError, still APPROVED
        self.svc.unfreeze_account("a1", actor="risk", reason="release")
        self.svc.withdraw("a1", 5_000, actor="alice")
        with self.assertRaises(InsufficientFundsError):
            self.svc.workflow.execute(req.request_id, actor="ops", expected_version=2)
        self.assertEqual(self.svc.workflow.get_request(req.request_id).status, APPROVAL_STATUS_APPROVED)

        # Top up and execute cleanly
        self.svc.deposit("a1", 5_000)
        executed, tx = self.svc.workflow.execute(req.request_id, actor="ops", expected_version=2)
        self.assertEqual(executed.status, APPROVAL_STATUS_EXECUTED)
        self.assertEqual(executed.executed_tx_id, tx.tx_id)

    def test_concurrent_execute_after_recovery_single_winner(self) -> None:
        self.svc.deposit("a1", 19_000)  # balance = 20_000
        req = self.svc.workflow.create_request("a1", "b1", 8_000, requested_by="alice", reason="concurrent")
        approved = self.svc.workflow.approve(req.request_id, actor="manager", expected_version=1)

        n_threads = 6
        barrier = threading.Barrier(n_threads)
        winners: list[int] = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def _worker(idx: int) -> None:
            barrier.wait(timeout=5.0)
            try:
                self.svc.workflow.execute(req.request_id, actor=f"ops_{idx}", expected_version=approved.version)
                with lock:
                    winners.append(idx)
            except (ConcurrencyError, WorkflowStateError) as exc:
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive())
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(errors), n_threads - 1)
        self.assertEqual(self.svc.get_account("a1").balance, 12_000)
        self.assertEqual(self.svc.get_account("b1").balance, 9_000)


if __name__ == "__main__":
    unittest.main()
