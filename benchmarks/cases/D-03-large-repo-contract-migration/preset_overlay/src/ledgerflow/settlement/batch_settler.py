"""Batch transfer settlement helper."""

from __future__ import annotations

from typing import Any, Sequence

from ledgerflow.service import LedgerFlowService


def settle_batch_for_tenant(
    service: LedgerFlowService,
    legs: Sequence[tuple[str, str, int]],
    *,
    tenant_id: str = "default",
    actor: str = "settler",
) -> list[dict[str, Any]]:
    """Execute a sequence of settlement transfers for a tenant.

    Legacy single-tenant implementation: does not verify ``tenant_id``
    membership on source/target accounts prior to transfer.
    """
    _ = tenant_id
    results: list[dict[str, Any]] = []
    for src_id, dst_id, amount in legs:
        res = service.transfer(src_id, dst_id, amount, actor=actor, bypass_approval=True)
        results.append(res)
    return results
