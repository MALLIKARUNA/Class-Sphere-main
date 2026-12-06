"""
Pydantic Schemas for Classroom Group Photo Face Detection (Phase 2).
Returns bounding boxes, confidence scores, and ephemeral in-memory crop previews
without identifying students or modifying attendance records.
"""
from typing import List
from pydantic import BaseModel, Field


class BoundingBox(BaseModel):
    x: int = Field(..., ge=0, description="Top-left X pixel coordinate in original image")
    y: int = Field(..., ge=0, description="Top-left Y pixel coordinate in original image")
    width: int = Field(..., ge=1, description="Bounding box width in pixels")
    height: int = Field(..., ge=1, description="Bounding box height in pixels")


class NormalizedBoundingBox(BaseModel):
    x: float = Field(..., ge=0.0, le=1.0)
    y: float = Field(..., ge=0.0, le=1.0)
    width: float = Field(..., gt=0.0, le=1.0)
    height: float = Field(..., gt=0.0, le=1.0)


class DetectedClassroomFace(BaseModel):
    detection_id: str
    bbox: BoundingBox
    normalized_bbox: NormalizedBoundingBox
    confidence: float = Field(..., ge=0.0, le=1.0)
    crop_ref: str
    crop_data_url: str
    crop_width: int = Field(..., ge=1)
    crop_height: int = Field(..., ge=1)


class ClassroomFaceDetectionResponse(BaseModel):
    model_name: str
    execution_provider: str = "CPUExecutionProvider"
    image_width: int = Field(..., ge=1)
    image_height: int = Field(..., ge=1)
    detected_faces_count: int = Field(..., ge=0)
    processing_time_ms: float = Field(..., ge=0.0)
    detections: List[DetectedClassroomFace]
    note: str = (
        "Phase 2 detection only: faces are localized and cropped in memory without student identification "
        "or attendance marking."
    )
