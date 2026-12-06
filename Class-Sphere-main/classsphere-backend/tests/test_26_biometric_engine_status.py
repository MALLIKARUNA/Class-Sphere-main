"""
Test Suite 26: Read-Only Biometric Engine Readiness & Registration Status (Option 1).
Verifies:
- Real YuNet + ArcFace model availability probe (biometric_engine_ready=True)
- Unavailable model handling (missing YuNet / missing ArcFace -> biometric_engine_ready=False)
- Registered student + backend available
- Unregistered student + backend available
- Zero embedding exposure & official_attendance_connected=False
- No 1:1 verification endpoint added in this milestone
"""
from datetime import datetime, timezone
from decimal import Decimal
import uuid

import pytest

from app.core.config import settings
from app.main import app
from app.models.biometrics import StudentFaceRegistration
from app.services import face_registration_service as fr_module
from app.services.biometric_pipeline import (
    ArcFaceEmbedder,
    BiometricPipeline,
    OpenCVYuNetDetector,
)
from app.services.face_registration_service import FaceRegistrationService


class _FakeResult:
    def __init__(self, mapping_row=None):
        self._mapping_row = mapping_row

    def mappings(self):
        return self

    def first(self):
        return self._mapping_row


class _InMemoryStatusSession:
    def __init__(self, student_row: dict, reg_row: dict | None):
        self.student_row = student_row
        self.reg_row = reg_row

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if "FROM student_profiles sp" in sql:
            return _FakeResult(mapping_row=self.student_row)
        if "set_config('app.current_student_profile_id'" in sql:
            return _FakeResult()
        if "FROM student_face_registrations" in sql:
            return _FakeResult(mapping_row=self.reg_row)
        return _FakeResult()


def _drive_no_io(coro):
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    raise AssertionError("Coroutine unexpectedly suspended on I/O")


def test_biometric_engine_readiness_real_models_and_missing_models():
    # 1. Real YuNet + ArcFace weights installed in .models/
    real_pipeline = BiometricPipeline()
    status = real_pipeline.get_engine_status()
    assert status.yunet_detector_ready is True
    assert status.arcface_embedder_ready is True
    assert status.biometric_engine_ready is True
    assert status.execution_provider == "CPUExecutionProvider"

    # 2. Missing YuNet detector
    missing_yunet = BiometricPipeline(
        detector=OpenCVYuNetDetector(".models/does_not_exist_yunet.onnx"),
        embedder=real_pipeline._embedder,
    )
    st_no_yunet = missing_yunet.get_engine_status()
    assert st_no_yunet.yunet_detector_ready is False
    assert st_no_yunet.arcface_embedder_ready is True
    assert st_no_yunet.biometric_engine_ready is False
    assert "YuNet" in st_no_yunet.status_message

    # 3. Missing ArcFace embedder
    missing_arc = BiometricPipeline(
        detector=real_pipeline._detector,
        embedder=ArcFaceEmbedder(".models/does_not_exist_arcface.onnx", settings.ARCFACE_MODEL_NAME),
    )
    st_no_arc = missing_arc.get_engine_status()
    assert st_no_arc.yunet_detector_ready is True
    assert st_no_arc.arcface_embedder_ready is False
    assert st_no_arc.biometric_engine_ready is False
    assert "ArcFace" in st_no_arc.status_message

    # 4. Both unavailable
    missing_both = BiometricPipeline(
        detector=OpenCVYuNetDetector(".models/missing_y.onnx"),
        embedder=ArcFaceEmbedder(".models/missing_a.onnx", settings.ARCFACE_MODEL_NAME),
    )
    st_both = missing_both.get_engine_status()
    assert st_both.yunet_detector_ready is False
    assert st_both.arcface_embedder_ready is False
    assert st_both.biometric_engine_ready is False


def test_registration_status_registered_unregistered_and_engine_unavailable(monkeypatch):
    async def _sync_threadpool(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(fr_module, "run_in_threadpool", _sync_threadpool)

    user_id = uuid.uuid4()
    dept_id = uuid.uuid4()
    student_id = uuid.uuid4()
    student_row = {
        "student_id": student_id,
        "roll_number": "24CS-A01",
        "enrollment_number": "ENR-2024-A001",
        "full_name": "Rahul Sharma",
        "section_name": "CSE-A",
    }

    real_pipeline = BiometricPipeline()

    # Scenario 1: Unregistered student + backend engine available
    unreg_session = _InMemoryStatusSession(student_row=student_row, reg_row=None)
    unreg_res = _drive_no_io(
        FaceRegistrationService.get_registration_status(
            session=unreg_session,
            user_id=user_id,
            department_id=dept_id,
            pipeline=real_pipeline,
        )
    )
    assert unreg_res.is_registered is False
    assert unreg_res.status == "NOT_REGISTERED"
    assert unreg_res.biometric_engine_ready is True
    assert unreg_res.yunet_detector_ready is True
    assert unreg_res.arcface_embedder_ready is True
    assert unreg_res.official_attendance_connected is False
    assert unreg_res.manual_attendance_available is True

    # Scenario 2: Registered student + backend engine available
    now = datetime.now(timezone.utc)
    reg_session = _InMemoryStatusSession(
        student_row=student_row,
        reg_row={
            "status": "REGISTERED",
            "consent_granted": True,
            "consent_version": settings.BIOMETRIC_CONSENT_VERSION,
            "consented_at": now,
            "model_name": settings.ARCFACE_MODEL_NAME,
            "embedding_dim": 512,
            "face_quality_score": Decimal("0.9123"),
            "created_at": now,
            "updated_at": now,
        },
    )
    reg_res = _drive_no_io(
        FaceRegistrationService.get_registration_status(
            session=reg_session,
            user_id=user_id,
            department_id=dept_id,
            pipeline=real_pipeline,
        )
    )
    assert reg_res.is_registered is True
    assert reg_res.status == "REGISTERED"
    assert reg_res.embedding_dim == 512
    assert reg_res.biometric_engine_ready is True
    assert reg_res.official_attendance_connected is False
    assert "embedding_ciphertext" not in reg_res.model_dump_json().lower()

    # Scenario 3: Backend biometric engine unavailable
    broken_pipeline = BiometricPipeline(
        detector=OpenCVYuNetDetector(".models/missing_yunet.onnx"),
        embedder=ArcFaceEmbedder(".models/missing_arcface.onnx", settings.ARCFACE_MODEL_NAME),
    )
    unavail_res = _drive_no_io(
        FaceRegistrationService.get_registration_status(
            session=reg_session,
            user_id=user_id,
            department_id=dept_id,
            pipeline=broken_pipeline,
        )
    )
    assert unavail_res.is_registered is True
    assert unavail_res.biometric_engine_ready is False
    assert unavail_res.yunet_detector_ready is False
    assert unavail_res.arcface_embedder_ready is False
    assert unavail_res.official_attendance_connected is False


def test_no_verify_endpoint_added_in_option1():
    paths = app.openapi()["paths"]
    assert "/api/v1/students/face-registration" in paths
    assert "/api/v1/students/face-registration/verify" not in paths
