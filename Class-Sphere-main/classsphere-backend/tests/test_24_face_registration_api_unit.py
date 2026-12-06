"""
Test Suite 24: In-Memory FastAPI Endpoint Tests for Student Face Registration.
Exercises real FastAPI routing, multipart UploadFile parsing, require_student RBAC,
consent enforcement, OpenCV + ArcFace pipeline, AES-256-GCM encryption,
and non-exposure of embeddings without requiring a TCP PostgreSQL connection.
"""
from datetime import datetime, timezone
from types import SimpleNamespace
import uuid

import cv2
import httpx
import numpy as np
import pytest

from app.core.config import settings
from app.core.dependencies import AuthenticatedUser, get_authenticated_db_session, get_current_active_user
from app.main import app
from app.models.biometrics import BiometricConsentAuditLog, StudentFaceRegistration
from app.services.biometric_crypto import decrypt_embedding
from app.services.biometric_pipeline import BiometricPipeline, DetectedFace
from app.services.face_registration_service import FaceRegistrationService


def _make_portrait_jpeg() -> bytes:
    img = np.full((320, 320, 3), (135, 145, 155), dtype=np.uint8)
    cv2.rectangle(img, (80, 70), (240, 250), (175, 165, 160), -1)
    cv2.circle(img, (130, 140), 12, (40, 40, 40), -1)
    cv2.circle(img, (190, 140), 12, (40, 40, 40), -1)
    cv2.line(img, (160, 145), (160, 185), (70, 70, 70), 3)
    cv2.ellipse(img, (160, 210), (26, 10), 0, 0, 180, (55, 55, 55), 3)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


class _FakeResult:
    def __init__(self, mapping_row=None, scalar_obj=None):
        self._mapping_row = mapping_row
        self._scalar_obj = scalar_obj

    def mappings(self):
        return self

    def first(self):
        return self._mapping_row

    def scalar_one_or_none(self):
        return self._scalar_obj


class _InMemoryBiometricSession:
    """Minimal async session double backing StudentFaceRegistration & BiometricConsentAuditLog."""

    def __init__(self, student_row: dict):
        self.student_row = student_row
        self.registration: StudentFaceRegistration | None = None
        self.audit_logs: list[BiometricConsentAuditLog] = []

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if "FROM student_profiles sp" in sql:
            return _FakeResult(mapping_row=self.student_row)
        if "set_config('app.current_student_profile_id'" in sql:
            return _FakeResult()
        if "DELETE FROM student_face_registrations" in sql:
            self.registration = None
            return _FakeResult()
        if "FROM student_face_registrations" in sql:
            if self.registration is None:
                return _FakeResult(mapping_row=None, scalar_obj=None)
            row = {
                "status": self.registration.status,
                "consent_granted": self.registration.consent_granted,
                "consent_version": self.registration.consent_version,
                "consented_at": self.registration.consented_at,
                "model_name": self.registration.model_name,
                "embedding_dim": self.registration.embedding_dim,
                "face_quality_score": self.registration.face_quality_score,
                "created_at": self.registration.created_at,
                "updated_at": self.registration.updated_at,
            }
            return _FakeResult(mapping_row=row, scalar_obj=self.registration)
        return _FakeResult()

    def add(self, obj):
        now = datetime.now(timezone.utc)
        if isinstance(obj, StudentFaceRegistration):
            obj.created_at = obj.created_at or now
            obj.updated_at = obj.updated_at or now
            self.registration = obj
        elif isinstance(obj, BiometricConsentAuditLog):
            self.audit_logs.append(obj)

    async def flush(self):
        return None


class _SingleFaceStubDetector:
    def detect(self, bgr_image: np.ndarray) -> list[DetectedFace]:
        h, w = bgr_image.shape[:2]
        cx, cy = w / 2.0, h / 2.0
        landmarks = np.array(
            [
                [cx - 30.0, cy - 20.0],
                [cx + 30.0, cy - 20.0],
                [cx, cy + 5.0],
                [cx - 22.0, cy + 40.0],
                [cx + 22.0, cy + 40.0],
            ],
            dtype=np.float32,
        )
        return [DetectedFace(bbox=(int(cx - 80), int(cy - 90), 160, 180), confidence=0.98, landmarks_5pt=landmarks)]


@pytest.mark.asyncio
async def test_face_registration_endpoints_end_to_end_in_memory(monkeypatch):
    inst_id = uuid.uuid4()
    dept_id = uuid.uuid4()
    user_id = uuid.uuid4()
    student_id = uuid.uuid4()

    fake_session = _InMemoryBiometricSession(
        {
            "student_id": student_id,
            "roll_number": "24CS-A01",
            "enrollment_number": "ENR-2024-A001",
            "full_name": "Rahul Sharma",
            "section_name": "CSE-A",
        }
    )

    active_principal = SimpleNamespace(
        value=AuthenticatedUser(
            id=user_id,
            email="student@classsphere.edu",
            full_name="Rahul Sharma",
            role="STUDENT",
            institution_id=inst_id,
            department_id=dept_id,
            is_active=True,
        )
    )

    async def _override_user():
        return active_principal.value

    async def _override_db():
        yield fake_session

    stub_pipeline = BiometricPipeline(detector=_SingleFaceStubDetector())
    monkeypatch.setattr(
        "app.api.v1.endpoints.face_registration.face_registration_service.register_face",
        lambda **kwargs: FaceRegistrationService.register_face(**kwargs, pipeline=stub_pipeline),
    )

    app.dependency_overrides[get_current_active_user] = _override_user
    app.dependency_overrides[get_authenticated_db_session] = _override_db

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # 1. Faculty role is rejected with 403 by real require_student guard
            active_principal.value = AuthenticatedUser(
                id=user_id,
                email="faculty@classsphere.edu",
                full_name="Dr. S. Kumar",
                role="FACULTY",
                institution_id=inst_id,
                department_id=dept_id,
                is_active=True,
            )
            forbidden = await client.get("/api/v1/students/face-registration")
            assert forbidden.status_code == 403
            assert forbidden.json()["error"]["code"] == "INSUFFICIENT_ROLE_PERMISSIONS"

            # Restore student principal
            active_principal.value = AuthenticatedUser(
                id=user_id,
                email="student@classsphere.edu",
                full_name="Rahul Sharma",
                role="STUDENT",
                institution_id=inst_id,
                department_id=dept_id,
                is_active=True,
            )

            # 2. Initial status is NOT_REGISTERED
            s0 = await client.get("/api/v1/students/face-registration")
            assert s0.status_code == 200
            assert s0.json()["is_registered"] is False
            assert s0.json()["status"] == "NOT_REGISTERED"
            assert s0.json()["manual_attendance_available"] is True

            # 3. Missing consent is rejected with 400 BIOMETRIC_CONSENT_REQUIRED
            no_consent = await client.post(
                "/api/v1/students/face-registration",
                files={"image": ("face.jpg", _make_portrait_jpeg(), "image/jpeg")},
                data={"consent_accepted": "false", "consent_version": settings.BIOMETRIC_CONSENT_VERSION},
            )
            assert no_consent.status_code == 400
            assert no_consent.json()["error"]["code"] == "BIOMETRIC_CONSENT_REQUIRED"

            # 4. Register face -> OpenCV alignment + real ArcFace ONNX + AES-256-GCM encryption
            reg = await client.post(
                "/api/v1/students/face-registration",
                files={"image": ("face.jpg", _make_portrait_jpeg(), "image/jpeg")},
                data={"consent_accepted": "true", "consent_version": settings.BIOMETRIC_CONSENT_VERSION},
            )
            assert reg.status_code == 200, reg.text
            payload = reg.json()
            assert payload["is_registered"] is True
            assert payload["status"] == "REGISTERED"
            assert payload["embedding_dim"] == 512
            assert payload["student_id"] == str(student_id)
            assert "embedding_ciphertext" not in reg.text.lower()
            assert "encryption_nonce" not in reg.text.lower()

            # Verify stored ciphertext decrypts back to a unit-norm 512-dim ArcFace vector
            assert fake_session.registration is not None
            vec = decrypt_embedding(
                fake_session.registration.embedding_ciphertext,
                fake_session.registration.encryption_nonce,
                institution_id=inst_id,
                student_id=student_id,
                model_name=fake_session.registration.model_name,
            )
            assert vec.shape == (512,)
            assert abs(float(np.linalg.norm(vec)) - 1.0) < 1e-4

            # 5. Re-register updates record and logs RE_REGISTER
            rereg = await client.post(
                "/api/v1/students/face-registration",
                files={"image": ("face2.jpg", _make_portrait_jpeg(), "image/jpeg")},
                data={"consent_accepted": "true", "consent_version": settings.BIOMETRIC_CONSENT_VERSION},
            )
            assert rereg.status_code == 200

            # 6. Delete biometric data -> clears registration & logs DELETE_BIOMETRIC_DATA
            deleted = await client.delete("/api/v1/students/face-registration")
            assert deleted.status_code == 200
            assert deleted.json()["deleted"] is True
            assert deleted.json()["status"] == "NOT_REGISTERED"
            assert deleted.json()["manual_attendance_available"] is True
            assert fake_session.registration is None
            assert [a.action for a in fake_session.audit_logs] == [
                "CONSENT_AND_REGISTER",
                "RE_REGISTER",
                "DELETE_BIOMETRIC_DATA",
            ]
    finally:
        app.dependency_overrides.clear()
