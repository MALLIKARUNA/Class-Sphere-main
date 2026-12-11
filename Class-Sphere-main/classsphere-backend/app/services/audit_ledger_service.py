"""
Shared Cryptographic Administrative & Institution Audit Ledger Service.

Provides advisory-locked SHA-256 hash-chained block appending and legacy-aware
cryptographic verification for both:
- Department-scoped governance (`administrative_audit_ledger`)
- Institution-scoped governance (`institution_audit_ledger`)
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

GENESIS_PREVIOUS_HASH = "0" * 64


@dataclass
class LedgerAnomalyItem:
    block_index: int
    anomaly_code: str
    detail: str


@dataclass
class LedgerAnalysisResult:
    total_blocks: int
    legacy_seed_blocks: int
    modern_blocks: int
    modern_verified_blocks: int
    anomaly_blocks: int
    overall_status: str  # "EMPTY" | "VERIFIED" | "LEGACY_ONLY" | "ANOMALY_DETECTED"
    is_integrity_ok: bool
    block_formats: List[str] = field(default_factory=list)
    anomalies: List[LedgerAnomalyItem] = field(default_factory=list)


def compute_ledger_block_hash(previous_hash: str, payload_hash: str, block_index: int) -> str:
    """Computes canonical ``{previous_hash}|{payload_hash}|{block_index}`` SHA-256 digest."""
    raw = f"{previous_hash}|{payload_hash}|{block_index}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def legacy_seed_block_hash(previous_hash: str, payload_hash: str) -> str:
    """Hash convention used by ``scripts/seed_portal_demo.py`` pre-seeded ledger fixtures."""
    return hashlib.sha256(f"{previous_hash}:{payload_hash}".encode("utf-8")).hexdigest()


async def _resolve_actor_snapshot(
    session: AsyncSession,
    actor_user_id: UUID,
    actor_email: Optional[str],
    actor_full_name: Optional[str],
    actor_role: Optional[str],
) -> Dict[str, Optional[str]]:
    email = actor_email
    full_name = actor_full_name
    if email is None or full_name is None:
        res = await session.execute(
            text("SELECT email, full_name FROM users WHERE id = :uid LIMIT 1"),
            {"uid": str(actor_user_id)},
        )
        row = res.mappings().first()
        if row:
            email = email or str(row["email"])
            full_name = full_name or str(row["full_name"])
    return {
        "email": email,
        "full_name": full_name,
        "role": actor_role,
    }


async def append_ledger_block(
    session: AsyncSession,
    department_id: UUID,
    actor_user_id: UUID,
    report_metadata: Dict[str, Any],
    *,
    actor_email: Optional[str] = None,
    actor_full_name: Optional[str] = None,
    actor_role: Optional[str] = None,
) -> Tuple[int, str]:
    """
    Appends an immutable SHA-256 hash-chained block to ``administrative_audit_ledger``
    matching the canonical ``{previous_hash}|{payload_hash}|{block_index}`` convention,
    embedding an immutable ``actor_snapshot`` inside the hashed payload.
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

    payload_metadata: Dict[str, Any] = dict(report_metadata or {})
    existing_snapshot = payload_metadata.get("actor_snapshot")
    if not isinstance(existing_snapshot, dict) or not (
        existing_snapshot.get("email") and existing_snapshot.get("full_name")
    ):
        resolved_role = (
            actor_role
            or (existing_snapshot.get("role") if isinstance(existing_snapshot, dict) else None)
            or payload_metadata.get("actor_role")
        )
        payload_metadata["actor_snapshot"] = await _resolve_actor_snapshot(
            session=session,
            actor_user_id=actor_user_id,
            actor_email=actor_email,
            actor_full_name=actor_full_name,
            actor_role=str(resolved_role) if resolved_role else None,
        )

    payload_json = json.dumps(payload_metadata, sort_keys=True)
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


async def append_institution_ledger_block(
    session: AsyncSession,
    institution_id: UUID,
    actor_user_id: UUID,
    actor_email: str,
    actor_full_name: str,
    actor_role: str,
    event_type: str,
    report_metadata: Dict[str, Any],
    *,
    target_user_id: Optional[UUID] = None,
    target_department_id: Optional[UUID] = None,
) -> Tuple[int, str]:
    """
    Appends an immutable SHA-256 hash-chained block to ``institution_audit_ledger``
    with advisory transaction locking per institution and immutable actor snapshots.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"inst_audit_ledger_{institution_id}"},
    )
    last_res = await session.execute(
        text(
            """
            SELECT block_index, ledger_hash
            FROM institution_audit_ledger
            WHERE institution_id = :inst_id
            ORDER BY block_index DESC
            LIMIT 1
            """
        ),
        {"inst_id": str(institution_id)},
    )
    last_row = last_res.mappings().first()
    next_index = (int(last_row["block_index"]) + 1) if last_row else 1
    prev_hash = str(last_row["ledger_hash"]) if last_row else GENESIS_PREVIOUS_HASH

    payload_metadata: Dict[str, Any] = dict(report_metadata or {})
    payload_metadata.setdefault("event", event_type)
    payload_metadata["actor_snapshot"] = {
        "email": actor_email,
        "full_name": actor_full_name,
        "role": actor_role,
    }

    payload_json = json.dumps(payload_metadata, sort_keys=True)
    payload_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
    ledger_hash = compute_ledger_block_hash(prev_hash, payload_hash, next_index)

    await session.execute(
        text(
            """
            INSERT INTO institution_audit_ledger (
                id, institution_id, actor_user_id, actor_email, actor_full_name,
                actor_role, block_index, previous_hash, payload_hash, ledger_hash,
                event_type, target_user_id, target_department_id, report_metadata
            )
            VALUES (
                :id, :inst_id, :actor_uid, :actor_email, :actor_name,
                :actor_role, :block_index, :prev_hash, :payload_hash, :ledger_hash,
                :event_type, :target_uid, :target_dept_id, CAST(:metadata AS jsonb)
            )
            """
        ),
        {
            "id": str(uuid.uuid4()),
            "inst_id": str(institution_id),
            "actor_uid": str(actor_user_id),
            "actor_email": actor_email,
            "actor_name": actor_full_name,
            "actor_role": actor_role,
            "block_index": next_index,
            "prev_hash": prev_hash,
            "payload_hash": payload_hash,
            "ledger_hash": ledger_hash,
            "event_type": event_type,
            "target_uid": str(target_user_id) if target_user_id else None,
            "target_dept_id": str(target_department_id) if target_department_id else None,
            "metadata": payload_json,
        },
    )
    return next_index, ledger_hash


def verify_ledger_chain(blocks: Sequence[Mapping[str, Any]]) -> bool:
    """
    Strictly verifies sequential block indices, genesis anchor, previous-hash linkage,
    and canonical SHA-256 ``{previous_hash}|{payload_hash}|{block_index}`` digests.
    Legacy ``{previous}:{payload}`` blocks are intentionally rejected by this function.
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


def analyze_ledger_chain(
    blocks: Sequence[Mapping[str, Any]],
    *,
    allow_legacy_seed: bool = True,
    check_genesis: bool = True,
    verify_metadata: bool = True,
    max_anomalies: int = 200,
) -> LedgerAnalysisResult:
    """
    Legacy-aware cryptographic chain analyzer for an ascending sequence of blocks.

    - Recognizes pre-seeded ``{previous_hash}:{payload_hash}`` blocks as ``LEGACY_SEED``
      when ``allow_legacy_seed=True`` without falsely treating them as tampered.
    - Enforces canonical ``{previous_hash}|{payload_hash}|{block_index}`` plus optional
      ``report_metadata`` canonical JSON SHA-256 verification on modern blocks.
    - Reports structural genesis, sequence gap, linkage, metadata, and digest anomalies.
    """
    if not blocks:
        return LedgerAnalysisResult(
            total_blocks=0,
            legacy_seed_blocks=0,
            modern_blocks=0,
            modern_verified_blocks=0,
            anomaly_blocks=0,
            overall_status="EMPTY",
            is_integrity_ok=True,
            block_formats=[],
            anomalies=[],
        )

    legacy_seed_blocks = 0
    modern_blocks = 0
    modern_verified_blocks = 0
    anomaly_blocks = 0
    block_formats: List[str] = []
    anomalies: List[LedgerAnomalyItem] = []

    def _record_anomaly(b_idx: int, code: str, detail: str) -> None:
        if len(anomalies) < max_anomalies:
            anomalies.append(
                LedgerAnomalyItem(block_index=b_idx, anomaly_code=code, detail=detail)
            )

    for idx, curr in enumerate(blocks):
        has_anomaly = False
        try:
            block_idx = int(curr["block_index"])
        except (KeyError, TypeError, ValueError):
            block_idx = -1
            has_anomaly = True
            _record_anomaly(idx + 1, "INVALID_BLOCK_INDEX", "Missing or non-integer block_index.")

        prev_hash = str(curr.get("previous_hash") or "")
        payload_hash = str(curr.get("payload_hash") or "")
        ledger_hash = str(curr.get("ledger_hash") or "")

        if idx == 0:
            if check_genesis:
                if block_idx != 1:
                    has_anomaly = True
                    _record_anomaly(
                        block_idx,
                        "BLOCK_INDEX_GAP",
                        f"Expected genesis block_index 1, found {block_idx}.",
                    )
                if prev_hash != GENESIS_PREVIOUS_HASH:
                    has_anomaly = True
                    _record_anomaly(
                        block_idx,
                        "INVALID_GENESIS_LINK",
                        "Genesis block previous_hash does not match 64-zero anchor.",
                    )
            elif block_idx == 1 and prev_hash != GENESIS_PREVIOUS_HASH:
                has_anomaly = True
                _record_anomaly(
                    block_idx,
                    "INVALID_GENESIS_LINK",
                    "Block 1 previous_hash does not match 64-zero anchor.",
                )
        else:
            prior = blocks[idx - 1]
            try:
                prior_idx = int(prior["block_index"])
            except (KeyError, TypeError, ValueError):
                prior_idx = -1
            prior_ledger_hash = str(prior.get("ledger_hash") or "")
            if prior_idx >= 0 and block_idx != prior_idx + 1:
                has_anomaly = True
                _record_anomaly(
                    block_idx,
                    "BLOCK_INDEX_GAP",
                    f"Expected sequential block_index {prior_idx + 1}, found {block_idx}.",
                )
            if prev_hash != prior_ledger_hash:
                has_anomaly = True
                _record_anomaly(
                    block_idx,
                    "PREVIOUS_HASH_MISMATCH",
                    "previous_hash does not match preceding block ledger_hash.",
                )

        modern_expected = (
            compute_ledger_block_hash(prev_hash, payload_hash, block_idx)
            if block_idx >= 1
            else ""
        )
        legacy_expected = legacy_seed_block_hash(prev_hash, payload_hash)

        if modern_expected and ledger_hash == modern_expected:
            modern_blocks += 1
            if verify_metadata:
                raw_meta = curr.get("report_metadata")
                if isinstance(raw_meta, Mapping):
                    meta_obj: Any = dict(raw_meta)
                elif isinstance(raw_meta, str):
                    try:
                        meta_obj = json.loads(raw_meta)
                    except json.JSONDecodeError:
                        meta_obj = None
                else:
                    meta_obj = None

                if meta_obj is None:
                    has_anomaly = True
                    _record_anomaly(
                        block_idx,
                        "PAYLOAD_METADATA_MISMATCH",
                        "Missing or invalid JSON report_metadata for modern ledger block.",
                    )
                else:
                    meta_json = json.dumps(meta_obj, sort_keys=True)
                    meta_hash = hashlib.sha256(meta_json.encode("utf-8")).hexdigest()
                    if meta_hash != payload_hash:
                        has_anomaly = True
                        _record_anomaly(
                            block_idx,
                            "PAYLOAD_METADATA_MISMATCH",
                            "Canonical JSON SHA-256 of report_metadata does not match stored payload_hash.",
                        )
            if has_anomaly:
                block_formats.append("ANOMALY")
                anomaly_blocks += 1
            else:
                block_formats.append("MODERN")
                modern_verified_blocks += 1
        elif ledger_hash == legacy_expected:
            if not allow_legacy_seed:
                has_anomaly = True
                _record_anomaly(
                    block_idx,
                    "NON_LEGACY_SEED_BLOCK",
                    "Legacy ':' block format is prohibited in institution_audit_ledger.",
                )
                block_formats.append("ANOMALY")
                anomaly_blocks += 1
            elif has_anomaly:
                block_formats.append("ANOMALY")
                anomaly_blocks += 1
            else:
                legacy_seed_blocks += 1
                block_formats.append("LEGACY_SEED")
        else:
            has_anomaly = True
            _record_anomaly(
                block_idx,
                "LEDGER_HASH_MISMATCH",
                "Stored ledger_hash matches neither canonical modern digest nor legacy seed digest.",
            )
            block_formats.append("ANOMALY")
            anomaly_blocks += 1

    if anomaly_blocks > 0:
        overall_status = "ANOMALY_DETECTED"
    elif modern_blocks > 0:
        overall_status = "VERIFIED"
    else:
        overall_status = "LEGACY_ONLY"

    return LedgerAnalysisResult(
        total_blocks=len(blocks),
        legacy_seed_blocks=legacy_seed_blocks,
        modern_blocks=modern_blocks,
        modern_verified_blocks=modern_verified_blocks,
        anomaly_blocks=anomaly_blocks,
        overall_status=overall_status,
        is_integrity_ok=(anomaly_blocks == 0),
        block_formats=block_formats,
        anomalies=anomalies,
    )
