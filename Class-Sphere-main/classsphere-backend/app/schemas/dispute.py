"""
Pydantic schemas for Faculty and HOD attendance dispute review workflows (Task 2).
"""
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

DisputeStatusLiteral = Literal["SUBMITTED", "UNDER_REVIEW", "ACCEPTED", "REJECTED"]
DisputeDecisionLiteral = Literal["UNDER_REVIEW", "ACCEPTED", "REJECTED"]
DisputeAcceptedAttendanceLiteral = Literal["PRESENT", "LATE"]


class DisputeReviewRequest(BaseModel):
    decision: DisputeDecisionLiteral
    resolution_notes: Optional[str] = Field(default=None, max_length=1000)
    attendance_status: Optional[DisputeAcceptedAttendanceLiteral] = Field(
        default=None,
        description="Target attendance status when decision is ACCEPTED (PRESENT or LATE).",
    )

    @model_validator(mode="after")
    def validate_decision_payload(self) -> "DisputeReviewRequest":
        cleaned_notes = self.resolution_notes.strip() if self.resolution_notes is not None else None
        if cleaned_notes == "":
            cleaned_notes = None
        self.resolution_notes = cleaned_notes

        if self.decision in ("ACCEPTED", "REJECTED"):
            if not self.resolution_notes or len(self.resolution_notes) < 5:
                raise ValueError("Resolution notes of at least 5 characters are required when accepting or rejecting a dispute.")
        if self.decision == "ACCEPTED":
            if self.attendance_status is None:
                self.attendance_status = "PRESENT"
        elif self.attendance_status is not None:
            raise ValueError("attendance_status can only be provided when decision is ACCEPTED.")

        return self


class DisputeSummaryCounts(BaseModel):
    submitted: int = 0
    under_review: int = 0
    accepted: int = 0
    rejected: int = 0
    total: int = 0


class DisputeAuditEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    actor_user_id: UUID
    actor_name: Optional[str] = None
    old_status: str
    new_status: str
    reason: str
    created_at: datetime


class StaffDisputeItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    department_id: UUID
    attendance_record_id: UUID
    student_id: UUID
    student_name: str
    roll_number: str
    class_session_id: UUID
    attendance_session_id: UUID
    session_date: str
    scheduled_time: Optional[str] = None
    subject_code: Optional[str] = None
    subject_name: Optional[str] = None
    section_name: Optional[str] = None
    room_number: Optional[str] = None
    assigned_faculty_id: Optional[UUID] = None
    assigned_faculty_name: Optional[str] = None
    status: DisputeStatusLiteral | str
    student_reason: str
    resolution_notes: Optional[str] = None
    dispute_evidence_metadata: Optional[Dict[str, Any]] = None
    reviewed_by_faculty_id: Optional[UUID] = None
    reviewed_by_name: Optional[str] = None
    attendance_status: str
    confidence_score: Optional[float] = None
    manual_override: bool = False
    is_finalized: bool = False
    created_at: datetime
    updated_at: datetime
    resolved_at: Optional[datetime] = None


class StaffDisputeDetailResponse(StaffDisputeItem):
    audit_trail: List[DisputeAuditEntryResponse] = Field(default_factory=list)


class StaffDisputeListResponse(BaseModel):
    items: List[StaffDisputeItem]
    counts: DisputeSummaryCounts


class DisputeReviewResponse(BaseModel):
    dispute: StaffDisputeDetailResponse
    old_attendance_status: str
    new_attendance_status: str
    attendance_counts: Dict[str, int]
    audit_recorded: bool
