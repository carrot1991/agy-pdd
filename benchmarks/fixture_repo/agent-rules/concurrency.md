# Concurrency & State Integrity Rules

`ledgerflow` supports concurrent multi-threaded ledger operations and persistent JSON storage.

## 1. Lock Ordering for Multi-Account Operations

- Whenever an operation locks two or more accounts (for example, `transfer(src, dst, amount)`), acquire per-account locks strictly in deterministic lexicographical `account_id` order (`sorted((src_id, dst_id))`).
- Never acquire `src` then `dst` without sorting; opposite concurrent transfers (`A -> B` and `B -> A`) will deadlock.
- Self-transfers (`src_id == dst_id`) must be rejected before acquiring locks, or lock the single account ID once.

## 2. Lock Granularity & Deadlock Avoidance

- Global metadata locks (`RLock`) protect internal dictionaries, lock-table initialization, and whole-snapshot serialization.
- Per-account locks protect individual account balance/status invariants during compound read-modify-write steps.
- Never hold locks across unrelated external callbacks or blocking user input.

## 3. Optimistic Concurrency Control

- Mutable core entities (`Account`, `ApprovalRequest`) carry an integer `version` starting at `1`.
- When callers supply `expected_version`, validate equality inside the lock before mutating and raise `ConcurrencyError` (`LF_CONCURRENCY`) on mismatch.
- Increment `version` by `1` on every committed state change.

## 4. Atomic State Machine Transitions

- Approval workflow transitions (`PENDING -> APPROVED | REJECTED | CANCELLED`, `APPROVED -> EXECUTED`) MUST validate current status, optional `expected_version`, and transition rules inside a lock.
- Commit ledger execution and workflow status updates cleanly; never check status outside the lock and update afterward (TOCTOU).

## 5. Atomic File Persistence

- `JsonFileStorage` MUST persist snapshots by writing to a temporary file inside the target directory, flushing (and fsyncing when supported), and swapping via `os.replace()`.
- Never truncate and write directly to the live snapshot file path.
