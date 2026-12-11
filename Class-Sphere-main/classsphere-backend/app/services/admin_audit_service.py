"""
Stage 7 — Governance & Audit Service.

Provides:
- Unified bounded cursor-paginated audit feed (`GET /admin/audit/events`) combining
  ``institution_audit_ledger`` and verified ``administrative_audit_ledger`` scopes
  without loading entire ledgers into memory.
- Ledger inventory + live PostgreSQL catalog privilege/FORCE-RLS inspection
  (`GET /admin/audit/ledgers`).
- Explicit full-chain cryptographic + metadata verification (`POST /admin/audit/verify`)
  with legacy ``{prev}:{payload}`` seed compatibility.
- Bounded attendance verification override audit history (`GET /admin/audit/attendance-overrides`).

Biometric consent logs (``biometric_consent_audit_logs``) are intentionally excluded.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
import hashlib
import json
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import validate_uuid_input
from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import AppException, NotFoundError
from app.schemas.admin_audit import (
    ActorSnapshotStatusLiteral,
    AdminAttendanceOverrideItem,
    AdminAttendanceOverridesResponse,
    AdminAuditEventItem,
    AdminAuditEventsResponse,
    AdminAuditLedgerInventoryItem,
    AdminAuditLedgersResponse,
    AdminAuditTablePrivilegeReport,
    AdminAuditVerifyAnomaly,
    AdminAuditVerifyLedgerResult,
    AdminAuditVerifyRequest,
    AdminAuditVerifyResponse,
    AuditBlockFormatLiteral,
    AuditScopeFilterLiteral,
    PaginationDirectionLiteral,
)
from app.services import audit_ledger_service
from app.services.admin_service import _ensure_admin_context, verified_department_rls_scope

_MAX_SMALL_OFFSET = 500
_LEDGER_SAMPLE_LIMIT = 10
_BIOMETRIC_EXCLUSION_NOTE = (
    "Biometric consent audit logs (biometric_consent_audit_logs) are intentionally "
    "excluded from Stage 7 administrative governance feeds to preserve privacy isolation."
)
_AUDIT_TABLES = (
    "administrative_audit_ledger",
    "institution_audit_ledger",
    "attendance_verification_audits",
)


@dataclass(frozen=True)
class _PaginationKey:
    created_at: datetime
    block_index: int
    row_id: UUID

    def sort_tuple(self) -> Tuple[datetime, int, int]:
        ts = self.created_at
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        else:
            ts = ts.astimezone(timezone.utc)
        return (ts, int(self.block_index), self.row_id.int)


def _encode_cursor(key: _PaginationKey) -> str:
    ts = key.created_at
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    payload = {
        "v": 1,
        "ts": ts.isoformat(timespec="microseconds"),
        "bi": int(key.block_index),
        "id": str(key.row_id),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> _PaginationKey:
    if not cursor or len(cursor) > 512:
        raise AppException(
            message="Invalid or malformed pagination cursor.",
            code="INVALID_PAGINATION_CURSOR",
            status_code=400,
        )
    try:
        padded = cursor + ("=" * ((4 - (len(cursor) % 4)) % 4))
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("v") != 1:
            raise ValueError("Unsupported cursor version")
        ts_raw = str(data["ts"])
        dt = datetime.fromisoformat(ts_raw)
        if dt.tzinfo is None:
            raise ValueError("Cursor timestamp missing timezone")
        dt_utc = dt.astimezone(timezone.utc)
        bi = int(data["bi"])
        if bi < 0:
            raise ValueError("Cursor block_index invalid")
        rid = UUID(str(data["id"]))
        return _PaginationKey(created_at=dt_utc, block_index=bi, row_id=rid)
    except Exception as exc:
        raise AppException(
            message="Invalid or malformed pagination cursor.",
            code="INVALID_PAGINATION_CURSOR",
            status_code=400,
        ) from exc


def _parse_date_bound(raw: Optional[str], *, is_end: bool, field_name: str) -> Optional[datetime]:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        # Pure YYYY-MM-DD date string -> full UTC day bounds
        if len(cleaned) == 10 and "T" not in cleaned and " " not in cleaned:
            d = date.fromisoformat(cleaned)
            return datetime.combine(
                d,
                time(23, 59, 59, 999999) if is_end else time(0, 0, 0, 0),
                tzinfo=timezone.utc,
            )
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError as exc:
        raise AppException(
            message=f"Invalid {field_name} filter value. Use ISO-8601 date or timestamp.",
            code="INVALID_DATE_FILTER",
            status_code=400,
        ) from exc


def _validate_pagination_args(
    cursor: Optional[str],
    offset: int,
    direction: PaginationDirectionLiteral,
) -> Optional[_PaginationKey]:
    if offset > _MAX_SMALL_OFFSET:
        raise AppException(
            message=(
                f"Offset pagination is bounded to {_MAX_SMALL_OFFSET}. "
                "Use cursor-based pagination for deeper ledger history."
            ),
            code="CURSOR_REQUIRED_FOR_LARGE_OFFSET",
            status_code=400,
        )
    if cursor is not None and offset > 0:
        raise AppException(
            message="offset cannot be combined with cursor pagination.",
            code="INVALID_PAGINATION_PARAMS",
            status_code=400,
        )
    if cursor is None and direction == "prev":
        raise AppException(
            message="direction='prev' requires a valid cursor.",
            code="INVALID_PAGINATION_PARAMS",
            status_code=400,
        )
    return _decode_cursor(cursor) if cursor is not None else None


async def _fetch_tenant_departments(session: AsyncSession, inst_id: UUID) -> List[Dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                """
                SELECT id, code, name
                FROM departments
                WHERE institution_id = :inst_id
                ORDER BY LOWER(code) ASC, id ASC
                """
            ),
            {"inst_id": str(inst_id)},
        )
    ).mappings().all()
    return [dict(r) for r in rows]


def _resolve_target_departments(
    all_depts: Sequence[Mapping[str, Any]],
    department_id: Optional[UUID | str],
) -> Tuple[Optional[Mapping[str, Any]], List[Mapping[str, Any]]]:
    if department_id is None:
        return None, list(all_depts)
    dept_uuid = validate_uuid_input(department_id, "department_id")
    matched = next((d for d in all_depts if d["id"] == dept_uuid), None)
    if matched is None:
        raise NotFoundError(
            "Department not found in your institution.",
            code="DEPARTMENT_NOT_FOUND",
        )
    return matched, [matched]


def _classify_single_block(
    *,
    ledger_scope: str,
    block_index: int,
    previous_hash: str,
    payload_hash: str,
    ledger_hash: str,
    report_metadata: Any,
) -> AuditBlockFormatLiteral:
    modern_expected = audit_ledger_service.compute_ledger_block_hash(
        previous_hash, payload_hash, block_index
    )
    if ledger_hash == modern_expected:
        if block_index == 1 and previous_hash != audit_ledger_service.GENESIS_PREVIOUS_HASH:
            return "ANOMALY"
        if isinstance(report_metadata, Mapping):
            canonical_json = json.dumps(dict(report_metadata), sort_keys=True)
            computed_payload = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
            if computed_payload != payload_hash:
                return "ANOMALY"
            return "MODERN"
        return "ANOMALY"

    if ledger_scope == "DEPARTMENT":
        legacy_expected = audit_ledger_service.legacy_seed_block_hash(previous_hash, payload_hash)
        if ledger_hash == legacy_expected:
            if block_index == 1 and previous_hash != audit_ledger_service.GENESIS_PREVIOUS_HASH:
                return "ANOMALY"
            return "LEGACY_SEED"

    return "ANOMALY"


def _extract_department_historical_actor(
    report_metadata: Mapping[str, Any],
) -> Tuple[Optional[str], Optional[str], Optional[str], ActorSnapshotStatusLiteral]:
    snap = report_metadata.get("actor_snapshot")
    if isinstance(snap, Mapping) and (snap.get("email") or snap.get("full_name")):
        email = str(snap["email"]) if snap.get("email") else None
        full_name = str(snap["full_name"]) if snap.get("full_name") else None
        role_val = snap.get("role") or report_metadata.get("actor_role")
        role = str(role_val) if role_val else None
        if email and full_name:
            return full_name, email, role, "IMMUTABLE_SNAPSHOT"
        return full_name, email, role, "PARTIAL_LEGACY_SNAPSHOT"

    endorsed_by = report_metadata.get("endorsed_by")
    actor_role = report_metadata.get("actor_role")
    if endorsed_by or actor_role:
        return (
            str(endorsed_by) if endorsed_by else None,
            None,
            str(actor_role) if actor_role else None,
            "PARTIAL_LEGACY_SNAPSHOT",
        )

    return None, None, None, "NO_HISTORICAL_SNAPSHOT"


def _derive_department_event_type(meta: Mapping[str, Any]) -> str:
    ev = meta.get("event")
    if ev:
        return str(ev)
    if "term" in meta:
        return f"SEED_BLOCK ({meta['term']})"
    return "DEPARTMENT_AUDIT_EVENT"


def _build_event_sql_filters(
    *,
    alias: str,
    is_institution: bool,
    department_id_filter: Optional[UUID],
    event_type: Optional[str],
    actor_search: Optional[str],
    dt_from: Optional[datetime],
    dt_to: Optional[datetime],
    params: Dict[str, Any],
) -> str:
    clauses: List[str] = []

    if is_institution:
        clauses.append(f"{alias}.institution_id = :inst_id")
        if department_id_filter is not None:
            clauses.append(f"{alias}.target_department_id = :filter_dept_id")
            params["filter_dept_id"] = str(department_id_filter)
    else:
        clauses.append(f"{alias}.department_id = :dept_id")

    if event_type:
        params["event_type_exact"] = event_type.strip().upper()
        if is_institution:
            clauses.append(f"UPPER({alias}.event_type) = :event_type_exact")
        else:
            clauses.append(
                f"""UPPER(
                    COALESCE(
                        NULLIF({alias}.report_metadata->>'event', ''),
                        CASE
                            WHEN {alias}.report_metadata ? 'term'
                            THEN 'SEED_BLOCK (' || ({alias}.report_metadata->>'term') || ')'
                            ELSE 'DEPARTMENT_AUDIT_EVENT'
                        END
                    )
                ) = :event_type_exact"""
            )

    if actor_search:
        params["actor_pattern"] = f"%{actor_search.strip()}%"
        if is_institution:
            clauses.append(
                f"({alias}.actor_full_name ILIKE :actor_pattern OR {alias}.actor_email ILIKE :actor_pattern OR {alias}.actor_role ILIKE :actor_pattern)"
            )
        else:
            clauses.append(
                f"""(
                    COALESCE({alias}.report_metadata->'actor_snapshot'->>'full_name', '') ILIKE :actor_pattern
                    OR COALESCE({alias}.report_metadata->'actor_snapshot'->>'email', '') ILIKE :actor_pattern
                    OR COALESCE({alias}.report_metadata->'actor_snapshot'->>'role', '') ILIKE :actor_pattern
                    OR COALESCE({alias}.report_metadata->>'endorsed_by', '') ILIKE :actor_pattern
                    OR COALESCE({alias}.report_metadata->>'actor_role', '') ILIKE :actor_pattern
                )"""
            )

    if dt_from is not None:
        params["dt_from"] = dt_from
        clauses.append(f"{alias}.created_at >= :dt_from")
    if dt_to is not None:
        params["dt_to"] = dt_to
        clauses.append(f"{alias}.created_at <= :dt_to")

    return " AND ".join(clauses)


def _apply_keyset_clause(
    where_sql: str,
    *,
    alias: str,
    block_col: str,
    cursor_key: Optional[_PaginationKey],
    direction: PaginationDirectionLiteral,
    params: Dict[str, Any],
) -> Tuple[str, str]:
    if cursor_key is None:
        return where_sql, f"{alias}.created_at DESC, {block_col} DESC, {alias}.id DESC"

    params["c_ts"] = cursor_key.created_at
    params["c_bi"] = cursor_key.block_index
    params["c_id"] = str(cursor_key.row_id)

    op = "<" if direction == "next" else ">"
    order_dir = "DESC" if direction == "next" else "ASC"
    keyset_sql = (
        f"({alias}.created_at, {block_col}, {alias}.id) "
        f"{op} (:c_ts, :c_bi, CAST(:c_id AS uuid))"
    )
    combined = f"{where_sql} AND {keyset_sql}" if where_sql else keyset_sql
    order_sql = f"{alias}.created_at {order_dir}, {block_col} {order_dir}, {alias}.id {order_dir}"
    return combined, order_sql


def _row_to_event_item(
    row: Mapping[str, Any],
    *,
    ledger_scope: str,
    inst_id: UUID,
    dept_info: Optional[Mapping[str, Any]],
) -> AdminAuditEventItem:
    raw_meta = row.get("report_metadata")
    meta: Dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}
    block_idx = int(row["block_index"])
    prev_hash = str(row["previous_hash"])
    payload_hash = str(row["payload_hash"])
    ledger_hash = str(row["ledger_hash"])

    block_format = _classify_single_block(
        ledger_scope=ledger_scope,
        block_index=block_idx,
        previous_hash=prev_hash,
        payload_hash=payload_hash,
        ledger_hash=ledger_hash,
        report_metadata=meta,
    )

    if ledger_scope == "INSTITUTION":
        return AdminAuditEventItem(
            ledger_scope="INSTITUTION",
            row_id=row["id"],
            institution_id=inst_id,
            department_id=row["target_department_id"],
            department_code=str(row["target_dept_code"]) if row.get("target_dept_code") else None,
            department_name=str(row["target_dept_name"]) if row.get("target_dept_name") else None,
            block_index=block_idx,
            event_type=str(row["event_type"]),
            historical_actor_name=str(row["actor_full_name"]),
            historical_actor_email=str(row["actor_email"]),
            historical_actor_role=str(row["actor_role"]),
            actor_snapshot_status="IMMUTABLE_SNAPSHOT",
            actor_user_id=row["actor_user_id"],
            target_user_id=row.get("target_user_id"),
            target_department_id=row.get("target_department_id"),
            block_format=block_format,
            previous_hash=prev_hash,
            payload_hash=payload_hash,
            ledger_hash=ledger_hash,
            report_metadata=meta,
            created_at=row["created_at"],
        )

    assert dept_info is not None
    actor_name, actor_email, actor_role, snap_status = _extract_department_historical_actor(meta)
    return AdminAuditEventItem(
        ledger_scope="DEPARTMENT",
        row_id=row["id"],
        institution_id=inst_id,
        department_id=dept_info["id"],
        department_code=str(dept_info["code"]),
        department_name=str(dept_info["name"]),
        block_index=block_idx,
        event_type=_derive_department_event_type(meta),
        historical_actor_name=actor_name,
        historical_actor_email=actor_email,
        historical_actor_role=actor_role,
        actor_snapshot_status=snap_status,
        actor_user_id=row.get("endorsed_by_user_id"),
        target_user_id=None,
        target_department_id=dept_info["id"],
        block_format=block_format,
        previous_hash=prev_hash,
        payload_hash=payload_hash,
        ledger_hash=ledger_hash,
        report_metadata=meta,
        created_at=row["created_at"],
    )


def _event_sort_key(item: AdminAuditEventItem) -> Tuple[datetime, int, int]:
    return _PaginationKey(
        created_at=item.created_at,
        block_index=item.block_index,
        row_id=item.row_id,
    ).sort_tuple()


async def list_audit_events(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    *,
    scope: AuditScopeFilterLiteral = "ALL",
    department_id: Optional[UUID | str] = None,
    event_type: Optional[str] = None,
    actor_search: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    limit: int = 25,
    offset: int = 0,
    cursor: Optional[str] = None,
    direction: PaginationDirectionLiteral = "next",
) -> AdminAuditEventsResponse:
    """
    Query unified institution + department audit history using bounded SQL fetches
    (keyset cursor pagination or bounded small offsets <= 500) and immutable actor snapshots.
    """
    inst_id = _ensure_admin_context(current_user)
    cursor_key = _validate_pagination_args(cursor, offset, direction)

    dt_from = _parse_date_bound(date_from, is_end=False, field_name="date_from")
    dt_to = _parse_date_bound(date_to, is_end=True, field_name="date_to")
    if dt_from is not None and dt_to is not None and dt_from > dt_to:
        raise AppException(
            message="date_from must not be later than date_to.",
            code="INVALID_DATE_RANGE",
            status_code=400,
        )

    all_depts = await _fetch_tenant_departments(session, inst_id)
    selected_dept, target_depts = _resolve_target_departments(all_depts, department_id)
    selected_dept_id = selected_dept["id"] if selected_dept is not None else None

    include_institution = scope in ("ALL", "INSTITUTION")
    include_departments = scope in ("ALL", "DEPARTMENT")

    fetch_cap = (offset + limit + 1) if cursor_key is None else (limit + 1)
    total_count = 0
    candidate_items: List[AdminAuditEventItem] = []

    if include_institution:
        inst_params: Dict[str, Any] = {"inst_id": str(inst_id)}
        inst_where = _build_event_sql_filters(
            alias="l",
            is_institution=True,
            department_id_filter=selected_dept_id,
            event_type=event_type,
            actor_search=actor_search,
            dt_from=dt_from,
            dt_to=dt_to,
            params=inst_params,
        )
        total_count += int(
            (
                await session.execute(
                    text(f"SELECT COUNT(*) FROM institution_audit_ledger l WHERE {inst_where}"),
                    inst_params,
                )
            ).scalar()
            or 0
        )

        page_params = dict(inst_params)
        page_where, order_sql = _apply_keyset_clause(
            inst_where,
            alias="l",
            block_col="l.block_index",
            cursor_key=cursor_key,
            direction=direction,
            params=page_params,
        )
        page_params["fetch_cap"] = fetch_cap
        inst_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT
                        l.id, l.institution_id, l.actor_user_id, l.actor_email,
                        l.actor_full_name, l.actor_role, l.block_index, l.previous_hash,
                        l.payload_hash, l.ledger_hash, l.event_type,
                        l.target_user_id, l.target_department_id, l.report_metadata,
                        l.created_at,
                        d.code AS target_dept_code, d.name AS target_dept_name
                    FROM institution_audit_ledger l
                    LEFT JOIN departments d
                      ON d.id = l.target_department_id
                     AND d.institution_id = l.institution_id
                    WHERE {page_where}
                    ORDER BY {order_sql}
                    LIMIT :fetch_cap
                    """
                ),
                page_params,
            )
        ).mappings().all()
        for r in inst_rows:
            candidate_items.append(
                _row_to_event_item(
                    r, ledger_scope="INSTITUTION", inst_id=inst_id, dept_info=None
                )
            )

    if include_departments:
        for dept in target_depts:
            dept_uuid: UUID = dept["id"]
            async with verified_department_rls_scope(session, inst_id, dept_uuid):
                dept_params: Dict[str, Any] = {"dept_id": str(dept_uuid)}
                dept_where = _build_event_sql_filters(
                    alias="l",
                    is_institution=False,
                    department_id_filter=None,
                    event_type=event_type,
                    actor_search=actor_search,
                    dt_from=dt_from,
                    dt_to=dt_to,
                    params=dept_params,
                )
                total_count += int(
                    (
                        await session.execute(
                            text(
                                f"SELECT COUNT(*) FROM administrative_audit_ledger l WHERE {dept_where}"
                            ),
                            dept_params,
                        )
                    ).scalar()
                    or 0
                )

                page_params = dict(dept_params)
                page_where, order_sql = _apply_keyset_clause(
                    dept_where,
                    alias="l",
                    block_col="l.block_index",
                    cursor_key=cursor_key,
                    direction=direction,
                    params=page_params,
                )
                page_params["fetch_cap"] = fetch_cap
                dept_rows = (
                    await session.execute(
                        text(
                            f"""
                            SELECT
                                l.id, l.department_id, l.endorsed_by_user_id, l.block_index,
                                l.previous_hash, l.payload_hash, l.ledger_hash,
                                l.report_metadata, l.created_at
                            FROM administrative_audit_ledger l
                            WHERE {page_where}
                            ORDER BY {order_sql}
                            LIMIT :fetch_cap
                            """
                        ),
                        page_params,
                    )
                ).mappings().all()
                for r in dept_rows:
                    candidate_items.append(
                        _row_to_event_item(
                            r, ledger_scope="DEPARTMENT", inst_id=inst_id, dept_info=dept
                        )
                    )

    if cursor_key is None:
        candidate_items.sort(key=_event_sort_key, reverse=True)
        page_items = candidate_items[offset : offset + limit]
        has_more = len(candidate_items) > (offset + limit)
        has_prev = offset > 0 and len(page_items) > 0
    elif direction == "next":
        candidate_items.sort(key=_event_sort_key, reverse=True)
        has_more = len(candidate_items) > limit
        page_items = candidate_items[:limit]
        has_prev = (
            await _any_event_exists_beyond(
                session=session,
                inst_id=inst_id,
                include_institution=include_institution,
                include_departments=include_departments,
                selected_dept_id=selected_dept_id,
                target_depts=target_depts,
                event_type=event_type,
                actor_search=actor_search,
                dt_from=dt_from,
                dt_to=dt_to,
                boundary_key=_PaginationKey(
                    created_at=page_items[0].created_at,
                    block_index=page_items[0].block_index,
                    row_id=page_items[0].row_id,
                ),
                direction="prev",
            )
            if page_items
            else total_count > 0
        )
    else:
        # direction == "prev": merge closest newer items ASC, then reverse to DESC
        candidate_items.sort(key=_event_sort_key, reverse=False)
        has_prev = len(candidate_items) > limit
        closest_asc = candidate_items[:limit]
        page_items = list(reversed(closest_asc))
        has_more = (
            await _any_event_exists_beyond(
                session=session,
                inst_id=inst_id,
                include_institution=include_institution,
                include_departments=include_departments,
                selected_dept_id=selected_dept_id,
                target_depts=target_depts,
                event_type=event_type,
                actor_search=actor_search,
                dt_from=dt_from,
                dt_to=dt_to,
                boundary_key=_PaginationKey(
                    created_at=page_items[-1].created_at,
                    block_index=page_items[-1].block_index,
                    row_id=page_items[-1].row_id,
                ),
                direction="next",
            )
            if page_items
            else total_count > 0
        )

    next_cursor = (
        _encode_cursor(
            _PaginationKey(
                created_at=page_items[-1].created_at,
                block_index=page_items[-1].block_index,
                row_id=page_items[-1].row_id,
            )
        )
        if page_items and has_more
        else None
    )
    prev_cursor = (
        _encode_cursor(
            _PaginationKey(
                created_at=page_items[0].created_at,
                block_index=page_items[0].block_index,
                row_id=page_items[0].row_id,
            )
        )
        if page_items and has_prev
        else None
    )

    return AdminAuditEventsResponse(
        scope=scope,
        events=page_items,
        total_count=total_count,
        limit=limit,
        offset_used=offset if cursor_key is None and offset > 0 else None,
        next_cursor=next_cursor,
        prev_cursor=prev_cursor,
        has_more=has_more,
        has_prev=has_prev,
        biometric_consent_excluded=True,
        biometric_exclusion_note=_BIOMETRIC_EXCLUSION_NOTE,
    )


async def _any_event_exists_beyond(
    *,
    session: AsyncSession,
    inst_id: UUID,
    include_institution: bool,
    include_departments: bool,
    selected_dept_id: Optional[UUID],
    target_depts: Sequence[Mapping[str, Any]],
    event_type: Optional[str],
    actor_search: Optional[str],
    dt_from: Optional[datetime],
    dt_to: Optional[datetime],
    boundary_key: _PaginationKey,
    direction: PaginationDirectionLiteral,
) -> bool:
    if include_institution:
        params: Dict[str, Any] = {"inst_id": str(inst_id)}
        where_sql = _build_event_sql_filters(
            alias="l",
            is_institution=True,
            department_id_filter=selected_dept_id,
            event_type=event_type,
            actor_search=actor_search,
            dt_from=dt_from,
            dt_to=dt_to,
            params=params,
        )
        b_where, _ = _apply_keyset_clause(
            where_sql,
            alias="l",
            block_col="l.block_index",
            cursor_key=boundary_key,
            direction=direction,
            params=params,
        )
        found = (
            await session.execute(
                text(f"SELECT 1 FROM institution_audit_ledger l WHERE {b_where} LIMIT 1"),
                params,
            )
        ).first()
        if found is not None:
            return True

    if include_departments:
        for dept in target_depts:
            dept_uuid: UUID = dept["id"]
            async with verified_department_rls_scope(session, inst_id, dept_uuid):
                params = {"dept_id": str(dept_uuid)}
                where_sql = _build_event_sql_filters(
                    alias="l",
                    is_institution=False,
                    department_id_filter=None,
                    event_type=event_type,
                    actor_search=actor_search,
                    dt_from=dt_from,
                    dt_to=dt_to,
                    params=params,
                )
                b_where, _ = _apply_keyset_clause(
                    where_sql,
                    alias="l",
                    block_col="l.block_index",
                    cursor_key=boundary_key,
                    direction=direction,
                    params=params,
                )
                found = (
                    await session.execute(
                        text(
                            f"SELECT 1 FROM administrative_audit_ledger l WHERE {b_where} LIMIT 1"
                        ),
                        params,
                    )
                ).first()
                if found is not None:
                    return True

    return False


async def _fetch_privilege_posture(
    session: AsyncSession,
) -> List[AdminAuditTablePrivilegeReport]:
    rows = (
        await session.execute(
            text(
                """
                SELECT
                    c.relname AS table_name,
                    c.relrowsecurity AS rls_enabled,
                    c.relforcerowsecurity AS rls_forced,
                    pg_get_userbyid(c.relowner) AS owner,
                    (
                        SELECT COALESCE(array_agg(DISTINCT g.priv ORDER BY g.priv), ARRAY[]::text[])
                        FROM (
                            SELECT a.privilege_type::text AS priv
                            FROM aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner))) a
                            WHERE a.grantee = 0
                        ) g
                    ) AS public_grants,
                    (
                        SELECT COALESCE(array_agg(DISTINCT g.priv ORDER BY g.priv), ARRAY[]::text[])
                        FROM (
                            SELECT a.privilege_type::text AS priv
                            FROM aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner))) a
                            WHERE a.grantee <> 0
                              AND pg_get_userbyid(a.grantee) = 'classsphere_app'
                        ) g
                    ) AS app_role_grants
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relname = ANY(:table_names)
                ORDER BY c.relname ASC
                """
            ),
            {"table_names": list(_AUDIT_TABLES)},
        )
    ).mappings().all()

    reports: List[AdminAuditTablePrivilegeReport] = []
    for r in rows:
        owner = str(r["owner"])
        rls_enabled = bool(r["rls_enabled"])
        rls_forced = bool(r["rls_forced"])
        public_grants = sorted(str(p) for p in (r["public_grants"] or []))
        app_grants = sorted(str(p) for p in (r["app_role_grants"] or []))
        append_only = (
            rls_enabled
            and rls_forced
            and len(public_grants) == 0
            and owner != "classsphere_app"
            and set(app_grants).issubset({"INSERT", "SELECT"})
        )
        reports.append(
            AdminAuditTablePrivilegeReport(
                table_name=str(r["table_name"]),
                owner=owner,
                rls_enabled=rls_enabled,
                rls_forced=rls_forced,
                public_grants=public_grants,
                app_role_grants=app_grants,
                append_only_verified=append_only,
            )
        )
    return reports


async def get_audit_ledgers_inventory(
    session: AsyncSession,
    current_user: AuthenticatedUser,
) -> AdminAuditLedgersResponse:
    """
    Return bounded recent-window integrity inventory across institution and department ledgers
    plus live PostgreSQL catalog privilege/RLS inspection across all 3 audit tables.
    """
    inst_id = _ensure_admin_context(current_user)

    inst_total = int(
        (
            await session.execute(
                text(
                    "SELECT COUNT(*) FROM institution_audit_ledger WHERE institution_id = :inst_id"
                ),
                {"inst_id": str(inst_id)},
            )
        ).scalar()
        or 0
    )
    inst_recent = (
        await session.execute(
            text(
                """
                SELECT block_index, previous_hash, payload_hash, ledger_hash, report_metadata, created_at
                FROM institution_audit_ledger
                WHERE institution_id = :inst_id
                ORDER BY block_index DESC
                LIMIT :lim
                """
            ),
            {"inst_id": str(inst_id), "lim": _LEDGER_SAMPLE_LIMIT},
        )
    ).mappings().all()

    inst_analysis = audit_ledger_service.analyze_ledger_chain(
        list(reversed(inst_recent)),
        allow_legacy_seed=False,
        check_genesis=(inst_total <= len(inst_recent)),
        verify_metadata=True,
    )
    inst_latest = inst_recent[0] if inst_recent else None
    inst_inventory = AdminAuditLedgerInventoryItem(
        ledger_scope="INSTITUTION",
        department_id=None,
        department_code=None,
        department_name="Institution Governance",
        total_blocks=inst_total,
        latest_block_index=int(inst_latest["block_index"]) if inst_latest else None,
        latest_ledger_hash=str(inst_latest["ledger_hash"]) if inst_latest else None,
        latest_created_at=inst_latest["created_at"] if inst_latest else None,
        recent_status=inst_analysis.overall_status,
        legacy_seed_blocks_in_sample=inst_analysis.legacy_seed_blocks,
        modern_verified_blocks_in_sample=inst_analysis.modern_verified_blocks,
        anomaly_blocks_in_sample=inst_analysis.anomaly_blocks,
    )

    all_depts = await _fetch_tenant_departments(session, inst_id)
    dept_inventories: List[AdminAuditLedgerInventoryItem] = []
    total_blocks = inst_total

    for dept in all_depts:
        dept_uuid: UUID = dept["id"]
        async with verified_department_rls_scope(session, inst_id, dept_uuid):
            dept_total = int(
                (
                    await session.execute(
                        text(
                            "SELECT COUNT(*) FROM administrative_audit_ledger WHERE department_id = :dept_id"
                        ),
                        {"dept_id": str(dept_uuid)},
                    )
                ).scalar()
                or 0
            )
            dept_recent = (
                await session.execute(
                    text(
                        """
                        SELECT block_index, previous_hash, payload_hash, ledger_hash,
                               report_metadata, created_at
                        FROM administrative_audit_ledger
                        WHERE department_id = :dept_id
                        ORDER BY block_index DESC
                        LIMIT :lim
                        """
                    ),
                    {"dept_id": str(dept_uuid), "lim": _LEDGER_SAMPLE_LIMIT},
                )
            ).mappings().all()

        dept_analysis = audit_ledger_service.analyze_ledger_chain(
            list(reversed(dept_recent)),
            allow_legacy_seed=True,
            check_genesis=(dept_total <= len(dept_recent)),
            verify_metadata=True,
        )
        dept_latest = dept_recent[0] if dept_recent else None
        total_blocks += dept_total
        dept_inventories.append(
            AdminAuditLedgerInventoryItem(
                ledger_scope="DEPARTMENT",
                department_id=dept_uuid,
                department_code=str(dept["code"]),
                department_name=str(dept["name"]),
                total_blocks=dept_total,
                latest_block_index=int(dept_latest["block_index"]) if dept_latest else None,
                latest_ledger_hash=str(dept_latest["ledger_hash"]) if dept_latest else None,
                latest_created_at=dept_latest["created_at"] if dept_latest else None,
                recent_status=dept_analysis.overall_status,
                legacy_seed_blocks_in_sample=dept_analysis.legacy_seed_blocks,
                modern_verified_blocks_in_sample=dept_analysis.modern_verified_blocks,
                anomaly_blocks_in_sample=dept_analysis.anomaly_blocks,
            )
        )

    privilege_posture = await _fetch_privilege_posture(session)
    return AdminAuditLedgersResponse(
        institution_ledger=inst_inventory,
        department_ledgers=dept_inventories,
        privilege_posture=privilege_posture,
        total_ledgers=1 + len(dept_inventories),
        total_blocks_across_ledgers=total_blocks,
        biometric_consent_excluded=True,
    )


async def verify_audit_ledgers(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    payload: AdminAuditVerifyRequest,
) -> AdminAuditVerifyResponse:
    """
    Explicit on-demand full-chain cryptographic & metadata verification.
    Detects genesis tampering, index gaps, broken links, metadata payload drift,
    and disallowed legacy formats in institution_audit_ledger while honoring legacy seeds.
    """
    inst_id = _ensure_admin_context(current_user)

    if payload.target_scope != "DEPARTMENT" and payload.department_id is not None:
        raise AppException(
            message="department_id filter is only valid when target_scope='DEPARTMENT'.",
            code="INVALID_VERIFY_SCOPE",
            status_code=400,
        )

    all_depts = await _fetch_tenant_departments(session, inst_id)
    _, target_depts = _resolve_target_departments(all_depts, payload.department_id)

    results: List[AdminAuditVerifyLedgerResult] = []

    if payload.target_scope in ("ALL", "INSTITUTION"):
        inst_rows = (
            await session.execute(
                text(
                    """
                    SELECT block_index, previous_hash, payload_hash, ledger_hash, report_metadata
                    FROM institution_audit_ledger
                    WHERE institution_id = :inst_id
                    ORDER BY block_index ASC
                    """
                ),
                {"inst_id": str(inst_id)},
            )
        ).mappings().all()
        analysis = audit_ledger_service.analyze_ledger_chain(
            inst_rows,
            allow_legacy_seed=False,
            check_genesis=True,
            verify_metadata=True,
        )
        results.append(
            AdminAuditVerifyLedgerResult(
                ledger_scope="INSTITUTION",
                department_id=None,
                department_code=None,
                department_name="Institution Governance",
                total_blocks=analysis.total_blocks,
                legacy_seed_blocks=analysis.legacy_seed_blocks,
                modern_blocks=analysis.modern_blocks,
                modern_verified_blocks=analysis.modern_verified_blocks,
                anomaly_blocks=analysis.anomaly_blocks,
                overall_status=analysis.overall_status,
                is_integrity_ok=analysis.is_integrity_ok,
                anomalies=[
                    AdminAuditVerifyAnomaly(
                        block_index=a.block_index,
                        anomaly_code=a.anomaly_code,
                        detail=a.detail,
                    )
                    for a in analysis.anomalies
                ],
            )
        )

    if payload.target_scope in ("ALL", "DEPARTMENT"):
        for dept in target_depts:
            dept_uuid: UUID = dept["id"]
            async with verified_department_rls_scope(session, inst_id, dept_uuid):
                dept_rows = (
                    await session.execute(
                        text(
                            """
                            SELECT block_index, previous_hash, payload_hash, ledger_hash, report_metadata
                            FROM administrative_audit_ledger
                            WHERE department_id = :dept_id
                            ORDER BY block_index ASC
                            """
                        ),
                        {"dept_id": str(dept_uuid)},
                    )
                ).mappings().all()
            analysis = audit_ledger_service.analyze_ledger_chain(
                dept_rows,
                allow_legacy_seed=True,
                check_genesis=True,
                verify_metadata=True,
            )
            results.append(
                AdminAuditVerifyLedgerResult(
                    ledger_scope="DEPARTMENT",
                    department_id=dept_uuid,
                    department_code=str(dept["code"]),
                    department_name=str(dept["name"]),
                    total_blocks=analysis.total_blocks,
                    legacy_seed_blocks=analysis.legacy_seed_blocks,
                    modern_blocks=analysis.modern_blocks,
                    modern_verified_blocks=analysis.modern_verified_blocks,
                    anomaly_blocks=analysis.anomaly_blocks,
                    overall_status=analysis.overall_status,
                    is_integrity_ok=analysis.is_integrity_ok,
                    anomalies=[
                        AdminAuditVerifyAnomaly(
                            block_index=a.block_index,
                            anomaly_code=a.anomaly_code,
                            detail=a.detail,
                        )
                        for a in analysis.anomalies
                    ],
                )
            )

    return AdminAuditVerifyResponse(
        verified_at=datetime.now(timezone.utc),
        target_scope=payload.target_scope,
        overall_integrity_ok=all(r.is_integrity_ok for r in results),
        results=results,
    )


async def list_attendance_overrides(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    *,
    department_id: Optional[UUID | str] = None,
    actor_search: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    limit: int = 25,
    offset: int = 0,
    cursor: Optional[str] = None,
    direction: PaginationDirectionLiteral = "next",
) -> AdminAttendanceOverridesResponse:
    """
    Bounded cursor-paginated feed of manual attendance status overrides across
    verified department RLS scopes.
    """
    inst_id = _ensure_admin_context(current_user)
    cursor_key = _validate_pagination_args(cursor, offset, direction)

    dt_from = _parse_date_bound(date_from, is_end=False, field_name="date_from")
    dt_to = _parse_date_bound(date_to, is_end=True, field_name="date_to")
    if dt_from is not None and dt_to is not None and dt_from > dt_to:
        raise AppException(
            message="date_from must not be later than date_to.",
            code="INVALID_DATE_RANGE",
            status_code=400,
        )

    all_depts = await _fetch_tenant_departments(session, inst_id)
    _, target_depts = _resolve_target_departments(all_depts, department_id)

    fetch_cap = (offset + limit + 1) if cursor_key is None else (limit + 1)
    total_count = 0
    candidate_items: List[AdminAttendanceOverrideItem] = []

    def _build_override_where(
        params: Dict[str, Any],
    ) -> str:
        clauses: List[str] = ["1=1"]
        if actor_search:
            params["actor_pattern"] = f"%{actor_search.strip()}%"
            clauses.append(
                """(
                    COALESCE(actor.full_name, '') ILIKE :actor_pattern
                    OR COALESCE(actor.email, '') ILIKE :actor_pattern
                    OR COALESCE(sp.roll_number, '') ILIKE :actor_pattern
                    OR COALESCE(su.full_name, '') ILIKE :actor_pattern
                    OR COALESCE(ava.reason, '') ILIKE :actor_pattern
                )"""
            )
        if dt_from is not None:
            params["dt_from"] = dt_from
            clauses.append("ava.created_at >= :dt_from")
        if dt_to is not None:
            params["dt_to"] = dt_to
            clauses.append("ava.created_at <= :dt_to")
        return " AND ".join(clauses)

    for dept in target_depts:
        dept_uuid: UUID = dept["id"]
        async with verified_department_rls_scope(session, inst_id, dept_uuid):
            base_params: Dict[str, Any] = {}
            base_where = _build_override_where(base_params)
            total_count += int(
                (
                    await session.execute(
                        text(
                            f"""
                            SELECT COUNT(*)
                            FROM attendance_verification_audits ava
                            JOIN attendance_records ar ON ar.id = ava.attendance_record_id
                            JOIN student_profiles sp ON sp.id = ar.student_id
                            LEFT JOIN users su ON su.id = sp.user_id
                            LEFT JOIN users actor ON actor.id = ava.actor_user_id
                            WHERE {base_where}
                            """
                        ),
                        base_params,
                    )
                ).scalar()
                or 0
            )

            page_params = dict(base_params)
            if cursor_key is not None:
                page_params["c_ts"] = cursor_key.created_at
                page_params["c_id"] = str(cursor_key.row_id)
                op = "<" if direction == "next" else ">"
                order_dir = "DESC" if direction == "next" else "ASC"
                page_where = (
                    f"{base_where} AND (ava.created_at, ava.id) {op} (:c_ts, CAST(:c_id AS uuid))"
                )
                order_sql = f"ava.created_at {order_dir}, ava.id {order_dir}"
            else:
                page_where = base_where
                order_sql = "ava.created_at DESC, ava.id DESC"

            page_params["fetch_cap"] = fetch_cap
            rows = (
                await session.execute(
                    text(
                        f"""
                        SELECT
                            ava.id,
                            ava.attendance_record_id,
                            ar.student_id,
                            sp.roll_number,
                            COALESCE(su.full_name, 'Student') AS student_name,
                            ava.actor_user_id,
                            actor.full_name AS actor_name,
                            actor.email AS actor_email,
                            ava.old_status,
                            ava.new_status,
                            ava.reason,
                            ava.created_at
                        FROM attendance_verification_audits ava
                        JOIN attendance_records ar ON ar.id = ava.attendance_record_id
                        JOIN student_profiles sp ON sp.id = ar.student_id
                        LEFT JOIN users su ON su.id = sp.user_id
                        LEFT JOIN users actor ON actor.id = ava.actor_user_id
                        WHERE {page_where}
                        ORDER BY {order_sql}
                        LIMIT :fetch_cap
                        """
                    ),
                    page_params,
                )
            ).mappings().all()

            for r in rows:
                candidate_items.append(
                    AdminAttendanceOverrideItem(
                        id=r["id"],
                        department_id=dept_uuid,
                        department_code=str(dept["code"]),
                        department_name=str(dept["name"]),
                        attendance_record_id=r["attendance_record_id"],
                        student_id=r["student_id"],
                        roll_number=str(r["roll_number"]),
                        student_name=str(r["student_name"]),
                        actor_user_id=r.get("actor_user_id"),
                        actor_name=str(r["actor_name"]) if r.get("actor_name") else None,
                        actor_email=str(r["actor_email"]) if r.get("actor_email") else None,
                        old_status=str(r["old_status"]),
                        new_status=str(r["new_status"]),
                        reason=str(r["reason"]),
                        created_at=r["created_at"],
                    )
                )

    def _ov_key(item: AdminAttendanceOverrideItem) -> Tuple[datetime, int, int]:
        return _PaginationKey(
            created_at=item.created_at, block_index=0, row_id=item.id
        ).sort_tuple()

    if cursor_key is None:
        candidate_items.sort(key=_ov_key, reverse=True)
        page_items = candidate_items[offset : offset + limit]
        has_more = len(candidate_items) > (offset + limit)
        has_prev = offset > 0 and len(page_items) > 0
    elif direction == "next":
        candidate_items.sort(key=_ov_key, reverse=True)
        has_more = len(candidate_items) > limit
        page_items = candidate_items[:limit]
        has_prev = (
            await _any_override_exists_beyond(
                session=session,
                inst_id=inst_id,
                target_depts=target_depts,
                actor_search=actor_search,
                dt_from=dt_from,
                dt_to=dt_to,
                boundary_key=_PaginationKey(
                    created_at=page_items[0].created_at, block_index=0, row_id=page_items[0].id
                ),
                direction="prev",
            )
            if page_items
            else total_count > 0
        )
    else:
        candidate_items.sort(key=_ov_key, reverse=False)
        has_prev = len(candidate_items) > limit
        page_items = list(reversed(candidate_items[:limit]))
        has_more = (
            await _any_override_exists_beyond(
                session=session,
                inst_id=inst_id,
                target_depts=target_depts,
                actor_search=actor_search,
                dt_from=dt_from,
                dt_to=dt_to,
                boundary_key=_PaginationKey(
                    created_at=page_items[-1].created_at, block_index=0, row_id=page_items[-1].id
                ),
                direction="next",
            )
            if page_items
            else total_count > 0
        )

    next_cursor = (
        _encode_cursor(
            _PaginationKey(
                created_at=page_items[-1].created_at, block_index=0, row_id=page_items[-1].id
            )
        )
        if page_items and has_more
        else None
    )
    prev_cursor = (
        _encode_cursor(
            _PaginationKey(
                created_at=page_items[0].created_at, block_index=0, row_id=page_items[0].id
            )
        )
        if page_items and has_prev
        else None
    )

    return AdminAttendanceOverridesResponse(
        overrides=page_items,
        total_count=total_count,
        limit=limit,
        next_cursor=next_cursor,
        prev_cursor=prev_cursor,
        has_more=has_more,
        has_prev=has_prev,
    )


async def _any_override_exists_beyond(
    *,
    session: AsyncSession,
    inst_id: UUID,
    target_depts: Sequence[Mapping[str, Any]],
    actor_search: Optional[str],
    dt_from: Optional[datetime],
    dt_to: Optional[datetime],
    boundary_key: _PaginationKey,
    direction: PaginationDirectionLiteral,
) -> bool:
    op = "<" if direction == "next" else ">"
    for dept in target_depts:
        dept_uuid: UUID = dept["id"]
        async with verified_department_rls_scope(session, inst_id, dept_uuid):
            params: Dict[str, Any] = {
                "c_ts": boundary_key.created_at,
                "c_id": str(boundary_key.row_id),
            }
            clauses: List[str] = [f"(ava.created_at, ava.id) {op} (:c_ts, CAST(:c_id AS uuid))"]
            if actor_search:
                params["actor_pattern"] = f"%{actor_search.strip()}%"
                clauses.append(
                    """(
                        COALESCE(actor.full_name, '') ILIKE :actor_pattern
                        OR COALESCE(actor.email, '') ILIKE :actor_pattern
                        OR COALESCE(sp.roll_number, '') ILIKE :actor_pattern
                        OR COALESCE(su.full_name, '') ILIKE :actor_pattern
                        OR COALESCE(ava.reason, '') ILIKE :actor_pattern
                    )"""
                )
            if dt_from is not None:
                params["dt_from"] = dt_from
                clauses.append("ava.created_at >= :dt_from")
            if dt_to is not None:
                params["dt_to"] = dt_to
                clauses.append("ava.created_at <= :dt_to")

            where_sql = " AND ".join(clauses)
            found = (
                await session.execute(
                    text(
                        f"""
                        SELECT 1
                        FROM attendance_verification_audits ava
                        JOIN attendance_records ar ON ar.id = ava.attendance_record_id
                        JOIN student_profiles sp ON sp.id = ar.student_id
                        LEFT JOIN users su ON su.id = sp.user_id
                        LEFT JOIN users actor ON actor.id = ava.actor_user_id
                        WHERE {where_sql}
                        LIMIT 1
                        """
                    ),
                    params,
                )
            ).first()
            if found is not None:
                return True
    return False
