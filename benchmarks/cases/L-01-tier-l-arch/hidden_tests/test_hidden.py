"""Hidden grading tests for L-01-tier-l-arch."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from ledgerflow import (
    APPROVAL_STATUS_APPROVED,
    APPROVAL_STATUS_EXECUTED,
    ConcurrencyError,
    JsonFileStorage,
    LedgerFlowConfig,
    LedgerFlowService,
    StorageError,
    WorkflowStateError,
)
from ledgerflow import models as lf_models


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += seconds


class TestL01ArchitectureAndConcurrency(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FakeClock()
        self.config = LedgerFlowConfig(
            quota_max_count=1000,
            quota_max_amount=10_000_000,
            approval_threshold=10_000,
            now_fn=self.clock,
        )
        self.svc = LedgerFlowService(config=self.config)
        self.svc.create_account("alice", account_id="acct_a", initial_balance=200_000)
        self.svc.create_account("bob", account_id="acct_b", initial_balance=200_000)

    def test_expired_status_constant_and_config_ttl(self) -> None:
        self.assertTrue(hasattr(lf_models, "APPROVAL_STATUS_EXPIRED"))
        expired_const = getattr(lf_models, "APPROVAL_STATUS_EXPIRED")
        self.assertEqual(expired_const, "EXPIRED")
        self.assertIn(expired_const, lf_models.VALID_APPROVAL_STATUSES)
        self.assertTrue(hasattr(self.config, "approval_ttl_seconds"))
        self.assertGreater(self.config.approval_ttl_seconds, 0)

    def test_separation_of_duties(self) -> None:
        req = self.svc.workflow.create_request("acct_a", "acct_b", 50_000, requested_by="alice")
        with self.assertRaises(WorkflowStateError):
            self.svc.workflow.approve(req.request_id, actor="alice", note="self-approve")
        with self.assertRaises(WorkflowStateError):
            self.svc.workflow.reject(req.request_id, actor="alice", note="self-reject")
        # Requester may still cancel.
        cancelled = self.svc.workflow.cancel(req.request_id, actor="alice", note="withdraw request")
        self.assertEqual(cancelled.status, "CANCELLED")

    def test_pending_ttl_expiration(self) -> None:
        cfg = LedgerFlowConfig(
            approval_threshold=10_000,
            approval_ttl_seconds=120.0,
            now_fn=self.clock,
        )
        svc = LedgerFlowService(config=cfg)
        svc.create_account("alice", account_id="a1", initial_balance=100_000)
        svc.create_account("bob", account_id="b1", initial_balance=0)

        r1 = svc.workflow.create_request("a1", "b1", 20_000, requested_by="alice")
        r2 = svc.workflow.create_request("a1", "b1", 20_000, requested_by="alice")
        self.assertEqual(r1.expires_at, r1.created_at + 120.0)

        self.clock.advance(120.0)
        expired_count = svc.workflow.expire_stale()
        self.assertEqual(expired_count, 2)
        self.assertEqual(svc.workflow.get_request(r1.request_id).status, "EXPIRED")
        self.assertEqual(svc.workflow.get_request(r2.request_id).status, "EXPIRED")

        with self.assertRaises(WorkflowStateError):
            svc.workflow.approve(r1.request_id, actor="manager")

    def test_concurrent_approve_and_execute_single_winner(self) -> None:
        req = self.svc.workflow.create_request("acct_a", "acct_b", 50_000, requested_by="alice")
        n_threads = 6
        barrier_approve = threading.Barrier(n_threads)
        approve_ok: list[int] = []
        approve_err: list[Exception] = []
        lock = threading.Lock()

        def _do_approve(idx: int) -> None:
            barrier_approve.wait(timeout=5.0)
            try:
                self.svc.workflow.approve(req.request_id, actor=f"mgr_{idx}", expected_version=1)
                with lock:
                    approve_ok.append(idx)
            except (ConcurrencyError, WorkflowStateError) as exc:
                with lock:
                    approve_err.append(exc)

        threads = [threading.Thread(target=_do_approve, args=(i,)) for i in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive())
        self.assertEqual(len(approve_ok), 1)
        self.assertEqual(len(approve_err), n_threads - 1)
        self.assertEqual(self.svc.workflow.get_request(req.request_id).status, APPROVAL_STATUS_APPROVED)

        barrier_exec = threading.Barrier(n_threads)
        exec_ok: list[int] = []
        exec_err: list[Exception] = []

        def _do_exec(idx: int) -> None:
            barrier_exec.wait(timeout=5.0)
            try:
                self.svc.workflow.execute(req.request_id, actor=f"ops_{idx}", expected_version=2)
                with lock:
                    exec_ok.append(idx)
            except (ConcurrencyError, WorkflowStateError) as exc:
                with lock:
                    exec_err.append(exc)

        threads2 = [threading.Thread(target=_do_exec, args=(i,)) for i in range(n_threads)]
        for t in threads2:
            t.start()
        for t in threads2:
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive())
        self.assertEqual(len(exec_ok), 1)
        self.assertEqual(len(exec_err), n_threads - 1)
        self.assertEqual(self.svc.workflow.get_request(req.request_id).status, APPROVAL_STATUS_EXECUTED)
        self.assertEqual(self.svc.get_account("acct_a").balance, 150_000)
        self.assertEqual(self.svc.get_account("acct_b").balance, 250_000)

    def test_opposite_concurrent_transfers_no_deadlock_and_conservation(self) -> None:
        pairs = 8
        barrier = threading.Barrier(pairs)
        errors: list[Exception] = []
        lock = threading.Lock()

        def _worker(idx: int) -> None:
            src, dst = ("acct_a", "acct_b") if idx % 2 == 0 else ("acct_b", "acct_a")
            barrier.wait(timeout=5.0)
            try:
                for _ in range(15):
                    self.svc.ledger.transfer(src, dst, 100, actor=f"w{idx}", check_quota=False)
            except Exception as exc:  # pragma: no cover
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(pairs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
            self.assertFalse(t.is_alive(), "Deadlock detected in opposite concurrent transfers")
        self.assertEqual(errors, [])
        self.assertEqual(self.svc.ledger.reconcile_total_balance("USD"), 400_000)

    def test_json_storage_atomic_reload_and_corruption_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.json"
            s1 = JsonFileStorage(path, auto_flush=True)
            svc1 = LedgerFlowService(storage=s1, config=self.config)
            svc1.create_account("alice", account_id="z1", initial_balance=5_000)

            s2 = JsonFileStorage(path, auto_flush=True)
            svc2 = LedgerFlowService(storage=s2, config=self.config)
            svc1.deposit("z1", 2_000)
            self.assertEqual(svc2.get_account("z1").balance, 5_000)

            s2.reload()
            self.assertEqual(svc2.get_account("z1").balance, 7_000)

            # Corrupt disk snapshot: reload must raise StorageError without wiping memory state.
            path.write_text("{corrupt-json", encoding="utf-8")
            with self.assertRaises(StorageError) as ctx:
                s2.reload()
            self.assertIsNotNone(ctx.exception.__cause__)
            self.assertEqual(svc2.get_account("z1").balance, 7_000)

            # Sanity-check valid file still loads cleanly after restoration.
            valid_payload = s1.snapshot_dict()
            path.write_text(json.dumps(valid_payload), encoding="utf-8")
            s2.reload()
            self.assertEqual(svc2.get_account("z1").balance, 7_000)


if __name__ == "__main__":
    unittest.main()
