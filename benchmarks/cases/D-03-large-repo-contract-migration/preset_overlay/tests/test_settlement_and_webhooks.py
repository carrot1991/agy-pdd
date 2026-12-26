"""Baseline tests for settlement and webhook subsystems."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ledgerflow import LedgerFlowService
from ledgerflow.settlement.batch_settler import settle_batch_for_tenant
from ledgerflow.settlement.netting import net_bilateral_flows
from ledgerflow.webhooks.event_mapper import collect_tenant_webhook_events


class TestSettlementAndWebhooks(unittest.TestCase):
    def test_settlement_netting_and_webhooks(self) -> None:
        svc = LedgerFlowService()
        svc.create_account("alice", account_id="s1", initial_balance=10_000)
        svc.create_account("bob", account_id="s2", initial_balance=2_000)
        res = settle_batch_for_tenant(svc, [("s1", "s2", 1_500)])
        self.assertEqual(len(res), 1)
        self.assertEqual(net_bilateral_flows([("a", "b", 300), ("b", "a", 100)]), [("a", "b", 200)])
        hooks = collect_tenant_webhook_events(svc, "default")
        self.assertGreaterEqual(len(hooks), 1)


if __name__ == "__main__":
    unittest.main()
