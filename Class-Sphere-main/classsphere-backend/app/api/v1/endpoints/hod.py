"""
HOD governance endpoints (department-scoped).
"""
from typing import Any, Awaitable, Dict, Optional, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import AuthenticatedUser, get_authenticated_db_session
from app.core.permissions import require_hod
from app.schemas.dispute import (
    DisputeReviewRequest,
    DisputeReviewResponse,
    DisputeStatusLiteral,
    StaffDisputeDetailResponse,
    StaffDisputeListResponse,
)
from app.schemas.timetable import (
    HodTimetableWorkspaceResponse,
    PublishTimetableResponse,
    TimetablePublishRequest,
    TimetableSlotItem,
    TimetableSlotWriteRequest,
    TimetableVersionCreateRequest,
    TimetableVersionStatusRequest,
    TimetableVersionSummary,
)
from app.services import dispute_service, portal_service, timetable_service

router = APIRouter(prefix="/hod", tags=["HOD Governance"])
_T = TypeVar("_T")


async def _commit_after(session: AsyncSession, op: Awaitable[_T]) -> _T:
    """Commit transaction before returning response so follow-up reads never see pre-commit state."""
    result = await op
    await session.commit()
    return result


@router.get("/dashboard", summary="Department governance dashboard")
async def dashboard(
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.hod_dashboard(session, user)


@router.get("/review", summary="Department review snapshot")
async def review(
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.hod_dashboard(session, user)


@router.get("/faculty-overview", summary="Faculty roster with workload and attendance")
async def faculty_overview(
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.hod_faculty_overview(session, user)


@router.get("/student-overview", summary="Student roster with attendance")
async def student_overview(
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.hod_student_overview(session, user)


@router.get("/class-overview", summary="Section level attendance overview")
async def class_overview(
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.hod_class_overview(session, user)


@router.get("/activity-overview", summary="Session activity telemetry overview")
async def activity_overview(
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.hod_activity_overview(session, user)


@router.get("/audit-logs", summary="Administrative audit ledger")
async def audit_logs(
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.hod_audit_logs(session, user)


@router.get("/admin-review", summary="Administrative review (ledger + attendance audits)")
async def admin_review(
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.hod_audit_logs(session, user)


@router.get("/timetable", summary="Published timetable")
async def timetable(
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.hod_timetable(session, user)


@router.get(
    "/timetable/workspace",
    response_model=HodTimetableWorkspaceResponse,
    summary="HOD timetable management workspace (versions, selected slots, and department catalog)",
)
async def timetable_workspace(
    version_id: Optional[UUID] = Query(default=None, description="Version UUID to inspect/edit"),
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> HodTimetableWorkspaceResponse:
    return await timetable_service.get_hod_workspace(session=session, user=user, version_id=version_id)


@router.post(
    "/timetable/versions",
    response_model=TimetableVersionSummary,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new DRAFT timetable version (empty or cloned from an existing version)",
)
async def create_timetable_version(
    payload: TimetableVersionCreateRequest,
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> TimetableVersionSummary:
    return await _commit_after(
        session, timetable_service.create_version(session=session, user=user, payload=payload)
    )


@router.post(
    "/timetable/versions/{version_id}/status",
    response_model=TimetableVersionSummary,
    summary="Transition a timetable version status (DRAFT, SUBMITTED, REJECTED, ARCHIVED)",
)
async def transition_timetable_version_status(
    version_id: UUID,
    payload: TimetableVersionStatusRequest,
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> TimetableVersionSummary:
    return await _commit_after(
        session,
        timetable_service.transition_version_status(
            session=session,
            user=user,
            version_id=version_id,
            payload=payload,
        ),
    )


@router.post(
    "/timetable/versions/{version_id}/publish",
    response_model=PublishTimetableResponse,
    summary="Atomically publish a non-empty timetable version, archive prior published version, and append audit ledger",
)
async def publish_timetable_version(
    version_id: UUID,
    payload: Optional[TimetablePublishRequest] = None,
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> PublishTimetableResponse:
    return await _commit_after(
        session,
        timetable_service.publish_version(
            session=session,
            user=user,
            version_id=version_id,
            payload=payload or TimetablePublishRequest(),
        ),
    )


@router.post(
    "/timetable/versions/{version_id}/slots",
    response_model=TimetableSlotItem,
    status_code=status.HTTP_201_CREATED,
    summary="Add a slot to a DRAFT or REJECTED timetable version",
)
async def create_timetable_slot(
    version_id: UUID,
    payload: TimetableSlotWriteRequest,
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> TimetableSlotItem:
    return await _commit_after(
        session,
        timetable_service.create_slot(
            session=session,
            user=user,
            version_id=version_id,
            payload=payload,
        ),
    )


@router.put(
    "/timetable/versions/{version_id}/slots/{slot_id}",
    response_model=TimetableSlotItem,
    summary="Update an existing slot in a DRAFT or REJECTED timetable version",
)
async def update_timetable_slot(
    version_id: UUID,
    slot_id: UUID,
    payload: TimetableSlotWriteRequest,
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> TimetableSlotItem:
    return await _commit_after(
        session,
        timetable_service.update_slot(
            session=session,
            user=user,
            version_id=version_id,
            slot_id=slot_id,
            payload=payload,
        ),
    )


@router.delete(
    "/timetable/versions/{version_id}/slots/{slot_id}",
    summary="Delete a slot from a DRAFT or REJECTED timetable version",
)
async def delete_timetable_slot(
    version_id: UUID,
    slot_id: UUID,
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await _commit_after(
        session,
        timetable_service.delete_slot(
            session=session,
            user=user,
            version_id=version_id,
            slot_id=slot_id,
        ),
    )


@router.get(
    "/attendance/disputes",
    response_model=StaffDisputeListResponse,
    summary="List department-wide student attendance disputes for HOD oversight",
)
async def list_department_disputes(
    status_filter: Optional[DisputeStatusLiteral] = Query(
        default=None, alias="status", description="Filter by SUBMITTED | UNDER_REVIEW | ACCEPTED | REJECTED"
    ),
    session_id: Optional[UUID] = Query(default=None, description="Optional class_session_id filter"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> StaffDisputeListResponse:
    return await dispute_service.list_disputes(
        session=session,
        user=user,
        status_filter=status_filter,
        session_id=session_id,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/attendance/disputes/{dispute_id}",
    response_model=StaffDisputeDetailResponse,
    summary="Inspect a department attendance dispute with audit history",
)
async def get_department_dispute_detail(
    dispute_id: UUID,
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> StaffDisputeDetailResponse:
    return await dispute_service.get_dispute_detail(
        session=session,
        user=user,
        dispute_id=dispute_id,
    )


@router.post(
    "/attendance/disputes/{dispute_id}/review",
    response_model=DisputeReviewResponse,
    summary="Transition or resolve a department attendance dispute as HOD",
)
async def review_department_dispute(
    dispute_id: UUID,
    payload: DisputeReviewRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_hod),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> DisputeReviewResponse:
    client_ip = request.client.host if request.client else None
    return await dispute_service.review_dispute(
        session=session,
        user=user,
        dispute_id=dispute_id,
        payload=payload,
        ip_address=client_ip,
    )
