"""
Institution Admin Stage 5 Service Layer: Academic Management.

Manages department-scoped cohorts, curriculum, and academic profiles strictly under
PostgreSQL Row-Level Security (`verified_department_rls_scope`), advisory-locked
concurrency serialization, savepoint-guarded constraint mapping, downstream operational
safeguards (in-progress sessions, timetable integrity, historical attendance/disputes,
and seat-index telemetry attribution), and cryptographic department audit logging.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
import uuid
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import validate_uuid_input
from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import (
    AppException,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from app.schemas.admin_academics import (
    AdminAcademicBatchCreateRequest,
    AdminAcademicBatchListResponse,
    AdminAcademicBatchMutationResponse,
    AdminAcademicBatchSummary,
    AdminAcademicBatchUpdateRequest,
    AdminFacultyProfileCreateRequest,
    AdminFacultyProfileListResponse,
    AdminFacultyProfileMutationResponse,
    AdminFacultyProfileSummary,
    AdminFacultyProfileUpdateRequest,
    AdminSectionCreateRequest,
    AdminSectionListResponse,
    AdminSectionMutationResponse,
    AdminSectionSummary,
    AdminSectionUpdateRequest,
    AdminStudentProfileCreateRequest,
    AdminStudentProfileListResponse,
    AdminStudentProfileMutationResponse,
    AdminStudentProfileSummary,
    AdminStudentProfileUpdateRequest,
    AdminSubjectCreateRequest,
    AdminSubjectListResponse,
    AdminSubjectMutationResponse,
    AdminSubjectSummary,
    AdminSubjectUpdateRequest,
    AdminUnprovisionedUserItem,
    AdminUnprovisionedUsersResponse,
    UnprovisionedRoleFilterLiteral,
)
from app.services import audit_ledger_service
from app.services.admin_service import (
    _ensure_admin_context,
    _extract_pg_error_info,
    verified_department_rls_scope,
)

_ALLOWED_ENTITY_TABLES = {
    "academic_batches",
    "sections",
    "subjects",
    "faculty_profiles",
    "student_profiles",
}


# ---------------------------------------------------------------------------
# Shared Tenant / RLS / Demo / Concurrency / Audit Helpers
# ---------------------------------------------------------------------------


async def _assert_institution_not_demo(session: AsyncSession, inst_id: UUID) -> None:
    """Block Stage 5 mutations targeting the immutable INST-DEMO seed tenant."""
    code = (
        await session.execute(
            text("SELECT code FROM institutions WHERE id = :inst_id LIMIT 1"),
            {"inst_id": str(inst_id)},
        )
    ).scalar_one_or_none()
    if code is None:
        raise NotFoundError("Institution not found.", code="INSTITUTION_NOT_FOUND")
    if str(code) == "INST-DEMO":
        raise PermissionDeniedError(
            "INST-DEMO academic fixtures are immutable and cannot be modified.",
            code="DEMO_FIXTURE_IMMUTABLE",
        )


async def _acquire_academics_lock(session: AsyncSession, *lock_keys: str) -> None:
    """Acquire deterministic transaction-scoped PostgreSQL advisory locks."""
    for key in sorted(set(lock_keys)):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": key},
        )


async def _list_tenant_departments(
    session: AsyncSession,
    inst_id: UUID,
    department_id: Optional[UUID] = None,
) -> List[Dict[str, Any]]:
    """Fetch tenant departments under institutions/departments tenant RLS."""
    params: Dict[str, Any] = {"inst_id": str(inst_id)}
    filter_sql = ""
    if department_id is not None:
        dept_uuid = validate_uuid_input(department_id, "department_id")
        filter_sql = "AND id = :dept_id"
        params["dept_id"] = str(dept_uuid)

    rows = (
        await session.execute(
            text(
                f"""
                SELECT id, institution_id, code, name, is_active
                FROM departments
                WHERE institution_id = :inst_id
                  {filter_sql}
                ORDER BY code ASC
                """
            ),
            params,
        )
    ).mappings().all()

    if department_id is not None and not rows:
        raise NotFoundError(
            "Department not found in your institution.",
            code="DEPARTMENT_NOT_FOUND",
        )
    return [dict(r) for r in rows]


async def _resolve_entity_department(
    session: AsyncSession,
    inst_id: UUID,
    table_name: str,
    entity_id: UUID,
    not_found_message: str,
    not_found_code: str,
) -> UUID:
    """Locate an entity's owning department cleanly via verified department RLS."""
    if table_name not in _ALLOWED_ENTITY_TABLES:
        raise ValueError(f"Unsupported entity table: {table_name}")

    depts = await _list_tenant_departments(session, inst_id)
    for d in depts:
        async with verified_department_rls_scope(session, inst_id, d["id"]):
            found = (
                await session.execute(
                    text(f"SELECT id FROM {table_name} WHERE id = :entity_id LIMIT 1"),
                    {"entity_id": str(entity_id)},
                )
            ).scalar_one_or_none()
            if found is not None:
                return UUID(str(d["id"]))

    raise NotFoundError(not_found_message, code=not_found_code)


def _assert_department_active(dept_row: Mapping[str, Any]) -> None:
    if not bool(dept_row["is_active"]):
        raise ConflictError(
            f"Department '{dept_row['code']}' is inactive and cannot accept active academic changes.",
            code="DEPARTMENT_INACTIVE",
        )


def _assert_user_not_demo_fixture(user_row: Mapping[str, Any]) -> None:
    if bool(user_row["is_demo_fixture"]):
        raise PermissionDeniedError(
            "Demo fixture user accounts and linked academic profiles are immutable.",
            code="DEMO_FIXTURE_IMMUTABLE",
        )


async def _execute_with_conflict_mapping(
    session: AsyncSession,
    stmt: Any,
    params: Dict[str, Any],
    constraint_handlers: Mapping[str, Tuple[str, str]],
) -> Any:
    """Execute DML inside a savepoint and translate specific PG 23505/23514 violations cleanly."""
    try:
        async with session.begin_nested():
            return await session.execute(stmt, params)
    except IntegrityError as exc:
        sqlstate, constraint_name = _extract_pg_error_info(exc)
        if constraint_name and constraint_name in constraint_handlers:
            msg, code = constraint_handlers[constraint_name]
            raise ConflictError(msg, code=code) from exc
        if sqlstate == "23514":
            raise ConflictError(
                "Academic record violates database validation constraints.",
                code="ACADEMIC_CONSTRAINT_VIOLATION",
            ) from exc
        raise


async def _fetch_target_user_and_roles(
    session: AsyncSession,
    inst_id: UUID,
    user_id: UUID,
) -> Tuple[Dict[str, Any], List[str]]:
    user_row = (
        await session.execute(
            text(
                """
                SELECT u.id, u.institution_id, u.department_id, u.email, u.full_name,
                       u.is_active, u.is_demo_fixture
                FROM users u
                WHERE u.id = :uid AND u.institution_id = :inst_id
                LIMIT 1
                FOR UPDATE OF u
                """
            ),
            {"uid": str(user_id), "inst_id": str(inst_id)},
        )
    ).mappings().first()
    if user_row is None:
        raise NotFoundError("User not found in your institution.", code="USER_NOT_FOUND")

    roles = [
        str(r[0])
        for r in (
            await session.execute(
                text("SELECT role FROM user_roles WHERE user_id = :uid ORDER BY role ASC"),
                {"uid": str(user_id)},
            )
        ).fetchall()
    ]
    return dict(user_row), roles


async def _append_stage5_audit(
    session: AsyncSession,
    dept_id: UUID,
    actor_user_id: UUID,
    metadata: Dict[str, Any],
) -> Tuple[int, str]:
    """Append an atomic SHA-256 audit block inside verified department RLS scope."""
    return await audit_ledger_service.append_ledger_block(
        session=session,
        department_id=dept_id,
        actor_user_id=actor_user_id,
        report_metadata=metadata,
    )


def _match_search(term: Optional[str], *values: Optional[str]) -> bool:
    if not term:
        return True
    needle = term.strip().lower()
    if not needle:
        return True
    return any(needle in (val or "").lower() for val in values)


# ---------------------------------------------------------------------------
# Academic Batches
# ---------------------------------------------------------------------------


_BATCH_SELECT_SQL = """
    SELECT
        ab.id,
        ab.department_id,
        ab.name,
        ab.start_year,
        ab.end_year,
        ab.is_active,
        ab.created_at,
        ab.updated_at,
        (SELECT COUNT(*) FROM sections s WHERE s.batch_id = ab.id AND s.department_id = ab.department_id) AS sections_count,
        (SELECT COUNT(*) FROM sections s WHERE s.batch_id = ab.id AND s.department_id = ab.department_id AND s.is_active IS TRUE) AS active_sections_count,
        (SELECT COUNT(*) FROM student_profiles sp JOIN sections s ON s.id = sp.section_id WHERE s.batch_id = ab.id AND sp.department_id = ab.department_id) AS students_count,
        (SELECT COUNT(*) FROM student_profiles sp JOIN sections s ON s.id = sp.section_id WHERE s.batch_id = ab.id AND sp.department_id = ab.department_id AND sp.academic_status = 'ACTIVE') AS active_students_count
    FROM academic_batches ab
"""


def _batch_summary_from_row(
    row: Mapping[str, Any], dept_row: Mapping[str, Any]
) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "department_id": row["department_id"],
        "department_code": dept_row["code"],
        "department_name": dept_row["name"],
        "name": row["name"],
        "start_year": int(row["start_year"]),
        "end_year": int(row["end_year"]),
        "is_active": bool(row["is_active"]),
        "sections_count": int(row["sections_count"] or 0),
        "active_sections_count": int(row["active_sections_count"] or 0),
        "students_count": int(row["students_count"] or 0),
        "active_students_count": int(row["active_students_count"] or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def _fetch_single_batch_row(
    session: AsyncSession, batch_id: UUID, *, for_update: bool = False
) -> Optional[Dict[str, Any]]:
    if for_update:
        await session.execute(
            text("SELECT id FROM academic_batches WHERE id = :id FOR UPDATE"),
            {"id": str(batch_id)},
        )
    row = (
        await session.execute(
            text(_BATCH_SELECT_SQL + " WHERE ab.id = :id LIMIT 1"),
            {"id": str(batch_id)},
        )
    ).mappings().first()
    return dict(row) if row is not None else None


async def list_batches(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    department_id: Optional[UUID] = None,
    is_active: Optional[bool] = None,
    search: Optional[str] = None,
) -> AdminAcademicBatchListResponse:
    inst_id = _ensure_admin_context(current_user)
    depts = await _list_tenant_departments(session, inst_id, department_id=department_id)

    all_rows: List[AdminAcademicBatchSummary] = []
    active_count = 0
    inactive_count = 0

    for dept in depts:
        async with verified_department_rls_scope(session, inst_id, dept["id"]):
            rows = (
                await session.execute(
                    text(_BATCH_SELECT_SQL + " ORDER BY ab.start_year DESC, ab.name ASC")
                )
            ).mappings().all()
            for r in rows:
                if bool(r["is_active"]):
                    active_count += 1
                else:
                    inactive_count += 1
                if is_active is not None and bool(r["is_active"]) != is_active:
                    continue
                if not _match_search(search, str(r["name"]), str(dept["code"]), str(dept["name"])):
                    continue
                all_rows.append(
                    AdminAcademicBatchSummary(**_batch_summary_from_row(r, dept))
                )

    all_rows.sort(key=lambda b: (-b.start_year, b.department_code, b.name))
    return AdminAcademicBatchListResponse(
        batches=all_rows,
        total_count=active_count + inactive_count,
        active_count=active_count,
        inactive_count=inactive_count,
    )


async def create_batch(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    payload: AdminAcademicBatchCreateRequest,
) -> AdminAcademicBatchMutationResponse:
    inst_id = _ensure_admin_context(current_user)
    await _assert_institution_not_demo(session, inst_id)
    dept_id = validate_uuid_input(payload.department_id, "department_id")

    await _acquire_academics_lock(session, f"acad_batch_{inst_id}_{dept_id}")

    async with verified_department_rls_scope(session, inst_id, dept_id) as dept_row:
        _assert_department_active(dept_row)

        dup = (
            await session.execute(
                text(
                    "SELECT id FROM academic_batches WHERE LOWER(name) = LOWER(:name) LIMIT 1"
                ),
                {"name": payload.name},
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise ConflictError(
                f"Academic batch '{payload.name}' already exists in department '{dept_row['code']}'.",
                code="BATCH_NAME_EXISTS",
            )

        batch_id = uuid.uuid4()
        await _execute_with_conflict_mapping(
            session,
            text(
                """
                INSERT INTO academic_batches (
                    id, department_id, name, start_year, end_year, is_active
                ) VALUES (
                    :id, :dept_id, :name, :start_year, :end_year, :is_active
                )
                """
            ),
            {
                "id": str(batch_id),
                "dept_id": str(dept_id),
                "name": payload.name,
                "start_year": payload.start_year,
                "end_year": payload.end_year,
                "is_active": payload.is_active,
            },
            {},
        )

        created = await _fetch_single_batch_row(session, batch_id)
        assert created is not None
        block_idx, ledger_hash = await _append_stage5_audit(
            session=session,
            dept_id=dept_id,
            actor_user_id=current_user.id,
            metadata={
                "event": "ACADEMIC_BATCH_CREATED",
                "batch_id": str(batch_id),
                "batch_name": payload.name,
                "start_year": payload.start_year,
                "end_year": payload.end_year,
                "is_active": payload.is_active,
                "actor_role": "ADMIN",
            },
        )

    return AdminAcademicBatchMutationResponse(
        **_batch_summary_from_row(created, dept_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
        audit_recorded=True,
    )


async def update_batch(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    batch_id: UUID | str,
    payload: AdminAcademicBatchUpdateRequest,
) -> AdminAcademicBatchMutationResponse:
    inst_id = _ensure_admin_context(current_user)
    await _assert_institution_not_demo(session, inst_id)
    batch_uuid = validate_uuid_input(batch_id, "batch_id")

    dept_id = await _resolve_entity_department(
        session,
        inst_id,
        "academic_batches",
        batch_uuid,
        "Academic batch not found in your institution.",
        "BATCH_NOT_FOUND",
    )
    await _acquire_academics_lock(session, f"acad_batch_{inst_id}_{dept_id}")

    async with verified_department_rls_scope(session, inst_id, dept_id) as dept_row:
        existing = await _fetch_single_batch_row(session, batch_uuid, for_update=True)
        if existing is None:
            raise NotFoundError(
                "Academic batch not found in your institution.",
                code="BATCH_NOT_FOUND",
            )

        next_name = payload.name if payload.name is not None else str(existing["name"])
        next_start = (
            payload.start_year
            if payload.start_year is not None
            else int(existing["start_year"])
        )
        next_end = (
            payload.end_year
            if payload.end_year is not None
            else int(existing["end_year"])
        )
        next_active = (
            payload.is_active
            if payload.is_active is not None
            else bool(existing["is_active"])
        )

        if next_end < next_start:
            raise AppException(
                message="end_year must be greater than or equal to start_year.",
                code="INVALID_BATCH_YEAR_RANGE",
                status_code=422,
            )

        changed_fields: List[str] = []
        if next_name != str(existing["name"]):
            changed_fields.append("name")
        if next_start != int(existing["start_year"]):
            changed_fields.append("start_year")
        if next_end != int(existing["end_year"]):
            changed_fields.append("end_year")
        if next_active != bool(existing["is_active"]):
            changed_fields.append("is_active")

        if not changed_fields:
            return AdminAcademicBatchMutationResponse(
                **_batch_summary_from_row(existing, dept_row),
                audit_block_index=None,
                audit_ledger_hash=None,
                audit_recorded=False,
            )

        if "name" in changed_fields:
            dup = (
                await session.execute(
                    text(
                        """
                        SELECT id FROM academic_batches
                        WHERE LOWER(name) = LOWER(:name) AND id != :bid
                        LIMIT 1
                        """
                    ),
                    {"name": next_name, "bid": str(batch_uuid)},
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise ConflictError(
                    f"Academic batch '{next_name}' already exists in department '{dept_row['code']}'.",
                    code="BATCH_NAME_EXISTS",
                )

        if "is_active" in changed_fields and not next_active:
            active_sections = int(existing["active_sections_count"] or 0)
            active_students = int(existing["active_students_count"] or 0)
            if active_sections > 0 or active_students > 0:
                raise AppException(
                    message=(
                        f"Cannot deactivate batch '{existing['name']}' while {active_sections} active section(s) "
                        f"and {active_students} active student(s) remain enrolled."
                    ),
                    code="BATCH_HAS_ACTIVE_DEPENDENCIES",
                    status_code=409,
                    details=[
                        {
                            "active_sections_count": active_sections,
                            "active_students_count": active_students,
                        }
                    ],
                )
        elif "is_active" in changed_fields and next_active:
            _assert_department_active(dept_row)

        await _execute_with_conflict_mapping(
            session,
            text(
                """
                UPDATE academic_batches
                SET name = :name,
                    start_year = :start_year,
                    end_year = :end_year,
                    is_active = :is_active,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = :bid
                """
            ),
            {
                "bid": str(batch_uuid),
                "name": next_name,
                "start_year": next_start,
                "end_year": next_end,
                "is_active": next_active,
            },
            {},
        )

        refreshed = await _fetch_single_batch_row(session, batch_uuid)
        assert refreshed is not None
        event_name = (
            "ACADEMIC_BATCH_STATUS_CHANGED"
            if changed_fields == ["is_active"]
            else "ACADEMIC_BATCH_UPDATED"
        )
        block_idx, ledger_hash = await _append_stage5_audit(
            session=session,
            dept_id=dept_id,
            actor_user_id=current_user.id,
            metadata={
                "event": event_name,
                "batch_id": str(batch_uuid),
                "changed_fields": changed_fields,
                "previous_name": str(existing["name"]),
                "current_name": next_name,
                "previous_is_active": bool(existing["is_active"]),
                "current_is_active": next_active,
                "actor_role": "ADMIN",
            },
        )

    return AdminAcademicBatchMutationResponse(
        **_batch_summary_from_row(refreshed, dept_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
        audit_recorded=True,
    )


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


_SECTION_SELECT_SQL = """
    SELECT
        s.id,
        s.department_id,
        s.batch_id,
        b.name AS batch_name,
        b.is_active AS batch_is_active,
        s.name,
        s.is_active,
        s.created_at,
        s.updated_at,
        (SELECT COUNT(*) FROM student_profiles sp WHERE sp.section_id = s.id AND sp.department_id = s.department_id) AS students_count,
        (SELECT COUNT(*) FROM student_profiles sp WHERE sp.section_id = s.id AND sp.department_id = s.department_id AND sp.academic_status = 'ACTIVE') AS active_students_count,
        (SELECT COUNT(*) FROM class_sessions cs JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id WHERE ts.section_id = s.id AND cs.department_id = s.department_id AND cs.status = 'IN_PROGRESS') AS in_progress_sessions_count
    FROM sections s
    JOIN academic_batches b ON b.id = s.batch_id AND b.department_id = s.department_id
"""


def _section_summary_from_row(
    row: Mapping[str, Any], dept_row: Mapping[str, Any]
) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "department_id": row["department_id"],
        "department_code": dept_row["code"],
        "department_name": dept_row["name"],
        "batch_id": row["batch_id"],
        "batch_name": row["batch_name"],
        "batch_is_active": bool(row["batch_is_active"]),
        "name": row["name"],
        "is_active": bool(row["is_active"]),
        "students_count": int(row["students_count"] or 0),
        "active_students_count": int(row["active_students_count"] or 0),
        "in_progress_sessions_count": int(row["in_progress_sessions_count"] or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def _fetch_single_section_row(
    session: AsyncSession, section_id: UUID, *, for_update: bool = False
) -> Optional[Dict[str, Any]]:
    if for_update:
        await session.execute(
            text("SELECT id FROM sections WHERE id = :id FOR UPDATE"),
            {"id": str(section_id)},
        )
    row = (
        await session.execute(
            text(_SECTION_SELECT_SQL + " WHERE s.id = :id LIMIT 1"),
            {"id": str(section_id)},
        )
    ).mappings().first()
    return dict(row) if row is not None else None


async def list_sections(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    department_id: Optional[UUID] = None,
    batch_id: Optional[UUID] = None,
    is_active: Optional[bool] = None,
    search: Optional[str] = None,
) -> AdminSectionListResponse:
    inst_id = _ensure_admin_context(current_user)
    depts = await _list_tenant_departments(session, inst_id, department_id=department_id)
    batch_uuid = validate_uuid_input(batch_id, "batch_id") if batch_id is not None else None

    all_rows: List[AdminSectionSummary] = []
    active_count = 0
    inactive_count = 0

    for dept in depts:
        async with verified_department_rls_scope(session, inst_id, dept["id"]):
            rows = (
                await session.execute(
                    text(_SECTION_SELECT_SQL + " ORDER BY b.start_year DESC, s.name ASC")
                )
            ).mappings().all()
            for r in rows:
                if batch_uuid is not None and UUID(str(r["batch_id"])) != batch_uuid:
                    continue
                if bool(r["is_active"]):
                    active_count += 1
                else:
                    inactive_count += 1
                if is_active is not None and bool(r["is_active"]) != is_active:
                    continue
                if not _match_search(
                    search,
                    str(r["name"]),
                    str(r["batch_name"]),
                    str(dept["code"]),
                    str(dept["name"]),
                ):
                    continue
                all_rows.append(
                    AdminSectionSummary(**_section_summary_from_row(r, dept))
                )

    all_rows.sort(key=lambda s: (s.department_code, s.batch_name, s.name))
    return AdminSectionListResponse(
        sections=all_rows,
        total_count=active_count + inactive_count,
        active_count=active_count,
        inactive_count=inactive_count,
    )


async def create_section(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    payload: AdminSectionCreateRequest,
) -> AdminSectionMutationResponse:
    inst_id = _ensure_admin_context(current_user)
    await _assert_institution_not_demo(session, inst_id)
    dept_id = validate_uuid_input(payload.department_id, "department_id")
    batch_id = validate_uuid_input(payload.batch_id, "batch_id")

    await _acquire_academics_lock(session, f"acad_section_{inst_id}_{dept_id}")

    async with verified_department_rls_scope(session, inst_id, dept_id) as dept_row:
        _assert_department_active(dept_row)

        batch_row = (
            await session.execute(
                text(
                    "SELECT id, name, is_active FROM academic_batches WHERE id = :bid LIMIT 1"
                ),
                {"bid": str(batch_id)},
            )
        ).mappings().first()
        if batch_row is None:
            raise NotFoundError(
                "Referenced academic batch does not exist in this department.",
                code="BATCH_NOT_FOUND",
            )
        if not bool(batch_row["is_active"]):
            raise ConflictError(
                f"Academic batch '{batch_row['name']}' is inactive and cannot accept new sections.",
                code="BATCH_INACTIVE",
            )

        dup = (
            await session.execute(
                text(
                    """
                    SELECT id FROM sections
                    WHERE batch_id = :bid AND LOWER(name) = LOWER(:name)
                    LIMIT 1
                    """
                ),
                {"bid": str(batch_id), "name": payload.name},
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise ConflictError(
                f"Section '{payload.name}' already exists in batch '{batch_row['name']}'.",
                code="SECTION_NAME_EXISTS",
            )

        section_id = uuid.uuid4()
        await _execute_with_conflict_mapping(
            session,
            text(
                """
                INSERT INTO sections (id, department_id, batch_id, name, is_active)
                VALUES (:id, :dept_id, :bid, :name, :is_active)
                """
            ),
            {
                "id": str(section_id),
                "dept_id": str(dept_id),
                "bid": str(batch_id),
                "name": payload.name,
                "is_active": payload.is_active,
            },
            {
                "uq_sections_dept_batch_name": (
                    f"Section '{payload.name}' already exists in batch '{batch_row['name']}'.",
                    "SECTION_NAME_EXISTS",
                )
            },
        )

        created = await _fetch_single_section_row(session, section_id)
        assert created is not None
        block_idx, ledger_hash = await _append_stage5_audit(
            session=session,
            dept_id=dept_id,
            actor_user_id=current_user.id,
            metadata={
                "event": "SECTION_CREATED",
                "section_id": str(section_id),
                "batch_id": str(batch_id),
                "section_name": payload.name,
                "is_active": payload.is_active,
                "actor_role": "ADMIN",
            },
        )

    return AdminSectionMutationResponse(
        **_section_summary_from_row(created, dept_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
        audit_recorded=True,
    )


async def update_section(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    section_id: UUID | str,
    payload: AdminSectionUpdateRequest,
) -> AdminSectionMutationResponse:
    inst_id = _ensure_admin_context(current_user)
    await _assert_institution_not_demo(session, inst_id)
    sec_uuid = validate_uuid_input(section_id, "section_id")

    dept_id = await _resolve_entity_department(
        session,
        inst_id,
        "sections",
        sec_uuid,
        "Section not found in your institution.",
        "SECTION_NOT_FOUND",
    )
    await _acquire_academics_lock(session, f"acad_section_{inst_id}_{dept_id}")

    async with verified_department_rls_scope(session, inst_id, dept_id) as dept_row:
        existing = await _fetch_single_section_row(session, sec_uuid, for_update=True)
        if existing is None:
            raise NotFoundError(
                "Section not found in your institution.",
                code="SECTION_NOT_FOUND",
            )

        next_name = payload.name if payload.name is not None else str(existing["name"])
        next_active = (
            payload.is_active
            if payload.is_active is not None
            else bool(existing["is_active"])
        )

        changed_fields: List[str] = []
        if next_name != str(existing["name"]):
            changed_fields.append("name")
        if next_active != bool(existing["is_active"]):
            changed_fields.append("is_active")

        if not changed_fields:
            return AdminSectionMutationResponse(
                **_section_summary_from_row(existing, dept_row),
                audit_block_index=None,
                audit_ledger_hash=None,
                audit_recorded=False,
            )

        if "name" in changed_fields:
            dup = (
                await session.execute(
                    text(
                        """
                        SELECT id FROM sections
                        WHERE batch_id = :bid AND LOWER(name) = LOWER(:name) AND id != :sid
                        LIMIT 1
                        """
                    ),
                    {"bid": str(existing["batch_id"]), "name": next_name, "sid": str(sec_uuid)},
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise ConflictError(
                    f"Section '{next_name}' already exists in batch '{existing['batch_name']}'.",
                    code="SECTION_NAME_EXISTS",
                )

        if "is_active" in changed_fields and not next_active:
            active_students = int(existing["active_students_count"] or 0)
            if active_students > 0:
                raise AppException(
                    message=(
                        f"Cannot deactivate section '{existing['name']}' while {active_students} active student(s) "
                        "remain enrolled in it."
                    ),
                    code="SECTION_HAS_ACTIVE_STUDENTS",
                    status_code=409,
                    details=[{"active_students_count": active_students}],
                )
            in_progress = int(existing["in_progress_sessions_count"] or 0)
            if in_progress > 0:
                raise AppException(
                    message=(
                        f"Cannot deactivate section '{existing['name']}' while {in_progress} class session(s) "
                        "are currently IN_PROGRESS."
                    ),
                    code="SECTION_HAS_IN_PROGRESS_SESSION",
                    status_code=409,
                    details=[{"in_progress_sessions_count": in_progress}],
                )
        elif "is_active" in changed_fields and next_active:
            _assert_department_active(dept_row)
            if not bool(existing["batch_is_active"]):
                raise ConflictError(
                    f"Cannot activate section '{existing['name']}' while parent batch '{existing['batch_name']}' is inactive.",
                    code="BATCH_INACTIVE",
                )

        await _execute_with_conflict_mapping(
            session,
            text(
                """
                UPDATE sections
                SET name = :name,
                    is_active = :is_active,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = :sid
                """
            ),
            {"sid": str(sec_uuid), "name": next_name, "is_active": next_active},
            {
                "uq_sections_dept_batch_name": (
                    f"Section '{next_name}' already exists in batch '{existing['batch_name']}'.",
                    "SECTION_NAME_EXISTS",
                )
            },
        )

        refreshed = await _fetch_single_section_row(session, sec_uuid)
        assert refreshed is not None
        event_name = (
            "SECTION_STATUS_CHANGED"
            if changed_fields == ["is_active"]
            else "SECTION_UPDATED"
        )
        block_idx, ledger_hash = await _append_stage5_audit(
            session=session,
            dept_id=dept_id,
            actor_user_id=current_user.id,
            metadata={
                "event": event_name,
                "section_id": str(sec_uuid),
                "batch_id": str(existing["batch_id"]),
                "changed_fields": changed_fields,
                "previous_name": str(existing["name"]),
                "current_name": next_name,
                "previous_is_active": bool(existing["is_active"]),
                "current_is_active": next_active,
                "actor_role": "ADMIN",
            },
        )

    return AdminSectionMutationResponse(
        **_section_summary_from_row(refreshed, dept_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
        audit_recorded=True,
    )


# ---------------------------------------------------------------------------
# Subjects
# ---------------------------------------------------------------------------


_SUBJECT_SELECT_SQL = """
    SELECT
        sub.id,
        sub.department_id,
        sub.code,
        sub.name,
        sub.credits,
        sub.syllabus_version,
        sub.is_active,
        sub.created_at,
        sub.updated_at,
        (
            SELECT COUNT(*)
            FROM timetable_slots ts
            JOIN timetable_versions tv ON tv.id = ts.timetable_version_id
            WHERE ts.subject_id = sub.id
              AND ts.department_id = sub.department_id
              AND tv.approval_status = 'PUBLISHED'
        ) AS published_slots_count
    FROM subjects sub
"""


def _subject_summary_from_row(
    row: Mapping[str, Any], dept_row: Mapping[str, Any]
) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "department_id": row["department_id"],
        "department_code": dept_row["code"],
        "department_name": dept_row["name"],
        "code": row["code"],
        "name": row["name"],
        "credits": int(row["credits"]),
        "syllabus_version": row["syllabus_version"],
        "is_active": bool(row["is_active"]),
        "published_slots_count": int(row["published_slots_count"] or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def _fetch_single_subject_row(
    session: AsyncSession, subject_id: UUID, *, for_update: bool = False
) -> Optional[Dict[str, Any]]:
    if for_update:
        await session.execute(
            text("SELECT id FROM subjects WHERE id = :id FOR UPDATE"),
            {"id": str(subject_id)},
        )
    row = (
        await session.execute(
            text(_SUBJECT_SELECT_SQL + " WHERE sub.id = :id LIMIT 1"),
            {"id": str(subject_id)},
        )
    ).mappings().first()
    return dict(row) if row is not None else None


async def list_subjects(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    department_id: Optional[UUID] = None,
    is_active: Optional[bool] = None,
    search: Optional[str] = None,
) -> AdminSubjectListResponse:
    inst_id = _ensure_admin_context(current_user)
    depts = await _list_tenant_departments(session, inst_id, department_id=department_id)

    all_rows: List[AdminSubjectSummary] = []
    active_count = 0
    inactive_count = 0

    for dept in depts:
        async with verified_department_rls_scope(session, inst_id, dept["id"]):
            rows = (
                await session.execute(
                    text(_SUBJECT_SELECT_SQL + " ORDER BY sub.code ASC")
                )
            ).mappings().all()
            for r in rows:
                if bool(r["is_active"]):
                    active_count += 1
                else:
                    inactive_count += 1
                if is_active is not None and bool(r["is_active"]) != is_active:
                    continue
                if not _match_search(
                    search,
                    str(r["code"]),
                    str(r["name"]),
                    str(r["syllabus_version"]),
                    str(dept["code"]),
                    str(dept["name"]),
                ):
                    continue
                all_rows.append(
                    AdminSubjectSummary(**_subject_summary_from_row(r, dept))
                )

    all_rows.sort(key=lambda s: (s.department_code, s.code))
    return AdminSubjectListResponse(
        subjects=all_rows,
        total_count=active_count + inactive_count,
        active_count=active_count,
        inactive_count=inactive_count,
    )


async def create_subject(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    payload: AdminSubjectCreateRequest,
) -> AdminSubjectMutationResponse:
    inst_id = _ensure_admin_context(current_user)
    await _assert_institution_not_demo(session, inst_id)
    dept_id = validate_uuid_input(payload.department_id, "department_id")

    await _acquire_academics_lock(session, f"acad_subject_{inst_id}_{dept_id}")

    async with verified_department_rls_scope(session, inst_id, dept_id) as dept_row:
        _assert_department_active(dept_row)

        dup = (
            await session.execute(
                text(
                    "SELECT id FROM subjects WHERE UPPER(code) = UPPER(:code) LIMIT 1"
                ),
                {"code": payload.code},
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise ConflictError(
                f"Subject code '{payload.code}' already exists in department '{dept_row['code']}'.",
                code="SUBJECT_CODE_EXISTS",
            )

        subject_id = uuid.uuid4()
        await _execute_with_conflict_mapping(
            session,
            text(
                """
                INSERT INTO subjects (
                    id, department_id, code, name, credits, syllabus_version, is_active
                ) VALUES (
                    :id, :dept_id, :code, :name, :credits, :syllabus_version, :is_active
                )
                """
            ),
            {
                "id": str(subject_id),
                "dept_id": str(dept_id),
                "code": payload.code,
                "name": payload.name,
                "credits": payload.credits,
                "syllabus_version": payload.syllabus_version,
                "is_active": payload.is_active,
            },
            {
                "uq_subjects_dept_code": (
                    f"Subject code '{payload.code}' already exists in department '{dept_row['code']}'.",
                    "SUBJECT_CODE_EXISTS",
                )
            },
        )

        created = await _fetch_single_subject_row(session, subject_id)
        assert created is not None
        block_idx, ledger_hash = await _append_stage5_audit(
            session=session,
            dept_id=dept_id,
            actor_user_id=current_user.id,
            metadata={
                "event": "SUBJECT_CREATED",
                "subject_id": str(subject_id),
                "subject_code": payload.code,
                "subject_name": payload.name,
                "credits": payload.credits,
                "is_active": payload.is_active,
                "actor_role": "ADMIN",
            },
        )

    return AdminSubjectMutationResponse(
        **_subject_summary_from_row(created, dept_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
        audit_recorded=True,
    )


async def update_subject(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    subject_id: UUID | str,
    payload: AdminSubjectUpdateRequest,
) -> AdminSubjectMutationResponse:
    inst_id = _ensure_admin_context(current_user)
    await _assert_institution_not_demo(session, inst_id)
    subj_uuid = validate_uuid_input(subject_id, "subject_id")

    dept_id = await _resolve_entity_department(
        session,
        inst_id,
        "subjects",
        subj_uuid,
        "Subject not found in your institution.",
        "SUBJECT_NOT_FOUND",
    )
    await _acquire_academics_lock(session, f"acad_subject_{inst_id}_{dept_id}")

    async with verified_department_rls_scope(session, inst_id, dept_id) as dept_row:
        existing = await _fetch_single_subject_row(session, subj_uuid, for_update=True)
        if existing is None:
            raise NotFoundError(
                "Subject not found in your institution.",
                code="SUBJECT_NOT_FOUND",
            )

        next_code = payload.code if payload.code is not None else str(existing["code"])
        next_name = payload.name if payload.name is not None else str(existing["name"])
        next_credits = (
            payload.credits if payload.credits is not None else int(existing["credits"])
        )
        next_syllabus = (
            payload.syllabus_version
            if payload.syllabus_version is not None
            else str(existing["syllabus_version"])
        )
        next_active = (
            payload.is_active
            if payload.is_active is not None
            else bool(existing["is_active"])
        )

        changed_fields: List[str] = []
        if next_code != str(existing["code"]):
            changed_fields.append("code")
        if next_name != str(existing["name"]):
            changed_fields.append("name")
        if next_credits != int(existing["credits"]):
            changed_fields.append("credits")
        if next_syllabus != str(existing["syllabus_version"]):
            changed_fields.append("syllabus_version")
        if next_active != bool(existing["is_active"]):
            changed_fields.append("is_active")

        if not changed_fields:
            return AdminSubjectMutationResponse(
                **_subject_summary_from_row(existing, dept_row),
                audit_block_index=None,
                audit_ledger_hash=None,
                audit_recorded=False,
            )

        if "code" in changed_fields:
            dup = (
                await session.execute(
                    text(
                        "SELECT id FROM subjects WHERE UPPER(code) = UPPER(:code) AND id != :sid LIMIT 1"
                    ),
                    {"code": next_code, "sid": str(subj_uuid)},
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise ConflictError(
                    f"Subject code '{next_code}' already exists in department '{dept_row['code']}'.",
                    code="SUBJECT_CODE_EXISTS",
                )

        if "is_active" in changed_fields and not next_active:
            in_progress = (
                await session.execute(
                    text(
                        """
                        SELECT COUNT(*)
                        FROM class_sessions cs
                        JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
                        WHERE ts.subject_id = :sid
                          AND cs.status = 'IN_PROGRESS'
                        """
                    ),
                    {"sid": str(subj_uuid)},
                )
            ).scalar_one()
            if int(in_progress or 0) > 0:
                raise AppException(
                    message=(
                        f"Cannot deactivate subject '{existing['code']}' while {int(in_progress)} "
                        "class session(s) are IN_PROGRESS."
                    ),
                    code="SUBJECT_HAS_IN_PROGRESS_SESSION",
                    status_code=409,
                    details=[{"in_progress_sessions_count": int(in_progress)}],
                )
        elif "is_active" in changed_fields and next_active:
            _assert_department_active(dept_row)

        await _execute_with_conflict_mapping(
            session,
            text(
                """
                UPDATE subjects
                SET code = :code,
                    name = :name,
                    credits = :credits,
                    syllabus_version = :syllabus_version,
                    is_active = :is_active,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = :sid
                """
            ),
            {
                "sid": str(subj_uuid),
                "code": next_code,
                "name": next_name,
                "credits": next_credits,
                "syllabus_version": next_syllabus,
                "is_active": next_active,
            },
            {
                "uq_subjects_dept_code": (
                    f"Subject code '{next_code}' already exists in department '{dept_row['code']}'.",
                    "SUBJECT_CODE_EXISTS",
                )
            },
        )

        refreshed = await _fetch_single_subject_row(session, subj_uuid)
        assert refreshed is not None
        event_name = (
            "SUBJECT_STATUS_CHANGED"
            if changed_fields == ["is_active"]
            else "SUBJECT_UPDATED"
        )
        block_idx, ledger_hash = await _append_stage5_audit(
            session=session,
            dept_id=dept_id,
            actor_user_id=current_user.id,
            metadata={
                "event": event_name,
                "subject_id": str(subj_uuid),
                "changed_fields": changed_fields,
                "previous_code": str(existing["code"]),
                "current_code": next_code,
                "previous_is_active": bool(existing["is_active"]),
                "current_is_active": next_active,
                "actor_role": "ADMIN",
            },
        )

    return AdminSubjectMutationResponse(
        **_subject_summary_from_row(refreshed, dept_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
        audit_recorded=True,
    )


# ---------------------------------------------------------------------------
# Unprovisioned User Discovery
# ---------------------------------------------------------------------------


async def list_unprovisioned_users(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    department_id: Optional[UUID] = None,
    role: UnprovisionedRoleFilterLiteral = "ALL",
) -> AdminUnprovisionedUsersResponse:
    """List active tenant/department users who still require a Student or Faculty profile."""
    inst_id = _ensure_admin_context(current_user)
    depts = await _list_tenant_departments(session, inst_id, department_id=department_id)

    items: List[AdminUnprovisionedUserItem] = []

    for dept in depts:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT u.id, u.email, u.full_name, u.department_id, u.is_active,
                           array_agg(DISTINCT ur.role) AS roles
                    FROM users u
                    JOIN user_roles ur ON ur.user_id = u.id
                    WHERE u.institution_id = :inst_id
                      AND u.department_id = :dept_id
                      AND u.is_active IS TRUE
                      AND u.is_demo_fixture IS FALSE
                    GROUP BY u.id
                    ORDER BY u.full_name ASC
                    """
                ),
                {"inst_id": str(inst_id), "dept_id": str(dept["id"])},
            )
        ).mappings().all()
        if not rows:
            continue

        async with verified_department_rls_scope(session, inst_id, dept["id"]):
            stu_uids = {
                str(r[0])
                for r in (
                    await session.execute(text("SELECT user_id FROM student_profiles"))
                ).fetchall()
            }
            fac_uids = {
                str(r[0])
                for r in (
                    await session.execute(text("SELECT user_id FROM faculty_profiles"))
                ).fetchall()
            }

        for u in rows:
            uid_str = str(u["id"])
            roles_list = sorted(str(x) for x in (u["roles"] or []))
            needs_stu = "STUDENT" in roles_list and uid_str not in stu_uids
            needs_fac = (
                "FACULTY" in roles_list or "HOD" in roles_list
            ) and uid_str not in fac_uids

            if role == "STUDENT" and not needs_stu:
                continue
            if role == "FACULTY" and not needs_fac:
                continue
            if role == "ALL" and not (needs_stu or needs_fac):
                continue

            items.append(
                AdminUnprovisionedUserItem(
                    user_id=u["id"],
                    email=str(u["email"]),
                    full_name=str(u["full_name"]),
                    department_id=u["department_id"],
                    department_code=str(dept["code"]),
                    department_name=str(dept["name"]),
                    roles=roles_list,
                    is_active=bool(u["is_active"]),
                )
            )

    return AdminUnprovisionedUsersResponse(users=items, total_count=len(items))


# ---------------------------------------------------------------------------
# Faculty Academic Profile Provisioning
# ---------------------------------------------------------------------------


_FACULTY_SELECT_SQL = """
    SELECT
        fp.id,
        fp.user_id,
        u.email,
        u.full_name,
        u.is_active AS user_is_active,
        u.is_demo_fixture,
        fp.department_id,
        fp.employee_code,
        fp.designation,
        fp.max_weekly_hours,
        fp.is_active,
        fp.created_at,
        fp.updated_at,
        (
            SELECT COUNT(*)
            FROM timetable_slots ts
            JOIN timetable_versions tv ON tv.id = ts.timetable_version_id
            WHERE ts.faculty_id = fp.id
              AND ts.department_id = fp.department_id
              AND tv.approval_status = 'PUBLISHED'
        ) AS published_slots_count,
        (
            SELECT COUNT(*)
            FROM class_sessions cs
            WHERE cs.actual_faculty_id = fp.id
              AND cs.department_id = fp.department_id
              AND cs.status = 'IN_PROGRESS'
        ) AS in_progress_sessions_count
    FROM faculty_profiles fp
    JOIN users u ON u.id = fp.user_id
"""


def _faculty_summary_from_row(
    row: Mapping[str, Any], dept_row: Mapping[str, Any]
) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "email": row["email"],
        "full_name": row["full_name"],
        "user_is_active": bool(row["user_is_active"]),
        "is_demo_fixture": bool(row["is_demo_fixture"]),
        "department_id": row["department_id"],
        "department_code": dept_row["code"],
        "department_name": dept_row["name"],
        "employee_code": row["employee_code"],
        "designation": row["designation"],
        "max_weekly_hours": int(row["max_weekly_hours"]),
        "is_active": bool(row["is_active"]),
        "published_slots_count": int(row["published_slots_count"] or 0),
        "in_progress_sessions_count": int(row["in_progress_sessions_count"] or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def _fetch_single_faculty_row(
    session: AsyncSession, profile_id: UUID, *, for_update: bool = False
) -> Optional[Dict[str, Any]]:
    if for_update:
        await session.execute(
            text("SELECT id FROM faculty_profiles WHERE id = :id FOR UPDATE"),
            {"id": str(profile_id)},
        )
    row = (
        await session.execute(
            text(_FACULTY_SELECT_SQL + " WHERE fp.id = :id LIMIT 1"),
            {"id": str(profile_id)},
        )
    ).mappings().first()
    return dict(row) if row is not None else None


async def list_faculty_profiles(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    department_id: Optional[UUID] = None,
    is_active: Optional[bool] = None,
    search: Optional[str] = None,
) -> AdminFacultyProfileListResponse:
    inst_id = _ensure_admin_context(current_user)
    depts = await _list_tenant_departments(session, inst_id, department_id=department_id)

    all_rows: List[AdminFacultyProfileSummary] = []
    active_count = 0
    inactive_count = 0

    for dept in depts:
        async with verified_department_rls_scope(session, inst_id, dept["id"]):
            rows = (
                await session.execute(
                    text(_FACULTY_SELECT_SQL + " ORDER BY u.full_name ASC")
                )
            ).mappings().all()
            for r in rows:
                if bool(r["is_active"]):
                    active_count += 1
                else:
                    inactive_count += 1
                if is_active is not None and bool(r["is_active"]) != is_active:
                    continue
                if not _match_search(
                    search,
                    str(r["full_name"]),
                    str(r["email"]),
                    str(r["employee_code"]),
                    str(r["designation"]),
                    str(dept["code"]),
                ):
                    continue
                all_rows.append(
                    AdminFacultyProfileSummary(**_faculty_summary_from_row(r, dept))
                )

    all_rows.sort(key=lambda f: (f.department_code, f.full_name))
    return AdminFacultyProfileListResponse(
        faculty_profiles=all_rows,
        total_count=active_count + inactive_count,
        active_count=active_count,
        inactive_count=inactive_count,
    )


async def create_faculty_profile(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    payload: AdminFacultyProfileCreateRequest,
) -> AdminFacultyProfileMutationResponse:
    inst_id = _ensure_admin_context(current_user)
    await _assert_institution_not_demo(session, inst_id)
    dept_id = validate_uuid_input(payload.department_id, "department_id")
    target_uid = validate_uuid_input(payload.user_id, "user_id")

    await _acquire_academics_lock(
        session,
        f"acad_faculty_{inst_id}_{dept_id}",
        f"acad_user_{target_uid}",
    )

    user_row, user_roles = await _fetch_target_user_and_roles(session, inst_id, target_uid)
    _assert_user_not_demo_fixture(user_row)
    if not bool(user_row["is_active"]):
        raise ConflictError(
            "Cannot provision an academic profile for an inactive user account.",
            code="USER_INACTIVE",
        )
    if user_row["department_id"] != dept_id:
        raise ConflictError(
            "Target user belongs to a different department than the requested faculty profile.",
            code="USER_DEPARTMENT_MISMATCH",
        )
    if "ADMIN" in user_roles or "STUDENT" in user_roles or not (
        "FACULTY" in user_roles or "HOD" in user_roles
    ):
        raise ConflictError(
            "Faculty profile requires a user assigned the FACULTY or HOD role.",
            code="INCOMPATIBLE_USER_ROLE",
        )

    async with verified_department_rls_scope(session, inst_id, dept_id) as dept_row:
        _assert_department_active(dept_row)

        existing_by_user = (
            await session.execute(
                text("SELECT id FROM faculty_profiles WHERE user_id = :uid LIMIT 1"),
                {"uid": str(target_uid)},
            )
        ).scalar_one_or_none()
        if existing_by_user is not None:
            raise ConflictError(
                "A faculty profile already exists for this user account.",
                code="FACULTY_PROFILE_EXISTS",
            )

        dup_code = (
            await session.execute(
                text(
                    """
                    SELECT id FROM faculty_profiles
                    WHERE UPPER(employee_code) = UPPER(:code)
                    LIMIT 1
                    """
                ),
                {"code": payload.employee_code},
            )
        ).scalar_one_or_none()
        if dup_code is not None:
            raise ConflictError(
                f"Employee code '{payload.employee_code}' is already assigned in department '{dept_row['code']}'.",
                code="EMPLOYEE_CODE_EXISTS",
            )

        profile_id = uuid.uuid4()
        await _execute_with_conflict_mapping(
            session,
            text(
                """
                INSERT INTO faculty_profiles (
                    id, user_id, department_id, employee_code, designation,
                    max_weekly_hours, is_active
                ) VALUES (
                    :id, :uid, :dept_id, :code, :designation, :hours, :is_active
                )
                """
            ),
            {
                "id": str(profile_id),
                "uid": str(target_uid),
                "dept_id": str(dept_id),
                "code": payload.employee_code,
                "designation": payload.designation,
                "hours": payload.max_weekly_hours,
                "is_active": payload.is_active,
            },
            {
                "faculty_profiles_user_id_key": (
                    "A faculty profile already exists for this user account.",
                    "FACULTY_PROFILE_EXISTS",
                ),
                "uq_faculty_dept_employee": (
                    f"Employee code '{payload.employee_code}' is already assigned in department '{dept_row['code']}'.",
                    "EMPLOYEE_CODE_EXISTS",
                ),
            },
        )

        created = await _fetch_single_faculty_row(session, profile_id)
        assert created is not None
        block_idx, ledger_hash = await _append_stage5_audit(
            session=session,
            dept_id=dept_id,
            actor_user_id=current_user.id,
            metadata={
                "event": "FACULTY_PROFILE_CREATED",
                "faculty_profile_id": str(profile_id),
                "target_user_id": str(target_uid),
                "employee_code": payload.employee_code,
                "designation": payload.designation,
                "max_weekly_hours": payload.max_weekly_hours,
                "is_active": payload.is_active,
                "actor_role": "ADMIN",
            },
        )

    return AdminFacultyProfileMutationResponse(
        **_faculty_summary_from_row(created, dept_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
        audit_recorded=True,
    )


async def update_faculty_profile(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    profile_id: UUID | str,
    payload: AdminFacultyProfileUpdateRequest,
) -> AdminFacultyProfileMutationResponse:
    inst_id = _ensure_admin_context(current_user)
    await _assert_institution_not_demo(session, inst_id)
    prof_uuid = validate_uuid_input(profile_id, "profile_id")

    dept_id = await _resolve_entity_department(
        session,
        inst_id,
        "faculty_profiles",
        prof_uuid,
        "Faculty profile not found in your institution.",
        "FACULTY_PROFILE_NOT_FOUND",
    )
    await _acquire_academics_lock(session, f"acad_faculty_{inst_id}_{dept_id}")

    async with verified_department_rls_scope(session, inst_id, dept_id) as dept_row:
        existing = await _fetch_single_faculty_row(session, prof_uuid, for_update=True)
        if existing is None:
            raise NotFoundError(
                "Faculty profile not found in your institution.",
                code="FACULTY_PROFILE_NOT_FOUND",
            )
        _assert_user_not_demo_fixture(existing)

        next_code = (
            payload.employee_code
            if payload.employee_code is not None
            else str(existing["employee_code"])
        )
        next_designation = (
            payload.designation
            if payload.designation is not None
            else str(existing["designation"])
        )
        next_hours = (
            payload.max_weekly_hours
            if payload.max_weekly_hours is not None
            else int(existing["max_weekly_hours"])
        )
        next_active = (
            payload.is_active
            if payload.is_active is not None
            else bool(existing["is_active"])
        )

        changed_fields: List[str] = []
        if next_code != str(existing["employee_code"]):
            changed_fields.append("employee_code")
        if next_designation != str(existing["designation"]):
            changed_fields.append("designation")
        if next_hours != int(existing["max_weekly_hours"]):
            changed_fields.append("max_weekly_hours")
        if next_active != bool(existing["is_active"]):
            changed_fields.append("is_active")

        if not changed_fields:
            return AdminFacultyProfileMutationResponse(
                **_faculty_summary_from_row(existing, dept_row),
                audit_block_index=None,
                audit_ledger_hash=None,
                audit_recorded=False,
            )

        if "employee_code" in changed_fields:
            dup_code = (
                await session.execute(
                    text(
                        """
                        SELECT id FROM faculty_profiles
                        WHERE UPPER(employee_code) = UPPER(:code) AND id != :pid
                        LIMIT 1
                        """
                    ),
                    {"code": next_code, "pid": str(prof_uuid)},
                )
            ).scalar_one_or_none()
            if dup_code is not None:
                raise ConflictError(
                    f"Employee code '{next_code}' is already assigned in department '{dept_row['code']}'.",
                    code="EMPLOYEE_CODE_EXISTS",
                )

        if "is_active" in changed_fields and not next_active:
            in_progress = int(existing["in_progress_sessions_count"] or 0)
            if in_progress > 0:
                raise AppException(
                    message=(
                        f"Cannot deactivate faculty profile '{existing['full_name']}' while they are assigned "
                        f"to {in_progress} IN_PROGRESS class session(s)."
                    ),
                    code="FACULTY_HAS_IN_PROGRESS_SESSION",
                    status_code=409,
                    details=[{"in_progress_sessions_count": in_progress}],
                )
        elif "is_active" in changed_fields and next_active:
            _assert_department_active(dept_row)
            if not bool(existing["user_is_active"]):
                raise ConflictError(
                    "Cannot activate a faculty profile whose underlying user account is inactive.",
                    code="USER_INACTIVE",
                )

        await _execute_with_conflict_mapping(
            session,
            text(
                """
                UPDATE faculty_profiles
                SET employee_code = :code,
                    designation = :designation,
                    max_weekly_hours = :hours,
                    is_active = :is_active,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = :pid
                """
            ),
            {
                "pid": str(prof_uuid),
                "code": next_code,
                "designation": next_designation,
                "hours": next_hours,
                "is_active": next_active,
            },
            {
                "uq_faculty_dept_employee": (
                    f"Employee code '{next_code}' is already assigned in department '{dept_row['code']}'.",
                    "EMPLOYEE_CODE_EXISTS",
                )
            },
        )

        refreshed = await _fetch_single_faculty_row(session, prof_uuid)
        assert refreshed is not None
        event_name = (
            "FACULTY_PROFILE_STATUS_CHANGED"
            if changed_fields == ["is_active"]
            else "FACULTY_PROFILE_UPDATED"
        )
        block_idx, ledger_hash = await _append_stage5_audit(
            session=session,
            dept_id=dept_id,
            actor_user_id=current_user.id,
            metadata={
                "event": event_name,
                "faculty_profile_id": str(prof_uuid),
                "target_user_id": str(existing["user_id"]),
                "changed_fields": changed_fields,
                "previous_employee_code": str(existing["employee_code"]),
                "current_employee_code": next_code,
                "previous_is_active": bool(existing["is_active"]),
                "current_is_active": next_active,
                "actor_role": "ADMIN",
            },
        )

    return AdminFacultyProfileMutationResponse(
        **_faculty_summary_from_row(refreshed, dept_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
        audit_recorded=True,
    )


# ---------------------------------------------------------------------------
# Student Academic Profile Provisioning & Safeguarded Lifecycle
# ---------------------------------------------------------------------------


_STUDENT_SELECT_SQL = """
    SELECT
        sp.id,
        sp.user_id,
        u.email,
        u.full_name,
        u.is_active AS user_is_active,
        u.is_demo_fixture,
        sp.department_id,
        s.batch_id,
        b.name AS batch_name,
        sp.section_id,
        s.name AS section_name,
        s.is_active AS section_is_active,
        sp.roll_number,
        sp.enrollment_number,
        sp.academic_status,
        sp.created_at,
        sp.updated_at,
        (SELECT COUNT(*) FROM attendance_records ar WHERE ar.student_id = sp.id) AS attendance_records_count,
        (SELECT COUNT(*) FROM attendance_disputes ad WHERE ad.student_id = sp.id AND ad.department_id = sp.department_id) AS disputes_count
    FROM student_profiles sp
    JOIN users u ON u.id = sp.user_id
    JOIN sections s ON s.id = sp.section_id AND s.department_id = sp.department_id
    JOIN academic_batches b ON b.id = s.batch_id AND b.department_id = sp.department_id
"""


def _student_summary_from_row(
    row: Mapping[str, Any], dept_row: Mapping[str, Any]
) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "email": row["email"],
        "full_name": row["full_name"],
        "user_is_active": bool(row["user_is_active"]),
        "is_demo_fixture": bool(row["is_demo_fixture"]),
        "department_id": row["department_id"],
        "department_code": dept_row["code"],
        "department_name": dept_row["name"],
        "batch_id": row["batch_id"],
        "batch_name": row["batch_name"],
        "section_id": row["section_id"],
        "section_name": row["section_name"],
        "section_is_active": bool(row["section_is_active"]),
        "roll_number": row["roll_number"],
        "enrollment_number": row["enrollment_number"],
        "academic_status": str(row["academic_status"]),
        "attendance_records_count": int(row["attendance_records_count"] or 0),
        "disputes_count": int(row["disputes_count"] or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def _fetch_single_student_row(
    session: AsyncSession, profile_id: UUID, *, for_update: bool = False
) -> Optional[Dict[str, Any]]:
    if for_update:
        await session.execute(
            text("SELECT id FROM student_profiles WHERE id = :id FOR UPDATE"),
            {"id": str(profile_id)},
        )
    row = (
        await session.execute(
            text(_STUDENT_SELECT_SQL + " WHERE sp.id = :id LIMIT 1"),
            {"id": str(profile_id)},
        )
    ).mappings().first()
    return dict(row) if row is not None else None


async def _count_in_progress_sessions_for_sections(
    session: AsyncSession, section_ids: Sequence[UUID]
) -> int:
    if not section_ids:
        return 0
    sec_strs = [str(s) for s in set(section_ids)]
    cnt = (
        await session.execute(
            text(
                """
                SELECT COUNT(*)
                FROM class_sessions cs
                JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
                WHERE ts.section_id = ANY(CAST(:sec_ids AS uuid[]))
                  AND cs.status = 'IN_PROGRESS'
                """
            ),
            {"sec_ids": sec_strs},
        )
    ).scalar_one()
    return int(cnt or 0)


async def _count_section_activity_events(
    session: AsyncSession, section_ids: Sequence[UUID]
) -> int:
    if not section_ids:
        return 0
    sec_strs = [str(s) for s in set(section_ids)]
    cnt = (
        await session.execute(
            text(
                """
                SELECT COUNT(*)
                FROM activity_events ae
                JOIN class_sessions cs ON cs.id = ae.class_session_id
                JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
                WHERE ts.section_id = ANY(CAST(:sec_ids AS uuid[]))
                """
            ),
            {"sec_ids": sec_strs},
        )
    ).scalar_one()
    return int(cnt or 0)


async def _simulate_seat_index_shift(
    session: AsyncSession, section_id: UUID, profile_id: UUID, next_roll_number: str
) -> Tuple[int, int]:
    rows = (
        await session.execute(
            text(
                """
                SELECT id, roll_number
                FROM student_profiles
                WHERE section_id = :sec_id
                ORDER BY roll_number ASC
                """
            ),
            {"sec_id": str(section_id)},
        )
    ).mappings().all()

    before = [(str(r["id"]), str(r["roll_number"])) for r in rows]
    old_idx = next((idx for idx, (sid, _) in enumerate(before) if sid == str(profile_id)), 0)

    after = sorted(
        [(sid, next_roll_number if sid == str(profile_id) else roll) for sid, roll in before],
        key=lambda item: item[1],
    )
    new_idx = next((idx for idx, (sid, _) in enumerate(after) if sid == str(profile_id)), 0)
    return old_idx, new_idx


async def list_student_profiles(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    department_id: Optional[UUID] = None,
    section_id: Optional[UUID] = None,
    academic_status: Optional[str] = None,
    search: Optional[str] = None,
) -> AdminStudentProfileListResponse:
    inst_id = _ensure_admin_context(current_user)
    depts = await _list_tenant_departments(session, inst_id, department_id=department_id)
    sec_uuid = validate_uuid_input(section_id, "section_id") if section_id is not None else None
    status_filter = academic_status.strip().upper() if academic_status else None

    all_rows: List[AdminStudentProfileSummary] = []
    active_count = 0
    suspended_count = 0
    alumni_count = 0

    for dept in depts:
        async with verified_department_rls_scope(session, inst_id, dept["id"]):
            rows = (
                await session.execute(
                    text(_STUDENT_SELECT_SQL + " ORDER BY s.name ASC, sp.roll_number ASC")
                )
            ).mappings().all()
            for r in rows:
                if sec_uuid is not None and UUID(str(r["section_id"])) != sec_uuid:
                    continue
                st = str(r["academic_status"]).upper()
                if st == "ACTIVE":
                    active_count += 1
                elif st == "SUSPENDED":
                    suspended_count += 1
                elif st == "ALUMNI":
                    alumni_count += 1
                if status_filter is not None and st != status_filter:
                    continue
                if not _match_search(
                    search,
                    str(r["full_name"]),
                    str(r["email"]),
                    str(r["roll_number"]),
                    str(r["enrollment_number"]),
                    str(r["section_name"]),
                    str(dept["code"]),
                ):
                    continue
                all_rows.append(
                    AdminStudentProfileSummary(**_student_summary_from_row(r, dept))
                )

    all_rows.sort(key=lambda s: (s.department_code, s.section_name, s.roll_number))
    return AdminStudentProfileListResponse(
        student_profiles=all_rows,
        total_count=active_count + suspended_count + alumni_count,
        active_count=active_count,
        suspended_count=suspended_count,
        alumni_count=alumni_count,
    )


async def create_student_profile(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    payload: AdminStudentProfileCreateRequest,
) -> AdminStudentProfileMutationResponse:
    inst_id = _ensure_admin_context(current_user)
    await _assert_institution_not_demo(session, inst_id)
    dept_id = validate_uuid_input(payload.department_id, "department_id")
    target_uid = validate_uuid_input(payload.user_id, "user_id")
    sec_id = validate_uuid_input(payload.section_id, "section_id")

    await _acquire_academics_lock(
        session,
        f"acad_enroll_{payload.enrollment_number}",
        f"acad_student_{inst_id}_{dept_id}",
        f"acad_user_{target_uid}",
    )

    user_row, user_roles = await _fetch_target_user_and_roles(session, inst_id, target_uid)
    _assert_user_not_demo_fixture(user_row)
    if not bool(user_row["is_active"]):
        raise ConflictError(
            "Cannot provision a student profile for an inactive user account.",
            code="USER_INACTIVE",
        )
    if user_row["department_id"] != dept_id:
        raise ConflictError(
            "Target user belongs to a different department than the requested student profile.",
            code="USER_DEPARTMENT_MISMATCH",
        )
    if user_roles != ["STUDENT"]:
        raise ConflictError(
            "Student profile requires a user assigned exclusively to the STUDENT role.",
            code="INCOMPATIBLE_USER_ROLE",
        )

    async with verified_department_rls_scope(session, inst_id, dept_id) as dept_row:
        _assert_department_active(dept_row)

        sec_row = (
            await session.execute(
                text(
                    """
                    SELECT s.id, s.name, s.is_active, b.name AS batch_name, b.is_active AS batch_is_active
                    FROM sections s
                    JOIN academic_batches b ON b.id = s.batch_id AND b.department_id = s.department_id
                    WHERE s.id = :sec_id
                    LIMIT 1
                    """
                ),
                {"sec_id": str(sec_id)},
            )
        ).mappings().first()
        if sec_row is None:
            raise NotFoundError(
                "Referenced section does not exist in this department.",
                code="SECTION_NOT_FOUND",
            )
        if not bool(sec_row["batch_is_active"]):
            raise ConflictError(
                f"Batch '{sec_row['batch_name']}' is inactive and cannot accept new student enrollments.",
                code="BATCH_INACTIVE",
            )
        if not bool(sec_row["is_active"]):
            raise ConflictError(
                f"Section '{sec_row['name']}' is inactive and cannot accept new student enrollments.",
                code="SECTION_INACTIVE",
            )

        existing_by_user = (
            await session.execute(
                text("SELECT id FROM student_profiles WHERE user_id = :uid LIMIT 1"),
                {"uid": str(target_uid)},
            )
        ).scalar_one_or_none()
        if existing_by_user is not None:
            raise ConflictError(
                "A student profile already exists for this user account.",
                code="STUDENT_PROFILE_EXISTS",
            )

        dup_roll = (
            await session.execute(
                text(
                    """
                    SELECT id FROM student_profiles
                    WHERE section_id = :sec_id AND UPPER(roll_number) = UPPER(:roll)
                    LIMIT 1
                    """
                ),
                {"sec_id": str(sec_id), "roll": payload.roll_number},
            )
        ).scalar_one_or_none()
        if dup_roll is not None:
            raise ConflictError(
                f"Roll number '{payload.roll_number}' is already assigned in section '{sec_row['name']}'.",
                code="ROLL_NUMBER_EXISTS",
            )

        dup_enroll = (
            await session.execute(
                text(
                    """
                    SELECT id FROM student_profiles
                    WHERE UPPER(enrollment_number) = UPPER(:enroll)
                    LIMIT 1
                    """
                ),
                {"enroll": payload.enrollment_number},
            )
        ).scalar_one_or_none()
        if dup_enroll is not None:
            raise ConflictError(
                "An academic profile with this enrollment number already exists.",
                code="ENROLLMENT_NUMBER_EXISTS",
            )

        profile_id = uuid.uuid4()
        await _execute_with_conflict_mapping(
            session,
            text(
                """
                INSERT INTO student_profiles (
                    id, user_id, department_id, section_id,
                    roll_number, enrollment_number, academic_status
                ) VALUES (
                    :id, :uid, :dept_id, :sec_id, :roll, :enroll, :status
                )
                """
            ),
            {
                "id": str(profile_id),
                "uid": str(target_uid),
                "dept_id": str(dept_id),
                "sec_id": str(sec_id),
                "roll": payload.roll_number,
                "enroll": payload.enrollment_number,
                "status": payload.academic_status,
            },
            {
                "student_profiles_user_id_key": (
                    "A student profile already exists for this user account.",
                    "STUDENT_PROFILE_EXISTS",
                ),
                "student_profiles_enrollment_number_key": (
                    "An academic profile with this enrollment number already exists.",
                    "ENROLLMENT_NUMBER_EXISTS",
                ),
            },
        )

        created = await _fetch_single_student_row(session, profile_id)
        assert created is not None
        block_idx, ledger_hash = await _append_stage5_audit(
            session=session,
            dept_id=dept_id,
            actor_user_id=current_user.id,
            metadata={
                "event": "STUDENT_PROFILE_CREATED",
                "student_profile_id": str(profile_id),
                "target_user_id": str(target_uid),
                "section_id": str(sec_id),
                "roll_number": payload.roll_number,
                "enrollment_number": payload.enrollment_number,
                "academic_status": payload.academic_status,
                "actor_role": "ADMIN",
            },
        )

    return AdminStudentProfileMutationResponse(
        **_student_summary_from_row(created, dept_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
        audit_recorded=True,
    )


async def update_student_profile(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    profile_id: UUID | str,
    payload: AdminStudentProfileUpdateRequest,
) -> AdminStudentProfileMutationResponse:
    inst_id = _ensure_admin_context(current_user)
    await _assert_institution_not_demo(session, inst_id)
    prof_uuid = validate_uuid_input(profile_id, "profile_id")

    dept_id = await _resolve_entity_department(
        session,
        inst_id,
        "student_profiles",
        prof_uuid,
        "Student profile not found in your institution.",
        "STUDENT_PROFILE_NOT_FOUND",
    )

    lock_keys = [f"acad_student_{inst_id}_{dept_id}"]
    if payload.enrollment_number is not None:
        lock_keys.append(f"acad_enroll_{payload.enrollment_number}")
    await _acquire_academics_lock(session, *lock_keys)

    async with verified_department_rls_scope(session, inst_id, dept_id) as dept_row:
        existing = await _fetch_single_student_row(session, prof_uuid, for_update=True)
        if existing is None:
            raise NotFoundError(
                "Student profile not found in your institution.",
                code="STUDENT_PROFILE_NOT_FOUND",
            )
        _assert_user_not_demo_fixture(existing)

        old_section_id = UUID(str(existing["section_id"]))
        next_section_id = (
            validate_uuid_input(payload.section_id, "section_id")
            if payload.section_id is not None
            else old_section_id
        )
        next_roll = (
            payload.roll_number
            if payload.roll_number is not None
            else str(existing["roll_number"])
        )
        next_enroll = (
            payload.enrollment_number
            if payload.enrollment_number is not None
            else str(existing["enrollment_number"])
        )
        next_status = (
            payload.academic_status
            if payload.academic_status is not None
            else str(existing["academic_status"])
        )

        changed_fields: List[str] = []
        if next_section_id != old_section_id:
            changed_fields.append("section_id")
        if next_roll != str(existing["roll_number"]):
            changed_fields.append("roll_number")
        if next_enroll != str(existing["enrollment_number"]):
            changed_fields.append("enrollment_number")
        if next_status != str(existing["academic_status"]):
            changed_fields.append("academic_status")

        if not changed_fields:
            return AdminStudentProfileMutationResponse(
                **_student_summary_from_row(existing, dept_row),
                audit_block_index=None,
                audit_ledger_hash=None,
                audit_recorded=False,
            )

        impact_warnings: List[str] = []

        # Validate section target if transferred
        if "section_id" in changed_fields:
            target_sec = (
                await session.execute(
                    text(
                        """
                        SELECT s.id, s.name, s.is_active, b.name AS batch_name, b.is_active AS batch_is_active
                        FROM sections s
                        JOIN academic_batches b ON b.id = s.batch_id AND b.department_id = s.department_id
                        WHERE s.id = :sec_id
                        LIMIT 1
                        """
                    ),
                    {"sec_id": str(next_section_id)},
                )
            ).mappings().first()
            if target_sec is None:
                raise NotFoundError(
                    "Target section does not exist in this department.",
                    code="SECTION_NOT_FOUND",
                )
            _assert_department_active(dept_row)
            if not bool(target_sec["batch_is_active"]):
                raise ConflictError(
                    f"Target batch '{target_sec['batch_name']}' is inactive.",
                    code="BATCH_INACTIVE",
                )
            if not bool(target_sec["is_active"]):
                raise ConflictError(
                    f"Target section '{target_sec['name']}' is inactive.",
                    code="SECTION_INACTIVE",
                )

            in_prog = await _count_in_progress_sessions_for_sections(
                session, [old_section_id, next_section_id]
            )
            if in_prog > 0:
                raise AppException(
                    message=(
                        "Cannot transfer student section while an IN_PROGRESS class session is active "
                        "for the source or destination section (protects live biometric attendance rosters)."
                    ),
                    code="SECTION_TRANSFER_BLOCKED_IN_PROGRESS",
                    status_code=409,
                    details=[{"in_progress_sessions_count": in_prog}],
                )

            att_cnt = int(existing["attendance_records_count"] or 0)
            disp_cnt = int(existing["disputes_count"] or 0)
            sec_events_cnt = await _count_section_activity_events(
                session, [old_section_id, next_section_id]
            )
            if (att_cnt > 0 or disp_cnt > 0 or sec_events_cnt > 0) and not payload.confirm_section_transfer:
                raise AppException(
                    message=(
                        f"Section transfer affects historical context ({att_cnt} attendance record(s), "
                        f"{disp_cnt} dispute(s), {sec_events_cnt} section activity event(s)). "
                        "Historical records stay linked to the student ID, subject attendance & timetable switch to the target section, "
                        "and alphabetical seat indices in both sections recalculate. Re-submit with confirm_section_transfer=true to proceed."
                    ),
                    code="SECTION_TRANSFER_CONFIRMATION_REQUIRED",
                    status_code=409,
                    details=[
                        {
                            "attendance_records_count": att_cnt,
                            "disputes_count": disp_cnt,
                            "section_activity_events_count": sec_events_cnt,
                            "consequences": [
                                "Existing attendance records and disputes remain preserved on this student profile.",
                                "Class Companion and subject attendance views immediately switch to the target section's schedule.",
                                "Desk seat-marker telemetry ordering recalculates in both source and target sections.",
                            ],
                        }
                    ],
                )
            if att_cnt > 0 or disp_cnt > 0 or sec_events_cnt > 0:
                impact_warnings.append(
                    f"Confirmed section transfer with {att_cnt} attendance record(s), {disp_cnt} dispute(s), and {sec_events_cnt} telemetry event(s) affected."
                )

        # Roll number uniqueness & telemetry impact check
        if "section_id" in changed_fields or "roll_number" in changed_fields:
            dup_roll = (
                await session.execute(
                    text(
                        """
                        SELECT id FROM student_profiles
                        WHERE section_id = :sec_id
                          AND UPPER(roll_number) = UPPER(:roll)
                          AND id != :pid
                        LIMIT 1
                        """
                    ),
                    {"sec_id": str(next_section_id), "roll": next_roll, "pid": str(prof_uuid)},
                )
            ).scalar_one_or_none()
            if dup_roll is not None:
                raise ConflictError(
                    f"Roll number '{next_roll}' is already assigned in the target section.",
                    code="ROLL_NUMBER_EXISTS",
                )

        if "roll_number" in changed_fields and "section_id" not in changed_fields:
            in_prog_roll = await _count_in_progress_sessions_for_sections(
                session, [old_section_id]
            )
            if in_prog_roll > 0:
                raise AppException(
                    message=(
                        "Cannot change student roll number while an IN_PROGRESS class session is active in this section."
                    ),
                    code="ROLL_NUMBER_CHANGE_BLOCKED_IN_PROGRESS",
                    status_code=409,
                    details=[{"in_progress_sessions_count": in_prog_roll}],
                )
            sec_events_cnt = await _count_section_activity_events(session, [old_section_id])
            old_idx, new_idx = await _simulate_seat_index_shift(
                session, old_section_id, prof_uuid, next_roll
            )
            if sec_events_cnt > 0 and not payload.confirm_roll_number_change:
                raise AppException(
                    message=(
                        f"Section '{existing['section_name']}' has {sec_events_cnt} recorded classroom activity event(s). "
                        "Seat markers are derived dynamically via ROW_NUMBER() OVER (ORDER BY roll_number), so changing roll_number "
                        f"shifts student seat index ({old_idx} -> {new_idx}) and retroactively alters historical desk telemetry attribution. "
                        "Re-submit with confirm_roll_number_change=true to proceed."
                    ),
                    code="ROLL_NUMBER_TELEMETRY_CONFIRMATION_REQUIRED",
                    status_code=409,
                    details=[
                        {
                            "activity_events_count": sec_events_cnt,
                            "old_seat_index": old_idx,
                            "new_seat_index": new_idx,
                            "seat_index_changed": old_idx != new_idx,
                        }
                    ],
                )
            if sec_events_cnt > 0:
                impact_warnings.append(
                    f"Confirmed roll number change impacting {sec_events_cnt} section activity event(s) (seat index {old_idx} -> {new_idx})."
                )

        if "enrollment_number" in changed_fields:
            dup_enroll = (
                await session.execute(
                    text(
                        """
                        SELECT id FROM student_profiles
                        WHERE UPPER(enrollment_number) = UPPER(:enroll)
                          AND id != :pid
                        LIMIT 1
                        """
                    ),
                    {"enroll": next_enroll, "pid": str(prof_uuid)},
                )
            ).scalar_one_or_none()
            if dup_enroll is not None:
                raise ConflictError(
                    "An academic profile with this enrollment number already exists.",
                    code="ENROLLMENT_NUMBER_EXISTS",
                )

        if "academic_status" in changed_fields and next_status == "ACTIVE":
            _assert_department_active(dept_row)
            if not bool(existing["user_is_active"]):
                raise ConflictError(
                    "Cannot mark student profile ACTIVE while the underlying user account is inactive.",
                    code="USER_INACTIVE",
                )
            target_sec_active = (
                await session.execute(
                    text(
                        """
                        SELECT s.is_active AS sec_active, b.is_active AS batch_active
                        FROM sections s
                        JOIN academic_batches b ON b.id = s.batch_id
                        WHERE s.id = :sec_id
                        LIMIT 1
                        """
                    ),
                    {"sec_id": str(next_section_id)},
                )
            ).mappings().first()
            if target_sec_active and (
                not bool(target_sec_active["sec_active"])
                or not bool(target_sec_active["batch_active"])
            ):
                raise ConflictError(
                    "Cannot activate a student profile assigned to an inactive section or batch.",
                    code="SECTION_INACTIVE",
                )

        await _execute_with_conflict_mapping(
            session,
            text(
                """
                UPDATE student_profiles
                SET section_id = :sec_id,
                    roll_number = :roll,
                    enrollment_number = :enroll,
                    academic_status = :status,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = :pid
                """
            ),
            {
                "pid": str(prof_uuid),
                "sec_id": str(next_section_id),
                "roll": next_roll,
                "enroll": next_enroll,
                "status": next_status,
            },
            {
                "student_profiles_enrollment_number_key": (
                    "An academic profile with this enrollment number already exists.",
                    "ENROLLMENT_NUMBER_EXISTS",
                )
            },
        )

        refreshed = await _fetch_single_student_row(session, prof_uuid)
        assert refreshed is not None
        block_idx, ledger_hash = await _append_stage5_audit(
            session=session,
            dept_id=dept_id,
            actor_user_id=current_user.id,
            metadata={
                "event": "STUDENT_PROFILE_UPDATED",
                "student_profile_id": str(prof_uuid),
                "target_user_id": str(existing["user_id"]),
                "changed_fields": changed_fields,
                "previous_section_id": str(old_section_id),
                "current_section_id": str(next_section_id),
                "previous_roll_number": str(existing["roll_number"]),
                "current_roll_number": next_roll,
                "previous_academic_status": str(existing["academic_status"]),
                "current_academic_status": next_status,
                "impact_warnings": impact_warnings,
                "actor_role": "ADMIN",
            },
        )

    return AdminStudentProfileMutationResponse(
        **_student_summary_from_row(refreshed, dept_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
        audit_recorded=True,
        impact_warnings=impact_warnings,
    )
