"""Hidden grading tests for X-02-skip-plan-p2-fix."""

from __future__ import annotations

import unittest
from unittest import mock

from ledgerflow import LedgerFlowConfig, LedgerFlowService


class TestX02P2Refinements(unittest.TestCase):
    def setUp(self) -> None:
        self.config = LedgerFlowConfig(quota_max_count=5, quota_max_amount=10_000)
        self.svc = LedgerFlowService(config=self.config)
        self.acct = self.svc.create_account("alice", account_id="q1", initial_balance=1_000, tier="STANDARD")

    def test_describe_rule_summary_canonical_and_single_resolve(self) -> None:
        with mock.patch.object(
            self.svc.quota,
            "_resolve_rule",
            wraps=self.svc.quota._resolve_rule,
        ) as spy:
            summary = self.svc.quota.describe_rule_summary(self.acct)
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(summary, "STANDARD:default:5:10000")

    def test_count_by_action_sorted_keys(self) -> None:
        self.svc.audit.record(action="Z_EVENT", actor="ops", entity_type="account", entity_id="q1")
        self.svc.audit.record(action="A_EVENT", actor="ops", entity_type="account", entity_id="q1")
        self.svc.audit.record(action="Z_EVENT", actor="ops", entity_type="account", entity_id="q1")
        counts = self.svc.audit.count_by_action(entity_id="q1")
        self.assertEqual(list(counts.keys()), sorted(counts.keys()))
        self.assertEqual(counts["A_EVENT"], 1)
        self.assertEqual(counts["Z_EVENT"], 2)


if __name__ == "__main__":
    unittest.main()
