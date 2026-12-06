"""
Test Suite 25: Classroom Group Photo Face Detection (Phase 2 YOLO Face).
Verifies letterbox preprocessing, [1, 5, 8400] tensor postprocessing, NMS,
coordinate rescaling, OpenCV face crop extraction, image validation errors,
staff-only RBAC enforcement, and OpenAPI registration.
"""
import base64
import uuid

import cv2
import numpy as np
import pytest

from app.core.config import settings
from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import PermissionDeniedError
from app.core.permissions import require_staff
from app.main import app
from app.services.yolo_face_detector import FaceDetectionError, YoloFaceDetector


def _make_classroom_test_image(width: int = 1280, height: int = 720) -> bytes:
    img = np.full((height, width, 3), (180, 185, 190), dtype=np.uint8)
    # Draw three distinct face-like regions (large front, medium mid-row, small back-row)
    for (cx, cy, r) in [(320, 360, 75), (720, 340, 48), (1040, 290, 26)]:
        cv2.circle(img, (cx, cy), r, (165, 150, 140), -1)
        cv2.circle(img, (cx - r // 3, cy - r // 4), max(3, r // 8), (35, 35, 35), -1)
        cv2.circle(img, (cx + r // 3, cy - r // 4), max(3, r // 8), (35, 35, 35), -1)
        cv2.ellipse(img, (cx, cy + r // 3), (max(5, r // 3), max(2, r // 7)), 0, 0, 180, (60, 50, 50), 2)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def _run_no_io_coro(coro):
    """Drives a pure async function with no socket I/O synchronously (sandbox-safe)."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    raise AssertionError("Expected coroutine to complete without suspending on I/O")


def test_yolo_letterbox_nms_coordinate_rescaling_and_face_cropping():
    img_bytes = _make_classroom_test_image(1280, 720)
    bgr = YoloFaceDetector.decode_and_validate_image(img_bytes, content_type="image/jpeg")
    blob, meta = YoloFaceDetector.preprocess_letterbox(bgr, input_size=640)

    assert blob.shape == (1, 3, 640, 640)
    assert blob.dtype == np.float32
    assert 0.0 <= float(blob.min()) <= float(blob.max()) <= 1.0
    # 1280x720 -> scale = 0.5, new_w = 640, new_h = 360, pad_left = 0, pad_top = 140
    assert pytest.approx(meta.scale, abs=1e-4) == 0.5
    assert meta.pad_left == 0
    assert meta.pad_top == 140

    # Construct a [1, 5, 8400] YOLOv8-face output tensor:
    # 1) Front face at (320, 360, 150, 150) -> in 640x640 letterbox: cx=160, cy=180+140=320, w=75, h=75
    # 2) Duplicate overlapping box near front face (should be suppressed by NMS)
    # 3) Small back-row face at (1040, 290, 52, 52) -> letterbox: cx=520, cy=145+140=285, w=26, h=26
    # 4) Low confidence false positive (0.20 < 0.45, should be filtered out)
    raw = np.zeros((1, 5, 8400), dtype=np.float32)
    raw[0, :, 0] = [160.0, 320.0, 75.0, 75.0, 0.94]
    raw[0, :, 1] = [162.0, 321.0, 74.0, 74.0, 0.81]
    raw[0, :, 2] = [520.0, 285.0, 26.0, 26.0, 0.78]
    raw[0, :, 3] = [360.0, 310.0, 40.0, 40.0, 0.20]

    boxes = YoloFaceDetector.postprocess_detections(
        raw_output=raw,
        meta=meta,
        orig_width=1280,
        orig_height=720,
        conf_threshold=0.45,
        iou_threshold=0.45,
    )
    assert len(boxes) == 2

    # First box (highest confidence 0.94): expected around x=245, y=285, w=150, h=150
    x1, y1, w1, h1, c1 = boxes[0]
    assert abs(x1 - 245) <= 2
    assert abs(y1 - 285) <= 2
    assert abs(w1 - 150) <= 2
    assert abs(h1 - 150) <= 2
    assert c1 == pytest.approx(0.94, abs=1e-3)

    # Second box (small back-row face 0.78): expected around x=1014, y=264, w=52, h=52
    x2, y2, w2, h2, c2 = boxes[1]
    assert abs(x2 - 1014) <= 2
    assert abs(y2 - 264) <= 2
    assert abs(w2 - 52) <= 2
    assert abs(h2 - 52) <= 2
    assert c2 == pytest.approx(0.78, abs=1e-3)

    # Verify OpenCV face crop extraction & JPEG data URLs
    detections = YoloFaceDetector.extract_face_crops(bgr, boxes)
    assert len(detections) == 2
    assert detections[0].detection_id == "face-01"
    assert detections[0].crop_ref == "crop-01"
    assert detections[0].crop_data_url.startswith("data:image/jpeg;base64,")
    assert 0.0 <= detections[0].normalized_bbox.x <= 1.0
    assert 0.0 < detections[0].normalized_bbox.width <= 1.0

    # Decode crop back via OpenCV to verify valid JPEG crop bytes
    crop_b64 = detections[0].crop_data_url.split(",", 1)[1]
    crop_arr = np.frombuffer(base64.b64decode(crop_b64), dtype=np.uint8)
    decoded_crop = cv2.imdecode(crop_arr, cv2.IMREAD_COLOR)
    assert decoded_crop is not None
    assert decoded_crop.shape[1] == detections[0].crop_width
    assert decoded_crop.shape[0] == detections[0].crop_height


def test_yolo_image_validation_rejections():
    with pytest.raises(FaceDetectionError) as empty_exc:
        YoloFaceDetector.decode_and_validate_image(b"")
    assert empty_exc.value.code == "EMPTY_IMAGE"

    with pytest.raises(FaceDetectionError) as type_exc:
        YoloFaceDetector.decode_and_validate_image(b"abc", content_type="application/pdf")
    assert type_exc.value.code == "UNSUPPORTED_IMAGE_TYPE"

    with pytest.raises(FaceDetectionError) as invalid_exc:
        YoloFaceDetector.decode_and_validate_image(b"not-a-valid-image", content_type="image/jpeg")
    assert invalid_exc.value.code == "INVALID_IMAGE_FORMAT"

    tiny_bytes = _make_classroom_test_image(80, 80)
    with pytest.raises(FaceDetectionError) as res_exc:
        YoloFaceDetector.decode_and_validate_image(tiny_bytes, content_type="image/jpeg")
    assert res_exc.value.code == "IMAGE_RESOLUTION_TOO_LOW"

    oversized_bytes = b"x" * (settings.CLASSROOM_MAX_IMAGE_BYTES + 1)
    with pytest.raises(FaceDetectionError) as size_exc:
        YoloFaceDetector.decode_and_validate_image(oversized_bytes, content_type="image/jpeg")
    assert size_exc.value.code == "IMAGE_TOO_LARGE"
    assert size_exc.value.status_code == 413


def test_yolo_detector_with_mocked_onnx_session_returns_structured_response(monkeypatch):
    detector = YoloFaceDetector(model_path=".models/yolov8n-face-lindevs.onnx")

    class _FakeSession:
        def run(self, _output_names, _feed):
            raw = np.zeros((1, 5, 8400), dtype=np.float32)
            raw[0, :, 0] = [160.0, 320.0, 75.0, 75.0, 0.91]
            raw[0, :, 1] = [360.0, 310.0, 48.0, 48.0, 0.87]
            return [raw]

    monkeypatch.setattr(detector, "_ensure_session", lambda: (_FakeSession(), "images", "output0"))

    res = detector.detect_classroom_faces(
        _make_classroom_test_image(1280, 720),
        content_type="image/jpeg",
    )
    assert res.model_name == settings.YOLO_FACE_MODEL_NAME
    assert res.execution_provider == "CPUExecutionProvider"
    assert res.image_width == 1280
    assert res.image_height == 720
    assert res.detected_faces_count == 2
    assert res.processing_time_ms >= 0.0
    assert [d.detection_id for d in res.detections] == ["face-01", "face-02"]


def test_faculty_face_detection_rbac_and_openapi_registration():
    # Confirm OpenAPI route registration & POST method
    paths = app.openapi()["paths"]
    assert "/api/v1/faculty/face-detection" in paths
    assert "post" in paths["/api/v1/faculty/face-detection"]

    # Verify require_staff rejects STUDENT with 403 INSUFFICIENT_ROLE_PERMISSIONS
    student_user = AuthenticatedUser(
        id=uuid.uuid4(),
        email="student@classsphere.edu",
        full_name="Rahul Sharma",
        role="STUDENT",
        institution_id=uuid.uuid4(),
        department_id=uuid.uuid4(),
        is_active=True,
    )
    with pytest.raises(PermissionDeniedError) as exc:
        _run_no_io_coro(require_staff(current_user=student_user))
    assert exc.value.status_code == 403
    assert exc.value.code == "INSUFFICIENT_ROLE_PERMISSIONS"

    faculty_user = AuthenticatedUser(
        id=uuid.uuid4(),
        email="faculty@classsphere.edu",
        full_name="Dr. S. Kumar",
        role="FACULTY",
        institution_id=uuid.uuid4(),
        department_id=uuid.uuid4(),
        is_active=True,
    )
    assert _run_no_io_coro(require_staff(current_user=faculty_user)) == faculty_user
