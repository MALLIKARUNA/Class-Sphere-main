"""
Student Face Registration Service (Phase 1).
Handles consent enforcement, OpenCV + ArcFace embedding generation, AES-256-GCM encryption,
RLS-scoped PostgreSQL persistence, and biometric data deletion.
"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppException, NotFoundError, PermissionDeniedError
from app.models.biometrics import BiometricConsentAuditLog, StudentFaceRegistration
from app.schemas.face_registration import (
    FaceRegistrationDeleteResponse,
    FaceRegistrationStatusResponse,
)
from app.services.biometric_crypto import encrypt_embedding
from app.services.biometric_pipeline import BiometricPipeline, biometric_pipeline


class FaceRegistrationService:
    """Service managing student facial embedding enrollment and privacy lifecycle."""

    @staticmethod
    async def _resolve_student_context(
        session: AsyncSession,
        user_id: UUID,
        department_id: Optional[UUID],
    ):
        if not department_id:
            raise PermissionDeniedError(
                message="Student user has no assigned department context.",
                code="NO_DEPARTMENT_ASSIGNED",
            )

        stmt = text("""
            SELECT sp.id AS student_id,
                   sp.roll_number,
                   sp.enrollment_number,
                   u.full_name,
                   s.name AS section_name
            FROM student_profiles sp
            JOIN users u ON u.id = sp.user_id
            JOIN sections s ON s.id = sp.section_id
            WHERE sp.user_id = :user_id AND sp.department_id = :dept_id
        """)
        res = await session.execute(stmt, {"user_id": str(user_id), "dept_id": str(department_id)})
        row = res.mappings().first()
        if not row:
            raise NotFoundError(
                message="Student profile record not found for the authenticated user.",
                code="STUDENT_PROFILE_NOT_FOUND",
            )

        await session.execute(
            text("SELECT set_config('app.current_student_profile_id', :stu_id, true)"),
            {"stu_id": str(row["student_id"])},
        )
        return row

    @classmethod
    async def get_registration_status(
        cls,
        session: AsyncSession,
        user_id: UUID,
        department_id: Optional[UUID],
        pipeline: BiometricPipeline = biometric_pipeline,
    ) -> FaceRegistrationStatusResponse:
        student = await cls._resolve_student_context(session, user_id, department_id)
        engine_status = await run_in_threadpool(pipeline.get_engine_status)

        reg_stmt = select(
            StudentFaceRegistration.status,
            StudentFaceRegistration.consent_granted,
            StudentFaceRegistration.consent_version,
            StudentFaceRegistration.consented_at,
            StudentFaceRegistration.model_name,
            StudentFaceRegistration.embedding_dim,
            StudentFaceRegistration.face_quality_score,
            StudentFaceRegistration.created_at,
            StudentFaceRegistration.updated_at,
        ).where(StudentFaceRegistration.student_id == student["student_id"])
        reg_row = (await session.execute(reg_stmt)).mappings().first()

        is_registered = bool(reg_row and reg_row["status"] == "REGISTERED")
        return FaceRegistrationStatusResponse(
            student_id=student["student_id"],
            roll_number=student["roll_number"],
            enrollment_number=student["enrollment_number"],
            full_name=student["full_name"],
            section_name=student["section_name"],
            is_registered=is_registered,
            status=reg_row["status"] if is_registered else "NOT_REGISTERED",
            consent_granted=bool(reg_row["consent_granted"]) if is_registered else False,
            consent_version=reg_row["consent_version"] if is_registered else settings.BIOMETRIC_CONSENT_VERSION,
            consented_at=reg_row["consented_at"] if is_registered else None,
            model_name=reg_row["model_name"] if is_registered else None,
            embedding_dim=reg_row["embedding_dim"] if is_registered else None,
            face_quality_score=float(reg_row["face_quality_score"])
            if is_registered and reg_row["face_quality_score"] is not None
            else None,
            registered_at=reg_row["created_at"] if is_registered else None,
            updated_at=reg_row["updated_at"] if is_registered else None,
            biometric_engine_ready=engine_status.biometric_engine_ready,
            yunet_detector_ready=engine_status.yunet_detector_ready,
            arcface_embedder_ready=engine_status.arcface_embedder_ready,
            execution_provider=engine_status.execution_provider,
            engine_status_message=engine_status.status_message,
            official_attendance_connected=bool(settings.BIOMETRIC_IDENTIFICATION_ENABLED),
        )

    @classmethod
    async def register_face(
        cls,
        session: AsyncSession,
        *,
        user_id: UUID,
        institution_id: UUID,
        department_id: Optional[UUID],
        image_bytes: bytes,
        consent_accepted: bool,
        consent_version: str,
        pipeline: BiometricPipeline = biometric_pipeline,
    ) -> FaceRegistrationStatusResponse:
        if not consent_accepted:
            raise AppException(
                message="Explicit biometric consent is required before facial processing.",
                code="BIOMETRIC_CONSENT_REQUIRED",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        clean_consent_version = (consent_version or "").strip() or settings.BIOMETRIC_CONSENT_VERSION
        student = await cls._resolve_student_context(session, user_id, department_id)
        student_id: UUID = student["student_id"]

        # Process image strictly in memory via OpenCV + ArcFace
        extraction = await run_in_threadpool(pipeline.extract_embedding, image_bytes)

        ciphertext, nonce, key_id = encrypt_embedding(
            extraction.embedding,
            institution_id=institution_id,
            student_id=student_id,
            model_name=extraction.model_name,
        )

        now = datetime.now(timezone.utc)
        existing = (
            await session.execute(
                select(StudentFaceRegistration).where(StudentFaceRegistration.student_id == student_id)
            )
        ).scalar_one_or_none()

        if existing:
            existing.consent_granted = True
            existing.consent_version = clean_consent_version
            existing.consented_at = now
            existing.model_name = extraction.model_name
            existing.embedding_dim = 512
            existing.embedding_ciphertext = ciphertext
            existing.encryption_nonce = nonce
            existing.encryption_key_id = key_id
            existing.face_quality_score = Decimal(str(extraction.quality_score))
            existing.status = "REGISTERED"
            existing.updated_at = now
            action = "RE_REGISTER"
            record = existing
        else:
            record = StudentFaceRegistration(
                institution_id=institution_id,
                department_id=department_id,
                student_id=student_id,
                consent_granted=True,
                consent_version=clean_consent_version,
                consented_at=now,
                model_name=extraction.model_name,
                embedding_dim=512,
                embedding_ciphertext=ciphertext,
                encryption_nonce=nonce,
                encryption_key_id=key_id,
                face_quality_score=Decimal(str(extraction.quality_score)),
                status="REGISTERED",
            )
            session.add(record)
            action = "CONSENT_AND_REGISTER"

        session.add(
            BiometricConsentAuditLog(
                institution_id=institution_id,
                department_id=department_id,
                student_id=student_id,
                actor_user_id=user_id,
                action=action,
                consent_version=clean_consent_version,
                model_name=extraction.model_name,
            )
        )
        await session.flush()

        engine_status = await run_in_threadpool(pipeline.get_engine_status)

        return FaceRegistrationStatusResponse(
            student_id=student_id,
            roll_number=student["roll_number"],
            enrollment_number=student["enrollment_number"],
            full_name=student["full_name"],
            section_name=student["section_name"],
            is_registered=True,
            status="REGISTERED",
            consent_granted=True,
            consent_version=clean_consent_version,
            consented_at=now,
            model_name=extraction.model_name,
            embedding_dim=512,
            face_quality_score=float(extraction.quality_score),
            registered_at=record.created_at or now,
            updated_at=record.updated_at or now,
            biometric_engine_ready=engine_status.biometric_engine_ready,
            yunet_detector_ready=engine_status.yunet_detector_ready,
            arcface_embedder_ready=engine_status.arcface_embedder_ready,
            execution_provider=engine_status.execution_provider,
            engine_status_message=engine_status.status_message,
            official_attendance_connected=bool(settings.BIOMETRIC_IDENTIFICATION_ENABLED),
        )

    @classmethod
    async def delete_registration(
        cls,
        session: AsyncSession,
        *,
        user_id: UUID,
        institution_id: UUID,
        department_id: Optional[UUID],
    ) -> FaceRegistrationDeleteResponse:
        student = await cls._resolve_student_context(session, user_id, department_id)
        student_id: UUID = student["student_id"]

        existing = (
            await session.execute(
                select(StudentFaceRegistration).where(StudentFaceRegistration.student_id == student_id)
            )
        ).scalar_one_or_none()

        if not existing:
            return FaceRegistrationDeleteResponse(
                deleted=False,
                is_registered=False,
                status="NOT_REGISTERED",
                message="No biometric registration is currently stored for your account.",
            )

        consent_version = existing.consent_version
        model_name = existing.model_name
        await session.execute(
            delete(StudentFaceRegistration).where(StudentFaceRegistration.student_id == student_id)
        )
        session.add(
            BiometricConsentAuditLog(
                institution_id=institution_id,
                department_id=department_id,
                student_id=student_id,
                actor_user_id=user_id,
                action="DELETE_BIOMETRIC_DATA",
                consent_version=consent_version,
                model_name=model_name,
            )
        )
        await session.flush()

        return FaceRegistrationDeleteResponse(
            deleted=True,
            is_registered=False,
            status="NOT_REGISTERED",
            message=(
                "Your encrypted facial embedding has been permanently deleted. "
                "Manual faculty attendance verification remains available."
            ),
        )


face_registration_service = FaceRegistrationService()
