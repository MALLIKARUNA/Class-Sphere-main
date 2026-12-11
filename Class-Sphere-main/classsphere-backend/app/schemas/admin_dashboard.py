"""
Pydantic response schemas for Stage 6 — Institution Admin Dashboard.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.admin import AdminInstitutionResponse

ModernLedgerStatusLiteral = Literal["VERIFIED", "LEGACY_ONLY", "ANOMALY_DETECTED", "EMPTY"]
AuditBlockFormatLiteral = Literal["MODERN", "LEGACY_SEED", "ANOMALY"]
WatchItemSourceLiteral = Literal["SOS", "ALERT", "DISPUTE", "GOVERNANCE"]
DashboardScopeLiteral = Literal["INSTITUTION", "DEPARTMENT"]


class AdminDashboardDepartmentOption(BaseModel):
    """Lightweight verified tenant department entry for scope filtering."""

    id: UUID
    code: str
    name: str
    is_active: bool


class AdminDashboardKpis(BaseModel):
    """
    Aggregated institution (or selected verified department) KPIs.

    Explicitly separates:
    - DISTINCT account counts vs multi-role memberships
    - User account active status vs academic profile status
    - Session attendance capture rate vs student attendance percentage
    - Legacy pre-seeded ledger blocks vs modern SHA-256 chain status
    """

    # Organization
    total_departments: int = 0
    active_departments: int = 0
    inactive_departments: int = 0
    departments_with_published_timetable: int = 0
    departments_without_hod: int = 0

    # Identity & RBAC (COUNT(DISTINCT user.id) for totals; roles may overlap per user)
    total_users: int = 0
    active_users: int = 0
    inactive_users: int = 0
    multi_role_users: int = 0
    unassigned_department_users: int = 0
    non_admin_unassigned_users: int = 0

    admin_role_users: int = 0
    hod_role_users: int = 0
    faculty_role_users: int = 0
    student_role_users: int = 0
    active_admin_role_users: int = 0
    active_hod_role_users: int = 0
    active_faculty_role_users: int = 0
    active_student_role_users: int = 0

    # Academic Profiles (distinct from user account is_active)
    total_faculty_profiles: int = 0
    active_faculty_profiles: int = 0
    inactive_faculty_profiles: int = 0
    total_student_profiles: int = 0
    active_student_profiles: int = 0
    suspended_student_profiles: int = 0
    alumni_student_profiles: int = 0

    # Unprovisioned Active Department Users (excluding immutable demo fixtures, matching Stage 5)
    unprovisioned_students: int = 0
    unprovisioned_faculty: int = 0
    unprovisioned_total: int = 0

    # Academic Structure & Infrastructure
    total_batches: int = 0
    active_batches: int = 0
    total_sections: int = 0
    active_sections: int = 0
    total_subjects: int = 0
    active_subjects: int = 0
    total_classrooms: int = 0
    active_classrooms: int = 0
    camera_classrooms: int = 0

    # Attendance Capture Coverage vs Student Attendance Percentage
    total_class_sessions: int = 0
    conducted_sessions: int = 0
    live_sessions_now: int = 0
    sessions_with_attendance: int = 0
    finalized_sessions: int = 0
    attendance_capture_rate: float = 0.0

    sessions_today: int = 0
    sessions_today_captured: int = 0
    today_attendance_capture_rate: float = 0.0
    today_attendance_records: int = 0
    today_student_attendance_percentage: float = 0.0

    total_attendance_records: int = 0
    present_records: int = 0
    late_records: int = 0
    unverified_records: int = 0
    absent_records: int = 0
    student_attendance_percentage: float = 0.0
    latest_session_date: Optional[date] = None

    # Safety & Disputes
    open_sos_incidents: int = 0
    total_sos_incidents: int = 0
    open_department_alerts: int = 0
    total_department_alerts: int = 0
    pending_attendance_disputes: int = 0
    total_attendance_disputes: int = 0

    # Aggregate Biometric Readiness (no PII, embeddings, keys, or registration IDs)
    biometric_registered_students: int = 0
    biometric_revoked_students: int = 0
    biometric_coverage_percentage: float = 0.0

    # Bounded Recent-Window Audit Summary (full verification deferred to Stage 7)
    total_audit_blocks: int = 0
    sampled_audit_blocks: int = 0
    legacy_seed_blocks_in_sample: int = 0
    modern_blocks_in_sample: int = 0
    modern_verified_blocks_in_sample: int = 0
    modern_anomaly_blocks_in_sample: int = 0
    modern_ledger_status: ModernLedgerStatusLiteral = "EMPTY"


class AdminDashboardTrendPoint(BaseModel):
    """Per-date attendance capture and status distribution across conducted sessions."""

    session_date: date
    total_sessions: int
    captured_sessions: int
    attendance_capture_rate: float
    present_count: int
    late_count: int
    unverified_count: int
    absent_count: int
    total_records: int
    student_attendance_percentage: float


class AdminDashboardDepartmentComparison(BaseModel):
    """Verified per-department operational, cohort, attendance, and ledger comparison."""

    id: UUID
    code: str
    name: str
    is_active: bool
    total_users: int = 0
    active_users: int = 0
    hod_count: int = 0
    faculty_count: int = 0
    student_count: int = 0
    active_faculty_profiles: int = 0
    active_student_profiles: int = 0
    unprovisioned_users: int = 0
    batches_count: int = 0
    sections_count: int = 0
    subjects_count: int = 0
    classrooms_count: int = 0
    camera_classrooms_count: int = 0
    has_published_timetable: bool = False
    published_academic_term: Optional[str] = None
    conducted_sessions: int = 0
    sessions_with_attendance: int = 0
    attendance_capture_rate: float = 0.0
    student_attendance_percentage: float = 0.0
    open_alerts_count: int = 0
    pending_disputes_count: int = 0
    open_sos_count: int = 0
    biometric_registered_count: int = 0
    audit_blocks_total: int = 0
    audit_legacy_seed_blocks_in_sample: int = 0
    audit_modern_blocks_in_sample: int = 0
    audit_modern_status: ModernLedgerStatusLiteral = "EMPTY"


class AdminDashboardWatchItem(BaseModel):
    """Actionable safety incident, dispute, or department governance attention item."""

    id: str
    source: WatchItemSourceLiteral
    department_id: Optional[UUID] = None
    department_code: Optional[str] = None
    code: Optional[str] = None
    severity: str
    status: str
    title: str
    detail: Optional[str] = None
    created_at: Optional[datetime] = None


class AdminDashboardAuditItem(BaseModel):
    """Recent department administrative audit entry from bounded ledger sampling."""

    department_id: UUID
    department_code: str
    block_index: int
    event: Optional[str] = None
    endorsed_by: str
    ledger_hash_preview: str
    block_format: AuditBlockFormatLiteral
    created_at: datetime


class AdminDashboardResponse(BaseModel):
    """Complete read-only payload for the Stage 6 Institution Admin Dashboard."""

    institution: AdminInstitutionResponse
    scope_mode: DashboardScopeLiteral
    selected_department_id: Optional[UUID] = None
    selected_department_code: Optional[str] = None
    selected_department_name: Optional[str] = None
    campus_date: date
    departments: List[AdminDashboardDepartmentOption] = Field(default_factory=list)
    kpis: AdminDashboardKpis
    attendance_trend: List[AdminDashboardTrendPoint] = Field(default_factory=list)
    department_breakdown: List[AdminDashboardDepartmentComparison] = Field(default_factory=list)
    attention_queue: List[AdminDashboardWatchItem] = Field(default_factory=list)
    recent_audits: List[AdminDashboardAuditItem] = Field(default_factory=list)
    audit_governance_note: str
