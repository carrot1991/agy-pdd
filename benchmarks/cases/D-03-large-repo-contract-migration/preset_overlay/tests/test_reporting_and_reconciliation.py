"""Baseline tests for reporting and reconciliation subsystems."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ledgerflow import LedgerFlowService
from ledgerflow.reconciliation.checker import verify_ledger_conservation
from ledgerflow.reporting.balance_sheet import build_balance_sheet


class TestReportingAndReconciliation(unittest.TestCase):
    def test_balance_sheet_and_conservation(self) -> None:
        svc = LedgerFlowService()
        svc.create_account("alice", account_id="r1", initial_balance=5_000)
        svc.create_account("bob", account_id="r2", initial_balance=3_000)
        sheet = build_balance_sheet(svc, currency="USD")
        self.assertEqual(sheet["total_balance"], 8_000)
        self.assertEqual(sheet["account_count"], 2)
        recon = verify_ledger_conservation(svc, currency="USD")
        self.assertTrue(recon["ok"])
        self.assertEqual(recon["total_balance"], 8_000)


if __name__ == "__main__":
    unittest.main()
