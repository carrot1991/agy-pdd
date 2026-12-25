# LedgerFlow Engineering Guide

`ledgerflow` is a zero-dependency Python 3.9+ reference ledger and approval workflow library used as an engineering benchmark fixture.

## Standards Routing

All changes MUST follow the high-priority engineering rules below (routed one level deep):

- [Coding Style](agent-rules/coding-style.md) — typing, `LF_` error codes, integer minor-unit amounts, zero-dependency Python 3.9+ compatibility, and secret hygiene.
- [Error Handling](agent-rules/error-handling.md) — `LedgerFlowError` hierarchy, `raise ... from exc` chaining, no swallowed exceptions, and structured error serialization.
- [Concurrency & State Integrity](agent-rules/concurrency.md) — lock ordering by `account_id`, optimistic `version` checks, atomic state transitions, and atomic file persistence.

For business definitions, account tiers, settlement terminology, and operational concepts, consult the domain glossary on demand:

- [Domain Glossary](docs/domain-glossary.md)

## Repository Layout

```text
src/ledgerflow/
  errors.py        # LF_* domain exception hierarchy
  config.py        # LedgerFlowConfig and injectable clock/limits
  models.py        # Dataclass entities (Account, Transaction, ApprovalRequest, ...)
  storage.py       # StorageBackend, InMemoryStorage, JsonFileStorage
  audit.py         # AuditLogger and structured event export
  idempotency.py   # IdempotencyStore (reserve/complete/purge lifecycle)
  quota.py         # QuotaManager (fixed-window count and amount limits)
  ledger.py        # LedgerEngine (accounts, freeze, deposit/withdraw, transfer)
  workflow.py      # ApprovalWorkflow (large-amount approval state machine)
  service.py       # LedgerFlowService facade orchestrating all modules
  cli.py           # JSON-output argparse CLI entry point
tests/
  test_fast_unit.py         # Fast deterministic unit tests (<1s)
  test_full_integration.py  # Concurrency, persistence, and end-to-end tests
scripts/
  verify.py        # Dual-mode verifier (--mode fast | full)
```

## Verification Commands

- Fast loop: `python3 scripts/verify.py --mode fast`
- Full gate: `python3 scripts/verify.py --mode full`

## Non-Negotiable Constraints

1. Standard library only under `src/ledgerflow/`, `tests/`, and `scripts/`.
2. Every module starts with `from __future__ import annotations` and stays compatible with Python 3.9+.
3. Do not mutate external state or rely on wall-clock sleeps in fast unit tests; inject `now_fn` via `LedgerFlowConfig`.
