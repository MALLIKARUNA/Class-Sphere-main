"""
Domain 8: Governance Models
Canonical Table 24: administrative_audit_ledger
Canonical Table 25: notifications
"""
import uuid
from datetime import datetime
from typing import Optional
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from app.models.base import Base, UUIDPrimaryKeyMixin

class AdministrativeAuditLedger(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "administrative_audit_ledger"
    __table_args__ = (
        UniqueConstraint("department_id", "block_index", name="uq_dept_ledger_block"),
    )

    department_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("departments.id", ondelete="CASCADE"), nullable=False, index=True
    )
    endorsed_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True
    )
    block_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    previous_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    ledger_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    report_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp(), nullable=False
    )


class InstitutionAuditLedger(Base, UUIDPrimaryKeyMixin):
    """Canonical Table 29: tenant-scoped append-only institution admin audit ledger."""

    __tablename__ = "institution_audit_ledger"
    __table_args__ = (
        ForeignKeyConstraint(
            ["institution_id", "actor_user_id"],
            ["users.institution_id", "users.id"],
            name="fk_inst_ledger_actor_tenant",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["institution_id", "target_user_id"],
            ["users.institution_id", "users.id"],
            name="fk_inst_ledger_target_user_tenant",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["institution_id", "target_department_id"],
            ["departments.institution_id", "departments.id"],
            name="fk_inst_ledger_target_dept_tenant",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("institution_id", "block_index", name="uq_inst_ledger_block"),
        UniqueConstraint("ledger_hash", name="uq_inst_ledger_hash"),
        CheckConstraint("block_index >= 1", name="chk_inst_ledger_block_positive"),
        CheckConstraint("actor_role IN ('ADMIN')", name="chk_inst_ledger_actor_role"),
        CheckConstraint(
            "char_length(previous_hash) = 64 AND char_length(payload_hash) = 64 AND char_length(ledger_hash) = 64",
            name="chk_inst_ledger_hash_lengths",
        ),
        Index(
            "idx_inst_ledger_tenant_created",
            "institution_id",
            "created_at",
            "block_index",
            "id",
        ),
        Index("idx_inst_ledger_tenant_event", "institution_id", "event_type"),
        Index("idx_inst_ledger_actor", "actor_user_id"),
    )

    institution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("institutions.id", ondelete="RESTRICT"), nullable=False
    )
    actor_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    actor_email: Mapped[str] = mapped_column(String(255), nullable=False)
    actor_full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    block_index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    previous_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    ledger_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    target_department_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    report_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp(), nullable=False
    )


class Notification(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint("category IN ('ATTENDANCE', 'INCIDENT', 'SYSTEM', 'TIMETABLE')", name="chk_notification_category"),
    )

    recipient_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role_target: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp(), nullable=False
    )
