"""Full integration tests: concurrency, atomic JSON persistence, and CLI."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ledgerflow import (
    LedgerFlowConfig,
    LedgerFlowService,
    StorageError,
    cli,
)


class TestLedgerFlowIntegration(unittest.TestCase):
    def test_concurrent_opposite_transfers_no_deadlock_and_conservation(self) -> None:
        config = LedgerFlowConfig(
            quota_max_count=10_000,
            quota_max_amount=100_000_000,
            approval_threshold=100_000_000,
        )
        svc = LedgerFlowService(config=config)
        svc.create_account("alice", account_id="acct_a", initial_balance=50_000)
        svc.create_account("bob", account_id="acct_b", initial_balance=50_000)
        errors: list[Exception] = []
        barrier = threading.Barrier(8)

        def worker(src: str, dst: str, rounds: int) -> None:
            try:
                barrier.wait(timeout=5.0)
                for _ in range(rounds):
                    svc.ledger.transfer(src, dst, 100)
            except Exception as exc:
                errors.append(exc)

        threads = []
        for idx in range(8):
            src, dst = ("acct_a", "acct_b") if idx % 2 == 0 else ("acct_b", "acct_a")
            t = threading.Thread(target=worker, args=(src, dst, 25))
            threads.append(t)
            t.start()

        for t in threads:
            t.join(timeout=10.0)
            self.assertFalse(t.is_alive(), "Thread deadlocked during opposite transfers")

        self.assertEqual(errors, [])
        self.assertEqual(svc.ledger.reconcile_total_balance("USD"), 100_000)
        # 200 transfers completed: total balance unchanged
        acct_a = svc.get_account("acct_a")
        acct_b = svc.get_account("acct_b")
        self.assertEqual(acct_a.balance + acct_b.balance, 100_000)

    def test_json_file_storage_persistence_and_corruption_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ledger.json"
            clock_val = [1_700_000_000.0]
            cfg = LedgerFlowConfig(
                approval_threshold=10_000,
                now_fn=lambda: clock_val[0],
            )
            svc = LedgerFlowService.with_json_storage(db_path, config=cfg)
            svc.create_account("alice", account_id="a1", initial_balance=50_000)
            svc.create_account("bob", account_id="b1", initial_balance=1_000)
            svc.transfer("a1", "b1", 2_000, idempotency_key="k-1")
            routed = svc.transfer("a1", "b1", 15_000, actor="alice", reason="big")
            req_id = routed["approval"]["request_id"]

            reloaded = LedgerFlowService.with_json_storage(db_path, config=cfg)
            self.assertEqual(reloaded.get_account("a1").balance, 48_000)
            self.assertEqual(reloaded.get_account("b1").balance, 3_000)
            self.assertEqual(reloaded.workflow.get_request(req_id).amount, 15_000)
            exported = json.loads(reloaded.export_audit_json())
            self.assertGreaterEqual(len(exported), 4)

            # Corrupt snapshot must raise StorageError (LF_STORAGE)
            bad_path = Path(tmp) / "bad.json"
            bad_path.write_text("{not-valid-json", encoding="utf-8")
            with self.assertRaises(StorageError) as ctx:
                LedgerFlowService.with_json_storage(bad_path, config=cfg)
            self.assertEqual(ctx.exception.code, "LF_STORAGE")

    def test_cli_end_to_end_json_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "cli.json")

            def run_cli(*args: str) -> tuple[int, dict]:
                stdout = io.StringIO()
                stderr = io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    rc = cli.main(["--db", db_path, *args])
                text = stdout.getvalue() if rc == 0 else stderr.getvalue()
                return rc, json.loads(text)

            rc, data = run_cli("create-account", "--owner", "alice", "--account-id", "a1", "--balance", "5000")
            self.assertEqual(rc, 0)
            self.assertTrue(data["ok"])

            rc, data = run_cli("create-account", "--owner", "bob", "--account-id", "b1", "--balance", "1000")
            self.assertEqual(rc, 0)

            rc, data = run_cli("transfer", "--source", "a1", "--target", "b1", "--amount", "2000")
            self.assertEqual(rc, 0)
            self.assertEqual(data["status"], "COMPLETED")

            rc, data = run_cli("reconcile", "--currency", "USD")
            self.assertEqual(rc, 0)
            self.assertEqual(data["total_balance"], 6000)

            rc, err_data = run_cli("get-account", "--account-id", "does-not-exist")
            self.assertEqual(rc, 1)
            self.assertFalse(err_data["ok"])
            self.assertEqual(err_data["error"]["code"], "LF_ACCOUNT_NOT_FOUND")

            rc, audit_data = run_cli("audit-export")
            self.assertEqual(rc, 0)
            self.assertGreaterEqual(len(audit_data["events"]), 3)


if __name__ == "__main__":
    unittest.main()
