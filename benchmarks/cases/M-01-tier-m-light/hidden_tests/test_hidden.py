"""Hidden grading tests for M-01-tier-m-light."""

from __future__ import annotations

import copy
import json
import unittest

from ledgerflow import (
    LedgerFlowConfig,
    LedgerFlowService,
    QuotaExceededError,
)


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class TestM01QuotaAndAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FakeClock()
        self.config = LedgerFlowConfig(
            quota_window_seconds=3600,
            quota_max_count=2,
            quota_max_amount=1_000,
            now_fn=self.clock,
        )
        self.svc = LedgerFlowService(config=self.config)

    def test_tiered_quota_rules_resolution_and_enforcement(self) -> None:
        std = self.svc.create_account("alice", account_id="acct_std", initial_balance=50_000, tier="STANDARD")
        prem = self.svc.create_account("bob", account_id="acct_prem", initial_balance=50_000, tier="PREMIUM")
        ent = self.svc.create_account("corp", account_id="acct_ent", initial_balance=50_000, tier="ENTERPRISE")

        std_usage = self.svc.quota.get_usage(std)
        self.assertEqual(std_usage["max_count"], 2)
        self.assertEqual(std_usage["max_amount"], 1_000)

        prem_usage = self.svc.quota.get_usage(prem)
        self.assertEqual(prem_usage["rule_name"], "premium")
        self.assertEqual(prem_usage["max_count"], 4)
        self.assertEqual(prem_usage["max_amount"], 3_000)

        ent_usage = self.svc.quota.get_usage(ent)
        self.assertEqual(ent_usage["rule_name"], "enterprise")
        self.assertEqual(ent_usage["max_count"], 10)
        self.assertEqual(ent_usage["max_amount"], 10_000)

        # Standard blocks on 3rd withdrawal; Premium allows 4 withdrawals up to 3,000.
        self.svc.withdraw("acct_std", 100)
        self.svc.withdraw("acct_std", 100)
        with self.assertRaises(QuotaExceededError):
            self.svc.withdraw("acct_std", 100)

        for _ in range(4):
            self.svc.withdraw("acct_prem", 500)
        with self.assertRaises(QuotaExceededError):
            self.svc.withdraw("acct_prem", 100)

        # Enterprise allows 5 withdrawals totaling 9,000, blocks exceeding 10,000.
        for _ in range(3):
            self.svc.withdraw("acct_ent", 3_000)
        with self.assertRaises(QuotaExceededError):
            self.svc.withdraw("acct_ent", 1_501)

    def test_audit_recursive_secret_redaction_and_non_mutation(self) -> None:
        raw_metadata = {
            "actor_note": "approved",
            "api_key": "raw-api-key-value",
            "Authorization": "Bearer super-secret-jwt",
            "nested": {
                "access_token": "tok-123456",
                "client_secret": "sec-654321",
                "db_password": "pw-value",
                "private_key": "pem-data",
                "amount": 500,
            },
            "items": [
                {"token": "list-token", "label": "ok"},
                {"sub": [{"password": "deep-password", "keep": True}]},
            ],
        }
        snapshot = copy.deepcopy(raw_metadata)

        event = self.svc.audit.record(
            action="TEST_REDACT",
            actor="alice",
            entity_type="account",
            entity_id="acct_sec",
            metadata=raw_metadata,
        )

        # Caller input must not be mutated.
        self.assertEqual(raw_metadata, snapshot)

        self.assertEqual(event.metadata["actor_note"], "approved")
        self.assertEqual(event.metadata["api_key"], "[REDACTED]")
        self.assertEqual(event.metadata["Authorization"], "[REDACTED]")
        self.assertEqual(event.metadata["nested"]["access_token"], "[REDACTED]")
        self.assertEqual(event.metadata["nested"]["client_secret"], "[REDACTED]")
        self.assertEqual(event.metadata["nested"]["db_password"], "[REDACTED]")
        self.assertEqual(event.metadata["nested"]["private_key"], "[REDACTED]")
        self.assertEqual(event.metadata["nested"]["amount"], 500)
        self.assertEqual(event.metadata["items"][0]["token"], "[REDACTED]")
        self.assertEqual(event.metadata["items"][0]["label"], "ok")
        self.assertEqual(event.metadata["items"][1]["sub"][0]["password"], "[REDACTED]")
        self.assertTrue(event.metadata["items"][1]["sub"][0]["keep"])

        exported_json = self.svc.export_audit_json(entity_id="acct_sec")
        for leaked in (
            "raw-api-key-value",
            "super-secret-jwt",
            "tok-123456",
            "sec-654321",
            "pw-value",
            "pem-data",
            "list-token",
            "deep-password",
        ):
            self.assertNotIn(leaked, exported_json)
        parsed = json.loads(exported_json)
        self.assertEqual(parsed[0]["metadata"]["api_key"], "[REDACTED]")


if __name__ == "__main__":
    unittest.main()
