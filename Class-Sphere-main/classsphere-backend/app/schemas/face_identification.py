"""
Pydantic Schemas for Classroom Student Identification (Phase 3B).

Returns human-review candidate identification proposals (MATCHED / UNCERTAIN / UNKNOWN)
without exposing biometric embeddings, ciphertexts, nonces, keys, or redundant crop images,
and without modifying attendance records.
"""
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.face_detection import BoundingBox, NormalizedBoundingBox

IdentificationOutcome = Literal["MATCHED", "UNCERTAIN", "UNKNOWN"]
CalibrationStatus = Literal["PROVISIONAL_UNVALIDATED", "CALIBRATED"]
AlignmentStatus = Literal[
    "ALIGNED",
    "FACE_TOO_SMALL",
    "INVALID_FACE_GEOMETRY",
    "LANDMARKS_UNAVAILABLE",
    "IMAGE_TOO_BLURRY",
    "ALIGNMENT_FAILED",
]


class IdentificationStatusResponse(BaseModel):
    identification_enabled: bool
    thresholds_calibrated: bool
    calibration_status: CalibrationStatus
    yolo_detector_ready: bool
    yunet_detector_ready: bool
    arcface_embedder_ready: bool
    execution_provider: str = "CPUExecutionProvider"
    status_message: str


class IdentificationThresholds(BaseModel):
    yolo_confidence_threshold: float
    yolo_iou_threshold: float
    match_threshold: float
    uncertain_threshold: float
    ambiguity_margin: float
    column_competition_margin: float


class IdentificationCandidate(BaseModel):
    student_id: UUID
    full_name: str
    roll_number: str
    similarity_score: float


class MatchedStudentResult(BaseModel):
    student_id: UUID
    full_name: str
    roll_number: str
    enrollment_number: str
    similarity_score: float
    margin_to_second: Optional[float] = None


class IdentifiedClassroomFace(BaseModel):
    detection_id: str
    bbox: BoundingBox
    normalized_bbox: NormalizedBoundingBox
    detection_confidence: float = Field(..., ge=0.0, le=1.0)
    alignment_status: AlignmentStatus
    face_quality_score: Optional[float] = None
    outcome: IdentificationOutcome
    reason_code: str
    matched_student: Optional[MatchedStudentResult] = None
    candidates: List[IdentificationCandidate] = Field(default_factory=list)


class IdentificationSummary(BaseModel):
    total_enrolled: int = Field(..., ge=0)
    registered_consented_count: int = Field(..., ge=0)
    detected_faces_count: int = Field(..., ge=0)
    aligned_faces_count: int = Field(..., ge=0)
    matched_count: int = Field(..., ge=0)
    uncertain_count: int = Field(..., ge=0)
    unknown_count: int = Field(..., ge=0)


class ClassroomFaceIdentificationResponse(BaseModel):
    class_session_id: UUID
    subject_code: str
    subject_name: str
    section_name: str
    session_status: str
    identification_enabled: bool
    calibration_status: CalibrationStatus
    attendance_modified: bool = False
    detector_model: str
    alignment_model: str = "yunet-2023mar-onnx"
    recognition_model: str
    execution_provider: str = "CPUExecutionProvider"
    image_width: int = Field(..., ge=1)
    image_height: int = Field(..., ge=1)
    processing_time_ms: float = Field(..., ge=0.0)
    thresholds: IdentificationThresholds
    summary: IdentificationSummary
    detections: List[IdentifiedClassroomFace]
    note: str = (
        "Phase 3B identification proposals only: faculty must review matches and uncertainties manually. "
        "No attendance records were created or modified."
    )
