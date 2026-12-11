"""
HOD Timetable Management & Faculty Weekly Schedule service (Task 3).

All operations run inside the single transaction-scoped, PostgreSQL RLS-enforced
AsyncSession supplied by ``app.core.dependencies.get_authenticated_db_session``.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import (
    AppException,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from app.schemas.timetable import (
    CatalogClassroomItem,
    CatalogFacultyItem,
    CatalogSectionItem,
    CatalogSubjectItem,
    FacultyWeeklyTimetableResponse,
    HodTimetableWorkspaceResponse,
    PublishTimetableResponse,
    TimetableCatalog,
    TimetablePublishRequest,
    TimetableSlotConflictItem,
    TimetableSlotItem,
    TimetableSlotWriteRequest,
    TimetableVersionCreateRequest,
    TimetableVersionStatusRequest,
    TimetableVersionSummary,
    minutes_to_hhmm,
)
from app.services.audit_ledger_service import append_ledger_block as _append_ledger_block
from app.services.portal_service import resolve_faculty

DAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"]
EDITABLE_STATUSES = {"DRAFT", "REJECTED"}
PUBLISHABLE_STATUSES = {"DRAFT", "SUBMITTED"}

ALLOWED_VERSION_TRANSITIONS: Dict[str, set[str]] = {
    "DRAFT": {"SUBMITTED", "PUBLISHED", "ARCHIVED"},
    "SUBMITTED": {"DRAFT", "REJECTED", "PUBLISHED", "ARCHIVED"},
    "REJECTED": {"DRAFT", "SUBMITTED", "ARCHIVED"},
    "PUBLISHED": {"ARCHIVED"},
    "ARCHIVED": set(),
}

_DAY_ORDER_SQL = """
    CASE ts.day_of_week
        WHEN 'MONDAY' THEN 0
        WHEN 'TUESDAY' THEN 1
        WHEN 'WEDNESDAY' THEN 2
        WHEN 'THURSDAY' THEN 3
        WHEN 'FRIDAY' THEN 4
        WHEN 'SATURDAY' THEN 5
        ELSE 6
    END
"""

_SLOT_SELECT = """
    SELECT ts.id, ts.timetable_version_id, ts.day_of_week,
           lower(ts.slot_minutes) AS start_minute,
           upper(ts.slot_minutes) AS end_minute,
           subj.id AS subject_id, subj.code AS subject_code, subj.name AS subject_name,
           sec.id AS section_id, sec.name AS section_name,
           room.id AS room_id, room.room_number, room.building,
           fp.id AS faculty_id, fu.full_name AS faculty_name, fp.employee_code
    FROM timetable_slots ts
    JOIN timetable_versions tv ON tv.id = ts.timetable_version_id
    JOIN subjects subj ON subj.id = ts.subject_id
    JOIN sections sec ON sec.id = ts.section_id
    JOIN classrooms room ON room.id = ts.room_id
    JOIN faculty_profiles fp ON fp.id = ts.faculty_id
    JOIN users fu ON fu.id = fp.user_id
"""


def _ensure_hod_context(user: AuthenticatedUser) -> UUID:
    if user.role not in {"HOD", "ADMIN"}:
        raise PermissionDeniedError(
            message="Only HOD or Admin principals may manage department timetables.",
            code="INSUFFICIENT_ROLE_PERMISSIONS",
        )
    if not user.department_id:
        raise NotFoundError(
            message="Department scope is not assigned to this account.",
            code="DEPARTMENT_MISSING",
        )
    return user.department_id


def _version_from_row(row: Dict[str, Any]) -> TimetableVersionSummary:
    status = str(row["approval_status"])
    return TimetableVersionSummary(
        id=row["id"],
        version_number=int(row["version_number"]),
        academic_term=row["academic_term"],
        approval_status=status,
        published_at=row["published_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        created_by_user_id=row["created_by_user_id"],
        created_by_name=row.get("created_by_name"),
        slot_count=int(row.get("slot_count") or 0),
        is_editable=status in EDITABLE_STATUSES,
    )


def _slot_from_row(row: Dict[str, Any]) -> TimetableSlotItem:
    start_m = int(row["start_minute"])
    end_m = int(row["end_minute"])
    day = str(row["day_of_week"])
    return TimetableSlotItem(
        id=row["id"],
        timetable_version_id=row["timetable_version_id"],
        day_of_week=day,
        day_index=DAYS.index(day) if day in DAYS else 0,
        start_minute=start_m,
        end_minute=end_m,
        start_time=minutes_to_hhmm(start_m),
        end_time=minutes_to_hhmm(end_m),
        subject_id=row["subject_id"],
        subject_code=row["subject_code"],
        subject_name=row["subject_name"],
        section_id=row["section_id"],
        section_name=row["section_name"],
        room_id=row["room_id"],
        room_number=row["room_number"],
        building=row["building"],
        faculty_id=row["faculty_id"],
        faculty_name=row["faculty_name"],
        employee_code=row["employee_code"],
    )


async def _fetch_version_summary(
    session: AsyncSession,
    version_id: UUID,
) -> Optional[TimetableVersionSummary]:
    res = await session.execute(
        text(
            """
            SELECT tv.id, tv.version_number, tv.academic_term, tv.approval_status,
                   tv.published_at, tv.created_at, tv.updated_at, tv.created_by_user_id,
                   cu.full_name AS created_by_name,
                   COUNT(ts.id) AS slot_count
            FROM timetable_versions tv
            LEFT JOIN users cu ON cu.id = tv.created_by_user_id
            LEFT JOIN timetable_slots ts ON ts.timetable_version_id = tv.id
            WHERE tv.id = :vid
            GROUP BY tv.id, tv.version_number, tv.academic_term, tv.approval_status,
                     tv.published_at, tv.created_at, tv.updated_at, tv.created_by_user_id,
                     cu.full_name
            """
        ),
        {"vid": str(version_id)},
    )
    row = res.mappings().first()
    return _version_from_row(dict(row)) if row else None


async def _fetch_versions(session: AsyncSession) -> List[TimetableVersionSummary]:
    res = await session.execute(
        text(
            """
            SELECT tv.id, tv.version_number, tv.academic_term, tv.approval_status,
                   tv.published_at, tv.created_at, tv.updated_at, tv.created_by_user_id,
                   cu.full_name AS created_by_name,
                   COUNT(ts.id) AS slot_count
            FROM timetable_versions tv
            LEFT JOIN users cu ON cu.id = tv.created_by_user_id
            LEFT JOIN timetable_slots ts ON ts.timetable_version_id = tv.id
            GROUP BY tv.id, tv.version_number, tv.academic_term, tv.approval_status,
                     tv.published_at, tv.created_at, tv.updated_at, tv.created_by_user_id,
                     cu.full_name
            ORDER BY
                CASE tv.approval_status
                    WHEN 'PUBLISHED' THEN 0
                    WHEN 'DRAFT' THEN 1
                    WHEN 'SUBMITTED' THEN 2
                    WHEN 'REJECTED' THEN 3
                    ELSE 4
                END,
                tv.created_at DESC,
                tv.version_number DESC
            """
        )
    )
    return [_version_from_row(dict(r)) for r in res.mappings().all()]


async def _fetch_version_slots(
    session: AsyncSession,
    version_id: UUID,
) -> List[TimetableSlotItem]:
    res = await session.execute(
        text(
            _SLOT_SELECT
            + f"""
            WHERE ts.timetable_version_id = :vid
            ORDER BY {_DAY_ORDER_SQL}, lower(ts.slot_minutes) ASC, sec.name ASC
            """
        ),
        {"vid": str(version_id)},
    )
    return [_slot_from_row(dict(r)) for r in res.mappings().all()]


async def _fetch_slot_by_id(session: AsyncSession, slot_id: UUID) -> Optional[TimetableSlotItem]:
    res = await session.execute(
        text(_SLOT_SELECT + " WHERE ts.id = :slot_id"),
        {"slot_id": str(slot_id)},
    )
    row = res.mappings().first()
    return _slot_from_row(dict(row)) if row else None


async def _fetch_catalog(session: AsyncSession) -> TimetableCatalog:
    fac_res = await session.execute(
        text(
            """
            SELECT fp.id, u.full_name, fp.employee_code, fp.designation,
                   fp.max_weekly_hours, fp.is_active
            FROM faculty_profiles fp
            JOIN users u ON u.id = fp.user_id
            ORDER BY fp.is_active DESC, u.full_name ASC
            """
        )
    )
    room_res = await session.execute(
        text(
            """
            SELECT id, room_number, building, floor, desk_capacity, has_camera, is_active
            FROM classrooms
            ORDER BY is_active DESC, building ASC, room_number ASC
            """
        )
    )
    subj_res = await session.execute(
        text(
            """
            SELECT id, code, name, credits, is_active
            FROM subjects
            ORDER BY is_active DESC, code ASC
            """
        )
    )
    sec_res = await session.execute(
        text(
            """
            SELECT sec.id, sec.name, b.name AS batch_name,
                   (sec.is_active AND b.is_active) AS is_active
            FROM sections sec
            JOIN academic_batches b ON b.id = sec.batch_id
            ORDER BY (sec.is_active AND b.is_active) DESC, sec.name ASC
            """
        )
    )
    return TimetableCatalog(
        faculty=[CatalogFacultyItem(**dict(r)) for r in fac_res.mappings().all()],
        classrooms=[CatalogClassroomItem(**dict(r)) for r in room_res.mappings().all()],
        subjects=[CatalogSubjectItem(**dict(r)) for r in subj_res.mappings().all()],
        sections=[CatalogSectionItem(**dict(r)) for r in sec_res.mappings().all()],
    )


async def _lock_version_row(
    session: AsyncSession,
    version_id: UUID,
) -> Dict[str, Any]:
    res = await session.execute(
        text(
            """
            SELECT id, department_id, version_number, academic_term,
                   approval_status, published_at, created_by_user_id
            FROM timetable_versions
            WHERE id = :vid
            FOR UPDATE
            """
        ),
        {"vid": str(version_id)},
    )
    row = res.mappings().first()
    if not row:
        raise NotFoundError(
            message="Timetable version not found in department scope.",
            code="TIMETABLE_VERSION_NOT_FOUND",
        )
    return dict(row)


async def _validate_slot_references(
    session: AsyncSession,
    payload: TimetableSlotWriteRequest,
) -> None:
    fac_res = await session.execute(
        text("SELECT id, is_active FROM faculty_profiles WHERE id = :id"),
        {"id": str(payload.faculty_id)},
    )
    fac = fac_res.mappings().first()
    if not fac:
        raise AppException(
            message="Referenced faculty profile does not exist in this department.",
            code="INVALID_FACULTY_REFERENCE",
            status_code=400,
        )
    if not fac["is_active"]:
        raise AppException(
            message="Selected faculty profile is inactive.",
            code="INACTIVE_FACULTY_REFERENCE",
            status_code=400,
        )

    room_res = await session.execute(
        text("SELECT id, is_active FROM classrooms WHERE id = :id"),
        {"id": str(payload.room_id)},
    )
    room = room_res.mappings().first()
    if not room:
        raise AppException(
            message="Referenced classroom does not exist in this department.",
            code="INVALID_ROOM_REFERENCE",
            status_code=400,
        )
    if not room["is_active"]:
        raise AppException(
            message="Selected classroom is inactive.",
            code="INACTIVE_ROOM_REFERENCE",
            status_code=400,
        )

    subj_res = await session.execute(
        text("SELECT id, is_active FROM subjects WHERE id = :id"),
        {"id": str(payload.subject_id)},
    )
    subj = subj_res.mappings().first()
    if not subj:
        raise AppException(
            message="Referenced subject does not exist in this department.",
            code="INVALID_SUBJECT_REFERENCE",
            status_code=400,
        )
    if not subj["is_active"]:
        raise AppException(
            message="Selected subject is inactive.",
            code="INACTIVE_SUBJECT_REFERENCE",
            status_code=400,
        )

    sec_res = await session.execute(
        text(
            """
            SELECT sec.id, sec.is_active, b.is_active AS batch_is_active
            FROM sections sec
            JOIN academic_batches b ON b.id = sec.batch_id
            WHERE sec.id = :id
            """
        ),
        {"id": str(payload.section_id)},
    )
    sec = sec_res.mappings().first()
    if not sec:
        raise AppException(
            message="Referenced section does not exist in this department.",
            code="INVALID_SECTION_REFERENCE",
            status_code=400,
        )
    if not sec["is_active"] or not sec["batch_is_active"]:
        raise AppException(
            message="Selected section is inactive.",
            code="INACTIVE_SECTION_REFERENCE",
            status_code=400,
        )


async def _detect_and_raise_conflicts(
    session: AsyncSession,
    version_id: UUID,
    payload: TimetableSlotWriteRequest,
    exclude_slot_id: Optional[UUID] = None,
) -> None:
    params: Dict[str, Any] = {
        "vid": str(version_id),
        "day": payload.day_of_week,
        "start_min": payload.start_minute,
        "end_min": payload.end_minute,
        "faculty_id": str(payload.faculty_id),
        "room_id": str(payload.room_id),
        "section_id": str(payload.section_id),
    }
    exclude_clause = ""
    if exclude_slot_id is not None:
        exclude_clause = "AND ts.id != :exclude_id"
        params["exclude_id"] = str(exclude_slot_id)

    res = await session.execute(
        text(
            f"""
            SELECT ts.id, ts.day_of_week,
                   lower(ts.slot_minutes) AS start_minute,
                   upper(ts.slot_minutes) AS end_minute,
                   ts.faculty_id, ts.room_id, ts.section_id,
                   subj.code AS subject_code, subj.name AS subject_name,
                   sec.name AS section_name,
                   room.room_number,
                   fu.full_name AS faculty_name
            FROM timetable_slots ts
            JOIN subjects subj ON subj.id = ts.subject_id
            JOIN sections sec ON sec.id = ts.section_id
            JOIN classrooms room ON room.id = ts.room_id
            JOIN faculty_profiles fp ON fp.id = ts.faculty_id
            JOIN users fu ON fu.id = fp.user_id
            WHERE ts.timetable_version_id = :vid
              AND ts.day_of_week = :day
              AND ts.slot_minutes && int4range(:start_min, :end_min, '[)')
              {exclude_clause}
              AND (
                  ts.faculty_id = :faculty_id
                  OR ts.room_id = :room_id
                  OR ts.section_id = :section_id
              )
            ORDER BY lower(ts.slot_minutes) ASC
            """
        ),
        params,
    )
    rows = res.mappings().all()
    if not rows:
        return

    conflicts: List[TimetableSlotConflictItem] = []
    messages: List[str] = []

    for r in rows:
        start_m = int(r["start_minute"])
        end_m = int(r["end_minute"])
        start_t = minutes_to_hhmm(start_m)
        end_t = minutes_to_hhmm(end_m)

        if str(r["faculty_id"]) == str(payload.faculty_id):
            conflicts.append(
                TimetableSlotConflictItem(
                    conflict_type="FACULTY",
                    conflicting_slot_id=r["id"],
                    day_of_week=r["day_of_week"],
                    start_minute=start_m,
                    end_minute=end_m,
                    start_time=start_t,
                    end_time=end_t,
                    subject_code=r["subject_code"],
                    subject_name=r["subject_name"],
                    section_name=r["section_name"],
                    room_number=r["room_number"],
                    faculty_name=r["faculty_name"],
                )
            )
            messages.append(
                f"Faculty conflict: {r['faculty_name']} already teaches {r['subject_code']} ({r['section_name']}) at {start_t}–{end_t}."
            )

        if str(r["room_id"]) == str(payload.room_id):
            conflicts.append(
                TimetableSlotConflictItem(
                    conflict_type="ROOM",
                    conflicting_slot_id=r["id"],
                    day_of_week=r["day_of_week"],
                    start_minute=start_m,
                    end_minute=end_m,
                    start_time=start_t,
                    end_time=end_t,
                    subject_code=r["subject_code"],
                    subject_name=r["subject_name"],
                    section_name=r["section_name"],
                    room_number=r["room_number"],
                    faculty_name=r["faculty_name"],
                )
            )
            messages.append(
                f"Room conflict: {r['room_number']} is occupied by {r['subject_code']} ({r['section_name']}) at {start_t}–{end_t}."
            )

        if str(r["section_id"]) == str(payload.section_id):
            conflicts.append(
                TimetableSlotConflictItem(
                    conflict_type="SECTION",
                    conflicting_slot_id=r["id"],
                    day_of_week=r["day_of_week"],
                    start_minute=start_m,
                    end_minute=end_m,
                    start_time=start_t,
                    end_time=end_t,
                    subject_code=r["subject_code"],
                    subject_name=r["subject_name"],
                    section_name=r["section_name"],
                    room_number=r["room_number"],
                    faculty_name=r["faculty_name"],
                )
            )
            messages.append(
                f"Section conflict: {r['section_name']} already has {r['subject_code']} in {r['room_number']} at {start_t}–{end_t}."
            )

    raise AppException(
        message=" ".join(messages),
        code="TIMETABLE_SLOT_CONFLICT",
        status_code=409,
        details=[c.model_dump(mode="json") for c in conflicts],
    )


def _raise_for_slot_integrity_error(exc: IntegrityError) -> None:
    msg = str(exc.orig)
    if "ex_timetable_faculty_collision" in msg:
        raise ConflictError(
            message="Faculty collision detected by database exclusion constraint.",
            code="TIMETABLE_SLOT_CONFLICT",
        )
    if "ex_timetable_room_collision" in msg:
        raise ConflictError(
            message="Classroom collision detected by database exclusion constraint.",
            code="TIMETABLE_SLOT_CONFLICT",
        )
    if "ex_timetable_section_collision" in msg:
        raise ConflictError(
            message="Section collision detected by database exclusion constraint.",
            code="TIMETABLE_SLOT_CONFLICT",
        )
    raise exc


async def get_hod_workspace(
    session: AsyncSession,
    user: AuthenticatedUser,
    version_id: Optional[UUID] = None,
) -> HodTimetableWorkspaceResponse:
    _ensure_hod_context(user)
    versions = await _fetch_versions(session)

    selected: Optional[TimetableVersionSummary] = None
    if version_id is not None:
        selected = next((v for v in versions if v.id == version_id), None)
        if not selected:
            raise NotFoundError(
                message="Requested timetable version was not found in your department.",
                code="TIMETABLE_VERSION_NOT_FOUND",
            )
    elif versions:
        selected = next((v for v in versions if v.approval_status == "PUBLISHED"), versions[0])

    slots = await _fetch_version_slots(session, selected.id) if selected else []
    catalog = await _fetch_catalog(session)
    return HodTimetableWorkspaceResponse(
        versions=versions,
        selected_version=selected,
        slots=slots,
        catalog=catalog,
    )


async def create_version(
    session: AsyncSession,
    user: AuthenticatedUser,
    payload: TimetableVersionCreateRequest,
) -> TimetableVersionSummary:
    dept_id = _ensure_hod_context(user)

    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"timetable_version_{dept_id}_{payload.academic_term}"},
    )

    if payload.clone_from_version_id is not None:
        src_res = await session.execute(
            text("SELECT id FROM timetable_versions WHERE id = :vid"),
            {"vid": str(payload.clone_from_version_id)},
        )
        if not src_res.first():
            raise NotFoundError(
                message="Source timetable version to clone was not found in this department.",
                code="SOURCE_VERSION_NOT_FOUND",
            )

    max_res = await session.execute(
        text(
            """
            SELECT COALESCE(MAX(version_number), 0) AS max_ver
            FROM timetable_versions
            WHERE department_id = :dept_id AND academic_term = :term
            """
        ),
        {"dept_id": str(dept_id), "term": payload.academic_term},
    )
    next_version = int(max_res.scalar() or 0) + 1
    new_version_id = uuid.uuid4()
    now_dt = datetime.now(timezone.utc)

    await session.execute(
        text(
            """
            INSERT INTO timetable_versions (
                id, department_id, version_number, academic_term,
                approval_status, created_by_user_id, created_at, updated_at
            )
            VALUES (
                :id, :dept_id, :ver_num, :term,
                'DRAFT', :uid, :now, :now
            )
            """
        ),
        {
            "id": str(new_version_id),
            "dept_id": str(dept_id),
            "ver_num": next_version,
            "term": payload.academic_term,
            "uid": str(user.id),
            "now": now_dt,
        },
    )

    if payload.clone_from_version_id is not None:
        await session.execute(
            text(
                """
                INSERT INTO timetable_slots (
                    id, department_id, timetable_version_id, faculty_id, room_id,
                    subject_id, section_id, day_of_week, slot_minutes, created_at
                )
                SELECT gen_random_uuid(), department_id, :target_vid, faculty_id, room_id,
                       subject_id, section_id, day_of_week, slot_minutes, :now
                FROM timetable_slots
                WHERE timetable_version_id = :source_vid
                """
            ),
            {
                "target_vid": str(new_version_id),
                "source_vid": str(payload.clone_from_version_id),
                "now": now_dt,
            },
        )

    created = await _fetch_version_summary(session, new_version_id)
    assert created is not None
    return created


async def create_slot(
    session: AsyncSession,
    user: AuthenticatedUser,
    version_id: UUID,
    payload: TimetableSlotWriteRequest,
) -> TimetableSlotItem:
    dept_id = _ensure_hod_context(user)
    version = await _lock_version_row(session, version_id)

    if version["approval_status"] not in EDITABLE_STATUSES:
        raise ConflictError(
            message=f"Timetable version '{version['academic_term']} v{version['version_number']}' has status '{version['approval_status']}' and cannot be modified.",
            code="VERSION_NOT_EDITABLE",
        )

    await _validate_slot_references(session, payload)
    await _detect_and_raise_conflicts(session, version_id, payload)

    slot_id = uuid.uuid4()
    now_dt = datetime.now(timezone.utc)
    try:
        await session.execute(
            text(
                """
                INSERT INTO timetable_slots (
                    id, department_id, timetable_version_id, faculty_id, room_id,
                    subject_id, section_id, day_of_week, slot_minutes, created_at
                )
                VALUES (
                    :id, :dept_id, :vid, :faculty_id, :room_id,
                    :subject_id, :section_id, :day, int4range(:start_min, :end_min, '[)'), :now
                )
                """
            ),
            {
                "id": str(slot_id),
                "dept_id": str(dept_id),
                "vid": str(version_id),
                "faculty_id": str(payload.faculty_id),
                "room_id": str(payload.room_id),
                "subject_id": str(payload.subject_id),
                "section_id": str(payload.section_id),
                "day": payload.day_of_week,
                "start_min": payload.start_minute,
                "end_min": payload.end_minute,
                "now": now_dt,
            },
        )
    except IntegrityError as exc:
        _raise_for_slot_integrity_error(exc)

    await session.execute(
        text("UPDATE timetable_versions SET updated_at = :now WHERE id = :vid"),
        {"now": now_dt, "vid": str(version_id)},
    )
    created = await _fetch_slot_by_id(session, slot_id)
    assert created is not None
    return created


async def update_slot(
    session: AsyncSession,
    user: AuthenticatedUser,
    version_id: UUID,
    slot_id: UUID,
    payload: TimetableSlotWriteRequest,
) -> TimetableSlotItem:
    _ensure_hod_context(user)
    version = await _lock_version_row(session, version_id)

    if version["approval_status"] not in EDITABLE_STATUSES:
        raise ConflictError(
            message=f"Timetable version '{version['academic_term']} v{version['version_number']}' has status '{version['approval_status']}' and cannot be modified.",
            code="VERSION_NOT_EDITABLE",
        )

    existing = await session.execute(
        text(
            "SELECT id FROM timetable_slots WHERE id = :slot_id AND timetable_version_id = :vid FOR UPDATE"
        ),
        {"slot_id": str(slot_id), "vid": str(version_id)},
    )
    if not existing.first():
        raise NotFoundError(
            message="Timetable slot not found in this version.",
            code="TIMETABLE_SLOT_NOT_FOUND",
        )

    await _validate_slot_references(session, payload)
    await _detect_and_raise_conflicts(session, version_id, payload, exclude_slot_id=slot_id)

    now_dt = datetime.now(timezone.utc)
    try:
        await session.execute(
            text(
                """
                UPDATE timetable_slots
                SET faculty_id = :faculty_id,
                    room_id = :room_id,
                    subject_id = :subject_id,
                    section_id = :section_id,
                    day_of_week = :day,
                    slot_minutes = int4range(:start_min, :end_min, '[)')
                WHERE id = :slot_id AND timetable_version_id = :vid
                """
            ),
            {
                "slot_id": str(slot_id),
                "vid": str(version_id),
                "faculty_id": str(payload.faculty_id),
                "room_id": str(payload.room_id),
                "subject_id": str(payload.subject_id),
                "section_id": str(payload.section_id),
                "day": payload.day_of_week,
                "start_min": payload.start_minute,
                "end_min": payload.end_minute,
            },
        )
    except IntegrityError as exc:
        _raise_for_slot_integrity_error(exc)

    await session.execute(
        text("UPDATE timetable_versions SET updated_at = :now WHERE id = :vid"),
        {"now": now_dt, "vid": str(version_id)},
    )
    updated = await _fetch_slot_by_id(session, slot_id)
    assert updated is not None
    return updated


async def delete_slot(
    session: AsyncSession,
    user: AuthenticatedUser,
    version_id: UUID,
    slot_id: UUID,
) -> Dict[str, Any]:
    _ensure_hod_context(user)
    version = await _lock_version_row(session, version_id)

    if version["approval_status"] not in EDITABLE_STATUSES:
        raise ConflictError(
            message=f"Timetable version '{version['academic_term']} v{version['version_number']}' has status '{version['approval_status']}' and cannot be modified.",
            code="VERSION_NOT_EDITABLE",
        )

    del_res = await session.execute(
        text(
            "DELETE FROM timetable_slots WHERE id = :slot_id AND timetable_version_id = :vid RETURNING id"
        ),
        {"slot_id": str(slot_id), "vid": str(version_id)},
    )
    if not del_res.first():
        raise NotFoundError(
            message="Timetable slot not found in this version.",
            code="TIMETABLE_SLOT_NOT_FOUND",
        )

    await session.execute(
        text("UPDATE timetable_versions SET updated_at = :now WHERE id = :vid"),
        {"now": datetime.now(timezone.utc), "vid": str(version_id)},
    )
    return {"deleted": True, "slot_id": str(slot_id), "version_id": str(version_id)}


async def transition_version_status(
    session: AsyncSession,
    user: AuthenticatedUser,
    version_id: UUID,
    payload: TimetableVersionStatusRequest,
) -> TimetableVersionSummary:
    dept_id = _ensure_hod_context(user)
    version = await _lock_version_row(session, version_id)
    current_status = str(version["approval_status"])
    target_status = payload.status

    if target_status not in ALLOWED_VERSION_TRANSITIONS.get(current_status, set()):
        raise ConflictError(
            message=f"Invalid timetable version transition from '{current_status}' to '{target_status}'.",
            code="INVALID_VERSION_TRANSITION",
        )

    now_dt = datetime.now(timezone.utc)
    await session.execute(
        text(
            """
            UPDATE timetable_versions
            SET approval_status = :status,
                updated_at = :now
            WHERE id = :vid
            """
        ),
        {"status": target_status, "now": now_dt, "vid": str(version_id)},
    )

    if current_status == "PUBLISHED" and target_status == "ARCHIVED":
        await _append_ledger_block(
            session=session,
            department_id=dept_id,
            actor_user_id=user.id,
            actor_email=user.email,
            actor_role=user.role,
            report_metadata={
                "event": "TIMETABLE_ARCHIVED",
                "version_id": str(version_id),
                "version_number": int(version["version_number"]),
                "academic_term": version["academic_term"],
                "notes": payload.notes,
            },
        )

    updated = await _fetch_version_summary(session, version_id)
    assert updated is not None
    return updated


async def publish_version(
    session: AsyncSession,
    user: AuthenticatedUser,
    version_id: UUID,
    payload: TimetablePublishRequest,
) -> PublishTimetableResponse:
    dept_id = _ensure_hod_context(user)

    # Fixed lock ordering guarantees serialization of concurrent publish & audit writes
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"publish_timetable_{dept_id}"},
    )

    version = await _lock_version_row(session, version_id)
    current_status = str(version["approval_status"])

    if current_status == "PUBLISHED":
        raise ConflictError(
            message="This timetable version is already published.",
            code="ALREADY_PUBLISHED",
        )
    if current_status not in PUBLISHABLE_STATUSES:
        raise ConflictError(
            message=f"Cannot publish timetable version from status '{current_status}'. Only DRAFT or SUBMITTED versions may be published.",
            code="INVALID_VERSION_TRANSITION",
        )

    cnt_res = await session.execute(
        text("SELECT COUNT(*) FROM timetable_slots WHERE timetable_version_id = :vid"),
        {"vid": str(version_id)},
    )
    slot_count = int(cnt_res.scalar() or 0)
    if slot_count == 0:
        raise ConflictError(
            message="Cannot publish an empty timetable version. Add at least one slot first.",
            code="EMPTY_TIMETABLE_VERSION",
        )

    now_dt = datetime.now(timezone.utc)

    prior_res = await session.execute(
        text(
            """
            SELECT id
            FROM timetable_versions
            WHERE department_id = :dept_id
              AND approval_status = 'PUBLISHED'
              AND id != :vid
            FOR UPDATE
            """
        ),
        {"dept_id": str(dept_id), "vid": str(version_id)},
    )
    prior_row = prior_res.mappings().first()
    prior_id: Optional[UUID] = prior_row["id"] if prior_row else None

    if prior_id is not None:
        await session.execute(
            text(
                """
                UPDATE timetable_versions
                SET approval_status = 'ARCHIVED',
                    updated_at = :now
                WHERE id = :prior_id
                """
            ),
            {"now": now_dt, "prior_id": str(prior_id)},
        )

    await session.execute(
        text(
            """
            UPDATE timetable_versions
            SET approval_status = 'PUBLISHED',
                published_at = :now,
                updated_at = :now
            WHERE id = :vid
            """
        ),
        {"now": now_dt, "vid": str(version_id)},
    )

    block_index, ledger_hash = await _append_ledger_block(
        session=session,
        department_id=dept_id,
        actor_user_id=user.id,
        actor_email=user.email,
        actor_role=user.role,
        report_metadata={
            "event": "TIMETABLE_PUBLISHED",
            "version_id": str(version_id),
            "version_number": int(version["version_number"]),
            "academic_term": version["academic_term"],
            "slot_count": slot_count,
            "archived_prior_version_id": str(prior_id) if prior_id else None,
            "notes": payload.notes,
        },
    )

    published_summary = await _fetch_version_summary(session, version_id)
    assert published_summary is not None
    return PublishTimetableResponse(
        published_version=published_summary,
        archived_prior_version_id=prior_id,
        audit_block_index=block_index,
        audit_ledger_hash=ledger_hash,
    )


async def get_faculty_weekly_timetable(
    session: AsyncSession,
    user: AuthenticatedUser,
) -> FacultyWeeklyTimetableResponse:
    faculty = await resolve_faculty(session, user)

    fac_meta_res = await session.execute(
        text(
            """
            SELECT fp.id, u.full_name, fp.employee_code, fp.designation,
                   fp.max_weekly_hours, fp.is_active
            FROM faculty_profiles fp
            JOIN users u ON u.id = fp.user_id
            WHERE fp.id = :fid
            """
        ),
        {"fid": str(faculty["id"])},
    )
    fac_row = dict(fac_meta_res.mappings().first())

    pub_res = await session.execute(
        text(
            """
            SELECT tv.id, tv.version_number, tv.academic_term, tv.approval_status,
                   tv.published_at, tv.created_at, tv.updated_at, tv.created_by_user_id,
                   cu.full_name AS created_by_name,
                   COUNT(ts.id) AS slot_count
            FROM timetable_versions tv
            LEFT JOIN users cu ON cu.id = tv.created_by_user_id
            LEFT JOIN timetable_slots ts ON ts.timetable_version_id = tv.id
            WHERE tv.approval_status = 'PUBLISHED'
            GROUP BY tv.id, tv.version_number, tv.academic_term, tv.approval_status,
                     tv.published_at, tv.created_at, tv.updated_at, tv.created_by_user_id,
                     cu.full_name
            LIMIT 1
            """
        )
    )
    pub_row = pub_res.mappings().first()
    published_version = _version_from_row(dict(pub_row)) if pub_row else None

    slots: List[TimetableSlotItem] = []
    if published_version is not None:
        slots_res = await session.execute(
            text(
                _SLOT_SELECT
                + f"""
                WHERE tv.approval_status = 'PUBLISHED'
                  AND ts.faculty_id = :fid
                ORDER BY {_DAY_ORDER_SQL}, lower(ts.slot_minutes) ASC
                """
            ),
            {"fid": str(faculty["id"])},
        )
        slots = [_slot_from_row(dict(r)) for r in slots_res.mappings().all()]

    total_minutes = sum((s.end_minute - s.start_minute) for s in slots)
    return FacultyWeeklyTimetableResponse(
        faculty=CatalogFacultyItem(**fac_row),
        published_version=published_version,
        slots=slots,
        slot_count=len(slots),
        total_weekly_minutes=total_minutes,
    )
