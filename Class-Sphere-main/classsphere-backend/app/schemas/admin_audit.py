"""
Pydantic schemas for Stage 7 — Governance & Audit APIs.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

AuditScopeFilterLiteral = Literal["ALL", "INSTITUTION", "DEPARTMENT"]
AuditLedgerScopeLiteral = Literal["INSTITUTION", "DEPARTMENT"]
PaginationDirectionLiteral = Literal["next", "prev"]
AuditBlockFormatLiteral = Literal["MODERN", "LEGACY_SEED", "ANOMALY"]
ActorSnapshotStatusLiteral = Literal[
    "IMMUTABLE_SNAPSHOT",
    "PARTIAL_LEGACY_SNAPSHOT",
    "NO_HISTORICAL_SNAPSHOT",
]
LedgerVerifyTargetLiteral = Literal["ALL", "INSTITUTION", "DEPARTMENT"]


class AdminAuditEventItem(BaseModel):
    """Unified governance audit event record preserving immutable actor snapshots."""

    ledger_scope: AuditLedgerScopeLiteral
    row_id: UUID
    institution_id: UUID
    department_id: Optional[UUID] = None
    department_code: Optional[str] = None
    department_name: Optional[str] = None
    block_index: int
    event_type: str
    historical_actor_name: Optional[str] = None
    historical_actor_email: Optional[str] = None
    historical_actor_role: Optional[str] = None
    actor_snapshot_status: ActorSnapshotStatusLiteral
    actor_user_id: Optional[UUID] = None
    target_user_id: Optional[UUID] = None
    target_department_id: Optional[UUID] = None
    block_format: AuditBlockFormatLiteral
    previous_hash: str
    payload_hash: str
    ledger_hash: str
    report_metadata: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class AdminAuditEventsResponse(BaseModel):
    """Bounded cursor-paginated response for unified institution + department audit logs."""

    scope: AuditScopeFilterLiteral
    events: List[AdminAuditEventItem] = Field(default_factory=list)
    total_count: int
    limit: int
    offset_used: Optional[int] = None
    next_cursor: Optional[str] = None
    prev_cursor: Optional[str] = None
    has_more: bool
    has_prev: bool
    biometric_consent_excluded: bool = True
    biometric_exclusion_note: str


class AdminAuditTablePrivilegeReport(BaseModel):
    """Live PostgreSQL catalog ACL and forced-RLS posture for an audit ledger table."""

    table_name: str
    owner: str
    rls_enabled: bool
    rls_forced: bool
    public_grants: List[str] = Field(default_factory=list)
    app_role_grants: List[str] = Field(default_factory=list)
    append_only_verified: bool


class AdminAuditLedgerInventoryItem(BaseModel):
    """Summary inventory item for institution or single department audit ledger."""

    ledger_scope: AuditLedgerScopeLiteral
    department_id: Optional[UUID] = None
    department_code: Optional[str] = None
    department_name: Optional[str] = None
    total_blocks: int = 0
    latest_block_index: Optional[int] = None
    latest_ledger_hash: Optional[str] = None
    latest_created_at: Optional[datetime] = None
    recent_status: str
    legacy_seed_blocks_in_sample: int = 0
    modern_verified_blocks_in_sample: int = 0
    anomaly_blocks_in_sample: int = 0


class AdminAuditLedgersResponse(BaseModel):
    """Inventory of institution and department ledgers plus live PostgreSQL append-only posture."""

    institution_ledger: AdminAuditLedgerInventoryItem
    department_ledgers: List[AdminAuditLedgerInventoryItem] = Field(default_factory=list)
    privilege_posture: List[AdminAuditTablePrivilegeReport] = Field(default_factory=list)
    total_ledgers: int
    total_blocks_across_ledgers: int
    biometric_consent_excluded: bool = True


class AdminAuditVerifyRequest(BaseModel):
    """Explicit full-chain cryptographic verification request."""

    target_scope: LedgerVerifyTargetLiteral = "ALL"
    department_id: Optional[UUID] = None


class AdminAuditVerifyAnomaly(BaseModel):
    """Structured integrity anomaly detected during cryptographic chain verification."""

    block_index: int
    anomaly_code: str
    detail: str


class AdminAuditVerifyLedgerResult(BaseModel):
    """Full-chain verification breakdown for one ledger."""

    ledger_scope: AuditLedgerScopeLiteral
    department_id: Optional[UUID] = None
    department_code: Optional[str] = None
    department_name: Optional[str] = None
    total_blocks: int
    legacy_seed_blocks: int
    modern_blocks: int
    modern_verified_blocks: int
    anomaly_blocks: int
    overall_status: str
    is_integrity_ok: bool
    anomalies: List[AdminAuditVerifyAnomaly] = Field(default_factory=list)


class AdminAuditVerifyResponse(BaseModel):
    """Overall full-chain verification result across requested ledger(s)."""

    verified_at: datetime
    target_scope: LedgerVerifyTargetLiteral
    overall_integrity_ok: bool
    results: List[AdminAuditVerifyLedgerResult] = Field(default_factory=list)


class AdminAttendanceOverrideItem(BaseModel):
    """Department-scoped manual attendance status override audit record."""

    id: UUID
    department_id: UUID
    department_code: str
    department_name: str
    attendance_record_id: UUID
    student_id: UUID
    roll_number: str
    student_name: str
    actor_user_id: Optional[UUID] = None
    actor_name: Optional[str] = None
    actor_email: Optional[str] = None
    old_status: str
    new_status: str
    reason: str
    created_at: datetime


class AdminAttendanceOverridesResponse(BaseModel):
    """Bounded cursor-paginated response for department attendance verification overrides."""

    overrides: List[AdminAttendanceOverrideItem] = Field(default_factory=list)
    total_count: int
    limit: int
    next_cursor: Optional[str] = None
    prev_cursor: Optional[str] = None
    has_more: bool
    has_prev: bool
