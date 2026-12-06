"""
Pydantic Schemas for Student Face Registration (Phase 1).
Never includes raw biometric embedding vectors or ciphertext in API responses.
"""
from datetime import datetime
from typing import Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field


class FaceRegistrationStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    student_id: UUID
    roll_number: str
    enrollment_number: str
    full_name: str
    section_name: str
    is_registered: bool
    status: str  # NOT_REGISTERED | REGISTERED
    consent_granted: bool
    consent_version: str
    consented_at: Optional[datetime] = None
    model_name: Optional[str] = None
    embedding_dim: Optional[int] = None
    face_quality_score: Optional[float] = None
    registered_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    biometric_engine_ready: bool = Field(
        default=False,
        description="True when both OpenCV YuNet and ArcFace ONNX models are verified ready on the server.",
    )
    yunet_detector_ready: bool = False
    arcface_embedder_ready: bool = False
    execution_provider: str = "CPUExecutionProvider"
    engine_status_message: str = "Biometric engine status unavailable."
    official_attendance_connected: bool = Field(
        default=False,
        description="Official attendance marking requires Phase 3 classroom group verification by faculty.",
    )
    manual_attendance_available: bool = Field(
        default=True,
        description="Students who opt out of biometric registration remain eligible for manual faculty verification.",
    )
    privacy_notice: str = Field(
        default=(
            "Your photograph is processed in memory only to generate an encrypted 512-dimensional facial embedding "
            "linked to your Student ID. The raw photograph is immediately discarded and never stored."
        )
    )


class FaceRegistrationDeleteResponse(BaseModel):
    deleted: bool
    is_registered: bool = False
    status: str = "NOT_REGISTERED"
    message: str
    manual_attendance_available: bool = True
