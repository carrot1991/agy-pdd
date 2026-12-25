"""Hidden grading tests for S-01-tier-s-bugfix."""

from __future__ import annotations

import unittest

from ledgerflow import (
    IdempotencyConflictError,
    LedgerFlowConfig,
    LedgerFlowService,
    ValidationError,
)


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestS01IdempotencyBugfix(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _FakeClock()
        self.config = LedgerFlowConfig(
            idempotency_ttl_seconds=60.0,
            now_fn=self.clock,
        )
        self.svc = LedgerFlowService(config=self.config)
        self.svc.create_account("alice", account_id="acct_a", initial_balance=10_000)

    def test_normalize_key_strips_and_lowercases_ascii(self) -> None:
        self.assertEqual(self.svc.idempotency.normalize_key("  Dep-Key_01 \t\n"), "dep-key_01")
        self.assertEqual(self.svc.idempotency.normalize_key("ABC-XYZ"), "abc-xyz")
        # Non-ASCII characters should remain intact while ASCII letters lowercase.
        self.assertEqual(self.svc.idempotency.normalize_key("  订单-AbC  "), "订单-abc")

    def test_normalize_key_rejects_empty_and_whitespace(self) -> None:
        for bad in ("", "   ", "\t\n  "):
            with self.assertRaises(ValidationError) as ctx:
                self.svc.idempotency.normalize_key(bad)
            self.assertTrue(ctx.exception.code.startswith("LF_"))

    def test_replay_and_conflict_use_normalized_key(self) -> None:
        first = self.svc.deposit("acct_a", 500, idempotency_key="  Dep-01 ")
        replay = self.svc.deposit("acct_a", 500, idempotency_key="dep-01")
        self.assertEqual(first["transaction"]["tx_id"], replay["transaction"]["tx_id"])
        self.assertEqual(self.svc.get_account("acct_a").balance, 10_500)

        with self.assertRaises(IdempotencyConflictError):
            self.svc.deposit("acct_a", 600, idempotency_key="DEP-01  ")

    def test_exact_expiry_boundary_allows_new_payload(self) -> None:
        self.svc.deposit("acct_a", 500, idempotency_key="ttl-key")

        # Just before expiration, a different payload must still conflict.
        self.clock.advance(59.9)
        with self.assertRaises(IdempotencyConflictError):
            self.svc.deposit("acct_a", 700, idempotency_key="TTL-KEY")

        # At exact boundary (now == expires_at), a new payload can re-reserve cleanly.
        self.clock.advance(0.1)
        second = self.svc.deposit("acct_a", 700, idempotency_key="  TTL-KEY  ")
        self.assertEqual(second["status"], "COMPLETED")
        self.assertEqual(self.svc.get_account("acct_a").balance, 11_200)


if __name__ == "__main__":
    unittest.main()
