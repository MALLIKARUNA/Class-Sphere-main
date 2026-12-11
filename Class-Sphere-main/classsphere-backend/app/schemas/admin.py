"""
Pydantic schemas for ClassSphere Admin backend foundation (Task 4, Stage 1).
"""
import re
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

_DOMAIN_PATTERN = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_DEPT_CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,31}$")
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
AdminRoleLiteral = Literal["ADMIN", "HOD", "FACULTY", "STUDENT"]
_ROLE_ORDER: Dict[str, int] = {"ADMIN": 0, "HOD": 1, "FACULTY": 2, "STUDENT": 3}
AuditScopeLiteral = Literal["DEPARTMENT", "INSTITUTION", "NONE"]
ModernLedgerStatusLiteral = Literal["EMPTY", "LEGACY_ONLY", "VERIFIED", "ANOMALY_DETECTED"]


class AdminInstitutionResponse(BaseModel):
    """Serialized institution profile returned to authenticated ADMIN users."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    name: str
    domain: Optional[str] = None
    timezone: str
    is_active: bool
    created_at: datetime
    updated_at: Optional[datetime] = None


class AdminInstitutionMutationResponse(AdminInstitutionResponse):
    """Institution profile update response with institution ledger status."""

    institution_audit_block_index: Optional[int] = None
    institution_audit_ledger_hash: Optional[str] = None
    institution_audit_recorded: bool = False
    audit_scope: AuditScopeLiteral = "NONE"


class AdminInstitutionUpdateRequest(BaseModel):
    """Partial update payload for an institution's mutable profile fields."""

    name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    domain: Optional[str] = Field(default=None, min_length=3, max_length=253)
    timezone: Optional[str] = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminInstitutionUpdateRequest":
        if self.name is not None:
            cleaned_name = self.name.strip()
            if len(cleaned_name) < 2:
                raise ValueError("name must contain at least 2 non-space characters.")
            self.name = cleaned_name

        if self.domain is not None:
            cleaned_domain = self.domain.strip().lower()
            if not _DOMAIN_PATTERN.fullmatch(cleaned_domain):
                raise ValueError("domain must be a valid DNS domain name (e.g. campus.edu).")
            self.domain = cleaned_domain

        if self.timezone is not None:
            cleaned_tz = self.timezone.strip()
            if not cleaned_tz:
                raise ValueError("timezone must not be empty.")
            try:
                ZoneInfo(cleaned_tz)
            except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
                raise ValueError(f"Invalid IANA timezone: {cleaned_tz}") from exc
            self.timezone = cleaned_tz

        if self.name is None and self.domain is None and self.timezone is None:
            raise ValueError(
                "At least one of name, domain, or timezone must be provided."
            )

        return self


def _normalize_department_code(raw: str) -> str:
    cleaned = raw.strip().upper()
    if not _DEPT_CODE_PATTERN.fullmatch(cleaned):
        raise ValueError(
            "code must be 2–32 characters using uppercase letters, numbers, hyphens, or underscores."
        )
    return cleaned


def _normalize_department_name(raw: str) -> str:
    cleaned = raw.strip()
    if len(cleaned) < 2:
        raise ValueError("name must contain at least 2 non-space characters.")
    return cleaned


class AdminDepartmentSummary(BaseModel):
    """Tenant-scoped department record with non-duplicated user role aggregates."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    institution_id: UUID
    code: str
    name: str
    is_active: bool
    users_count: int = 0
    active_users_count: int = 0
    hod_count: int = 0
    faculty_count: int = 0
    student_count: int = 0
    created_at: datetime
    updated_at: Optional[datetime] = None


class AdminDepartmentListResponse(BaseModel):
    """Department directory response including tenant-wide active/inactive totals."""

    departments: List[AdminDepartmentSummary]
    total_count: int
    active_count: int
    inactive_count: int


class AdminDepartmentAuditSummary(BaseModel):
    """Recent cryptographic audit ledger entry within a verified department scope."""

    block_index: int
    payload_hash: str
    ledger_hash: str
    previous_hash: str
    endorsed_by: str
    event: Optional[str] = None
    report_metadata: Dict[str, Any]
    created_at: datetime


class AdminDepartmentDetailResponse(AdminDepartmentSummary):
    """Detailed department view with RLS-enforced resource counts and ledger verification."""

    batches_count: int = 0
    sections_count: int = 0
    subjects_count: int = 0
    classrooms_count: int = 0
    faculty_profiles_count: int = 0
    student_profiles_count: int = 0
    audit_blocks_count: int = 0
    audit_chain_valid: bool = True
    audit_modern_status: ModernLedgerStatusLiteral = "EMPTY"
    audit_legacy_seed_blocks: int = 0
    audit_modern_blocks: int = 0
    recent_audits: List[AdminDepartmentAuditSummary] = Field(default_factory=list)


class AdminDepartmentMutationResponse(AdminDepartmentSummary):
    """Department response returned from create/update with optional appended ledger metadata."""

    audit_block_index: Optional[int] = None
    audit_ledger_hash: Optional[str] = None


class AdminDepartmentCreateRequest(BaseModel):
    """Create payload for adding a new department to the authenticated ADMIN's tenant."""

    code: str = Field(..., min_length=2, max_length=32)
    name: str = Field(..., min_length=2, max_length=255)
    is_active: bool = True

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminDepartmentCreateRequest":
        self.code = _normalize_department_code(self.code)
        self.name = _normalize_department_name(self.name)
        return self


class AdminDepartmentUpdateRequest(BaseModel):
    """Partial update payload for editing department code/name or active status."""

    code: Optional[str] = Field(default=None, min_length=2, max_length=32)
    name: Optional[str] = Field(default=None, min_length=2, max_length=255)
    is_active: Optional[bool] = None

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminDepartmentUpdateRequest":
        if self.code is not None:
            self.code = _normalize_department_code(self.code)
        if self.name is not None:
            self.name = _normalize_department_name(self.name)
        if self.code is None and self.name is None and self.is_active is None:
            raise ValueError(
                "At least one of code, name, or is_active must be provided."
            )
        return self


def _normalize_user_email(raw: str) -> str:
    cleaned = raw.strip().lower()
    if not cleaned or len(cleaned) > 255 or not _EMAIL_PATTERN.fullmatch(cleaned):
        raise ValueError("email must be a valid institutional email address.")
    return cleaned


def _normalize_user_full_name(raw: str) -> str:
    cleaned = raw.strip()
    if len(cleaned) < 2 or len(cleaned) > 255:
        raise ValueError("full_name must be between 2 and 255 non-space characters.")
    return cleaned


def _validate_strong_password(raw: str) -> str:
    if not raw or not raw.strip() or len(raw) < 10 or len(raw) > 128:
        raise ValueError("Password must be between 10 and 128 characters.")
    has_upper = any(ch.isupper() for ch in raw)
    has_lower = any(ch.islower() for ch in raw)
    has_digit = any(ch.isdigit() for ch in raw)
    has_special = any(not ch.isalnum() for ch in raw)
    if not (has_upper and has_lower and has_digit and has_special):
        raise ValueError(
            "Password must include uppercase, lowercase, digit, and special characters."
        )
    return raw


def _validate_and_normalize_roles(roles: List[AdminRoleLiteral]) -> List[AdminRoleLiteral]:
    unique_roles = sorted(set(roles), key=lambda r: _ROLE_ORDER.get(r, 99))
    if not unique_roles:
        raise ValueError("At least one institutional role must be assigned.")
    if "ADMIN" in unique_roles and len(unique_roles) > 1:
        raise ValueError("ADMIN role cannot be combined with department-scoped roles.")
    if "STUDENT" in unique_roles and len(unique_roles) > 1:
        raise ValueError("STUDENT role cannot be combined with staff or ADMIN roles.")
    return unique_roles


class AdminUserFacultyProfileSummary(BaseModel):
    """Read-only RLS-verified summary of a linked faculty_profiles record."""

    id: UUID
    department_id: UUID
    employee_code: str
    designation: str
    max_weekly_hours: int
    is_active: bool


class AdminUserStudentProfileSummary(BaseModel):
    """Read-only RLS-verified summary of a linked student_profiles record."""

    id: UUID
    department_id: UUID
    section_id: UUID
    section_name: Optional[str] = None
    batch_name: Optional[str] = None
    roll_number: str
    enrollment_number: str
    academic_status: str


class AdminUserSummary(BaseModel):
    """Core institutional identity summary (excludes credentials and password hashes)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    institution_id: UUID
    department_id: Optional[UUID] = None
    department_code: Optional[str] = None
    department_name: Optional[str] = None
    email: str
    full_name: str
    roles: List[AdminRoleLiteral]
    is_active: bool
    is_demo_fixture: bool
    academic_profile_mode: Literal["NOT_APPLICABLE", "DEFERRED_TO_STAGE5"]
    created_at: datetime
    updated_at: Optional[datetime] = None


class AdminUserListResponse(BaseModel):
    """Tenant user directory response with active/inactive summary counters."""

    users: List[AdminUserSummary]
    total_count: int
    active_count: int
    inactive_count: int


class AdminUserDetailResponse(AdminUserSummary):
    """Detailed user identity view including RLS-checked academic profile presence."""

    faculty_profile: Optional[AdminUserFacultyProfileSummary] = None
    student_profile: Optional[AdminUserStudentProfileSummary] = None
    profile_provisioning_status: Literal[
        "NOT_APPLICABLE_ADMIN",
        "PROVISIONED",
        "NOT_PROVISIONED_STAGE5",
    ]


class AdminUserMutationResponse(AdminUserSummary):
    """Mutation response returning safe identity fields and Mode B audit status."""

    audit_block_index: Optional[int] = None
    audit_ledger_hash: Optional[str] = None
    audit_recorded: bool = False
    audit_note: Optional[str] = None
    institution_audit_block_index: Optional[int] = None
    institution_audit_ledger_hash: Optional[str] = None
    institution_audit_recorded: bool = False
    audit_scope: AuditScopeLiteral = "NONE"


class AdminUserCreateRequest(BaseModel):
    """Create payload for provisioning a core institutional user account + role(s)."""

    email: str = Field(..., min_length=5, max_length=255)
    full_name: str = Field(..., min_length=2, max_length=255)
    password: str = Field(..., min_length=10, max_length=128)
    roles: List[AdminRoleLiteral] = Field(..., min_length=1)
    department_id: Optional[UUID] = None
    is_active: bool = True

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminUserCreateRequest":
        self.email = _normalize_user_email(self.email)
        self.full_name = _normalize_user_full_name(self.full_name)
        self.password = _validate_strong_password(self.password)
        self.roles = _validate_and_normalize_roles(self.roles)

        if "ADMIN" in self.roles and self.department_id is not None:
            raise ValueError(
                "Institution-wide ADMIN accounts cannot be scoped to a department."
            )
        if "ADMIN" not in self.roles and self.department_id is None:
            raise ValueError(
                "department_id is required for HOD, FACULTY, and STUDENT accounts."
            )
        return self


class AdminUserUpdateRequest(BaseModel):
    """
    Partial update payload for user identity, department association, and active status.
    Distinguishes omitted `department_id` from explicit `null`.
    """

    email: Optional[str] = None
    full_name: Optional[str] = None
    department_id: Optional[UUID] = None
    is_active: Optional[bool] = None

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminUserUpdateRequest":
        updatable = {"email", "full_name", "department_id", "is_active"}
        provided = self.model_fields_set & updatable
        if not provided:
            raise ValueError(
                "At least one of email, full_name, department_id, or is_active must be provided."
            )

        if "email" in self.model_fields_set:
            if self.email is None:
                raise ValueError("email cannot be null.")
            self.email = _normalize_user_email(self.email)

        if "full_name" in self.model_fields_set:
            if self.full_name is None:
                raise ValueError("full_name cannot be null.")
            self.full_name = _normalize_user_full_name(self.full_name)

        if "is_active" in self.model_fields_set and self.is_active is None:
            raise ValueError("is_active cannot be null.")

        return self


class AdminUserRolesUpdateRequest(BaseModel):
    """Role replacement payload for reconciling a user's `user_roles` assignments."""

    roles: List[AdminRoleLiteral] = Field(..., min_length=1)
    department_id: Optional[UUID] = None

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminUserRolesUpdateRequest":
        self.roles = _validate_and_normalize_roles(self.roles)
        if "ADMIN" in self.roles and self.department_id is not None:
            raise ValueError(
                "Institution-wide ADMIN accounts cannot be scoped to a department."
            )
        return self


class AdminUserPasswordResetRequest(BaseModel):
    """Admin password reset payload (Argon2id hashed server-side, never echoed)."""

    new_password: str = Field(..., min_length=10, max_length=128)

    @model_validator(mode="after")
    def validate_password(self) -> "AdminUserPasswordResetRequest":
        self.new_password = _validate_strong_password(self.new_password)
        return self
