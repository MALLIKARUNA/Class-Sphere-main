"""
Student Face Registration API Endpoints (Phase 1).
Strictly scoped to authenticated STUDENT principals under PostgreSQL RLS.
Never exposes biometric embeddings or stores raw photographs.
"""
from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.dependencies import AuthenticatedUser, get_authenticated_db_session
from app.core.permissions import require_student
from app.schemas.face_registration import (
    FaceRegistrationDeleteResponse,
    FaceRegistrationStatusResponse,
)
from app.services.face_registration_service import face_registration_service

router = APIRouter(prefix="/students/face-registration", tags=["Student Face Registration"])


@router.get(
    "",
    response_model=FaceRegistrationStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Student Face Registration Status",
)
async def get_face_registration_status(
    current_user: AuthenticatedUser = Depends(require_student),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> FaceRegistrationStatusResponse:
    """Returns registration status and consent metadata without exposing biometric vectors."""
    return await face_registration_service.get_registration_status(
        session=session,
        user_id=current_user.id,
        department_id=current_user.department_id,
    )


@router.post(
    "",
    response_model=FaceRegistrationStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Register or Update Student Facial Embedding",
)
async def register_student_face(
    image: UploadFile = File(..., description="Captured front-facing photograph (JPEG or PNG)"),
    consent_accepted: bool = Form(..., description="Explicit student consent for biometric processing"),
    consent_version: str = Form(settings.BIOMETRIC_CONSENT_VERSION),
    current_user: AuthenticatedUser = Depends(require_student),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> FaceRegistrationStatusResponse:
    """
    Processes a captured face image in memory via OpenCV + ArcFace, encrypts the 512-dim embedding
    with AES-256-GCM, links it to student_profiles.id, and discards raw image bytes immediately.
    """
    image_bytes = await image.read()
    return await face_registration_service.register_face(
        session=session,
        user_id=current_user.id,
        institution_id=current_user.institution_id,
        department_id=current_user.department_id,
        image_bytes=image_bytes,
        consent_accepted=consent_accepted,
        consent_version=consent_version,
    )


@router.delete(
    "",
    response_model=FaceRegistrationDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete Stored Student Facial Embedding",
)
async def delete_student_face_registration(
    current_user: AuthenticatedUser = Depends(require_student),
    session: AsyncSession = Depends(get_authenticated_db_session),
) -> FaceRegistrationDeleteResponse:
    """Deletes the authenticated student's encrypted facial embedding and logs revocation."""
    return await face_registration_service.delete_registration(
        session=session,
        user_id=current_user.id,
        institution_id=current_user.institution_id,
        department_id=current_user.department_id,
    )
