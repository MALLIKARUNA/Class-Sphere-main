"""
Pydantic schemas for HOD Timetable Management & Faculty Weekly Timetable (Task 3).
"""
from datetime import datetime
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

DayOfWeekLiteral = Literal[
    "MONDAY",
    "TUESDAY",
    "WEDNESDAY",
    "THURSDAY",
    "FRIDAY",
    "SATURDAY",
]
TimetableApprovalStatusLiteral = Literal[
    "DRAFT",
    "SUBMITTED",
    "REJECTED",
    "PUBLISHED",
    "ARCHIVED",
]
TimetableTargetStatusLiteral = Literal[
    "DRAFT",
    "SUBMITTED",
    "REJECTED",
    "ARCHIVED",
]


def minutes_to_hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


class TimetableVersionCreateRequest(BaseModel):
    academic_term: str = Field(..., min_length=2, max_length=32)
    clone_from_version_id: Optional[UUID] = Field(
        default=None,
        description="Optional existing version UUID in this department whose slots will be cloned into the new DRAFT.",
    )

    @model_validator(mode="after")
    def clean_term(self) -> "TimetableVersionCreateRequest":
        cleaned = self.academic_term.strip()
        if len(cleaned) < 2:
            raise ValueError("academic_term must contain at least 2 non-space characters.")
        self.academic_term = cleaned
        return self


class TimetableVersionStatusRequest(BaseModel):
    status: TimetableTargetStatusLiteral
    notes: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def clean_notes(self) -> "TimetableVersionStatusRequest":
        if self.notes is not None:
            stripped = self.notes.strip()
            self.notes = stripped if stripped else None
        return self


class TimetablePublishRequest(BaseModel):
    notes: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def clean_notes(self) -> "TimetablePublishRequest":
        if self.notes is not None:
            stripped = self.notes.strip()
            self.notes = stripped if stripped else None
        return self


class TimetableSlotWriteRequest(BaseModel):
    faculty_id: UUID
    room_id: UUID
    subject_id: UUID
    section_id: UUID
    day_of_week: DayOfWeekLiteral
    start_minute: int = Field(..., ge=0, lt=1440)
    end_minute: int = Field(..., gt=0, le=1440)

    @model_validator(mode="after")
    def validate_range(self) -> "TimetableSlotWriteRequest":
        if self.end_minute <= self.start_minute:
            raise ValueError("end_minute must be strictly greater than start_minute.")
        if (self.end_minute - self.start_minute) < 15:
            raise ValueError("Timetable slot duration must be at least 15 minutes.")
        return self


class TimetableSlotConflictItem(BaseModel):
    conflict_type: Literal["FACULTY", "ROOM", "SECTION"]
    conflicting_slot_id: UUID
    day_of_week: DayOfWeekLiteral
    start_minute: int
    end_minute: int
    start_time: str
    end_time: str
    subject_code: str
    subject_name: str
    section_name: str
    room_number: str
    faculty_name: str


class TimetableVersionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    version_number: int
    academic_term: str
    approval_status: TimetableApprovalStatusLiteral | str
    published_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime
    created_by_user_id: Optional[UUID] = None
    created_by_name: Optional[str] = None
    slot_count: int = 0
    is_editable: bool = False


class TimetableSlotItem(BaseModel):
    id: UUID
    timetable_version_id: UUID
    day_of_week: DayOfWeekLiteral | str
    day_index: int
    start_minute: int
    end_minute: int
    start_time: str
    end_time: str
    subject_id: UUID
    subject_code: str
    subject_name: str
    section_id: UUID
    section_name: str
    room_id: UUID
    room_number: str
    building: str
    faculty_id: UUID
    faculty_name: str
    employee_code: str


class CatalogFacultyItem(BaseModel):
    id: UUID
    full_name: str
    employee_code: str
    designation: str
    max_weekly_hours: int
    is_active: bool


class CatalogClassroomItem(BaseModel):
    id: UUID
    room_number: str
    building: str
    floor: int
    desk_capacity: int
    has_camera: bool
    is_active: bool


class CatalogSubjectItem(BaseModel):
    id: UUID
    code: str
    name: str
    credits: int
    is_active: bool = True


class CatalogSectionItem(BaseModel):
    id: UUID
    name: str
    batch_name: str
    is_active: bool = True


class TimetableCatalog(BaseModel):
    faculty: List[CatalogFacultyItem]
    classrooms: List[CatalogClassroomItem]
    subjects: List[CatalogSubjectItem]
    sections: List[CatalogSectionItem]


class HodTimetableWorkspaceResponse(BaseModel):
    versions: List[TimetableVersionSummary]
    selected_version: Optional[TimetableVersionSummary] = None
    slots: List[TimetableSlotItem]
    catalog: TimetableCatalog


class PublishTimetableResponse(BaseModel):
    published_version: TimetableVersionSummary
    archived_prior_version_id: Optional[UUID] = None
    audit_block_index: int
    audit_ledger_hash: str


class FacultyWeeklyTimetableResponse(BaseModel):
    faculty: CatalogFacultyItem
    published_version: Optional[TimetableVersionSummary] = None
    slots: List[TimetableSlotItem]
    slot_count: int
    total_weekly_minutes: int
