# Coding Style Rules

These rules are mandatory for every file under `src/ledgerflow/`, `tests/`, and `scripts/`.

## 1. Python Version & Dependencies

- **Zero external dependencies**: Import only Python standard library modules and `ledgerflow.*` internal modules.
- **Python 3.9+ compatibility**:
  - Place `from __future__ import annotations` as the first import in every `.py` file.
  - Do NOT use `match`/`case`, `dataclass(slots=True)`, `type X = ...`, or runtime `isinstance(x, A | B)` expressions.
  - Use `isinstance(x, (A, B))` for multi-type runtime checks.

## 2. Type Annotations & Naming

- Provide explicit parameter and return type annotations for all public classes, methods, and functions.
- Follow PEP 8 naming: `CamelCase` classes, `snake_case` functions/variables, `UPPER_SNAKE_CASE` constants.
- Domain error codes MUST use the `LF_` prefix (for example `LF_VALIDATION`, `LF_INSUFFICIENT_FUNDS`).

## 3. Monetary Precision

- Represent all monetary amounts as integer minor units (cents, `int`).
- **NEVER** use `float` or binary floating-point arithmetic for balances, transfer amounts, limits, or totals.
- Explicitly reject `bool` values passed where an integer amount is expected (`isinstance(amount, bool)`).
- Positive-amount operations (`deposit`, `withdraw`, `transfer`, approval requests) require `amount > 0`.

## 4. Forbidden Patterns

- **No bare `except:`** blocks anywhere in production or script code.
- **No raw secret/token output**: Never pass secrets, API tokens, passwords, private keys, or authorization headers directly to `print()`, `logging`, or unredacted exception messages.
- **No hidden global time in core logic**: Accept an injectable clock (`now_fn: Callable[[], float]`) through `LedgerFlowConfig` so expiration and quota windows remain deterministic in tests.
- Avoid mutable default arguments on functions and dataclasses; use `field(default_factory=...)`.
