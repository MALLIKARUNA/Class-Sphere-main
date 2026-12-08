"""
Pydantic schemas for ClassSphere Admin Stage 5: Academic Management.
"""
import re
from datetime import datetime
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

AcademicStatusLiteral = Literal["ACTIVE", "SUSPENDED", "ALUMNI"]
UnprovisionedRoleFilterLiteral = Literal["STUDENT", "FACULTY", "ALL"]

_SUBJECT_CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._-]{1,31}$")
_PERSON_CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._/-]{0,63}$")


def _clean_text(raw: str, field_name: str, min_len: int, max_len: int) -> str:
    cleaned = raw.strip()
    if len(cleaned) < min_len or len(cleaned) > max_len:
        raise ValueError(
            f"{field_name} must be between {min_len} and {max_len} non-space characters."
        )
    return cleaned


def _normalize_subject_code(raw: str) -> str:
    cleaned = raw.strip().upper()
    if not _SUBJECT_CODE_PATTERN.fullmatch(cleaned):
        raise ValueError(
            "code must be 2–32 characters using uppercase letters, numbers, dots, hyphens, or underscores."
        )
    return cleaned


def _normalize_identifier_code(raw: str, field_name: str, min_len: int = 2) -> str:
    cleaned = raw.strip().upper()
    if len(cleaned) < min_len or len(cleaned) > 64 or not _PERSON_CODE_PATTERN.fullmatch(cleaned):
        raise ValueError(
            f"{field_name} must be {min_len}–64 characters starting with alphanumeric and containing only letters, numbers, '.', '_', '-', or '/'."
        )
    return cleaned


class Stage5AuditMetadata(BaseModel):
    audit_block_index: Optional[int] = None
    audit_ledger_hash: Optional[str] = None
    audit_recorded: bool = False


# ---------------------------------------------------------------------------
# Academic Batches
# ---------------------------------------------------------------------------


class AdminAcademicBatchSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    department_id: UUID
    department_code: str
    department_name: str
    name: str
    start_year: int
    end_year: int
    is_active: bool
    sections_count: int = 0
    active_sections_count: int = 0
    students_count: int = 0
    active_students_count: int = 0
    created_at: datetime
    updated_at: datetime


class AdminAcademicBatchListResponse(BaseModel):
    batches: List[AdminAcademicBatchSummary]
    total_count: int
    active_count: int
    inactive_count: int


class AdminAcademicBatchMutationResponse(AdminAcademicBatchSummary, Stage5AuditMetadata):
    pass


class AdminAcademicBatchCreateRequest(BaseModel):
    department_id: UUID
    name: str = Field(..., min_length=2, max_length=64)
    start_year: int = Field(..., ge=1950, le=2100)
    end_year: int = Field(..., ge=1950, le=2100)
    is_active: bool = True

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminAcademicBatchCreateRequest":
        self.name = _clean_text(self.name, "name", 2, 64)
        if self.end_year < self.start_year:
            raise ValueError("end_year must be greater than or equal to start_year.")
        return self


class AdminAcademicBatchUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=64)
    start_year: Optional[int] = Field(default=None, ge=1950, le=2100)
    end_year: Optional[int] = Field(default=None, ge=1950, le=2100)
    is_active: Optional[bool] = None

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminAcademicBatchUpdateRequest":
        if self.name is not None:
            self.name = _clean_text(self.name, "name", 2, 64)
        if (
            self.start_year is not None
            and self.end_year is not None
            and self.end_year < self.start_year
        ):
            raise ValueError("end_year must be greater than or equal to start_year.")
        if (
            self.name is None
            and self.start_year is None
            and self.end_year is None
            and self.is_active is None
        ):
            raise ValueError(
                "At least one of name, start_year, end_year, or is_active must be provided."
            )
        return self


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


class AdminSectionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    department_id: UUID
    department_code: str
    department_name: str
    batch_id: UUID
    batch_name: str
    batch_is_active: bool
    name: str
    is_active: bool
    students_count: int = 0
    active_students_count: int = 0
    in_progress_sessions_count: int = 0
    created_at: datetime
    updated_at: datetime


class AdminSectionListResponse(BaseModel):
    sections: List[AdminSectionSummary]
    total_count: int
    active_count: int
    inactive_count: int


class AdminSectionMutationResponse(AdminSectionSummary, Stage5AuditMetadata):
    pass


class AdminSectionCreateRequest(BaseModel):
    department_id: UUID
    batch_id: UUID
    name: str = Field(..., min_length=1, max_length=32)
    is_active: bool = True

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminSectionCreateRequest":
        self.name = _clean_text(self.name, "name", 1, 32)
        return self


class AdminSectionUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=32)
    is_active: Optional[bool] = None

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminSectionUpdateRequest":
        if self.name is not None:
            self.name = _clean_text(self.name, "name", 1, 32)
        if self.name is None and self.is_active is None:
            raise ValueError("At least one of name or is_active must be provided.")
        return self


# ---------------------------------------------------------------------------
# Subjects
# ---------------------------------------------------------------------------


class AdminSubjectSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    department_id: UUID
    department_code: str
    department_name: str
    code: str
    name: str
    credits: int
    syllabus_version: str
    is_active: bool
    published_slots_count: int = 0
    created_at: datetime
    updated_at: datetime


class AdminSubjectListResponse(BaseModel):
    subjects: List[AdminSubjectSummary]
    total_count: int
    active_count: int
    inactive_count: int


class AdminSubjectMutationResponse(AdminSubjectSummary, Stage5AuditMetadata):
    pass


class AdminSubjectCreateRequest(BaseModel):
    department_id: UUID
    code: str = Field(..., min_length=2, max_length=32)
    name: str = Field(..., min_length=2, max_length=255)
    credits: int = Field(default=4, ge=1, le=12)
    syllabus_version: str = Field(default="2024-V1", min_length=2, max_length=32)
    is_active: bool = True

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminSubjectCreateRequest":
        self.code = _normalize_subject_code(self.code)
        self.name = _clean_text(self.name, "name", 2, 255)
        self.syllabus_version = _clean_text(self.syllabus_version, "syllabus_version", 2, 32)
        return self


class AdminSubjectUpdateRequest(BaseModel):
    code: Optional[str] = Field(default=None, min_length=2, max_length=32)
    name: Optional[str] = Field(default=None, min_length=2, max_length=255)
    credits: Optional[int] = Field(default=None, ge=1, le=12)
    syllabus_version: Optional[str] = Field(default=None, min_length=2, max_length=32)
    is_active: Optional[bool] = None

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminSubjectUpdateRequest":
        if self.code is not None:
            self.code = _normalize_subject_code(self.code)
        if self.name is not None:
            self.name = _clean_text(self.name, "name", 2, 255)
        if self.syllabus_version is not None:
            self.syllabus_version = _clean_text(self.syllabus_version, "syllabus_version", 2, 32)
        if (
            self.code is None
            and self.name is None
            and self.credits is None
            and self.syllabus_version is None
            and self.is_active is None
        ):
            raise ValueError(
                "At least one of code, name, credits, syllabus_version, or is_active must be provided."
            )
        return self


# ---------------------------------------------------------------------------
# Unprovisioned User Discovery Helper
# ---------------------------------------------------------------------------


class AdminUnprovisionedUserItem(BaseModel):
    user_id: UUID
    email: str
    full_name: str
    department_id: UUID
    department_code: str
    department_name: str
    roles: List[str]
    is_active: bool


class AdminUnprovisionedUsersResponse(BaseModel):
    users: List[AdminUnprovisionedUserItem]
    total_count: int


# ---------------------------------------------------------------------------
# Faculty Profiles
# ---------------------------------------------------------------------------


class AdminFacultyProfileSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    email: str
    full_name: str
    user_is_active: bool
    is_demo_fixture: bool
    department_id: UUID
    department_code: str
    department_name: str
    employee_code: str
    designation: str
    max_weekly_hours: int
    is_active: bool
    published_slots_count: int = 0
    in_progress_sessions_count: int = 0
    created_at: datetime
    updated_at: datetime


class AdminFacultyProfileListResponse(BaseModel):
    faculty_profiles: List[AdminFacultyProfileSummary]
    total_count: int
    active_count: int
    inactive_count: int


class AdminFacultyProfileMutationResponse(AdminFacultyProfileSummary, Stage5AuditMetadata):
    pass


class AdminFacultyProfileCreateRequest(BaseModel):
    department_id: UUID
    user_id: UUID
    employee_code: str = Field(..., min_length=2, max_length=64)
    designation: str = Field(..., min_length=2, max_length=64)
    max_weekly_hours: int = Field(default=16, ge=1, le=40)
    is_active: bool = True

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminFacultyProfileCreateRequest":
        self.employee_code = _normalize_identifier_code(self.employee_code, "employee_code", min_len=2)
        self.designation = _clean_text(self.designation, "designation", 2, 64)
        return self


class AdminFacultyProfileUpdateRequest(BaseModel):
    employee_code: Optional[str] = Field(default=None, min_length=2, max_length=64)
    designation: Optional[str] = Field(default=None, min_length=2, max_length=64)
    max_weekly_hours: Optional[int] = Field(default=None, ge=1, le=40)
    is_active: Optional[bool] = None

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminFacultyProfileUpdateRequest":
        if self.employee_code is not None:
            self.employee_code = _normalize_identifier_code(
                self.employee_code, "employee_code", min_len=2
            )
        if self.designation is not None:
            self.designation = _clean_text(self.designation, "designation", 2, 64)
        if (
            self.employee_code is None
            and self.designation is None
            and self.max_weekly_hours is None
            and self.is_active is None
        ):
            raise ValueError(
                "At least one of employee_code, designation, max_weekly_hours, or is_active must be provided."
            )
        return self


# ---------------------------------------------------------------------------
# Student Profiles
# ---------------------------------------------------------------------------


class AdminStudentProfileSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    email: str
    full_name: str
    user_is_active: bool
    is_demo_fixture: bool
    department_id: UUID
    department_code: str
    department_name: str
    batch_id: UUID
    batch_name: str
    section_id: UUID
    section_name: str
    section_is_active: bool
    roll_number: str
    enrollment_number: str
    academic_status: AcademicStatusLiteral | str
    attendance_records_count: int = 0
    disputes_count: int = 0
    created_at: datetime
    updated_at: datetime


class AdminStudentProfileListResponse(BaseModel):
    student_profiles: List[AdminStudentProfileSummary]
    total_count: int
    active_count: int
    suspended_count: int
    alumni_count: int


class AdminStudentProfileMutationResponse(AdminStudentProfileSummary, Stage5AuditMetadata):
    impact_warnings: List[str] = Field(default_factory=list)


class AdminStudentProfileCreateRequest(BaseModel):
    department_id: UUID
    user_id: UUID
    section_id: UUID
    roll_number: str = Field(..., min_length=1, max_length=64)
    enrollment_number: str = Field(..., min_length=2, max_length=64)
    academic_status: AcademicStatusLiteral = "ACTIVE"

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminStudentProfileCreateRequest":
        self.roll_number = _normalize_identifier_code(self.roll_number, "roll_number", min_len=1)
        self.enrollment_number = _normalize_identifier_code(
            self.enrollment_number, "enrollment_number", min_len=2
        )
        return self


class AdminStudentProfileUpdateRequest(BaseModel):
    section_id: Optional[UUID] = None
    roll_number: Optional[str] = Field(default=None, min_length=1, max_length=64)
    enrollment_number: Optional[str] = Field(default=None, min_length=2, max_length=64)
    academic_status: Optional[AcademicStatusLiteral] = None
    confirm_section_transfer: bool = False
    confirm_roll_number_change: bool = False

    @model_validator(mode="after")
    def validate_and_normalize(self) -> "AdminStudentProfileUpdateRequest":
        if self.roll_number is not None:
            self.roll_number = _normalize_identifier_code(
                self.roll_number, "roll_number", min_len=1
            )
        if self.enrollment_number is not None:
            self.enrollment_number = _normalize_identifier_code(
                self.enrollment_number, "enrollment_number", min_len=2
            )
        if (
            self.section_id is None
            and self.roll_number is None
            and self.enrollment_number is None
            and self.academic_status is None
        ):
            raise ValueError(
                "At least one of section_id, roll_number, enrollment_number, or academic_status must be provided."
            )
        return self
