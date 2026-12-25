# LedgerFlow Domain Glossary

This document provides background business terminology, operational concepts, and lifecycle descriptions for the `ledgerflow` reference system. It is intended as on-demand reference material rather than inline coding rules.

## 1. Core Domain Concepts

### Ledger
The ledger is the authoritative double-entry-inspired balance record for all managed accounts within a single tenant or simulation workspace. Every balance mutation produces an immutable `Transaction` entry recording the operation type, integer minor-unit amount, resulting balance snapshot(s), optional idempotency key, and correlation metadata.

### Minor Units (Cents)
All monetary values across customer wallets, merchant settlement accounts, reserve pools, and daily quota configurations are denominated in integer minor units of the account currency (for example, `100` represents `$1.00` in USD or `¥1.00` in CNY). Currency conversion and FX rate negotiation are out of scope for the core engine; accounts in a transfer must share the same currency code.

### Account
An `Account` represents a single logical balance holder identified by an immutable `account_id`. Accounts carry:
- `owner_id`: Logical customer, merchant, or department identifier.
- `currency`: Three-letter ISO-style uppercase currency code (default `USD`).
- `balance`: Current available funds in integer minor units; cannot drop below zero.
- `status`: Lifecycle state (`ACTIVE`, `FROZEN`, or `CLOSED`).
- `tier`: Service tier determining default policy profiles (`STANDARD`, `PREMIUM`, or `ENTERPRISE`).
- `version`: Monotonically increasing integer used for optimistic concurrency control.

### Account Status Lifecycle
- **ACTIVE**: Eligible for deposits, withdrawals, inbound transfers, and outbound transfers.
- **FROZEN**: Temporarily suspended for compliance review, dispute resolution, or risk investigation. Deposits may be blocked or reviewed according to operational policy; in the base engine, frozen accounts cannot initiate withdrawals or transfers and cannot receive balance mutations until unfrozen.
- **CLOSED**: Permanently retired after zeroing out remaining balances. Closed accounts remain visible for audit reconciliation and historical transaction lookup.

### Account Tiers
Account tiers express the commercial relationship and risk envelope of an account holder:
- **STANDARD**: Default tier for newly onboarded personal or small-merchant accounts. Subject to baseline daily transaction count and cumulative outbound amount limits.
- **PREMIUM**: Verified high-activity accounts eligible for elevated quota policies and faster manual review SLAs when large transfers require approval.
- **ENTERPRISE**: Institutional treasury or marketplace settlement accounts that typically operate with higher batch throughput, custom multi-approver workflows, and scheduled reconciliation exports.

Note: In the base `ledgerflow` implementation, `QuotaManager` enforces a single default fixed-window policy across accounts; tier-aware policy overrides are an intentional future extension point.

## 2. Transaction Taxonomy

Every committed balance operation emits one `Transaction` record with a unique `tx_id`:
- **DEPOSIT**: External inflow increasing a single account balance. Always positive.
- **WITHDRAW**: External outflow decreasing a single account balance. Requires sufficient funds and an `ACTIVE` account.
- **TRANSFER**: Atomic internal movement debiting `source_account_id` and crediting `target_account_id` by the exact same integer minor-unit amount. Zero net change across the ledger.

Transactions are append-only historical facts. Reversals or refunds in downstream systems should be modeled as explicit compensating transactions rather than deleting or overwriting prior ledger rows.

## 3. Idempotency Lifecycle

Financial APIs frequently receive duplicate requests due to client retries, network partitions, or queue redelivery. An `IdempotencyRecord` tracks an operation key across three stages:
1. **Reserved (`IN_PROGRESS`)**: The key has been claimed by an active request together with a deterministic `request_hash` fingerprint.
2. **Completed (`COMPLETED`)**: The operation succeeded and cached its JSON-serializable response payload for safe replay.
3. **Expired**: Once `created_at + ttl_seconds` elapses relative to the injected clock, the record becomes eligible for cleanup via `purge_expired()`.

A request presenting the same idempotency key with a different `request_hash` represents a conflicting client misuse and triggers `IdempotencyConflictError` (`LF_IDEMPOTENCY_CONFLICT`).

## 4. Quota Windows

To reduce fraud exposure and accidental runaway scripts, outbound operations (`WITHDRAW` and `TRANSFER`) are checked against fixed time windows configured by `QuotaRule`:
- **Window Length (`window_seconds`)**: Fixed bucket duration aligned to epoch multiples (default `86400` seconds for a UTC daily window).
- **Transaction Count Limit (`max_count`)**: Maximum number of outbound operations permitted per account inside a single window.
- **Cumulative Amount Limit (`max_amount`)**: Maximum sum of outbound minor units permitted per account inside a single window.

Failed operations (for example, insufficient funds or frozen account rejections) must not consume quota capacity.

## 5. Large-Amount Approval Workflow

Transfers exceeding `LedgerFlowConfig.approval_threshold` (measured in integer minor units) follow a controlled approval workflow instead of executing immediately through the standard fast path:
- **PENDING**: Request submitted and awaiting a human or automated reviewer decision.
- **APPROVED**: Reviewer approved execution; funds are not yet moved until `execute_approval()` completes.
- **REJECTED**: Reviewer declined the request with a reason; terminal state.
- **CANCELLED**: Requester withdrew the pending request before decision; terminal state.
- **EXECUTED**: Approved request was executed against the ledger and linked to its resulting `tx_id`; terminal state.

Separation of duties requires that operational deployments review `requested_by` versus `decided_by` according to tenant risk policies.

## 6. Audit Events & Reconciliation

`AuditLogger` records structured, timestamped `AuditEvent` objects covering account creation, status updates, balance operations, quota rejections, idempotency hits, and approval transitions. Downstream compliance pipelines consume exported JSON snapshots for:
- Daily ledger balance checksum reconciliation (`sum(all balances)` equals `sum(deposits) - sum(withdrawals)`).
- Incident timeline reconstruction using `actor`, `entity_id`, and `metadata`.
- Security review ensuring sensitive fields (such as API tokens, passwords, signing secrets, or bearer headers) are redacted before external export.

## 7. Frequently Asked Questions

**Q: Why does a ledger workspace reject negative deposit amounts?**
Negative deposits blur the boundary between inflows and outflows and weaken auditability. Use `withdraw()` for outflows and `transfer()` for internal movements.

**Q: Why does the base engine not support floating-point dollars?**
Floating-point arithmetic introduces binary rounding drift (for example, `0.1 + 0.2 != 0.3`), which violates reconciliation invariants across millions of transactions.

**Q: Where do approval requests live across restarts?**
When `LedgerFlowService` is backed by `JsonFileStorage`, approval requests, accounts, transactions, idempotency records, quota usage counters, and audit events are serialized together into a single atomic JSON snapshot.

**Q: How are time-sensitive rules tested deterministically?**
Both `LedgerFlowConfig` and storage-backed services accept a `now_fn` callable returning epoch seconds as a `float`. Tests advance a fake clock explicitly instead of calling `time.sleep()`.
