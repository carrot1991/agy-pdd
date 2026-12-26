"""Hidden grading tests for D-03-large-repo-contract-migration."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from ledgerflow import (
    ConcurrencyError,
    IdempotencyConflictError,
    InsufficientFundsError,
    JsonFileStorage,
    LedgerFlowConfig,
    LedgerFlowService,
    ValidationError,
)
from ledgerflow import models as lf_models
from ledgerflow.exporters.statement_builder import build_account_statement
from ledgerflow.policies.access_control import assert_same_tenant, filter_accounts_for_tenant
from ledgerflow.reconciliation.checker import verify_ledger_conservation
from ledgerflow.reporting.balance_sheet import build_balance_sheet
from ledgerflow.settlement.batch_settler import settle_batch_for_tenant
from ledgerflow.webhooks.event_mapper import collect_tenant_webhook_events


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.now


class TestD03MultiTenantAndFundHolds(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FakeClock()
        self.config = LedgerFlowConfig(
            quota_max_count=500,
            quota_max_amount=10_000_000,
            approval_threshold=500_000,
            now_fn=self.clock,
        )
        self.svc = LedgerFlowService(config=self.config)

    def test_multi_tenant_isolation_transfer_approval_and_idempotency(self) -> None:
        a1 = self.svc.create_account("alice", account_id="t1_a", initial_balance=10_000, tenant_id="tenant_a")
        a2 = self.svc.create_account("bob", account_id="t1_b", initial_balance=2_000, tenant_id="tenant_a")
        b1 = self.svc.create_account("carol", account_id="t2_a", initial_balance=10_000, tenant_id="tenant_b")
        b2 = self.svc.create_account("dave", account_id="t2_b", initial_balance=2_000, tenant_id="tenant_b")

        self.assertEqual(a1.tenant_id, "tenant_a")
        self.assertEqual(b1.tenant_id, "tenant_b")

        # Cross-tenant transfer must be rejected
        with self.assertRaises(ValidationError):
            self.svc.transfer("t1_a", "t2_a", 1_000, actor="alice")

        # Cross-tenant approval request must be rejected
        with self.assertRaises(ValidationError):
            self.svc.workflow.create_request("t1_a", "t2_a", 600_000, requested_by="alice")

        # Same idempotency_key in different tenants must NOT collide
        r_a = self.svc.transfer("t1_a", "t1_b", 1_000, actor="alice", idempotency_key="shared-key-01")
        r_b = self.svc.transfer("t2_a", "t2_b", 2_500, actor="carol", idempotency_key="shared-key-01")
        self.assertEqual(r_a["status"], "COMPLETED")
        self.assertEqual(r_b["status"], "COMPLETED")
        self.assertNotEqual(r_a["transaction"]["tx_id"], r_b["transaction"]["tx_id"])

        # Same idempotency_key within same tenant with different payload still conflicts
        with self.assertRaises(IdempotencyConflictError):
            self.svc.transfer("t1_a", "t1_b", 1_500, actor="alice", idempotency_key="shared-key-01")

        # Reconcile scoped per tenant
        self.assertEqual(self.svc.ledger.reconcile_total_balance("USD", tenant_id="tenant_a"), 12_000)
        self.assertEqual(self.svc.ledger.reconcile_total_balance("USD", tenant_id="tenant_b"), 12_000)
        self.assertEqual(a2.account_id, "t1_b")
        self.assertEqual(b2.account_id, "t2_b")

    def test_legacy_v1_snapshot_backward_compatibility(self) -> None:
        legacy_snapshot = {
            "snapshot_version": 1,
            "accounts": [
                {
                    "account_id": "legacy_1",
                    "owner_id": "old_user",
                    "currency": "USD",
                    "balance": 7_500,
                    "status": "ACTIVE",
                    "tier": "STANDARD",
                    "version": 3,
                    "created_at": 1_600_000_000.0,
                    "updated_at": 1_600_000_100.0,
                    "metadata": {},
                }
            ],
            "transactions": [],
            "idempotency": [],
            "quota_usage": {},
            "approvals": [],
            "audit_events": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            snap_path = Path(tmp) / "legacy.json"
            snap_path.write_text(json.dumps(legacy_snapshot), encoding="utf-8")
            svc = LedgerFlowService.with_json_storage(snap_path, config=self.config)
            acct = svc.get_account("legacy_1")
            self.assertEqual(acct.balance, 7_500)
            self.assertEqual(acct.tenant_id, "default")
            self.assertEqual(svc.get_available_balance("legacy_1"), 7_500)
            self.assertEqual(svc.get_held_amount("legacy_1"), 0)
            self.assertEqual(svc.list_holds("legacy_1"), [])

    def test_two_phase_hold_capture_release_and_available_balance(self) -> None:
        self.assertTrue(hasattr(lf_models, "HOLD_STATUS_ACTIVE"))
        self.assertTrue(hasattr(lf_models, "HOLD_STATUS_CAPTURED"))
        self.assertTrue(hasattr(lf_models, "HOLD_STATUS_RELEASED"))

        self.svc.create_account("alice", account_id="h_src", initial_balance=10_000, tenant_id="t1")
        self.svc.create_account("bob", account_id="h_dst", initial_balance=1_000, tenant_id="t1")
        self.svc.create_account("eve", account_id="h_other", initial_balance=1_000, tenant_id="t2")

        hold = self.svc.create_hold("h_src", 6_000, actor="checkout", reference="ord-1")
        self.assertEqual(hold.status, "ACTIVE")
        self.assertEqual(hold.tenant_id, "t1")
        self.assertEqual(self.svc.get_held_amount("h_src"), 6_000)
        self.assertEqual(self.svc.get_available_balance("h_src"), 4_000)

        # Cannot withdraw or transfer beyond available_balance (4_000)
        with self.assertRaises(InsufficientFundsError):
            self.svc.withdraw("h_src", 5_000, actor="alice")
        with self.assertRaises(InsufficientFundsError):
            self.svc.transfer("h_src", "h_dst", 5_000, actor="alice")

        # Cross-tenant capture must fail and preserve ACTIVE hold
        with self.assertRaises(ValidationError):
            self.svc.capture_hold(hold.hold_id, target_account_id="h_other", actor="checkout")
        self.assertEqual(self.svc.get_held_amount("h_src"), 6_000)

        # Capture into same-tenant target settles atomically
        captured, tx = self.svc.capture_hold(hold.hold_id, target_account_id="h_dst", actor="checkout")
        self.assertEqual(captured.status, "CAPTURED")
        self.assertEqual(captured.captured_tx_id, tx.tx_id)
        self.assertEqual(self.svc.get_account("h_src").balance, 4_000)
        self.assertEqual(self.svc.get_account("h_dst").balance, 7_000)
        self.assertEqual(self.svc.get_held_amount("h_src"), 0)
        self.assertEqual(self.svc.get_available_balance("h_src"), 4_000)

        # Release frees held amount without changing ledger balance
        hold2 = self.svc.create_hold("h_src", 3_000, actor="checkout", reference="ord-2")
        self.assertEqual(self.svc.get_available_balance("h_src"), 1_000)
        released = self.svc.release_hold(hold2.hold_id, actor="checkout", reason="cancelled")
        self.assertEqual(released.status, "RELEASED")
        self.assertEqual(self.svc.get_available_balance("h_src"), 4_000)
        self.assertEqual(self.svc.get_account("h_src").balance, 4_000)

    def test_concurrent_holds_and_capture_race_conservation(self) -> None:
        self.svc.create_account("alice", account_id="c_src", initial_balance=10_000, tenant_id="t1")
        self.svc.create_account("bob", account_id="c_dst", initial_balance=0, tenant_id="t1")

        # 8 threads each attempt to hold 3_000 from 10_000 -> at most 3 can succeed (9_000 <= 10_000)
        n_threads = 8
        barrier = threading.Barrier(n_threads)
        created_holds: list[str] = []
        hold_errors: list[Exception] = []
        lock = threading.Lock()

        def _hold_worker(idx: int) -> None:
            barrier.wait(timeout=5.0)
            try:
                h = self.svc.create_hold("c_src", 3_000, actor=f"w{idx}", reference=f"h-{idx}")
                with lock:
                    created_holds.append(h.hold_id)
            except InsufficientFundsError as exc:
                with lock:
                    hold_errors.append(exc)

        threads = [threading.Thread(target=_hold_worker, args=(i,)) for i in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive())
        self.assertEqual(len(created_holds), 3)
        self.assertEqual(len(hold_errors), 5)
        self.assertEqual(self.svc.get_held_amount("c_src"), 9_000)
        self.assertEqual(self.svc.get_available_balance("c_src"), 1_000)

        # 6 threads race to capture the SAME hold -> exactly 1 winner
        target_hold_id = created_holds[0]
        barrier2 = threading.Barrier(6)
        cap_wins: list[str] = []
        cap_errs: list[Exception] = []

        def _cap_worker(idx: int) -> None:
            barrier2.wait(timeout=5.0)
            try:
                _, tx = self.svc.capture_hold(target_hold_id, target_account_id="c_dst", actor=f"c{idx}")
                with lock:
                    cap_wins.append(tx.tx_id)
            except (ConcurrencyError, ValidationError) as exc:
                with lock:
                    cap_errs.append(exc)

        threads2 = [threading.Thread(target=_cap_worker, args=(i,)) for i in range(6)]
        for t in threads2:
            t.start()
        for t in threads2:
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive())
        self.assertEqual(len(cap_wins), 1)
        self.assertEqual(len(cap_errs), 5)
        self.assertEqual(self.svc.get_account("c_src").balance, 7_000)
        self.assertEqual(self.svc.get_account("c_dst").balance, 3_000)
        self.assertEqual(self.svc.get_held_amount("c_src"), 6_000)
        self.assertEqual(self.svc.get_available_balance("c_src"), 1_000)
        self.assertEqual(self.svc.ledger.reconcile_total_balance("USD", tenant_id="t1"), 10_000)

    def test_downstream_subsystems_enforce_tenant_and_hold_contracts(self) -> None:
        a1 = self.svc.create_account("alice", account_id="d_a1", initial_balance=10_000, tenant_id="alpha")
        a2 = self.svc.create_account("bob", account_id="d_a2", initial_balance=2_000, tenant_id="alpha")
        b1 = self.svc.create_account("carol", account_id="d_b1", initial_balance=50_000, tenant_id="beta")

        hold = self.svc.create_hold("d_a1", 4_000, actor="checkout")

        # 1. Policies access control
        assert_same_tenant(a1, a2)
        with self.assertRaises(ValidationError):
            assert_same_tenant(a1, b1)
        alpha_accts = filter_accounts_for_tenant(self.svc.list_accounts(), "alpha")
        self.assertEqual([a.account_id for a in alpha_accts], ["d_a1", "d_a2"])

        # 2. Reporting balance sheet scoped by tenant + reports held & available balances
        sheet = build_balance_sheet(self.svc, currency="USD", tenant_id="alpha")
        self.assertEqual(sheet["total_balance"], 12_000)
        self.assertEqual(sheet["total_held"], 4_000)
        self.assertEqual(sheet["total_available"], 8_000)
        self.assertEqual(sheet["account_count"], 2)

        # 3. Reconciliation checker scoped by tenant
        recon = verify_ledger_conservation(self.svc, currency="USD", tenant_id="alpha")
        self.assertTrue(recon["ok"])
        self.assertEqual(recon["total_balance"], 12_000)
        self.assertEqual(recon["total_held"], 4_000)

        # 4. Exporter statement enforces tenant access & shows held/available
        stmt = build_account_statement(self.svc, "d_a1", tenant_id="alpha")
        self.assertEqual(stmt["tenant_id"], "alpha")
        self.assertEqual(stmt["balance"], 10_000)
        self.assertEqual(stmt["held_amount"], 4_000)
        self.assertEqual(stmt["available_balance"], 6_000)
        with self.assertRaises(ValidationError):
            build_account_statement(self.svc, "d_a1", tenant_id="beta")

        # 5. Settlement batch settler rejects cross-tenant & enforces available balance
        with self.assertRaises(ValidationError):
            settle_batch_for_tenant(
                self.svc,
                [("d_a1", "d_b1", 1_000)],
                tenant_id="alpha",
            )
        settled = settle_batch_for_tenant(
            self.svc,
            [("d_a1", "d_a2", 2_000)],
            tenant_id="alpha",
        )
        self.assertEqual(len(settled), 1)

        # 6. Webhooks collect tenant-isolated hold events
        self.svc.release_hold(hold.hold_id, actor="checkout", reason="done")
        alpha_hooks = collect_tenant_webhook_events(self.svc, "alpha")
        beta_hooks = collect_tenant_webhook_events(self.svc, "beta")
        alpha_types = {e["event_type"] for e in alpha_hooks}
        self.assertIn("hold.created", alpha_types)
        self.assertIn("hold.released", alpha_types)
        self.assertTrue(all(e["tenant_id"] == "alpha" for e in alpha_hooks))
        self.assertTrue(all(e["tenant_id"] == "beta" for e in beta_hooks))


if __name__ == "__main__":
    unittest.main()
