"""
Institution Admin endpoints (Task 4, Stage 1: Backend Foundation).
"""
from typing import Awaitable, Optional, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import AuthenticatedUser, get_authenticated_db_session
from app.core.permissions import require_admin
from app.schemas.admin import (
    AdminDepartmentCreateRequest,
    AdminDepartmentDetailResponse,
    AdminDepartmentListResponse,
    AdminDepartmentMutationResponse,
    AdminDepartmentUpdateRequest,
    AdminInstitutionMutationResponse,
    AdminInstitutionResponse,
    AdminInstitutionUpdateRequest,
    AdminRoleLiteral,
    AdminUserCreateRequest,
    AdminUserDetailResponse,
    AdminUserListResponse,
    AdminUserMutationResponse,
    AdminUserPasswordResetRequest,
    AdminUserRolesUpdateRequest,
    AdminUserUpdateRequest,
)
from app.schemas.admin_academics import (
    AcademicStatusLiteral,
    AdminAcademicBatchCreateRequest,
    AdminAcademicBatchListResponse,
    AdminAcademicBatchMutationResponse,
    AdminAcademicBatchUpdateRequest,
    AdminFacultyProfileCreateRequest,
    AdminFacultyProfileListResponse,
    AdminFacultyProfileMutationResponse,
    AdminFacultyProfileUpdateRequest,
    AdminSectionCreateRequest,
    AdminSectionListResponse,
    AdminSectionMutationResponse,
    AdminSectionUpdateRequest,
    AdminStudentProfileCreateRequest,
    AdminStudentProfileListResponse,
    AdminStudentProfileMutationResponse,
    AdminStudentProfileUpdateRequest,
    AdminSubjectCreateRequest,
    AdminSubjectListResponse,
    AdminSubjectMutationResponse,
    AdminSubjectUpdateRequest,
    AdminUnprovisionedUsersResponse,
    UnprovisionedRoleFilterLiteral,
)
from app.schemas.admin_audit import (
    AdminAttendanceOverridesResponse,
    AdminAuditEventsResponse,
    AdminAuditLedgersResponse,
    AdminAuditVerifyRequest,
    AdminAuditVerifyResponse,
    AuditScopeFilterLiteral,
    PaginationDirectionLiteral,
)
from app.schemas.admin_dashboard import AdminDashboardResponse
from app.services import (
    admin_academics_service,
    admin_audit_service,
    admin_dashboard_service,
    admin_service,
)

router = APIRouter(prefix="/admin", tags=["Admin"])

_T = TypeVar("_T")


async def _commit_after(session: AsyncSession, op: Awaitable[_T]) -> _T:
    """Await a mutating service coroutine and commit before returning HTTP response."""
    result = await op
    await session.commit()
    return result


@router.get(
    "/institution",
    response_model=AdminInstitutionResponse,
    status_code=status.HTTP_200_OK,
    summary="Get authenticated ADMIN institution profile",
)
async def get_institution_profile(
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminInstitutionResponse:
    """Return the institution profile for the authenticated ADMIN's tenant."""
    return await admin_service.get_institution_profile(
        session=db,
        current_user=current_user,
    )


@router.patch(
    "/institution",
    response_model=AdminInstitutionMutationResponse,
    status_code=status.HTTP_200_OK,
    summary="Update authenticated ADMIN institution profile",
)
async def update_institution_profile(
    payload: AdminInstitutionUpdateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminInstitutionMutationResponse:
    """Update the authenticated ADMIN's institution profile and commit eagerly."""
    return await _commit_after(
        db,
        admin_service.update_institution_profile(
            session=db,
            current_user=current_user,
            payload=payload,
        ),
    )


@router.get(
    "/dashboard",
    response_model=AdminDashboardResponse,
    status_code=status.HTTP_200_OK,
    summary="Get institution or verified department Admin Dashboard summary",
)
async def get_admin_dashboard(
    department_id: Optional[UUID] = Query(default=None),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminDashboardResponse:
    """Return aggregated Admin KPIs, attendance capture/rate trends, alerts, and bounded audit feed."""
    return await admin_dashboard_service.get_admin_dashboard(
        session=db,
        current_user=current_user,
        department_id=department_id,
    )


@router.get(
    "/departments",
    response_model=AdminDepartmentListResponse,
    status_code=status.HTTP_200_OK,
    summary="List institution departments",
)
async def list_departments(
    search: Optional[str] = Query(default=None, max_length=100),
    is_active: Optional[bool] = Query(default=None),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminDepartmentListResponse:
    """List departments belonging to the authenticated ADMIN's institution."""
    return await admin_service.list_departments(
        session=db,
        current_user=current_user,
        search=search,
        is_active=is_active,
    )


@router.post(
    "/departments",
    response_model=AdminDepartmentMutationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create department and append genesis audit ledger block",
)
async def create_department(
    payload: AdminDepartmentCreateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminDepartmentMutationResponse:
    """Create a department atomically with its genesis audit ledger block and commit."""
    return await _commit_after(
        db,
        admin_service.create_department(
            session=db,
            current_user=current_user,
            payload=payload,
        ),
    )


@router.get(
    "/departments/{department_id}",
    response_model=AdminDepartmentDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get detailed department summary with RLS-scoped counts and audit history",
)
async def get_department_detail(
    department_id: UUID,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminDepartmentDetailResponse:
    """Return full tenant/department RLS-enforced department detail and ledger integrity."""
    return await admin_service.get_department_detail(
        session=db,
        current_user=current_user,
        department_id=department_id,
    )


@router.patch(
    "/departments/{department_id}",
    response_model=AdminDepartmentMutationResponse,
    status_code=status.HTTP_200_OK,
    summary="Update department code/name or active status",
)
async def update_department(
    department_id: UUID,
    payload: AdminDepartmentUpdateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminDepartmentMutationResponse:
    """Update department attributes or activation status cleanly with audit tracking."""
    return await _commit_after(
        db,
        admin_service.update_department(
            session=db,
            current_user=current_user,
            department_id=department_id,
            payload=payload,
        ),
    )


@router.get(
    "/users",
    response_model=AdminUserListResponse,
    status_code=status.HTTP_200_OK,
    summary="List institution users and assigned roles",
)
async def list_users(
    search: Optional[str] = Query(default=None, max_length=100),
    role: Optional[AdminRoleLiteral] = Query(default=None),
    department_id: Optional[UUID] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminUserListResponse:
    """List institutional user accounts and roles without exposing password credentials."""
    return await admin_service.list_users(
        session=db,
        current_user=current_user,
        search=search,
        role=role,
        department_id=department_id,
        is_active=is_active,
    )


@router.post(
    "/users",
    response_model=AdminUserMutationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user account and assign initial roles",
)
async def create_user(
    payload: AdminUserCreateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminUserMutationResponse:
    """Create a core user account and roles (academic profiles remain deferred to Stage 5)."""
    return await _commit_after(
        db,
        admin_service.create_user(
            session=db,
            current_user=current_user,
            payload=payload,
        ),
    )


@router.get(
    "/users/{user_id}",
    response_model=AdminUserDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get detailed user identity, roles, and RLS-checked academic profile presence",
)
async def get_user_detail(
    user_id: UUID,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminUserDetailResponse:
    """Inspect a user account and any linked department-RLS academic profiles."""
    return await admin_service.get_user_detail(
        session=db,
        current_user=current_user,
        user_id=user_id,
    )


@router.patch(
    "/users/{user_id}",
    response_model=AdminUserMutationResponse,
    status_code=status.HTTP_200_OK,
    summary="Update user identity, department association, or active status",
)
async def update_user(
    user_id: UUID,
    payload: AdminUserUpdateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminUserMutationResponse:
    """Update user identity/status safely without allowing self-deactivation or orphan profiles."""
    return await _commit_after(
        db,
        admin_service.update_user(
            session=db,
            current_user=current_user,
            user_id=user_id,
            payload=payload,
        ),
    )


@router.put(
    "/users/{user_id}/roles",
    response_model=AdminUserMutationResponse,
    status_code=status.HTTP_200_OK,
    summary="Replace assigned institutional roles for a user account",
)
async def update_user_roles(
    user_id: UUID,
    payload: AdminUserRolesUpdateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminUserMutationResponse:
    """Reconcile assigned roles with self-demotion and last-active-ADMIN protections."""
    return await _commit_after(
        db,
        admin_service.update_user_roles(
            session=db,
            current_user=current_user,
            user_id=user_id,
            payload=payload,
        ),
    )


@router.post(
    "/users/{user_id}/reset-password",
    response_model=AdminUserMutationResponse,
    status_code=status.HTTP_200_OK,
    summary="Reset a user's password via server-side Argon2id hashing",
)
async def reset_user_password(
    user_id: UUID,
    payload: AdminUserPasswordResetRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminUserMutationResponse:
    """Replace password hash cleanly using Argon2id while honoring demo-fixture protection."""
    return await _commit_after(
        db,
        admin_service.reset_user_password(
            session=db,
            current_user=current_user,
            user_id=user_id,
            payload=payload,
        ),
    )


# ---------------------------------------------------------------------------
# Stage 5: Academic Management (Batches, Sections, Subjects, Profiles)
# ---------------------------------------------------------------------------


@router.get(
    "/academics/batches",
    response_model=AdminAcademicBatchListResponse,
    status_code=status.HTTP_200_OK,
    summary="List department-scoped academic batches under verified RLS",
)
async def list_academic_batches(
    department_id: Optional[UUID] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=100),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminAcademicBatchListResponse:
    return await admin_academics_service.list_batches(
        session=db,
        current_user=current_user,
        department_id=department_id,
        is_active=is_active,
        search=search,
    )


@router.post(
    "/academics/batches",
    response_model=AdminAcademicBatchMutationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an academic batch inside a verified active department",
)
async def create_academic_batch(
    payload: AdminAcademicBatchCreateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminAcademicBatchMutationResponse:
    return await _commit_after(
        db,
        admin_academics_service.create_batch(
            session=db, current_user=current_user, payload=payload
        ),
    )


@router.patch(
    "/academics/batches/{batch_id}",
    response_model=AdminAcademicBatchMutationResponse,
    status_code=status.HTTP_200_OK,
    summary="Update or activate/deactivate an academic batch cleanly",
)
async def update_academic_batch(
    batch_id: UUID,
    payload: AdminAcademicBatchUpdateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminAcademicBatchMutationResponse:
    return await _commit_after(
        db,
        admin_academics_service.update_batch(
            session=db, current_user=current_user, batch_id=batch_id, payload=payload
        ),
    )


@router.get(
    "/academics/sections",
    response_model=AdminSectionListResponse,
    status_code=status.HTTP_200_OK,
    summary="List department-scoped academic sections under verified RLS",
)
async def list_sections(
    department_id: Optional[UUID] = Query(default=None),
    batch_id: Optional[UUID] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=100),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminSectionListResponse:
    return await admin_academics_service.list_sections(
        session=db,
        current_user=current_user,
        department_id=department_id,
        batch_id=batch_id,
        is_active=is_active,
        search=search,
    )


@router.post(
    "/academics/sections",
    response_model=AdminSectionMutationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a section under an active same-department batch",
)
async def create_section(
    payload: AdminSectionCreateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminSectionMutationResponse:
    return await _commit_after(
        db,
        admin_academics_service.create_section(
            session=db, current_user=current_user, payload=payload
        ),
    )


@router.patch(
    "/academics/sections/{section_id}",
    response_model=AdminSectionMutationResponse,
    status_code=status.HTTP_200_OK,
    summary="Rename or activate/deactivate a section with active-student/session guards",
)
async def update_section(
    section_id: UUID,
    payload: AdminSectionUpdateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminSectionMutationResponse:
    return await _commit_after(
        db,
        admin_academics_service.update_section(
            session=db, current_user=current_user, section_id=section_id, payload=payload
        ),
    )


@router.get(
    "/academics/subjects",
    response_model=AdminSubjectListResponse,
    status_code=status.HTTP_200_OK,
    summary="List department-scoped subjects under verified RLS",
)
async def list_subjects(
    department_id: Optional[UUID] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=100),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminSubjectListResponse:
    return await admin_academics_service.list_subjects(
        session=db,
        current_user=current_user,
        department_id=department_id,
        is_active=is_active,
        search=search,
    )


@router.post(
    "/academics/subjects",
    response_model=AdminSubjectMutationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a subject in an active department",
)
async def create_subject(
    payload: AdminSubjectCreateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminSubjectMutationResponse:
    return await _commit_after(
        db,
        admin_academics_service.create_subject(
            session=db, current_user=current_user, payload=payload
        ),
    )


@router.patch(
    "/academics/subjects/{subject_id}",
    response_model=AdminSubjectMutationResponse,
    status_code=status.HTTP_200_OK,
    summary="Update or activate/deactivate a subject",
)
async def update_subject(
    subject_id: UUID,
    payload: AdminSubjectUpdateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminSubjectMutationResponse:
    return await _commit_after(
        db,
        admin_academics_service.update_subject(
            session=db, current_user=current_user, subject_id=subject_id, payload=payload
        ),
    )


@router.get(
    "/academics/unprovisioned-users",
    response_model=AdminUnprovisionedUsersResponse,
    status_code=status.HTTP_200_OK,
    summary="List active department users who do not yet have an academic profile",
)
async def list_unprovisioned_users(
    department_id: Optional[UUID] = Query(default=None),
    role: UnprovisionedRoleFilterLiteral = Query(default="ALL"),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminUnprovisionedUsersResponse:
    return await admin_academics_service.list_unprovisioned_users(
        session=db, current_user=current_user, department_id=department_id, role=role
    )


@router.get(
    "/academics/faculty",
    response_model=AdminFacultyProfileListResponse,
    status_code=status.HTTP_200_OK,
    summary="List provisioned faculty profiles across departments",
)
async def list_faculty_profiles(
    department_id: Optional[UUID] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=100),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminFacultyProfileListResponse:
    return await admin_academics_service.list_faculty_profiles(
        session=db,
        current_user=current_user,
        department_id=department_id,
        is_active=is_active,
        search=search,
    )


@router.post(
    "/academics/faculty",
    response_model=AdminFacultyProfileMutationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Provision a faculty academic profile for a FACULTY or HOD account",
)
async def create_faculty_profile(
    payload: AdminFacultyProfileCreateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminFacultyProfileMutationResponse:
    return await _commit_after(
        db,
        admin_academics_service.create_faculty_profile(
            session=db, current_user=current_user, payload=payload
        ),
    )


@router.patch(
    "/academics/faculty/{profile_id}",
    response_model=AdminFacultyProfileMutationResponse,
    status_code=status.HTTP_200_OK,
    summary="Update or safely activate/deactivate a faculty academic profile",
)
async def update_faculty_profile(
    profile_id: UUID,
    payload: AdminFacultyProfileUpdateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminFacultyProfileMutationResponse:
    return await _commit_after(
        db,
        admin_academics_service.update_faculty_profile(
            session=db, current_user=current_user, profile_id=profile_id, payload=payload
        ),
    )


@router.get(
    "/academics/students",
    response_model=AdminStudentProfileListResponse,
    status_code=status.HTTP_200_OK,
    summary="List provisioned student academic profiles across departments",
)
async def list_student_profiles(
    department_id: Optional[UUID] = Query(default=None),
    section_id: Optional[UUID] = Query(default=None),
    academic_status: Optional[AcademicStatusLiteral] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=100),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminStudentProfileListResponse:
    return await admin_academics_service.list_student_profiles(
        session=db,
        current_user=current_user,
        department_id=department_id,
        section_id=section_id,
        academic_status=academic_status,
        search=search,
    )


@router.post(
    "/academics/students",
    response_model=AdminStudentProfileMutationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Provision a student academic profile linked to a section",
)
async def create_student_profile(
    payload: AdminStudentProfileCreateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminStudentProfileMutationResponse:
    return await _commit_after(
        db,
        admin_academics_service.create_student_profile(
            session=db, current_user=current_user, payload=payload
        ),
    )


@router.patch(
    "/academics/students/{profile_id}",
    response_model=AdminStudentProfileMutationResponse,
    status_code=status.HTTP_200_OK,
    summary="Update student profile, status, roll number, or transfer sections safely",
)
async def update_student_profile(
    profile_id: UUID,
    payload: AdminStudentProfileUpdateRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminStudentProfileMutationResponse:
    return await _commit_after(
        db,
        admin_academics_service.update_student_profile(
            session=db, current_user=current_user, profile_id=profile_id, payload=payload
        ),
    )


# ---------------------------------------------------------------------------
# Stage 7 — Governance & Audit
# ---------------------------------------------------------------------------


@router.get(
    "/audit/events",
    response_model=AdminAuditEventsResponse,
    status_code=status.HTTP_200_OK,
    summary="List unified institution and verified department audit events",
)
async def list_audit_events(
    scope: AuditScopeFilterLiteral = Query(default="ALL"),
    department_id: Optional[UUID] = Query(default=None),
    event_type: Optional[str] = Query(default=None, max_length=64),
    actor_search: Optional[str] = Query(default=None, max_length=120),
    date_from: Optional[str] = Query(default=None, max_length=40),
    date_to: Optional[str] = Query(default=None, max_length=40),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    cursor: Optional[str] = Query(default=None, max_length=512),
    direction: PaginationDirectionLiteral = Query(default="next"),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminAuditEventsResponse:
    return await admin_audit_service.list_audit_events(
        session=db,
        current_user=current_user,
        scope=scope,
        department_id=department_id,
        event_type=event_type,
        actor_search=actor_search,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
        cursor=cursor,
        direction=direction,
    )


@router.get(
    "/audit/ledgers",
    response_model=AdminAuditLedgersResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect institution and department ledger inventory and append-only DB posture",
)
async def get_audit_ledgers_inventory(
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminAuditLedgersResponse:
    return await admin_audit_service.get_audit_ledgers_inventory(
        session=db,
        current_user=current_user,
    )


@router.post(
    "/audit/verify",
    response_model=AdminAuditVerifyResponse,
    status_code=status.HTTP_200_OK,
    summary="Run full-chain cryptographic & metadata verification on audit ledgers",
)
async def verify_audit_ledgers(
    payload: AdminAuditVerifyRequest,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminAuditVerifyResponse:
    return await admin_audit_service.verify_audit_ledgers(
        session=db,
        current_user=current_user,
        payload=payload,
    )


@router.get(
    "/audit/attendance-overrides",
    response_model=AdminAttendanceOverridesResponse,
    status_code=status.HTTP_200_OK,
    summary="List department-scoped attendance verification override audits",
)
async def list_attendance_overrides(
    department_id: Optional[UUID] = Query(default=None),
    actor_search: Optional[str] = Query(default=None, max_length=120),
    date_from: Optional[str] = Query(default=None, max_length=40),
    date_to: Optional[str] = Query(default=None, max_length=40),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    cursor: Optional[str] = Query(default=None, max_length=512),
    direction: PaginationDirectionLiteral = Query(default="next"),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_authenticated_db_session),
) -> AdminAttendanceOverridesResponse:
    return await admin_audit_service.list_attendance_overrides(
        session=db,
        current_user=current_user,
        department_id=department_id,
        actor_search=actor_search,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
        cursor=cursor,
        direction=direction,
    )
