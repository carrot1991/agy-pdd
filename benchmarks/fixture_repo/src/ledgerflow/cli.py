"""JSON-output command-line interface for LedgerFlow."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence

from ledgerflow.config import LedgerFlowConfig
from ledgerflow.errors import LedgerFlowError
from ledgerflow.service import LedgerFlowService


def build_parser() -> argparse.ArgumentParser:
    """Construct the argparse CLI parser."""
    parser = argparse.ArgumentParser(
        prog="ledgerflow",
        description="Zero-dependency reference ledger and approval workflow CLI",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional path to JSON snapshot storage file",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create-account", help="Create a ledger account")
    p_create.add_argument("--owner", required=True)
    p_create.add_argument("--account-id", default=None)
    p_create.add_argument("--currency", default="USD")
    p_create.add_argument("--balance", type=int, default=0)
    p_create.add_argument("--tier", default="STANDARD")

    p_get = sub.add_parser("get-account", help="Fetch account details")
    p_get.add_argument("--account-id", required=True)

    sub.add_parser("list-accounts", help="List all accounts")

    p_dep = sub.add_parser("deposit", help="Deposit integer minor units")
    p_dep.add_argument("--account-id", required=True)
    p_dep.add_argument("--amount", type=int, required=True)
    p_dep.add_argument("--idempotency-key", default=None)
    p_dep.add_argument("--actor", default="cli")

    p_wd = sub.add_parser("withdraw", help="Withdraw integer minor units")
    p_wd.add_argument("--account-id", required=True)
    p_wd.add_argument("--amount", type=int, required=True)
    p_wd.add_argument("--idempotency-key", default=None)
    p_wd.add_argument("--actor", default="cli")

    p_tx = sub.add_parser("transfer", help="Transfer integer minor units")
    p_tx.add_argument("--source", required=True)
    p_tx.add_argument("--target", required=True)
    p_tx.add_argument("--amount", type=int, required=True)
    p_tx.add_argument("--idempotency-key", default=None)
    p_tx.add_argument("--actor", default="cli")
    p_tx.add_argument("--reason", default="")

    p_audit = sub.add_parser("audit-export", help="Export structured audit events")
    p_audit.add_argument("--entity-id", default=None)
    p_audit.add_argument("--action", default=None)

    p_rec = sub.add_parser("reconcile", help="Reconcile total balance for a currency")
    p_rec.add_argument("--currency", default="USD")

    return parser


def _build_service(db_path: str | None) -> LedgerFlowService:
    config = LedgerFlowConfig()
    if db_path:
        return LedgerFlowService.with_json_storage(db_path, config=config)
    return LedgerFlowService(config=config)


def dispatch(args: argparse.Namespace) -> dict[str, Any]:
    """Execute a parsed CLI command and return a JSON-serializable dict."""
    service = _build_service(args.db)
    cmd = args.command
    if cmd == "create-account":
        account = service.create_account(
            args.owner,
            account_id=args.account_id,
            currency=args.currency,
            initial_balance=args.balance,
            tier=args.tier,
            actor="cli",
        )
        return {"ok": True, "account": account.to_dict()}
    if cmd == "get-account":
        return {"ok": True, "account": service.get_account(args.account_id).to_dict()}
    if cmd == "list-accounts":
        return {"ok": True, "accounts": [a.to_dict() for a in service.list_accounts()]}
    if cmd == "deposit":
        result = service.deposit(
            args.account_id,
            args.amount,
            actor=args.actor,
            idempotency_key=args.idempotency_key,
        )
        return {"ok": True, **result}
    if cmd == "withdraw":
        result = service.withdraw(
            args.account_id,
            args.amount,
            actor=args.actor,
            idempotency_key=args.idempotency_key,
        )
        return {"ok": True, **result}
    if cmd == "transfer":
        result = service.transfer(
            args.source,
            args.target,
            args.amount,
            actor=args.actor,
            idempotency_key=args.idempotency_key,
            reason=args.reason,
        )
        return {"ok": True, **result}
    if cmd == "audit-export":
        events = service.audit.export_events(
            entity_id=args.entity_id,
            action=args.action,
        )
        return {"ok": True, "events": events}
    if cmd == "reconcile":
        total = service.ledger.reconcile_total_balance(args.currency)
        return {"ok": True, "currency": args.currency.upper(), "total_balance": total}
    raise LedgerFlowError(f"Unsupported command: {cmd}", code="LF_VALIDATION")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning process exit code."""
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        payload = dispatch(args)
        print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False))
        return 0
    except LedgerFlowError as exc:
        error_payload = {"ok": False, "error": exc.to_dict()}
        print(json.dumps(error_payload, indent=2, sort_keys=True, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
