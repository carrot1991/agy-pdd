"""Baseline tests for policies and exporters subsystems."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ledgerflow import LedgerFlowService
from ledgerflow.exporters.statement_builder import build_account_statement
from ledgerflow.policies.access_control import filter_accounts_for_tenant


class TestPoliciesAndExporters(unittest.TestCase):
    def test_statement_and_account_filter(self) -> None:
        svc = LedgerFlowService()
        svc.create_account("alice", account_id="p1", initial_balance=4_000)
        stmt = build_account_statement(svc, "p1")
        self.assertEqual(stmt["balance"], 4_000)
        self.assertEqual(len(filter_accounts_for_tenant(svc.list_accounts(), "default")), 1)


if __name__ == "__main__":
    unittest.main()
