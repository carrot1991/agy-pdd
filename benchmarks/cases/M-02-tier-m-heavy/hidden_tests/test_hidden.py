"""Hidden grading tests for M-02-tier-m-heavy."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from ledgerflow import (
    InsufficientFundsError,
    LedgerFlowConfig,
    LedgerFlowError,
    LedgerFlowService,
)
from ledgerflow import cli
from ledgerflow.errors import BatchTransferError, InvalidFreezeReasonError
from ledgerflow.models import BatchTransferItem


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class TestM02BatchTransferAndFreezeReason(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FakeClock()
        self.config = LedgerFlowConfig(
            quota_max_count=100,
            quota_max_amount=1_000_000,
            now_fn=self.clock,
        )
        self.svc = LedgerFlowService(config=self.config)
        self.svc.create_account("alice", account_id="a1", initial_balance=10_000)
        self.svc.create_account("bob", account_id="b1", initial_balance=5_000)
        self.svc.create_account("carol", account_id="c1", initial_balance=1_000)

    def test_custom_errors_use_lf_prefix(self) -> None:
        self.assertTrue(issubclass(BatchTransferError, LedgerFlowError))
        self.assertTrue(issubclass(InvalidFreezeReasonError, LedgerFlowError))
        self.assertEqual(BatchTransferError("batch err").code, "LF_BATCH_TRANSFER")
        self.assertEqual(InvalidFreezeReasonError("bad reason").code, "LF_FREEZE_REASON")

    def test_freeze_reason_validation(self) -> None:
        for bad_reason in ("", "   ", "ab"):
            with self.assertRaises(InvalidFreezeReasonError) as ctx:
                self.svc.freeze_account("a1", actor="risk", reason=bad_reason)
            self.assertEqual(ctx.exception.code, "LF_FREEZE_REASON")
        frozen = self.svc.freeze_account("a1", actor="risk", reason="suspicious activity")
        self.assertEqual(frozen.status, "FROZEN")

    def test_batch_transfer_happy_path_and_idempotency(self) -> None:
        items = [
            BatchTransferItem("a1", "b1", 2_000, reference="r1", metadata={"api_key": "raw-secret-key"}),
            BatchTransferItem("b1", "c1", 1_500, reference="r2"),
        ]
        res1 = self.svc.transfer_batch(items, actor="ops", idempotency_key="batch-01")
        res2 = self.svc.transfer_batch(items, actor="ops", idempotency_key="batch-01")
        self.assertEqual(res1["status"], "COMPLETED")
        self.assertEqual(len(res1["transactions"]), 2)
        self.assertEqual(
            [t["tx_id"] for t in res1["transactions"]],
            [t["tx_id"] for t in res2["transactions"]],
        )
        self.assertEqual(self.svc.get_account("a1").balance, 8_000)
        self.assertEqual(self.svc.get_account("b1").balance, 5_500)
        self.assertEqual(self.svc.get_account("c1").balance, 2_500)
        self.assertEqual(self.svc.ledger.reconcile_total_balance("USD"), 16_000)

        exported = self.svc.export_audit_json()
        self.assertNotIn("raw-secret-key", exported)

    def test_batch_transfer_atomicity_on_second_item_failure(self) -> None:
        tx_count_before = len(self.svc.ledger.list_transactions())
        items = [
            {"source_account_id": "a1", "target_account_id": "b1", "amount": 3_000},
            {"source_account_id": "c1", "target_account_id": "a1", "amount": 9_999},
        ]
        with self.assertRaises((InsufficientFundsError, BatchTransferError)):
            self.svc.transfer_batch(items, actor="ops")
        self.assertEqual(self.svc.get_account("a1").balance, 10_000)
        self.assertEqual(self.svc.get_account("b1").balance, 5_000)
        self.assertEqual(self.svc.get_account("c1").balance, 1_000)
        self.assertEqual(len(self.svc.ledger.list_transactions()), tx_count_before)

    def test_batch_transfer_empty_and_malformed_dict_chaining(self) -> None:
        with self.assertRaises(BatchTransferError):
            self.svc.transfer_batch([], actor="ops")
        with self.assertRaises(BatchTransferError) as ctx:
            self.svc.ledger.transfer_batch([{"source_account_id": "a1"}], actor="ops")
        self.assertIsNotNone(ctx.exception.__cause__)

    def test_cli_transfer_batch_success_and_bad_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "ledger.json")
            svc = LedgerFlowService.with_json_storage(db_path, config=self.config)
            svc.create_account("alice", account_id="x1", initial_balance=5_000)
            svc.create_account("bob", account_id="x2", initial_balance=1_000)

            buf = io.StringIO()
            items_json = json.dumps([{"source_account_id": "x1", "target_account_id": "x2", "amount": 1_200}])
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["--db", db_path, "transfer-batch", "--items-json", items_json, "--actor", "cli"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(len(payload["transactions"]), 1)

            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc_bad = cli.main(["--db", db_path, "transfer-batch", "--items-json", "{bad-json"])
            self.assertEqual(rc_bad, 1)
            err_payload = json.loads(err_buf.getvalue())
            self.assertFalse(err_payload["ok"])
            self.assertTrue(err_payload["error"]["code"].startswith("LF_"))


if __name__ == "__main__":
    unittest.main()
