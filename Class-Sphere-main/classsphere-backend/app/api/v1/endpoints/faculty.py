"""
Faculty console endpoints.

Requires a FACULTY / HOD / ADMIN principal. Attendance overrides are audited in
``attendance_verification_audits`` and rejected once the session is finalized.
"""
from typing import Any, Dict, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.dependencies import AuthenticatedUser, get_authenticated_db_session
from app.core.permissions import require_staff
from app.schemas.dispute import (
    DisputeReviewRequest,
    DisputeReviewResponse,
    DisputeStatusLiteral,
    StaffDisputeDetailResponse,
    StaffDisputeListResponse,
)
from app.schemas.face_detection import ClassroomFaceDetectionResponse
from app.schemas.face_identification import (
    ApplyBiometricIdentificationsRequest,
    ApplyBiometricIdentificationsResponse,
    ClassroomFaceIdentificationResponse,
    IdentificationStatusResponse,
    StartAttendanceSessionRequest,
    StartAttendanceSessionResponse,
)
from app.schemas.timetable import FacultyWeeklyTimetableResponse
from app.services import dispute_service, portal_service, timetable_service
from app.services.classroom_identification_service import classroom_identification_service
from app.services.yolo_face_detector import FaceDetectionError, yolo_face_detector

router = APIRouter(prefix="/faculty", tags=["Faculty Console"])

_UPLOAD_CHUNK_BYTES = 64 * 1024


async def _read_bounded_upload(upload: UploadFile, max_bytes: int) -> bytes:
    """Read an uploaded image incrementally and reject payloads exceeding max_bytes before full buffering."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            max_mb = max_bytes // (1024 * 1024)
            raise FaceDetectionError(
                f"Classroom image exceeds maximum allowed size of {max_mb} MB.",
                code="IMAGE_TOO_LARGE",
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        chunks.append(chunk)
    return b"".join(chunks)


class OverrideRequest(BaseModel):
    record_id: str = Field(..., description="Attendance record UUID")
    status: str = Field(..., description="PRESENT | LATE | UNVERIFIED | ABSENT")
    reason: str = Field(..., min_length=5, max_length=500, description="Audited justification")


@router.get("/today-classes", summary="Faculty classes scheduled today")
async def today_classes(
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.faculty_today_classes(session, user)


@router.get(
    "/timetable",
    response_model=FacultyWeeklyTimetableResponse,
    summary="Read-only weekly published timetable assigned to the authenticated faculty member",
)
async def weekly_timetable(
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> FacultyWeeklyTimetableResponse:
    return await timetable_service.get_faculty_weekly_timetable(session=session, user=user)


@router.get("/dashboard", summary="Faculty dashboard")
async def dashboard(
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.faculty_dashboard(session, user)


@router.get("/daily-overview", summary="Faculty daily overview with activity breakdown")
async def daily_overview(
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.faculty_daily_overview(session, user)


@router.get("/alerts", summary="Active classroom alerts and incidents")
async def alerts(
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.faculty_alerts(session, user)


@router.get("/class-log/{session_id}", summary="Class log for a session")
async def class_log(
    session_id: str,
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.class_log(session, user, session_id)


@router.get("/class-dashboard/{session_id}", summary="Complete class dashboard")
async def class_dashboard(
    session_id: str,
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    detail = await portal_service.attendance_session_detail(session, user, session_id)
    log = await portal_service.class_log(session, user, session_id)
    activity = await portal_service.session_activity_summary(session, user, session_id)
    return {"attendance": detail, "log": log, "activity": activity}


@router.get(
    "/attendance/disputes",
    response_model=StaffDisputeListResponse,
    summary="List attendance disputes for faculty's assigned class sessions",
)
async def list_disputes(
    status_filter: Optional[DisputeStatusLiteral] = Query(
        default=None, alias="status", description="Filter by SUBMITTED | UNDER_REVIEW | ACCEPTED | REJECTED"
    ),
    session_id: Optional[UUID] = Query(default=None, description="Optional class_session_id filter"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: AuthenticatedUser = Depends(require_staff),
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
    summary="Inspect a specific attendance dispute with audit history",
)
async def get_dispute_detail(
    dispute_id: UUID,
    user: AuthenticatedUser = Depends(require_staff),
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
    summary="Transition or resolve an attendance dispute (UNDER_REVIEW, ACCEPTED, REJECTED)",
)
async def review_dispute(
    dispute_id: UUID,
    payload: DisputeReviewRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_staff),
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


@router.post(
    "/attendance/start",
    response_model=StartAttendanceSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Start or open an IN_PROGRESS class attendance session with UNVERIFIED roster records",
)
async def start_attendance(
    payload: StartAttendanceSessionRequest,
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> StartAttendanceSessionResponse:
    result = await portal_service.start_attendance_session(
        session,
        user,
        class_session_id=payload.class_session_id,
        timetable_slot_id=payload.timetable_slot_id,
    )
    return StartAttendanceSessionResponse(**result)


@router.get("/attendance/{session_id}", summary="Attendance session detail with roster")
async def attendance_detail(
    session_id: str,
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.attendance_session_detail(session, user, session_id)


@router.post("/attendance/{session_id}/override", summary="Override an attendance record")
async def override_record(
    session_id: str,
    payload: OverrideRequest,
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.override_attendance_record(
        session, user, session_id, payload.record_id, payload.status, payload.reason
    )


@router.post("/attendance/{session_id}/finalize", summary="Finalize an attendance session")
async def finalize_session(
    session_id: str,
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.finalize_attendance_session(session, user, session_id)


@router.get("/activity/{session_id}", summary="Per-student activity summary for a session")
async def activity_summary(
    session_id: str,
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.session_activity_summary(session, user, session_id)


@router.get("/profile", summary="Authenticated faculty profile and subject allocations")
async def get_profile(
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.get_faculty_profile(session, user)


@router.get("/roster", summary="Read-only assigned class student rosters for the authenticated faculty member")
async def get_assigned_roster(
    user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> Dict[str, Any]:
    return await portal_service.get_faculty_assigned_roster(session, user)


@router.post(
    "/face-detection",
    response_model=ClassroomFaceDetectionResponse,
    status_code=status.HTTP_200_OK,
    summary="Detect faces in a classroom group photograph (Phase 2 YOLO Face)",
)
async def detect_classroom_faces(
    image: UploadFile = File(..., description="Classroom group photograph (JPEG, PNG, or WebP)"),
    confidence_threshold: float = Form(settings.YOLO_FACE_CONF_THRESHOLD, ge=0.1, le=0.95),
    iou_threshold: float = Form(settings.YOLO_FACE_IOU_THRESHOLD, ge=0.1, le=0.9),
    session_id: str = Form(..., description="Active, unfinalized IN_PROGRESS class session UUID"),
    current_user: AuthenticatedUser = Depends(require_staff),
    db_session: AsyncSession = Depends(get_authenticated_db_session),
) -> ClassroomFaceDetectionResponse:
    """
    Detects all visible faces in a classroom photograph using yolov8n-face-lindevs.onnx
    strictly for an owned, active, unfinalized IN_PROGRESS class session and returns
    bounding boxes plus ephemeral OpenCV face crops without identifying students or
    modifying attendance records.
    """
    await portal_service.authorize_active_face_detection_session(db_session, current_user, session_id)
    image_bytes = await _read_bounded_upload(image, settings.CLASSROOM_MAX_IMAGE_BYTES)
    return await run_in_threadpool(
        yolo_face_detector.detect_classroom_faces,
        image_bytes,
        content_type=image.content_type,
        conf_threshold=confidence_threshold,
        iou_threshold=iou_threshold,
    )


@router.get(
    "/face-identification/status",
    response_model=IdentificationStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Read-only readiness, feature flag, and calibration status for Phase 3B identification",
)
async def get_face_identification_status(
    _user: AuthenticatedUser = Depends(require_staff),
) -> IdentificationStatusResponse:
    return classroom_identification_service.get_identification_status()


@router.post(
    "/attendance/{session_id}/apply-identifications",
    response_model=ApplyBiometricIdentificationsResponse,
    status_code=status.HTTP_200_OK,
    summary="Apply faculty-reviewed biometric candidate confirmations as PRESENT without auto-marking ABSENT",
)
async def apply_biometric_identifications(
    session_id: str,
    payload: ApplyBiometricIdentificationsRequest,
    request: Request,
    current_user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> ApplyBiometricIdentificationsResponse:
    client_ip = request.client.host if request.client else None
    result = await portal_service.apply_biometric_identifications(
        session,
        current_user,
        session_id,
        payload.detections,
        ip_address=client_ip,
    )
    return ApplyBiometricIdentificationsResponse(**result)


@router.post(
    "/attendance/{session_id}/identify",
    response_model=ClassroomFaceIdentificationResponse,
    status_code=status.HTTP_200_OK,
    summary="Identify consented enrolled students in an IN_PROGRESS class session photograph (Phase 3B)",
)
async def identify_classroom_students(
    session_id: str,
    request: Request,
    image: UploadFile = File(..., description="Classroom group photograph (JPEG, PNG, or WebP)"),
    current_user: AuthenticatedUser = Depends(require_staff),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> ClassroomFaceIdentificationResponse:
    image_bytes = await _read_bounded_upload(image, settings.CLASSROOM_MAX_IMAGE_BYTES)
    client_ip = request.client.host if request.client else None
    return await classroom_identification_service.identify_session_faces(
        session=session,
        current_user=current_user,
        session_id=session_id,
        image_bytes=image_bytes,
        content_type=image.content_type,
        ip_address=client_ip,
    )
