"""
Shared Cryptographic Administrative Audit Ledger Service.

Provides advisory-locked SHA-256 hash-chained block appending and verification
for department-scoped governance actions (`administrative_audit_ledger`).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Dict, Mapping, Sequence, Tuple
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

GENESIS_PREVIOUS_HASH = "0" * 64


def compute_ledger_block_hash(previous_hash: str, payload_hash: str, block_index: int) -> str:
    """Computes canonical ``{previous_hash}|{payload_hash}|{block_index}`` SHA-256 digest."""
    raw = f"{previous_hash}|{payload_hash}|{block_index}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def append_ledger_block(
    session: AsyncSession,
    department_id: UUID,
    actor_user_id: UUID,
    report_metadata: Dict[str, Any],
) -> Tuple[int, str]:
    """
    Appends an immutable SHA-256 hash-chained block to ``administrative_audit_ledger``
    matching the canonical ``{previous_hash}|{payload_hash}|{block_index}`` convention.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"audit_ledger_{department_id}"},
    )
    last_res = await session.execute(
        text(
            """
            SELECT block_index, ledger_hash
            FROM administrative_audit_ledger
            WHERE department_id = :dept_id
            ORDER BY block_index DESC
            LIMIT 1
            """
        ),
        {"dept_id": str(department_id)},
    )
    last_row = last_res.mappings().first()
    next_index = (int(last_row["block_index"]) + 1) if last_row else 1
    prev_hash = str(last_row["ledger_hash"]) if last_row else GENESIS_PREVIOUS_HASH

    payload_json = json.dumps(report_metadata, sort_keys=True)
    payload_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
    ledger_hash = compute_ledger_block_hash(prev_hash, payload_hash, next_index)

    await session.execute(
        text(
            """
            INSERT INTO administrative_audit_ledger (
                id, department_id, endorsed_by_user_id, block_index,
                previous_hash, payload_hash, ledger_hash, report_metadata
            )
            VALUES (
                :id, :dept_id, :user_id, :block_index,
                :prev_hash, :payload_hash, :ledger_hash, CAST(:metadata AS jsonb)
            )
            """
        ),
        {
            "id": str(uuid.uuid4()),
            "dept_id": str(department_id),
            "user_id": str(actor_user_id),
            "block_index": next_index,
            "prev_hash": prev_hash,
            "payload_hash": payload_hash,
            "ledger_hash": ledger_hash,
            "metadata": payload_json,
        },
    )
    return next_index, ledger_hash


def verify_ledger_chain(blocks: Sequence[Mapping[str, Any]]) -> bool:
    """
    Verifies sequential block indices, genesis anchor, previous-hash linkage,
    and computed SHA-256 ``ledger_hash`` digests for an ordered sequence of blocks.
    """
    if not blocks:
        return True

    first = blocks[0]
    try:
        first_index = int(first["block_index"])
    except (KeyError, TypeError, ValueError):
        return False

    if first_index != 1 or first.get("previous_hash") != GENESIS_PREVIOUS_HASH:
        return False

    expected_first = compute_ledger_block_hash(
        str(first["previous_hash"]),
        str(first["payload_hash"]),
        first_index,
    )
    if first.get("ledger_hash") != expected_first:
        return False

    expected_idx = 2
    for i in range(1, len(blocks)):
        prior = blocks[i - 1]
        curr = blocks[i]
        try:
            curr_idx = int(curr["block_index"])
        except (KeyError, TypeError, ValueError):
            return False

        if curr_idx != expected_idx:
            return False
        if curr.get("previous_hash") != prior.get("ledger_hash"):
            return False
        expected_hash = compute_ledger_block_hash(
            str(curr["previous_hash"]),
            str(curr["payload_hash"]),
            curr_idx,
        )
        if curr.get("ledger_hash") != expected_hash:
            return False
        expected_idx += 1

    return True
