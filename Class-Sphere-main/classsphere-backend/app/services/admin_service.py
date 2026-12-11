"""
Admin service layer for ClassSphere (Task 4, Stage 1: Backend Foundation).

Provides:
- Institution-scoped ADMIN authorization checks.
- Verified department RLS scoping helper with savepoint-safe GUC restoration.
- Institution profile read and update operations with savepoint-protected
  domain uniqueness conflict handling.
"""
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, List, Mapping, Optional, Sequence, Tuple
import uuid
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import validate_uuid_input
from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import ConflictError, NotFoundError, PermissionDeniedError
from app.core.security import get_password_hash
from app.models.identity import User
from app.models.tenancy import Department, Institution
from app.schemas.admin import (
    AdminDepartmentAuditSummary,
    AdminDepartmentCreateRequest,
    AdminDepartmentDetailResponse,
    AdminDepartmentListResponse,
    AdminDepartmentMutationResponse,
    AdminDepartmentSummary,
    AdminDepartmentUpdateRequest,
    AdminInstitutionMutationResponse,
    AdminInstitutionResponse,
    AdminInstitutionUpdateRequest,
    AdminRoleLiteral,
    AdminUserCreateRequest,
    AdminUserDetailResponse,
    AdminUserFacultyProfileSummary,
    AdminUserListResponse,
    AdminUserMutationResponse,
    AdminUserPasswordResetRequest,
    AdminUserRolesUpdateRequest,
    AdminUserStudentProfileSummary,
    AdminUserSummary,
    AdminUserUpdateRequest,
    _ROLE_ORDER,
)
from app.services import audit_ledger_service

_INSTITUTION_DOMAIN_CONSTRAINT = "institutions_domain_key"
_DEPARTMENT_CODE_CONSTRAINT = "uq_dept_institution_code"
_USER_EMAIL_CONSTRAINT = "users_email_key"
_INSTITUTION_ADMIN_AUDIT_NOTE = (
    "Mode B (Strict Unscoped-Actor Rule): Institution-wide ADMIN user-management events "
    "are recorded exclusively in institution_audit_ledger; department-scoped audit_recorded remains false."
)
_EMPTY_DEPT_COUNTS: Dict[str, int] = {
    "users_count": 0,
    "active_users_count": 0,
    "hod_count": 0,
    "faculty_count": 0,
    "student_count": 0,
}


def _ensure_admin_context(current_user: AuthenticatedUser) -> UUID:
    """Verify active ADMIN privileges and return the validated tenant UUID."""
    if not current_user.is_active or str(current_user.role).upper() != "ADMIN":
        raise PermissionDeniedError(
            "Only active ADMIN users can perform institution administrative operations.",
            code="FORBIDDEN",
        )
    if not current_user.institution_id:
        raise PermissionDeniedError(
            "Authenticated ADMIN user is missing institution scope.",
            code="FORBIDDEN",
        )
    return validate_uuid_input(current_user.institution_id, "institution_id")


def _extract_pg_error_info(exc: BaseException) -> Tuple[Optional[str], Optional[str]]:
    """Extract PostgreSQL SQLSTATE and constraint name from a SQLAlchemy/asyncpg error."""
    orig = getattr(exc, "orig", None) or exc
    driver_exc = getattr(orig, "driver_exception", None) or orig
    sqlstate = (
        getattr(driver_exc, "sqlstate", None)
        or getattr(orig, "sqlstate", None)
        or getattr(orig, "pgcode", None)
    )
    constraint_name = getattr(driver_exc, "constraint_name", None) or getattr(
        orig, "constraint_name", None
    )
    return sqlstate, constraint_name


@asynccontextmanager
async def verified_department_rls_scope(
    session: AsyncSession,
    institution_id: UUID | str,
    department_id: UUID | str,
) -> AsyncIterator[Dict[str, Any]]:
    """
    Temporarily scope `app.current_department_id` after verifying department membership.

    Validation runs before mutating any GUC. The yielded body executes inside a
    savepoint (`begin_nested`) so that even if a PostgreSQL statement fails inside
    the scope and aborts the subtransaction (`25P02`), exiting restores the outer
    transaction cleanly before the `finally` block restores the previous GUC value.
    """
    if not session.in_transaction():
        raise RuntimeError(
            "verified_department_rls_scope requires an active database transaction."
        )

    inst_uuid = validate_uuid_input(institution_id, "institution_id")
    dept_uuid = validate_uuid_input(department_id, "department_id")

    dept_res = await session.execute(
        text(
            """
            SELECT id, institution_id, code, name, is_active
            FROM departments
            WHERE id = :dept_id
              AND institution_id = :inst_id
            LIMIT 1
            """
        ),
        {
            "dept_id": str(dept_uuid),
            "inst_id": str(inst_uuid),
        },
    )
    dept_row = dept_res.mappings().first()
    if not dept_row:
        raise NotFoundError(
            "Department not found in your institution.",
            code="DEPARTMENT_NOT_FOUND",
        )

    prev_res = await session.execute(
        text("SELECT COALESCE(current_setting('app.current_department_id', true), '')")
    )
    prev_dept_setting = str(prev_res.scalar_one() or "")

    try:
        async with session.begin_nested():
            await session.execute(
                text("SELECT set_config('app.current_department_id', :dept_id, true)"),
                {"dept_id": str(dept_uuid)},
            )
            yield dict(dept_row)
    finally:
        await session.execute(
            text("SELECT set_config('app.current_department_id', :prev_dept, true)"),
            {"prev_dept": prev_dept_setting},
        )


async def get_institution_profile(
    session: AsyncSession,
    current_user: AuthenticatedUser,
) -> AdminInstitutionResponse:
    """Return the authenticated ADMIN's tenant-scoped institution profile."""
    inst_id = _ensure_admin_context(current_user)
    res = await session.execute(
        select(Institution)
        .where(Institution.id == inst_id)
        .limit(1)
    )
    inst = res.scalar_one_or_none()
    if inst is None:
        raise NotFoundError(
            "Institution not found.",
            code="INSTITUTION_NOT_FOUND",
        )
    return AdminInstitutionResponse.model_validate(inst)


async def update_institution_profile(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    payload: AdminInstitutionUpdateRequest,
) -> AdminInstitutionMutationResponse:
    """Update mutable institution profile fields atomically with institution ledger audit."""
    inst_id = _ensure_admin_context(current_user)

    lock_res = await session.execute(
        select(Institution)
        .where(Institution.id == inst_id)
        .with_for_update()
    )
    existing = lock_res.scalar_one_or_none()
    if existing is None:
        raise NotFoundError(
            "Institution not found.",
            code="INSTITUTION_NOT_FOUND",
        )

    changed_fields: List[str] = []
    previous_values: Dict[str, Any] = {}
    current_values: Dict[str, Any] = {}
    update_values: Dict[str, Any] = {}

    if payload.name is not None and payload.name != existing.name:
        changed_fields.append("name")
        previous_values["name"] = existing.name
        current_values["name"] = payload.name
        update_values["name"] = payload.name
    if payload.domain is not None and payload.domain != existing.domain:
        changed_fields.append("domain")
        previous_values["domain"] = existing.domain
        current_values["domain"] = payload.domain
        update_values["domain"] = payload.domain
    if payload.timezone is not None and payload.timezone != existing.timezone:
        changed_fields.append("timezone")
        previous_values["timezone"] = existing.timezone
        current_values["timezone"] = payload.timezone
        update_values["timezone"] = payload.timezone

    if not changed_fields:
        return AdminInstitutionMutationResponse(
            **AdminInstitutionResponse.model_validate(existing).model_dump(),
            institution_audit_block_index=None,
            institution_audit_ledger_hash=None,
            institution_audit_recorded=False,
            audit_scope="NONE",
        )

    update_values["updated_at"] = func.now()

    try:
        async with session.begin_nested():
            upd_res = await session.execute(
                update(Institution)
                .where(Institution.id == inst_id)
                .values(**update_values)
                .returning(
                    Institution.id,
                    Institution.code,
                    Institution.name,
                    Institution.domain,
                    Institution.timezone,
                    Institution.is_active,
                    Institution.created_at,
                    Institution.updated_at,
                )
            )
            row = upd_res.mappings().first()
    except IntegrityError as exc:
        sqlstate, constraint_name = _extract_pg_error_info(exc)
        if sqlstate == "23505" and constraint_name == _INSTITUTION_DOMAIN_CONSTRAINT:
            raise ConflictError(
                "An institution with this domain already exists.",
                code="INSTITUTION_DOMAIN_EXISTS",
            ) from exc
        raise

    if row is None:
        raise NotFoundError(
            "Institution not found.",
            code="INSTITUTION_NOT_FOUND",
        )

    inst_idx, inst_hash = await audit_ledger_service.append_institution_ledger_block(
        session=session,
        institution_id=inst_id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        actor_full_name=current_user.full_name,
        actor_role="ADMIN",
        event_type="INSTITUTION_PROFILE_UPDATED",
        report_metadata={
            "event": "INSTITUTION_PROFILE_UPDATED",
            "institution_code": str(row["code"]),
            "changed_fields": changed_fields,
            "previous": previous_values,
            "current": current_values,
        },
    )

    return AdminInstitutionMutationResponse(
        **AdminInstitutionResponse.model_validate(row).model_dump(),
        institution_audit_block_index=inst_idx,
        institution_audit_ledger_hash=inst_hash,
        institution_audit_recorded=True,
        audit_scope="INSTITUTION",
    )


async def _acquire_department_write_lock(session: AsyncSession, inst_id: UUID) -> None:
    """
    Serialize department code checks and mutations per institution cleanly across
    concurrent transactions without requiring a functional-index migration.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"dept_mgmt_{inst_id}"},
    )


async def _fetch_department_user_counts(
    session: AsyncSession,
    inst_id: UUID,
    department_id: Optional[UUID] = None,
) -> Dict[UUID, Dict[str, int]]:
    """
    Aggregate non-duplicated per-department user and role counts under tenant RLS.
    `users` and `user_roles` are tenant-scoped in PostgreSQL RLS.
    """
    dept_filter_sql = "AND u.department_id = :dept_id" if department_id is not None else ""
    params: Dict[str, Any] = {"inst_id": str(inst_id)}
    if department_id is not None:
        params["dept_id"] = str(department_id)

    res = await session.execute(
        text(
            f"""
            SELECT
                u.department_id,
                COUNT(DISTINCT u.id) AS users_count,
                COUNT(DISTINCT u.id) FILTER (WHERE u.is_active) AS active_users_count,
                COUNT(DISTINCT u.id) FILTER (WHERE ur.role = 'HOD') AS hod_count,
                COUNT(DISTINCT u.id) FILTER (WHERE ur.role = 'FACULTY') AS faculty_count,
                COUNT(DISTINCT u.id) FILTER (WHERE ur.role = 'STUDENT') AS student_count
            FROM users u
            LEFT JOIN user_roles ur ON ur.user_id = u.id
            WHERE u.institution_id = :inst_id
              AND u.department_id IS NOT NULL
              {dept_filter_sql}
            GROUP BY u.department_id
            """
        ),
        params,
    )
    counts_by_dept: Dict[UUID, Dict[str, int]] = {}
    for row in res.mappings().all():
        did = row["department_id"]
        counts_by_dept[did] = {
            "users_count": int(row["users_count"] or 0),
            "active_users_count": int(row["active_users_count"] or 0),
            "hod_count": int(row["hod_count"] or 0),
            "faculty_count": int(row["faculty_count"] or 0),
            "student_count": int(row["student_count"] or 0),
        }
    return counts_by_dept


def _build_department_summary_dict(
    dept_row: Mapping[str, Any],
    counts_map: Optional[Mapping[UUID, Dict[str, int]]] = None,
) -> Dict[str, Any]:
    counts = (
        counts_map.get(dept_row["id"], _EMPTY_DEPT_COUNTS)
        if counts_map is not None
        else _EMPTY_DEPT_COUNTS
    )
    return {
        "id": dept_row["id"],
        "institution_id": dept_row["institution_id"],
        "code": dept_row["code"],
        "name": dept_row["name"],
        "is_active": bool(dept_row["is_active"]),
        "created_at": dept_row["created_at"],
        "updated_at": dept_row["updated_at"],
        **counts,
    }


async def list_departments(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    search: Optional[str] = None,
    is_active: Optional[bool] = None,
) -> AdminDepartmentListResponse:
    """List tenant departments with non-duplicated user/role counts and search/status filtering."""
    inst_id = _ensure_admin_context(current_user)

    rows = (
        await session.execute(
            select(
                Department.id,
                Department.institution_id,
                Department.code,
                Department.name,
                Department.is_active,
                Department.created_at,
                Department.updated_at,
            )
            .where(Department.institution_id == inst_id)
            .order_by(Department.is_active.desc(), Department.code.asc())
        )
    ).mappings().all()

    total_count = len(rows)
    active_count = sum(1 for r in rows if bool(r["is_active"]))
    inactive_count = total_count - active_count

    counts_map = await _fetch_department_user_counts(session, inst_id)

    search_norm = search.strip().lower() if search and search.strip() else None
    summaries: List[AdminDepartmentSummary] = []
    for r in rows:
        if is_active is not None and bool(r["is_active"]) != is_active:
            continue
        if search_norm is not None:
            if (
                search_norm not in str(r["code"]).lower()
                and search_norm not in str(r["name"]).lower()
            ):
                continue
        summaries.append(
            AdminDepartmentSummary.model_validate(
                _build_department_summary_dict(r, counts_map)
            )
        )

    return AdminDepartmentListResponse(
        departments=summaries,
        total_count=total_count,
        active_count=active_count,
        inactive_count=inactive_count,
    )


async def get_department_detail(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    department_id: UUID | str,
) -> AdminDepartmentDetailResponse:
    """
    Return department metadata, tenant user counts, RLS-scoped academic asset counts,
    and verified audit ledger chain status for one department in the ADMIN's tenant.
    """
    inst_id = _ensure_admin_context(current_user)

    async with verified_department_rls_scope(session, inst_id, department_id) as scoped_dept:
        dept_uuid: UUID = scoped_dept["id"]

        dept_row = (
            await session.execute(
                select(
                    Department.id,
                    Department.institution_id,
                    Department.code,
                    Department.name,
                    Department.is_active,
                    Department.created_at,
                    Department.updated_at,
                )
                .where(
                    Department.id == dept_uuid,
                    Department.institution_id == inst_id,
                )
                .limit(1)
            )
        ).mappings().first()
        if dept_row is None:
            raise NotFoundError(
                "Department not found in your institution.",
                code="DEPARTMENT_NOT_FOUND",
            )

        counts_map = await _fetch_department_user_counts(
            session, inst_id, department_id=dept_uuid
        )

        # All child cohort/infrastructure/profile counts require active department RLS scope
        resource_counts = (
            await session.execute(
                text(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM academic_batches WHERE department_id = :dept_id) AS batches_count,
                        (SELECT COUNT(*) FROM sections WHERE department_id = :dept_id) AS sections_count,
                        (SELECT COUNT(*) FROM subjects WHERE department_id = :dept_id) AS subjects_count,
                        (SELECT COUNT(*) FROM classrooms WHERE department_id = :dept_id) AS classrooms_count,
                        (SELECT COUNT(*) FROM faculty_profiles WHERE department_id = :dept_id) AS faculty_profiles_count,
                        (SELECT COUNT(*) FROM student_profiles WHERE department_id = :dept_id) AS student_profiles_count
                    """
                ),
                {"dept_id": str(dept_uuid)},
            )
        ).mappings().one()

        ledger_rows = (
            await session.execute(
                text(
                    """
                    SELECT l.block_index, l.previous_hash, l.payload_hash, l.ledger_hash,
                           l.report_metadata, l.created_at,
                           COALESCE(u.full_name, 'Unknown') AS endorsed_by
                    FROM administrative_audit_ledger l
                    LEFT JOIN users u ON u.id = l.endorsed_by_user_id
                    WHERE l.department_id = :dept_id
                    ORDER BY l.block_index ASC
                    """
                ),
                {"dept_id": str(dept_uuid)},
            )
        ).mappings().all()

    analysis = audit_ledger_service.analyze_ledger_chain(
        ledger_rows,
        allow_legacy_seed=True,
        check_genesis=True,
        verify_metadata=True,
    )
    recent_audits = [
        AdminDepartmentAuditSummary(
            block_index=int(r["block_index"]),
            payload_hash=str(r["payload_hash"]),
            ledger_hash=str(r["ledger_hash"]),
            previous_hash=str(r["previous_hash"]),
            endorsed_by=str(r["endorsed_by"]),
            event=(r["report_metadata"] or {}).get("event")
            if isinstance(r["report_metadata"], dict)
            else None,
            report_metadata=dict(r["report_metadata"] or {}),
            created_at=r["created_at"],
        )
        for r in reversed(ledger_rows[-10:])
    ]

    base = _build_department_summary_dict(dept_row, counts_map)
    return AdminDepartmentDetailResponse(
        **base,
        batches_count=int(resource_counts["batches_count"] or 0),
        sections_count=int(resource_counts["sections_count"] or 0),
        subjects_count=int(resource_counts["subjects_count"] or 0),
        classrooms_count=int(resource_counts["classrooms_count"] or 0),
        faculty_profiles_count=int(resource_counts["faculty_profiles_count"] or 0),
        student_profiles_count=int(resource_counts["student_profiles_count"] or 0),
        audit_blocks_count=len(ledger_rows),
        audit_chain_valid=analysis.is_integrity_ok,
        audit_modern_status=analysis.overall_status,  # type: ignore[arg-type]
        audit_legacy_seed_blocks=analysis.legacy_seed_blocks,
        audit_modern_blocks=analysis.modern_verified_blocks,
        recent_audits=recent_audits,
    )


async def create_department(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    payload: AdminDepartmentCreateRequest,
) -> AdminDepartmentMutationResponse:
    """
    Create a new department and atomically write its genesis audit ledger block (#1)
    within verified department RLS scope in the same transaction.
    """
    inst_id = _ensure_admin_context(current_user)
    await _acquire_department_write_lock(session, inst_id)

    dup_res = await session.execute(
        select(Department.id)
        .where(
            Department.institution_id == inst_id,
            func.upper(Department.code) == payload.code,
        )
        .limit(1)
    )
    if dup_res.scalar_one_or_none() is not None:
        raise ConflictError(
            f"A department with code '{payload.code}' already exists in this institution.",
            code="DEPARTMENT_CODE_EXISTS",
        )

    new_dept_id = uuid.uuid4()
    try:
        async with session.begin_nested():
            ins_res = await session.execute(
                text(
                    """
                    INSERT INTO departments (id, institution_id, code, name, is_active)
                    VALUES (:id, :inst_id, :code, :name, :is_active)
                    RETURNING id, institution_id, code, name, is_active, created_at, updated_at
                    """
                ),
                {
                    "id": str(new_dept_id),
                    "inst_id": str(inst_id),
                    "code": payload.code,
                    "name": payload.name,
                    "is_active": payload.is_active,
                },
            )
            created_row = dict(ins_res.mappings().one())
    except IntegrityError as exc:
        sqlstate, constraint_name = _extract_pg_error_info(exc)
        if sqlstate == "23505" and constraint_name == _DEPARTMENT_CODE_CONSTRAINT:
            raise ConflictError(
                f"A department with code '{payload.code}' already exists in this institution.",
                code="DEPARTMENT_CODE_EXISTS",
            ) from exc
        raise

    # Atomic genesis audit block inside the same DB transaction before commit
    async with verified_department_rls_scope(session, inst_id, created_row["id"]):
        block_idx, ledger_hash = await audit_ledger_service.append_ledger_block(
            session=session,
            department_id=created_row["id"],
            actor_user_id=current_user.id,
            report_metadata={
                "event": "DEPARTMENT_CREATED",
                "department_id": str(created_row["id"]),
                "department_code": created_row["code"],
                "department_name": created_row["name"],
                "is_active": bool(created_row["is_active"]),
                "actor_role": "ADMIN",
            },
        )

    return AdminDepartmentMutationResponse(
        **_build_department_summary_dict(created_row),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
    )


async def update_department(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    department_id: UUID | str,
    payload: AdminDepartmentUpdateRequest,
) -> AdminDepartmentMutationResponse:
    """
    Update a department's code, name, and/or active status cleanly with concurrency
    serialization, savepoint-guarded uniqueness mapping, no-op audit suppression,
    and cryptographic audit ledger integration.
    """
    inst_id = _ensure_admin_context(current_user)
    dept_uuid = validate_uuid_input(department_id, "department_id")

    await _acquire_department_write_lock(session, inst_id)

    existing = (
        await session.execute(
            select(
                Department.id,
                Department.institution_id,
                Department.code,
                Department.name,
                Department.is_active,
                Department.created_at,
                Department.updated_at,
            )
            .where(
                Department.id == dept_uuid,
                Department.institution_id == inst_id,
            )
            .with_for_update()
        )
    ).mappings().first()

    if existing is None:
        raise NotFoundError(
            "Department not found in your institution.",
            code="DEPARTMENT_NOT_FOUND",
        )

    next_code = payload.code if payload.code is not None else str(existing["code"])
    next_name = payload.name if payload.name is not None else str(existing["name"])
    next_is_active = (
        payload.is_active
        if payload.is_active is not None
        else bool(existing["is_active"])
    )

    changed_fields: List[str] = []
    if next_code != str(existing["code"]):
        changed_fields.append("code")
    if next_name != str(existing["name"]):
        changed_fields.append("name")
    if next_is_active != bool(existing["is_active"]):
        changed_fields.append("is_active")

    counts_map = await _fetch_department_user_counts(
        session, inst_id, department_id=dept_uuid
    )

    # No-op PATCH must not mutate DB or append an unnecessary audit ledger block
    if not changed_fields:
        return AdminDepartmentMutationResponse(
            **_build_department_summary_dict(existing, counts_map),
            audit_block_index=None,
            audit_ledger_hash=None,
        )

    if payload.code is not None:
        dup_res = await session.execute(
            select(Department.id)
            .where(
                Department.institution_id == inst_id,
                func.upper(Department.code) == next_code,
                Department.id != dept_uuid,
            )
            .limit(1)
        )
        if dup_res.scalar_one_or_none() is not None:
            raise ConflictError(
                f"A department with code '{next_code}' already exists in this institution.",
                code="DEPARTMENT_CODE_EXISTS",
            )

    update_values: Dict[str, Any] = {
        "updated_at": func.now(),
        "code": next_code,
        "name": next_name,
        "is_active": next_is_active,
    }

    try:
        async with session.begin_nested():
            upd_res = await session.execute(
                update(Department)
                .where(
                    Department.id == dept_uuid,
                    Department.institution_id == inst_id,
                )
                .values(**update_values)
                .returning(
                    Department.id,
                    Department.institution_id,
                    Department.code,
                    Department.name,
                    Department.is_active,
                    Department.created_at,
                    Department.updated_at,
                )
            )
            updated_row = upd_res.mappings().first()
    except IntegrityError as exc:
        sqlstate, constraint_name = _extract_pg_error_info(exc)
        if sqlstate == "23505" and constraint_name == _DEPARTMENT_CODE_CONSTRAINT:
            raise ConflictError(
                f"A department with code '{next_code}' already exists in this institution.",
                code="DEPARTMENT_CODE_EXISTS",
            ) from exc
        raise

    if updated_row is None:
        raise NotFoundError(
            "Department not found in your institution.",
            code="DEPARTMENT_NOT_FOUND",
        )

    event_name = (
        "DEPARTMENT_STATUS_CHANGED"
        if changed_fields == ["is_active"]
        else "DEPARTMENT_UPDATED"
    )
    async with verified_department_rls_scope(session, inst_id, dept_uuid):
        block_idx, ledger_hash = await audit_ledger_service.append_ledger_block(
            session=session,
            department_id=dept_uuid,
            actor_user_id=current_user.id,
            report_metadata={
                "event": event_name,
                "department_id": str(dept_uuid),
                "changed_fields": changed_fields,
                "previous": {
                    "code": str(existing["code"]),
                    "name": str(existing["name"]),
                    "is_active": bool(existing["is_active"]),
                },
                "current": {
                    "code": str(updated_row["code"]),
                    "name": str(updated_row["name"]),
                    "is_active": bool(updated_row["is_active"]),
                },
                "actor_role": "ADMIN",
            },
        )

    return AdminDepartmentMutationResponse(
        **_build_department_summary_dict(updated_row, counts_map),
        audit_block_index=block_idx,
        audit_ledger_hash=ledger_hash,
    )


async def _acquire_user_write_lock(session: AsyncSession, inst_id: UUID) -> None:
    """
    Serialize user mutations, email uniqueness checks, and last-active-ADMIN guards
    per institution using a transaction-scoped PostgreSQL advisory lock.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"user_mgmt_{inst_id}"},
    )


async def _fetch_roles_by_user(
    session: AsyncSession,
    inst_id: UUID,
    user_id: Optional[UUID] = None,
) -> Dict[UUID, List[AdminRoleLiteral]]:
    """Fetch canonical sorted `user_roles` per user under tenant RLS."""
    user_filter_sql = "AND ur.user_id = :uid" if user_id is not None else ""
    params: Dict[str, Any] = {"inst_id": str(inst_id)}
    if user_id is not None:
        params["uid"] = str(user_id)

    res = await session.execute(
        text(
            f"""
            SELECT ur.user_id, ur.role
            FROM user_roles ur
            JOIN users u ON u.id = ur.user_id
            WHERE u.institution_id = :inst_id
              {user_filter_sql}
            """
        ),
        params,
    )
    roles_map: Dict[UUID, List[AdminRoleLiteral]] = {}
    for row in res.mappings().all():
        uid = row["user_id"]
        role_val: AdminRoleLiteral = row["role"]
        roles_map.setdefault(uid, []).append(role_val)

    for uid, role_list in roles_map.items():
        roles_map[uid] = sorted(set(role_list), key=lambda r: _ROLE_ORDER.get(r, 99))
    return roles_map


async def _fetch_tenant_user_row(
    session: AsyncSession,
    inst_id: UUID,
    user_uuid: UUID,
    *,
    for_update: bool = False,
) -> Optional[Dict[str, Any]]:
    """Fetch a single user with joined tenant department metadata (never fetches password_hash)."""
    lock_clause = "FOR UPDATE OF u" if for_update else ""
    row = (
        await session.execute(
            text(
                f"""
                SELECT u.id, u.institution_id, u.department_id, u.email, u.full_name,
                       u.is_active, u.is_demo_fixture, u.created_at, u.updated_at,
                       d.code AS department_code, d.name AS department_name
                FROM users u
                LEFT JOIN departments d
                  ON d.id = u.department_id
                 AND d.institution_id = u.institution_id
                WHERE u.id = :uid
                  AND u.institution_id = :inst_id
                LIMIT 1
                {lock_clause}
                """
            ),
            {"uid": str(user_uuid), "inst_id": str(inst_id)},
        )
    ).mappings().first()
    return dict(row) if row is not None else None


async def _assert_active_institution_department(
    session: AsyncSession,
    inst_id: UUID,
    department_id: UUID,
) -> Dict[str, Any]:
    """Ensure `department_id` belongs to the tenant and is currently active."""
    dept_row = (
        await session.execute(
            select(
                Department.id,
                Department.code,
                Department.name,
                Department.is_active,
            )
            .where(
                Department.id == department_id,
                Department.institution_id == inst_id,
            )
            .limit(1)
        )
    ).mappings().first()
    if dept_row is None:
        raise NotFoundError(
            "Department not found in your institution.",
            code="DEPARTMENT_NOT_FOUND",
        )
    if not bool(dept_row["is_active"]):
        raise ConflictError(
            f"Department '{dept_row['code']}' is inactive and cannot accept user assignments.",
            code="DEPARTMENT_INACTIVE",
        )
    return dict(dept_row)


async def _check_user_has_department_profile(
    session: AsyncSession,
    inst_id: UUID,
    user_uuid: UUID,
    current_dept_id: UUID,
) -> Tuple[bool, bool]:
    """
    Inspect `faculty_profiles` and `student_profiles` strictly under verified tenant
    and department RLS without bypassing PostgreSQL RLS policies.
    """
    async with verified_department_rls_scope(session, inst_id, current_dept_id):
        row = (
            await session.execute(
                text(
                    """
                    SELECT
                        EXISTS(
                            SELECT 1 FROM faculty_profiles
                            WHERE user_id = :uid AND department_id = :dept_id
                        ) AS has_faculty_profile,
                        EXISTS(
                            SELECT 1 FROM student_profiles
                            WHERE user_id = :uid AND department_id = :dept_id
                        ) AS has_student_profile
                    """
                ),
                {"uid": str(user_uuid), "dept_id": str(current_dept_id)},
            )
        ).mappings().one()
    return bool(row["has_faculty_profile"]), bool(row["has_student_profile"])


def _assert_not_demo_fixture_user(user_row: Mapping[str, Any]) -> None:
    if bool(user_row["is_demo_fixture"]):
        raise PermissionDeniedError(
            "Demo fixture user accounts are immutable and cannot be modified.",
            code="DEMO_FIXTURE_IMMUTABLE",
        )


async def _assert_admin_lockout_protections(
    session: AsyncSession,
    inst_id: UUID,
    current_user: AuthenticatedUser,
    target_user_row: Mapping[str, Any],
    current_roles: Sequence[str],
    next_roles: Sequence[str],
    next_is_active: bool,
) -> None:
    """
    Enforce self-deactivation protection, self-demotion protection, and institution-wide
    last-active-ADMIN protection cleanly under the tenant advisory lock.
    """
    target_uid: UUID = target_user_row["id"]
    currently_active = bool(target_user_row["is_active"])
    currently_admin = "ADMIN" in current_roles
    will_be_admin = "ADMIN" in next_roles

    if target_uid == current_user.id:
        if not next_is_active:
            raise ConflictError(
                "You cannot deactivate your own active ADMIN account.",
                code="CANNOT_DEACTIVATE_SELF",
            )
        if currently_admin and not will_be_admin:
            raise ConflictError(
                "You cannot remove your own ADMIN role.",
                code="CANNOT_DEMOTE_SELF",
            )

    if currently_admin and currently_active and (not next_is_active or not will_be_admin):
        other_active_admins = (
            await session.execute(
                text(
                    """
                    SELECT COUNT(DISTINCT u.id)
                    FROM users u
                    JOIN user_roles ur ON ur.user_id = u.id
                    WHERE u.institution_id = :inst_id
                      AND u.id != :target_uid
                      AND u.is_active = true
                      AND ur.role = 'ADMIN'
                    """
                ),
                {"inst_id": str(inst_id), "target_uid": str(target_uid)},
            )
        ).scalar_one()
        if int(other_active_admins or 0) == 0:
            raise ConflictError(
                "At least one active ADMIN user must remain in this institution.",
                code="LAST_ACTIVE_ADMIN_REQUIRED",
            )


def _build_user_summary_dict(
    user_row: Mapping[str, Any],
    roles: Sequence[AdminRoleLiteral],
) -> Dict[str, Any]:
    dept_id = user_row["department_id"]
    profile_mode = (
        "NOT_APPLICABLE"
        if list(roles) == ["ADMIN"] and dept_id is None
        else "DEFERRED_TO_STAGE5"
    )
    return {
        "id": user_row["id"],
        "institution_id": user_row["institution_id"],
        "department_id": dept_id,
        "department_code": user_row.get("department_code"),
        "department_name": user_row.get("department_name"),
        "email": user_row["email"],
        "full_name": user_row["full_name"],
        "roles": list(roles),
        "is_active": bool(user_row["is_active"]),
        "is_demo_fixture": bool(user_row["is_demo_fixture"]),
        "academic_profile_mode": profile_mode,
        "created_at": user_row["created_at"],
        "updated_at": user_row["updated_at"],
    }


async def _record_user_institution_audit(
    session: AsyncSession,
    inst_id: UUID,
    actor: AuthenticatedUser,
    event_type: str,
    target_user_id: UUID,
    target_department_id: Optional[UUID],
    metadata: Dict[str, Any],
) -> Tuple[int, str]:
    """
    Mode B (Strict Unscoped-Actor Rule):
    Write ALL `/admin/users*` governance events exclusively to ``institution_audit_ledger``,
    never duplicating into ``administrative_audit_ledger``.
    """
    return await audit_ledger_service.append_institution_ledger_block(
        session=session,
        institution_id=inst_id,
        actor_user_id=actor.id,
        actor_email=actor.email,
        actor_full_name=actor.full_name,
        actor_role="ADMIN",
        event_type=event_type,
        report_metadata=metadata,
        target_user_id=target_user_id,
        target_department_id=target_department_id,
    )


async def list_users(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    search: Optional[str] = None,
    role: Optional[AdminRoleLiteral] = None,
    department_id: Optional[UUID] = None,
    is_active: Optional[bool] = None,
) -> AdminUserListResponse:
    """List tenant users with assigned roles, department metadata, and summary totals."""
    inst_id = _ensure_admin_context(current_user)

    user_rows = (
        await session.execute(
            text(
                """
                SELECT u.id, u.institution_id, u.department_id, u.email, u.full_name,
                       u.is_active, u.is_demo_fixture, u.created_at, u.updated_at,
                       d.code AS department_code, d.name AS department_name
                FROM users u
                LEFT JOIN departments d
                  ON d.id = u.department_id
                 AND d.institution_id = u.institution_id
                WHERE u.institution_id = :inst_id
                ORDER BY u.is_active DESC, LOWER(u.email) ASC
                """
            ),
            {"inst_id": str(inst_id)},
        )
    ).mappings().all()

    total_count = len(user_rows)
    active_count = sum(1 for r in user_rows if bool(r["is_active"]))
    inactive_count = total_count - active_count

    roles_map = await _fetch_roles_by_user(session, inst_id)
    search_norm = search.strip().lower() if search and search.strip() else None

    users: List[AdminUserSummary] = []
    for row in user_rows:
        user_roles = roles_map.get(row["id"], [])
        if is_active is not None and bool(row["is_active"]) != is_active:
            continue
        if department_id is not None and row["department_id"] != department_id:
            continue
        if role is not None and role not in user_roles:
            continue
        if search_norm is not None:
            if (
                search_norm not in str(row["email"]).lower()
                and search_norm not in str(row["full_name"]).lower()
            ):
                continue
        users.append(
            AdminUserSummary.model_validate(_build_user_summary_dict(row, user_roles))
        )

    return AdminUserListResponse(
        users=users,
        total_count=total_count,
        active_count=active_count,
        inactive_count=inactive_count,
    )


async def get_user_detail(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    user_id: UUID | str,
) -> AdminUserDetailResponse:
    """
    Return core user identity, roles, and RLS-checked academic profile presence
    using verified tenant & department RLS context (`verified_department_rls_scope`).
    """
    inst_id = _ensure_admin_context(current_user)
    user_uuid = validate_uuid_input(user_id, "user_id")

    user_row = await _fetch_tenant_user_row(session, inst_id, user_uuid)
    if user_row is None:
        raise NotFoundError("User not found in your institution.", code="USER_NOT_FOUND")

    roles_map = await _fetch_roles_by_user(session, inst_id, user_id=user_uuid)
    user_roles = roles_map.get(user_uuid, [])

    faculty_profile: Optional[AdminUserFacultyProfileSummary] = None
    student_profile: Optional[AdminUserStudentProfileSummary] = None

    dept_id = user_row["department_id"]
    if dept_id is not None:
        async with verified_department_rls_scope(session, inst_id, dept_id):
            fac_row = (
                await session.execute(
                    text(
                        """
                        SELECT id, department_id, employee_code, designation,
                               max_weekly_hours, is_active
                        FROM faculty_profiles
                        WHERE user_id = :uid AND department_id = :dept_id
                        LIMIT 1
                        """
                    ),
                    {"uid": str(user_uuid), "dept_id": str(dept_id)},
                )
            ).mappings().first()
            if fac_row is not None:
                faculty_profile = AdminUserFacultyProfileSummary(
                    id=fac_row["id"],
                    department_id=fac_row["department_id"],
                    employee_code=fac_row["employee_code"],
                    designation=fac_row["designation"],
                    max_weekly_hours=int(fac_row["max_weekly_hours"]),
                    is_active=bool(fac_row["is_active"]),
                )

            stu_row = (
                await session.execute(
                    text(
                        """
                        SELECT sp.id, sp.department_id, sp.section_id,
                               sp.roll_number, sp.enrollment_number, sp.academic_status,
                               s.name AS section_name, b.name AS batch_name
                        FROM student_profiles sp
                        LEFT JOIN sections s ON s.id = sp.section_id
                        LEFT JOIN academic_batches b ON b.id = s.batch_id
                        WHERE sp.user_id = :uid AND sp.department_id = :dept_id
                        LIMIT 1
                        """
                    ),
                    {"uid": str(user_uuid), "dept_id": str(dept_id)},
                )
            ).mappings().first()
            if stu_row is not None:
                student_profile = AdminUserStudentProfileSummary(
                    id=stu_row["id"],
                    department_id=stu_row["department_id"],
                    section_id=stu_row["section_id"],
                    section_name=stu_row["section_name"],
                    batch_name=stu_row["batch_name"],
                    roll_number=stu_row["roll_number"],
                    enrollment_number=stu_row["enrollment_number"],
                    academic_status=stu_row["academic_status"],
                )

    if user_roles == ["ADMIN"] and dept_id is None:
        provisioning_status = "NOT_APPLICABLE_ADMIN"
    elif faculty_profile is not None or student_profile is not None:
        provisioning_status = "PROVISIONED"
    else:
        provisioning_status = "NOT_PROVISIONED_STAGE5"

    return AdminUserDetailResponse(
        **_build_user_summary_dict(user_row, user_roles),
        faculty_profile=faculty_profile,
        student_profile=student_profile,
        profile_provisioning_status=provisioning_status,
    )


async def create_user(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    payload: AdminUserCreateRequest,
) -> AdminUserMutationResponse:
    """
    Create a core user account (`users`) and assigned `user_roles` cleanly decoupled from
    Stage 5 academic profile provisioning, using Argon2id hashing and savepoint-protected
    global email uniqueness handling.
    """
    inst_id = _ensure_admin_context(current_user)
    await _acquire_user_write_lock(session, inst_id)

    if payload.department_id is not None:
        await _assert_active_institution_department(session, inst_id, payload.department_id)

    dup_res = await session.execute(
        select(User.id)
        .where(
            User.institution_id == inst_id,
            func.lower(User.email) == payload.email,
        )
        .limit(1)
    )
    if dup_res.scalar_one_or_none() is not None:
        raise ConflictError(
            "An account with this email already exists.",
            code="USER_EMAIL_EXISTS",
        )

    new_user_id = uuid.uuid4()
    password_hash = get_password_hash(payload.password)

    try:
        async with session.begin_nested():
            await session.execute(
                text(
                    """
                    INSERT INTO users (
                        id, institution_id, department_id, email, full_name,
                        password_hash, is_active, is_demo_fixture
                    )
                    VALUES (
                        :id, :inst_id, :dept_id, :email, :full_name,
                        :password_hash, :is_active, false
                    )
                    """
                ),
                {
                    "id": str(new_user_id),
                    "inst_id": str(inst_id),
                    "dept_id": str(payload.department_id) if payload.department_id else None,
                    "email": payload.email,
                    "full_name": payload.full_name,
                    "password_hash": password_hash,
                    "is_active": payload.is_active,
                },
            )
    except IntegrityError as exc:
        sqlstate, constraint_name = _extract_pg_error_info(exc)
        if sqlstate == "23505" and constraint_name == _USER_EMAIL_CONSTRAINT:
            raise ConflictError(
                "An account with this email already exists.",
                code="USER_EMAIL_EXISTS",
            ) from exc
        raise

    for role_name in payload.roles:
        await session.execute(
            text("INSERT INTO user_roles (id, user_id, role) VALUES (:id, :uid, :role)"),
            {"id": str(uuid.uuid4()), "uid": str(new_user_id), "role": role_name},
        )

    inst_idx, inst_hash = await _record_user_institution_audit(
        session=session,
        inst_id=inst_id,
        actor=current_user,
        event_type="USER_CREATED",
        target_user_id=new_user_id,
        target_department_id=payload.department_id,
        metadata={
            "event": "USER_CREATED",
            "target_user_id": str(new_user_id),
            "target_email": payload.email,
            "roles": list(payload.roles),
            "department_id": str(payload.department_id) if payload.department_id else None,
            "is_active": bool(payload.is_active),
        },
    )

    created_row = await _fetch_tenant_user_row(session, inst_id, new_user_id)
    assert created_row is not None
    return AdminUserMutationResponse(
        **_build_user_summary_dict(created_row, payload.roles),
        audit_block_index=None,
        audit_ledger_hash=None,
        audit_recorded=False,
        audit_note=_INSTITUTION_ADMIN_AUDIT_NOTE,
        institution_audit_block_index=inst_idx,
        institution_audit_ledger_hash=inst_hash,
        institution_audit_recorded=True,
        audit_scope="INSTITUTION",
    )


async def update_user(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    user_id: UUID | str,
    payload: AdminUserUpdateRequest,
) -> AdminUserMutationResponse:
    """
    Update user identity metadata, department assignment, or activation status.
    Correctly distinguishes omitted `department_id` from explicit `null` via `model_fields_set`.
    """
    inst_id = _ensure_admin_context(current_user)
    user_uuid = validate_uuid_input(user_id, "user_id")
    await _acquire_user_write_lock(session, inst_id)

    existing = await _fetch_tenant_user_row(session, inst_id, user_uuid, for_update=True)
    if existing is None:
        raise NotFoundError("User not found in your institution.", code="USER_NOT_FOUND")
    _assert_not_demo_fixture_user(existing)

    roles_map = await _fetch_roles_by_user(session, inst_id, user_id=user_uuid)
    current_roles = roles_map.get(user_uuid, [])

    dept_explicitly_set = "department_id" in payload.model_fields_set
    next_dept_id = (
        payload.department_id if dept_explicitly_set else existing["department_id"]
    )
    next_email = (
        payload.email
        if "email" in payload.model_fields_set and payload.email is not None
        else str(existing["email"])
    )
    next_full_name = (
        payload.full_name
        if "full_name" in payload.model_fields_set and payload.full_name is not None
        else str(existing["full_name"])
    )
    next_is_active = (
        payload.is_active
        if "is_active" in payload.model_fields_set and payload.is_active is not None
        else bool(existing["is_active"])
    )

    await _assert_admin_lockout_protections(
        session=session,
        inst_id=inst_id,
        current_user=current_user,
        target_user_row=existing,
        current_roles=current_roles,
        next_roles=current_roles,
        next_is_active=next_is_active,
    )

    if "ADMIN" in current_roles and next_dept_id is not None:
        raise ConflictError(
            "Institution-wide ADMIN users cannot be bound to a department.",
            code="DEPARTMENT_NOT_ALLOWED_FOR_ADMIN",
        )
    if "ADMIN" not in current_roles and next_dept_id is None:
        raise ConflictError(
            "Department-scoped roles (HOD, FACULTY, STUDENT) require an assigned department.",
            code="DEPARTMENT_REQUIRED_FOR_ROLE",
        )

    dept_changed = next_dept_id != existing["department_id"]
    if dept_changed:
        if existing["department_id"] is not None:
            has_fac, has_stu = await _check_user_has_department_profile(
                session, inst_id, user_uuid, existing["department_id"]
            )
            if has_fac or has_stu:
                raise ConflictError(
                    "Cannot change department while the user has an existing academic profile in the current department.",
                    code="USER_HAS_DEPARTMENT_PROFILE",
                )
        if next_dept_id is not None:
            await _assert_active_institution_department(session, inst_id, next_dept_id)

    changed_fields: List[str] = []
    if next_email != str(existing["email"]):
        changed_fields.append("email")
    if next_full_name != str(existing["full_name"]):
        changed_fields.append("full_name")
    if dept_changed:
        changed_fields.append("department_id")
    if next_is_active != bool(existing["is_active"]):
        changed_fields.append("is_active")

    if not changed_fields:
        return AdminUserMutationResponse(
            **_build_user_summary_dict(existing, current_roles),
            audit_block_index=None,
            audit_ledger_hash=None,
            audit_recorded=False,
            audit_note=None,
            institution_audit_block_index=None,
            institution_audit_ledger_hash=None,
            institution_audit_recorded=False,
            audit_scope="NONE",
        )

    if "email" in changed_fields:
        dup_res = await session.execute(
            select(User.id)
            .where(
                User.institution_id == inst_id,
                func.lower(User.email) == next_email,
                User.id != user_uuid,
            )
            .limit(1)
        )
        if dup_res.scalar_one_or_none() is not None:
            raise ConflictError(
                "An account with this email already exists.",
                code="USER_EMAIL_EXISTS",
            )

    try:
        async with session.begin_nested():
            await session.execute(
                update(User)
                .where(User.id == user_uuid, User.institution_id == inst_id)
                .values(
                    email=next_email,
                    full_name=next_full_name,
                    department_id=next_dept_id,
                    is_active=next_is_active,
                    updated_at=func.now(),
                )
            )
    except IntegrityError as exc:
        sqlstate, constraint_name = _extract_pg_error_info(exc)
        if sqlstate == "23505" and constraint_name == _USER_EMAIL_CONSTRAINT:
            raise ConflictError(
                "An account with this email already exists.",
                code="USER_EMAIL_EXISTS",
            ) from exc
        raise

    event_name = (
        "USER_STATUS_CHANGED"
        if changed_fields == ["is_active"]
        else "USER_UPDATED"
    )
    target_dept = next_dept_id if dept_changed else existing["department_id"]
    inst_idx, inst_hash = await _record_user_institution_audit(
        session=session,
        inst_id=inst_id,
        actor=current_user,
        event_type=event_name,
        target_user_id=user_uuid,
        target_department_id=target_dept,
        metadata={
            "event": event_name,
            "target_user_id": str(user_uuid),
            "target_email": next_email,
            "changed_fields": changed_fields,
            "previous_is_active": bool(existing["is_active"]),
            "current_is_active": next_is_active,
            "previous_department_id": str(existing["department_id"])
            if existing["department_id"]
            else None,
            "current_department_id": str(next_dept_id) if next_dept_id else None,
        },
    )

    refreshed_row = await _fetch_tenant_user_row(session, inst_id, user_uuid)
    assert refreshed_row is not None
    return AdminUserMutationResponse(
        **_build_user_summary_dict(refreshed_row, current_roles),
        audit_block_index=None,
        audit_ledger_hash=None,
        audit_recorded=False,
        audit_note=_INSTITUTION_ADMIN_AUDIT_NOTE,
        institution_audit_block_index=inst_idx,
        institution_audit_ledger_hash=inst_hash,
        institution_audit_recorded=True,
        audit_scope="INSTITUTION",
    )


async def update_user_roles(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    user_id: UUID | str,
    payload: AdminUserRolesUpdateRequest,
) -> AdminUserMutationResponse:
    """
    Replace assigned `user_roles` atomically with strict self-demotion protection,
    last-active-ADMIN serialization, and department/profile consistency checks.
    """
    inst_id = _ensure_admin_context(current_user)
    user_uuid = validate_uuid_input(user_id, "user_id")
    await _acquire_user_write_lock(session, inst_id)

    existing = await _fetch_tenant_user_row(session, inst_id, user_uuid, for_update=True)
    if existing is None:
        raise NotFoundError("User not found in your institution.", code="USER_NOT_FOUND")
    _assert_not_demo_fixture_user(existing)

    roles_map = await _fetch_roles_by_user(session, inst_id, user_id=user_uuid)
    current_roles = roles_map.get(user_uuid, [])

    await _assert_admin_lockout_protections(
        session=session,
        inst_id=inst_id,
        current_user=current_user,
        target_user_row=existing,
        current_roles=current_roles,
        next_roles=payload.roles,
        next_is_active=bool(existing["is_active"]),
    )

    if "ADMIN" in payload.roles:
        next_dept_id: Optional[UUID] = None
    else:
        dept_explicit = "department_id" in payload.model_fields_set
        next_dept_id = (
            payload.department_id if dept_explicit else existing["department_id"]
        )
        if next_dept_id is None:
            raise ConflictError(
                "Department-scoped roles (HOD, FACULTY, STUDENT) require an assigned department.",
                code="DEPARTMENT_REQUIRED_FOR_ROLE",
            )

    dept_changed = next_dept_id != existing["department_id"]
    if dept_changed:
        if existing["department_id"] is not None:
            has_fac, has_stu = await _check_user_has_department_profile(
                session, inst_id, user_uuid, existing["department_id"]
            )
            if has_fac or has_stu:
                raise ConflictError(
                    "Cannot change department while the user has an existing academic profile in the current department.",
                    code="USER_HAS_DEPARTMENT_PROFILE",
                )
        if next_dept_id is not None:
            await _assert_active_institution_department(session, inst_id, next_dept_id)

    if payload.roles == current_roles and not dept_changed:
        return AdminUserMutationResponse(
            **_build_user_summary_dict(existing, current_roles),
            audit_block_index=None,
            audit_ledger_hash=None,
            audit_recorded=False,
            audit_note=None,
            institution_audit_block_index=None,
            institution_audit_ledger_hash=None,
            institution_audit_recorded=False,
            audit_scope="NONE",
        )

    if dept_changed:
        await session.execute(
            update(User)
            .where(User.id == user_uuid, User.institution_id == inst_id)
            .values(department_id=next_dept_id, updated_at=func.now())
        )
    else:
        await session.execute(
            update(User)
            .where(User.id == user_uuid, User.institution_id == inst_id)
            .values(updated_at=func.now())
        )

    removed_roles = [r for r in current_roles if r not in payload.roles]
    added_roles = [r for r in payload.roles if r not in current_roles]

    for r_del in removed_roles:
        await session.execute(
            text("DELETE FROM user_roles WHERE user_id = :uid AND role = :role"),
            {"uid": str(user_uuid), "role": r_del},
        )
    for r_add in added_roles:
        await session.execute(
            text("INSERT INTO user_roles (id, user_id, role) VALUES (:id, :uid, :role)"),
            {"id": str(uuid.uuid4()), "uid": str(user_uuid), "role": r_add},
        )

    # Mode B: all Admin role/department transitions record exclusively in institution_audit_ledger
    target_dept = next_dept_id if dept_changed else existing["department_id"]
    inst_idx, inst_hash = await _record_user_institution_audit(
        session=session,
        inst_id=inst_id,
        actor=current_user,
        event_type="USER_ROLES_UPDATED",
        target_user_id=user_uuid,
        target_department_id=target_dept,
        metadata={
            "event": "USER_ROLES_UPDATED",
            "target_user_id": str(user_uuid),
            "target_email": str(existing["email"]),
            "previous_roles": list(current_roles),
            "current_roles": list(payload.roles),
            "previous_department_id": str(existing["department_id"])
            if existing["department_id"]
            else None,
            "current_department_id": str(next_dept_id) if next_dept_id else None,
        },
    )

    refreshed_row = await _fetch_tenant_user_row(session, inst_id, user_uuid)
    assert refreshed_row is not None
    return AdminUserMutationResponse(
        **_build_user_summary_dict(refreshed_row, payload.roles),
        audit_block_index=None,
        audit_ledger_hash=None,
        audit_recorded=False,
        audit_note=_INSTITUTION_ADMIN_AUDIT_NOTE,
        institution_audit_block_index=inst_idx,
        institution_audit_ledger_hash=inst_hash,
        institution_audit_recorded=True,
        audit_scope="INSTITUTION",
    )


async def reset_user_password(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    user_id: UUID | str,
    payload: AdminUserPasswordResetRequest,
) -> AdminUserMutationResponse:
    """Reset a user's password via server-side Argon2id hashing (never logs or echoes secrets)."""
    inst_id = _ensure_admin_context(current_user)
    user_uuid = validate_uuid_input(user_id, "user_id")
    await _acquire_user_write_lock(session, inst_id)

    existing = await _fetch_tenant_user_row(session, inst_id, user_uuid, for_update=True)
    if existing is None:
        raise NotFoundError("User not found in your institution.", code="USER_NOT_FOUND")
    _assert_not_demo_fixture_user(existing)

    roles_map = await _fetch_roles_by_user(session, inst_id, user_id=user_uuid)
    current_roles = roles_map.get(user_uuid, [])

    new_hash = get_password_hash(payload.new_password)
    await session.execute(
        update(User)
        .where(User.id == user_uuid, User.institution_id == inst_id)
        .values(password_hash=new_hash, updated_at=func.now())
    )

    inst_idx, inst_hash = await _record_user_institution_audit(
        session=session,
        inst_id=inst_id,
        actor=current_user,
        event_type="USER_PASSWORD_RESET",
        target_user_id=user_uuid,
        target_department_id=existing["department_id"],
        metadata={
            "event": "USER_PASSWORD_RESET",
            "target_user_id": str(user_uuid),
            "target_email": str(existing["email"]),
            "target_department_id": str(existing["department_id"])
            if existing["department_id"]
            else None,
        },
    )

    refreshed_row = await _fetch_tenant_user_row(session, inst_id, user_uuid)
    assert refreshed_row is not None
    return AdminUserMutationResponse(
        **_build_user_summary_dict(refreshed_row, current_roles),
        audit_block_index=None,
        audit_ledger_hash=None,
        audit_recorded=False,
        audit_note=_INSTITUTION_ADMIN_AUDIT_NOTE,
        institution_audit_block_index=inst_idx,
        institution_audit_ledger_hash=inst_hash,
        institution_audit_recorded=True,
        audit_scope="INSTITUTION",
    )
