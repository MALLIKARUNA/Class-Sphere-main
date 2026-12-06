"""
Biometric Face Registration Models (Phase 1).
Stores encrypted 512-dimensional ArcFace embeddings linked to student_profiles.id
and an append-only consent/deletion audit log.
"""
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Optional
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy import (
    String,
    Integer,
    Boolean,
    LargeBinary,
    Numeric,
    ForeignKey,
    ForeignKeyConstraint,
    CheckConstraint,
    DateTime,
    func,
)
from app.models.base import Base, UUIDPrimaryKeyMixin, TimestampMixin


class StudentFaceRegistration(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "student_face_registrations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["department_id", "student_id"],
            ["student_profiles.department_id", "student_profiles.id"],
            name="fk_face_reg_student_dept",
            ondelete="CASCADE",
        ),
        CheckConstraint("embedding_dim = 512", name="chk_face_reg_embedding_dim"),
        CheckConstraint("octet_length(encryption_nonce) = 12", name="chk_face_reg_nonce_len"),
        CheckConstraint("status IN ('REGISTERED', 'REVOKED')", name="chk_face_reg_status"),
        CheckConstraint("consent_granted IS TRUE", name="chk_face_reg_consent_required"),
    )

    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    department_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("departments.id", ondelete="CASCADE"), nullable=False, index=True
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, index=True
    )
    consent_granted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    consent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    consented_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    model_name: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_dim: Mapped[int] = mapped_column(Integer, default=512, nullable=False)
    embedding_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encryption_nonce: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encryption_key_id: Mapped[str] = mapped_column(String(32), nullable=False)
    face_quality_score: Mapped[Optional[Decimal]] = mapped_column(Numeric(5, 4), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="REGISTERED", nullable=False)


class BiometricConsentAuditLog(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "biometric_consent_audit_logs"
    __table_args__ = (
        CheckConstraint(
            "action IN ('CONSENT_AND_REGISTER', 'RE_REGISTER', 'DELETE_BIOMETRIC_DATA')",
            name="chk_biometric_audit_action",
        ),
    )

    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="CASCADE"), nullable=False
    )
    department_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("departments.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("student_profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(48), nullable=False)
    consent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp(), nullable=False
    )
