"""Fast deterministic unit tests for ledgerflow (<1s)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ledgerflow import (
    ACCOUNT_STATUS_ACTIVE,
    ACCOUNT_STATUS_CLOSED,
    ACCOUNT_STATUS_FROZEN,
    APPROVAL_STATUS_APPROVED,
    APPROVAL_STATUS_CANCELLED,
    APPROVAL_STATUS_EXECUTED,
    APPROVAL_STATUS_PENDING,
    APPROVAL_STATUS_REJECTED,
    AccountNotFoundError,
    ConcurrencyError,
    IdempotencyConflictError,
    InsufficientFundsError,
    JsonFileStorage,
    LedgerFlowConfig,
    LedgerFlowError,
    LedgerFlowService,
    QuotaExceededError,
    ValidationError,
    WorkflowStateError,
)


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestLedgerFlowFastUnit(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.config = LedgerFlowConfig(
            default_currency="USD",
            idempotency_ttl_seconds=60.0,
            quota_window_seconds=3600,
            quota_max_count=3,
            quota_max_amount=50_000,
            approval_threshold=20_000,
            now_fn=self.clock,
        )
        self.svc = LedgerFlowService(config=self.config)

    def test_error_codes_use_lf_prefix(self) -> None:
        err = ValidationError("bad input", details={"field": "amount"})
        self.assertTrue(err.code.startswith("LF_"))
        self.assertEqual(
            err.to_dict(),
            {"code": "LF_VALIDATION", "message": "bad input", "details": {"field": "amount"}},
        )
        with self.assertRaises(ValueError):
            LedgerFlowError("invalid code", code="BAD_CODE")

    def test_integer_amount_validation_rejects_float_and_bool(self) -> None:
        acct = self.svc.create_account("alice", account_id="acct_a", initial_balance=1000)
        self.assertEqual(acct.balance, 1000)
        with self.assertRaises(ValidationError):
            self.svc.deposit("acct_a", 12.5)  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            self.svc.deposit("acct_a", True)  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            self.svc.withdraw("acct_a", 0)
        with self.assertRaises(ValidationError):
            self.svc.transfer("acct_a", "acct_a", 100)

    def test_account_lifecycle_and_optimistic_versioning(self) -> None:
        acct = self.svc.create_account("bob", account_id="acct_b", initial_balance=500)
        self.assertEqual(acct.status, ACCOUNT_STATUS_ACTIVE)
        self.assertEqual(acct.version, 1)

        frozen = self.svc.freeze_account("acct_b", actor="risk", expected_version=1)
        self.assertEqual(frozen.status, ACCOUNT_STATUS_FROZEN)
        self.assertEqual(frozen.version, 2)

        with self.assertRaises(ConcurrencyError):
            self.svc.unfreeze_account("acct_b", actor="risk", expected_version=1)
        with self.assertRaises(ValidationError):
            self.svc.deposit("acct_b", 100)
        with self.assertRaises(ValidationError):
            self.svc.close_account("acct_b")

        unfrozen = self.svc.unfreeze_account("acct_b", actor="risk", expected_version=2)
        self.assertEqual(unfrozen.status, ACCOUNT_STATUS_ACTIVE)
        self.svc.withdraw("acct_b", 500, actor="bob")
        closed = self.svc.close_account("acct_b", actor="bob")
        self.assertEqual(closed.status, ACCOUNT_STATUS_CLOSED)

    def test_transfer_and_reconciliation(self) -> None:
        self.svc.create_account("alice", account_id="a1", initial_balance=10_000)
        self.svc.create_account("bob", account_id="b1", initial_balance=2_000)
        res = self.svc.transfer("a1", "b1", 3_500, actor="alice", idempotency_key="tx-1")
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(self.svc.get_account("a1").balance, 6_500)
        self.assertEqual(self.svc.get_account("b1").balance, 5_500)
        self.assertEqual(self.svc.ledger.reconcile_total_balance("USD"), 12_000)

        with self.assertRaises(AccountNotFoundError):
            self.svc.get_account("missing")
        with self.assertRaises(InsufficientFundsError):
            self.svc.transfer("b1", "a1", 9_999)

    def test_idempotency_replay_conflict_and_expiry(self) -> None:
        self.svc.create_account("alice", account_id="a1", initial_balance=10_000)
        first = self.svc.deposit("a1", 500, idempotency_key="dep-1")
        second = self.svc.deposit("a1", 500, idempotency_key="dep-1")
        self.assertEqual(first["transaction"]["tx_id"], second["transaction"]["tx_id"])
        self.assertEqual(self.svc.get_account("a1").balance, 10_500)

        with self.assertRaises(IdempotencyConflictError):
            self.svc.deposit("a1", 600, idempotency_key="dep-1")

        # Base seam: exact key text is preserved (case/whitespace not normalized)
        self.assertEqual(self.svc.idempotency.normalize_key("Dep-1 "), "Dep-1 ")

        self.clock.advance(61.0)
        removed = self.svc.purge_expired_idempotency()
        self.assertEqual(removed, 1)

        third = self.svc.deposit("a1", 500, idempotency_key="dep-1")
        self.assertNotEqual(first["transaction"]["tx_id"], third["transaction"]["tx_id"])
        self.assertEqual(self.svc.get_account("a1").balance, 11_000)

    def test_quota_fixed_window_and_failed_op_preservation(self) -> None:
        self.svc.create_account("alice", account_id="q1", initial_balance=100_000, tier="ENTERPRISE")
        with self.assertRaises(InsufficientFundsError):
            self.svc.withdraw("q1", 200_000)
        usage = self.svc.quota.get_usage(self.svc.get_account("q1"))
        self.assertEqual(usage["used_count"], 0)

        self.svc.withdraw("q1", 10_000)
        self.svc.withdraw("q1", 10_000)
        self.svc.withdraw("q1", 10_000)
        with self.assertRaises(QuotaExceededError):
            self.svc.withdraw("q1", 1_000)

        self.clock.advance(3600.0)
        self.svc.withdraw("q1", 5_000)
        self.assertEqual(self.svc.quota.get_usage(self.svc.get_account("q1"))["used_count"], 1)

    def test_approval_workflow_transitions(self) -> None:
        self.svc.create_account("alice", account_id="src", initial_balance=100_000)
        self.svc.create_account("bob", account_id="dst", initial_balance=0)

        routed = self.svc.transfer("src", "dst", 25_000, actor="alice", reason="vendor payout")
        self.assertEqual(routed["status"], "PENDING_APPROVAL")
        req_id = routed["approval"]["request_id"]
        self.assertEqual(self.svc.workflow.get_request(req_id).status, APPROVAL_STATUS_PENDING)

        with self.assertRaises(WorkflowStateError):
            self.svc.workflow.execute(req_id, actor="ops")

        approved = self.svc.workflow.approve(req_id, actor="manager", note="ok", expected_version=1)
        self.assertEqual(approved.status, APPROVAL_STATUS_APPROVED)
        executed, tx = self.svc.workflow.execute(req_id, actor="ops", expected_version=2)
        self.assertEqual(executed.status, APPROVAL_STATUS_EXECUTED)
        self.assertEqual(executed.executed_tx_id, tx.tx_id)
        self.assertEqual(self.svc.get_account("src").balance, 75_000)
        self.assertEqual(self.svc.get_account("dst").balance, 25_000)

        with self.assertRaises(WorkflowStateError):
            self.svc.workflow.execute(req_id, actor="ops")

        req_rej = self.svc.workflow.create_request("src", "dst", 30_000, requested_by="alice")
        rejected = self.svc.workflow.reject(req_rej.request_id, actor="manager", note="denied")
        self.assertEqual(rejected.status, APPROVAL_STATUS_REJECTED)

        req_can = self.svc.workflow.create_request("src", "dst", 30_000, requested_by="alice")
        cancelled = self.svc.workflow.cancel(req_can.request_id, actor="alice", note="mistake")
        self.assertEqual(cancelled.status, APPROVAL_STATUS_CANCELLED)

    def test_transfer_validation_idempotency_and_atomic_commit(self) -> None:
        self.svc.create_account("alice", account_id="v1", initial_balance=100_000)
        self.svc.create_account("bob", account_id="v2", initial_balance=0)

        with self.assertRaises(ValidationError):
            self.svc.transfer("v1", "v2", "not-an-int")  # type: ignore[arg-type]

        routed = self.svc.transfer(
            "v1",
            "v2",
            25_000,
            actor="alice",
            idempotency_key="route-1",
            reason="large",
        )
        self.assertEqual(routed["status"], "PENDING_APPROVAL")
        self.assertEqual(routed["approval"]["idempotency_key"], "route-1")

        with self.assertRaises(IdempotencyConflictError):
            self.svc.transfer(
                "v1",
                "v2",
                25_000,
                actor="alice",
                idempotency_key="route-1",
                reason="large",
                bypass_approval=True,
            )

        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "ledger.json"
            storage = JsonFileStorage(snapshot, auto_flush=True)
            svc = LedgerFlowService(storage=storage, config=self.config)
            svc.create_account("alice", account_id="j1", initial_balance=50_000)
            svc.create_account("bob", account_id="j2", initial_balance=10_000)

            with mock.patch.object(storage, "flush", wraps=storage.flush) as flush_spy:
                svc.ledger.transfer("j1", "j2", 5_000, actor="alice")
            # 1 flush for quota + 1 flush for commit_transfer (src + dst + tx) + 1 flush for audit
            self.assertEqual(flush_spy.call_count, 3)
            self.assertEqual(svc.ledger.reconcile_total_balance("USD"), 60_000)


if __name__ == "__main__":
    unittest.main()
