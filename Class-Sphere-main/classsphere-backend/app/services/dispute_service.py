"""
Faculty and HOD attendance dispute review workflow service (Task 2).

All queries and mutations reuse the active authenticated PostgreSQL transaction
provided by ``app.core.dependencies.get_authenticated_db_session`` without creating
nested transactions or issuing cross-user notification inserts that conflict with
``policy_notifications_user``.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import ConflictError, NotFoundError, PermissionDeniedError
from app.schemas.dispute import (
    DisputeAuditEntryResponse,
    DisputeReviewRequest,
    DisputeReviewResponse,
    DisputeSummaryCounts,
    StaffDisputeDetailResponse,
    StaffDisputeItem,
    StaffDisputeListResponse,
)
from app.services.portal_service import recompute_attendance_counts

ALLOWED_DISPUTE_TRANSITIONS: Dict[str, set[str]] = {
    "SUBMITTED": {"UNDER_REVIEW", "ACCEPTED", "REJECTED"},
    "UNDER_REVIEW": {"ACCEPTED", "REJECTED"},
    "ACCEPTED": set(),
    "REJECTED": set(),
}

_DISPUTE_SELECT_BASE = """
    SELECT ad.id, ad.department_id, ad.attendance_record_id, ad.student_id,
           ad.status, ad.student_reason, ad.resolution_notes,
           ad.dispute_evidence_metadata, ad.reviewed_by_faculty_id,
           ad.created_at, ad.updated_at, ad.resolved_at,
           sp.roll_number, stu_u.full_name AS student_name,
           ar.status AS attendance_status, ar.confidence_score, ar.manual_override,
           att_s.id AS attendance_session_id, att_s.is_finalized,
           att_s.present_count, att_s.late_count, att_s.unverified_count, att_s.total_enrolled,
           cs.id AS class_session_id, cs.session_date,
           cs.actual_faculty_id AS assigned_faculty_id,
           lower(ts.slot_minutes) AS start_minute,
           subj.code AS subject_code, subj.name AS subject_name,
           sec.name AS section_name,
           room.room_number,
           afp_u.full_name AS assigned_faculty_name,
           COALESCE(
               rfp_u.full_name,
               CASE
                   WHEN ad.status = 'ACCEPTED' THEN (
                       SELECT au.full_name
                       FROM attendance_verification_audits ava
                       JOIN users au ON au.id = ava.actor_user_id
                       WHERE ava.attendance_record_id = ad.attendance_record_id
                         AND ava.reason LIKE 'Dispute #%'
                       ORDER BY ava.created_at DESC
                       LIMIT 1
                   )
                   ELSE NULL
               END
           ) AS reviewed_by_name
    FROM attendance_disputes ad
    JOIN attendance_records ar ON ar.id = ad.attendance_record_id
    JOIN attendance_sessions att_s ON att_s.id = ar.attendance_session_id
    JOIN class_sessions cs ON cs.id = att_s.class_session_id
    JOIN student_profiles sp ON sp.id = ad.student_id
    JOIN users stu_u ON stu_u.id = sp.user_id
    LEFT JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
    LEFT JOIN subjects subj ON subj.id = ts.subject_id
    LEFT JOIN sections sec ON sec.id = ts.section_id
    LEFT JOIN classrooms room ON room.id = cs.actual_room_id
    LEFT JOIN faculty_profiles afp ON afp.id = cs.actual_faculty_id
    LEFT JOIN users afp_u ON afp_u.id = afp.user_id
    LEFT JOIN faculty_profiles rfp ON rfp.id = ad.reviewed_by_faculty_id
    LEFT JOIN users rfp_u ON rfp_u.id = rfp.user_id
"""


def _float_or_none(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def _hhmm(minutes: Any) -> Optional[str]:
    if minutes is None:
        return None
    total = int(minutes)
    return f"{(total // 60):02d}:{(total % 60):02d}"


async def _resolve_reviewer_context(
    session: AsyncSession,
    user: AuthenticatedUser,
) -> Tuple[Optional[UUID], bool]:
    """
    Resolves optional ``faculty_profiles.id`` and whether caller is restricted to
    ``cs.actual_faculty_id``.

    - ``FACULTY`` requires a linked ``faculty_profiles`` row and is strictly scoped to
      sessions where ``cs.actual_faculty_id`` matches that profile.
    - ``HOD`` and ``ADMIN`` have department-wide scope; their ``faculty_profiles`` lookup
      is optional so governance accounts without a faculty row can still review disputes.
    """
    if user.role not in {"FACULTY", "HOD", "ADMIN"}:
        raise PermissionDeniedError(
            message="Only faculty, HOD, or admin accounts may access attendance disputes.",
            code="INSUFFICIENT_ROLE_PERMISSIONS",
        )

    res = await session.execute(
        text("SELECT id FROM faculty_profiles WHERE user_id = :uid"),
        {"uid": str(user.id)},
    )
    row = res.mappings().first()

    if user.role == "FACULTY":
        if not row:
            raise NotFoundError(
                message="No faculty profile is linked to this account",
                code="FACULTY_PROFILE_MISSING",
            )
        return row["id"], True

    return (row["id"] if row else None), False


def _row_to_item(row: Dict[str, Any]) -> StaffDisputeItem:
    sess_date = (
        row["session_date"].isoformat()
        if hasattr(row["session_date"], "isoformat")
        else str(row["session_date"])
    )
    return StaffDisputeItem(
        id=row["id"],
        department_id=row["department_id"],
        attendance_record_id=row["attendance_record_id"],
        student_id=row["student_id"],
        student_name=row["student_name"],
        roll_number=row["roll_number"],
        class_session_id=row["class_session_id"],
        attendance_session_id=row["attendance_session_id"],
        session_date=sess_date,
        scheduled_time=_hhmm(row["start_minute"]),
        subject_code=row["subject_code"],
        subject_name=row["subject_name"],
        section_name=row["section_name"],
        room_number=row["room_number"],
        assigned_faculty_id=row["assigned_faculty_id"],
        assigned_faculty_name=row["assigned_faculty_name"],
        status=row["status"],
        student_reason=row["student_reason"],
        resolution_notes=row["resolution_notes"],
        dispute_evidence_metadata=row["dispute_evidence_metadata"],
        reviewed_by_faculty_id=row["reviewed_by_faculty_id"],
        reviewed_by_name=row["reviewed_by_name"],
        attendance_status=row["attendance_status"],
        confidence_score=_float_or_none(row["confidence_score"]),
        manual_override=bool(row["manual_override"]),
        is_finalized=bool(row["is_finalized"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        resolved_at=row["resolved_at"],
    )


async def _fetch_audit_trail(
    session: AsyncSession,
    attendance_record_id: UUID,
) -> List[DisputeAuditEntryResponse]:
    res = await session.execute(
        text(
            """
            SELECT ava.id, ava.actor_user_id, actor.full_name AS actor_name,
                   ava.old_status, ava.new_status, ava.reason, ava.created_at
            FROM attendance_verification_audits ava
            JOIN users actor ON actor.id = ava.actor_user_id
            WHERE ava.attendance_record_id = :record_id
            ORDER BY ava.created_at DESC
            """
        ),
        {"record_id": str(attendance_record_id)},
    )
    return [DisputeAuditEntryResponse(**dict(r)) for r in res.mappings().all()]


async def _fetch_dispute_row(
    session: AsyncSession,
    dispute_id: UUID,
) -> Optional[Dict[str, Any]]:
    res = await session.execute(
        text(_DISPUTE_SELECT_BASE + " WHERE ad.id = :dispute_id"),
        {"dispute_id": str(dispute_id)},
    )
    row = res.mappings().first()
    return dict(row) if row else None


def _ensure_faculty_ownership(
    assigned_faculty_id: Optional[UUID],
    reviewer_faculty_id: Optional[UUID],
    is_faculty_scoped: bool,
) -> None:
    if is_faculty_scoped and str(assigned_faculty_id) != str(reviewer_faculty_id):
        raise PermissionDeniedError(
            message="Faculty may only access attendance disputes belonging to their own class sessions.",
            code="DISPUTE_SESSION_NOT_OWNED",
        )


async def list_disputes(
    session: AsyncSession,
    user: AuthenticatedUser,
    status_filter: Optional[str] = None,
    session_id: Optional[UUID] = None,
    limit: int = 50,
    offset: int = 0,
) -> StaffDisputeListResponse:
    reviewer_faculty_id, is_faculty_scoped = await _resolve_reviewer_context(session, user)

    base_filters = ["1=1"]
    params: Dict[str, Any] = {"limit": limit, "offset": offset}

    if is_faculty_scoped:
        base_filters.append("cs.actual_faculty_id = :reviewer_faculty_id")
        params["reviewer_faculty_id"] = str(reviewer_faculty_id)

    if session_id is not None:
        base_filters.append("cs.id = :class_session_id")
        params["class_session_id"] = str(session_id)

    scope_where = " AND ".join(base_filters)

    counts_sql = f"""
        SELECT COUNT(*) FILTER (WHERE ad.status = 'SUBMITTED') AS submitted,
               COUNT(*) FILTER (WHERE ad.status = 'UNDER_REVIEW') AS under_review,
               COUNT(*) FILTER (WHERE ad.status = 'ACCEPTED') AS accepted,
               COUNT(*) FILTER (WHERE ad.status = 'REJECTED') AS rejected,
               COUNT(*) AS total
        FROM attendance_disputes ad
        JOIN attendance_records ar ON ar.id = ad.attendance_record_id
        JOIN attendance_sessions att_s ON att_s.id = ar.attendance_session_id
        JOIN class_sessions cs ON cs.id = att_s.class_session_id
        WHERE {scope_where}
    """
    counts_res = await session.execute(text(counts_sql), params)
    counts_row = counts_res.mappings().first()
    counts = DisputeSummaryCounts(
        submitted=int(counts_row["submitted"] or 0),
        under_review=int(counts_row["under_review"] or 0),
        accepted=int(counts_row["accepted"] or 0),
        rejected=int(counts_row["rejected"] or 0),
        total=int(counts_row["total"] or 0),
    )

    list_filters = list(base_filters)
    if status_filter is not None:
        list_filters.append("ad.status = :status_filter")
        params["status_filter"] = status_filter
    list_where = " AND ".join(list_filters)

    list_sql = (
        _DISPUTE_SELECT_BASE
        + f"""
        WHERE {list_where}
        ORDER BY
            CASE ad.status
                WHEN 'SUBMITTED' THEN 0
                WHEN 'UNDER_REVIEW' THEN 1
                WHEN 'ACCEPTED' THEN 2
                ELSE 3
            END,
            ad.created_at DESC
        LIMIT :limit OFFSET :offset
        """
    )
    list_res = await session.execute(text(list_sql), params)
    items = [_row_to_item(dict(r)) for r in list_res.mappings().all()]
    return StaffDisputeListResponse(items=items, counts=counts)


async def get_dispute_detail(
    session: AsyncSession,
    user: AuthenticatedUser,
    dispute_id: UUID,
) -> StaffDisputeDetailResponse:
    reviewer_faculty_id, is_faculty_scoped = await _resolve_reviewer_context(session, user)

    row = await _fetch_dispute_row(session, dispute_id)
    if not row:
        raise NotFoundError("Attendance dispute not found", code="DISPUTE_NOT_FOUND")

    _ensure_faculty_ownership(row["assigned_faculty_id"], reviewer_faculty_id, is_faculty_scoped)

    item = _row_to_item(row)
    audit_trail = await _fetch_audit_trail(session, row["attendance_record_id"])
    return StaffDisputeDetailResponse(**item.model_dump(), audit_trail=audit_trail)


async def review_dispute(
    session: AsyncSession,
    user: AuthenticatedUser,
    dispute_id: UUID,
    payload: DisputeReviewRequest,
    ip_address: Optional[str] = None,
) -> DisputeReviewResponse:
    reviewer_faculty_id, is_faculty_scoped = await _resolve_reviewer_context(session, user)

    # Row-level lock on base inner-joined dispute + attendance record serializes concurrent reviews.
    lock_res = await session.execute(
        text(
            """
            SELECT ad.id, ad.status, ad.attendance_record_id,
                   ar.status AS old_attendance_status,
                   att_s.id AS attendance_session_id,
                   cs.actual_faculty_id AS assigned_faculty_id
            FROM attendance_disputes ad
            JOIN attendance_records ar ON ar.id = ad.attendance_record_id
            JOIN attendance_sessions att_s ON att_s.id = ar.attendance_session_id
            JOIN class_sessions cs ON cs.id = att_s.class_session_id
            WHERE ad.id = :dispute_id
            FOR UPDATE OF ad, ar
            """
        ),
        {"dispute_id": str(dispute_id)},
    )
    locked = lock_res.mappings().first()
    if not locked:
        raise NotFoundError("Attendance dispute not found", code="DISPUTE_NOT_FOUND")

    _ensure_faculty_ownership(locked["assigned_faculty_id"], reviewer_faculty_id, is_faculty_scoped)

    current_status: str = locked["status"]
    target_status: str = payload.decision

    if current_status in {"ACCEPTED", "REJECTED"}:
        raise ConflictError(
            message=f"Dispute is already finalized with status '{current_status}' and cannot be modified again.",
            code="DISPUTE_ALREADY_RESOLVED",
        )

    if target_status not in ALLOWED_DISPUTE_TRANSITIONS.get(current_status, set()):
        raise ConflictError(
            message=f"Invalid dispute transition from '{current_status}' to '{target_status}'.",
            code="INVALID_DISPUTE_TRANSITION",
        )

    now_dt = datetime.now(timezone.utc)
    rev_faculty_param = str(reviewer_faculty_id) if reviewer_faculty_id else None
    old_attendance_status: str = locked["old_attendance_status"]
    new_attendance_status: str = old_attendance_status
    audit_recorded = False

    if target_status == "UNDER_REVIEW":
        await session.execute(
            text(
                """
                UPDATE attendance_disputes
                SET status = 'UNDER_REVIEW',
                    reviewed_by_faculty_id = COALESCE(:rev_fac_id, reviewed_by_faculty_id),
                    resolution_notes = COALESCE(:notes, resolution_notes),
                    updated_at = :now
                WHERE id = :dispute_id
                """
            ),
            {
                "dispute_id": str(dispute_id),
                "rev_fac_id": rev_faculty_param,
                "notes": payload.resolution_notes,
                "now": now_dt,
            },
        )
    elif target_status == "REJECTED":
        await session.execute(
            text(
                """
                UPDATE attendance_disputes
                SET status = 'REJECTED',
                    reviewed_by_faculty_id = :rev_fac_id,
                    resolution_notes = :notes,
                    resolved_at = :now,
                    updated_at = :now
                WHERE id = :dispute_id
                """
            ),
            {
                "dispute_id": str(dispute_id),
                "rev_fac_id": rev_faculty_param,
                "notes": payload.resolution_notes,
                "now": now_dt,
            },
        )
    elif target_status == "ACCEPTED":
        new_attendance_status = payload.attendance_status or "PRESENT"
        attendance_record_id = locked["attendance_record_id"]
        attendance_session_id = locked["attendance_session_id"]

        await session.execute(
            text(
                """
                UPDATE attendance_disputes
                SET status = 'ACCEPTED',
                    reviewed_by_faculty_id = :rev_fac_id,
                    resolution_notes = :notes,
                    resolved_at = :now,
                    updated_at = :now
                WHERE id = :dispute_id
                """
            ),
            {
                "dispute_id": str(dispute_id),
                "rev_fac_id": rev_faculty_param,
                "notes": payload.resolution_notes,
                "now": now_dt,
            },
        )

        await session.execute(
            text(
                """
                UPDATE attendance_records
                SET status = :new_status,
                    manual_override = true,
                    updated_at = :now
                WHERE id = :record_id
                """
            ),
            {
                "new_status": new_attendance_status,
                "record_id": str(attendance_record_id),
                "now": now_dt,
            },
        )

        audit_id = uuid.uuid4()
        audit_reason = f"Dispute #{str(dispute_id)[:8]} accepted: {payload.resolution_notes}"[:1000]
        clean_ip = ip_address[:45] if ip_address else None
        await session.execute(
            text(
                """
                INSERT INTO attendance_verification_audits (
                    id, attendance_record_id, actor_user_id,
                    old_status, new_status, reason, ip_address, created_at
                )
                VALUES (
                    :id, :record_id, :actor_user_id,
                    :old_status, :new_status, :reason, :ip_address, :created_at
                )
                """
            ),
            {
                "id": str(audit_id),
                "record_id": str(attendance_record_id),
                "actor_user_id": str(user.id),
                "old_status": old_attendance_status,
                "new_status": new_attendance_status,
                "reason": audit_reason,
                "ip_address": clean_ip,
                "created_at": now_dt,
            },
        )
        audit_recorded = True

        await recompute_attendance_counts(session, str(attendance_session_id))

    updated_row = await _fetch_dispute_row(session, dispute_id)
    if not updated_row:
        raise NotFoundError("Attendance dispute not found after update", code="DISPUTE_NOT_FOUND")

    detail = StaffDisputeDetailResponse(
        **_row_to_item(updated_row).model_dump(),
        audit_trail=await _fetch_audit_trail(session, updated_row["attendance_record_id"]),
    )

    present_count = int(updated_row["present_count"] or 0)
    late_count = int(updated_row["late_count"] or 0)
    unverified_count = int(updated_row["unverified_count"] or 0)
    total_enrolled = int(updated_row["total_enrolled"] or 0)
    attendance_counts = {
        "present_count": present_count,
        "late_count": late_count,
        "unverified_count": unverified_count,
        "absent_count": max(total_enrolled - present_count - late_count - unverified_count, 0),
        "total_enrolled": total_enrolled,
    }

    return DisputeReviewResponse(
        dispute=detail,
        old_attendance_status=old_attendance_status,
        new_attendance_status=new_attendance_status,
        attendance_counts=attendance_counts,
        audit_recorded=audit_recorded,
    )
