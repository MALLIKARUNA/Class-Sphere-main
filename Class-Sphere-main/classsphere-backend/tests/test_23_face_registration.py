"""
Test Suite 23: Student Face Registration (Phase 1 Biometric Enrollment).
Verifies AES-256-GCM embedding encryption, OpenCV validation & alignment,
ArcFace ONNX inference, consent enforcement, RBAC, RLS isolation,
non-exposure of embeddings, and biometric deletion.
"""
import uuid
import cv2
import numpy as np
import pytest
from cryptography.exceptions import InvalidTag

from app.core.security import get_password_hash
from app.services.biometric_crypto import decrypt_embedding, encrypt_embedding
from app.services.biometric_pipeline import (
    ArcFaceEmbedder,
    BiometricPipeline,
    BiometricValidationError,
    DetectedFace,
)
from app.services.face_registration_service import FaceRegistrationService
from app.core.config import BASE_DIR, settings


async def _login_token(async_client, institution_id, email: str, password: str) -> str:
    res = await async_client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": password,
            "institution_id": str(institution_id),
        },
    )
    assert res.status_code == 200, f"Login failed for {email}: {res.text}"
    return res.json()["access_token"]


def _make_jpeg_bytes(width: int = 320, height: int = 320, color=(130, 140, 150)) -> bytes:
    img = np.full((height, width, 3), color, dtype=np.uint8)
    # Add mild texture so Laplacian sharpness > 18 when cropped
    cv2.rectangle(img, (80, 70), (240, 250), (170, 160, 155), -1)
    cv2.circle(img, (130, 140), 12, (40, 40, 40), -1)
    cv2.circle(img, (190, 140), 12, (40, 40, 40), -1)
    cv2.line(img, (160, 145), (160, 185), (70, 70, 70), 3)
    cv2.ellipse(img, (160, 210), (26, 10), 0, 0, 180, (55, 55, 55), 3)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


class _SingleFaceStubDetector:
    """Deterministic single-face detector used to exercise OpenCV alignment + real ArcFace ONNX in API tests."""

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
        return [
            DetectedFace(
                bbox=(int(cx - 80), int(cy - 90), 160, 180),
                confidence=0.98,
                landmarks_5pt=landmarks,
            )
        ]


class _MultiFaceStubDetector:
    def detect(self, bgr_image: np.ndarray) -> list[DetectedFace]:
        single = _SingleFaceStubDetector().detect(bgr_image)[0]
        return [single, single]


def test_biometric_crypto_aes256_gcm_roundtrip_and_aad_binding():
    inst_id = uuid.uuid4()
    stu_id = uuid.uuid4()
    other_stu_id = uuid.uuid4()
    model_name = settings.ARCFACE_MODEL_NAME

    vec = np.linspace(-0.5, 0.5, 512, dtype=np.float32)
    vec = vec / np.linalg.norm(vec)

    ciphertext, nonce, key_id = encrypt_embedding(
        vec,
        institution_id=inst_id,
        student_id=stu_id,
        model_name=model_name,
    )
    assert len(nonce) == 12
    assert key_id == settings.BIOMETRIC_ENCRYPTION_KEY_ID
    assert ciphertext != vec.tobytes()

    recovered = decrypt_embedding(
        ciphertext,
        nonce,
        institution_id=inst_id,
        student_id=stu_id,
        model_name=model_name,
    )
    assert np.allclose(recovered, vec, atol=1e-6)

    # AAD binding prevents cross-student ciphertext swapping
    with pytest.raises(InvalidTag):
        decrypt_embedding(
            ciphertext,
            nonce,
            institution_id=inst_id,
            student_id=other_stu_id,
            model_name=model_name,
        )


def test_arcface_onnx_and_opencv_validation_pipeline():
    # Verify real ArcFace ONNX inference outputs a normalized 512-dim vector
    arcface_path = f"{BASE_DIR}/{settings.ARCFACE_MODEL_PATH}"
    embedder = ArcFaceEmbedder(arcface_path, settings.ARCFACE_MODEL_NAME)
    aligned_112 = np.random.default_rng(42).integers(40, 220, size=(112, 112, 3), dtype=np.uint8)
    embedding = embedder.embed_aligned_face(aligned_112)
    assert embedding.shape == (512,)
    assert embedding.dtype == np.float32
    assert abs(float(np.linalg.norm(embedding)) - 1.0) < 1e-4

    # Verify OpenCV image validation & alignment rejections
    pipeline = BiometricPipeline()
    with pytest.raises(BiometricValidationError) as empty_exc:
        pipeline.extract_embedding(b"")
    assert empty_exc.value.code == "EMPTY_IMAGE"

    with pytest.raises(BiometricValidationError) as fmt_exc:
        pipeline.extract_embedding(b"not-an-image")
    assert fmt_exc.value.code == "INVALID_IMAGE_FORMAT"

    small_bytes = _make_jpeg_bytes(width=80, height=80)
    with pytest.raises(BiometricValidationError) as small_exc:
        pipeline.extract_embedding(small_bytes)
    assert small_exc.value.code == "IMAGE_RESOLUTION_TOO_LOW"

    # Blank solid image has no detectable face via OpenCV YuNet
    blank_img = np.full((320, 320, 3), 120, dtype=np.uint8)
    ok, blank_buf = cv2.imencode(".jpg", blank_img)
    assert ok
    with pytest.raises(BiometricValidationError) as no_face_exc:
        pipeline.extract_embedding(blank_buf.tobytes())
    assert no_face_exc.value.code == "NO_FACE_DETECTED"

    # Multiple faces rejection
    multi_pipeline = BiometricPipeline(detector=_MultiFaceStubDetector(), embedder=embedder)
    with pytest.raises(BiometricValidationError) as multi_exc:
        multi_pipeline.extract_embedding(_make_jpeg_bytes())
    assert multi_exc.value.code == "MULTIPLE_FACES_DETECTED"


@pytest.mark.asyncio
async def test_face_registration_rbac_and_consent_enforcement(async_client, test_tenant):
    fac_token = await _login_token(
        async_client,
        test_tenant["institution_id"],
        test_tenant["faculty_email"],
        test_tenant["test_password"],
    )
    fac_headers = {"Authorization": f"Bearer {fac_token}"}

    # Non-student roles cannot access student face registration endpoints
    for method in ("get", "delete"):
        res = await getattr(async_client, method)("/api/v1/students/face-registration", headers=fac_headers)
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "INSUFFICIENT_ROLE_PERMISSIONS"

    stu_token = await _login_token(
        async_client,
        test_tenant["institution_id"],
        test_tenant["student_email"],
        test_tenant["test_password"],
    )
    stu_headers = {"Authorization": f"Bearer {stu_token}"}

    # Consent must be explicitly granted
    no_consent_res = await async_client.post(
        "/api/v1/students/face-registration",
        headers=stu_headers,
        files={"image": ("face.jpg", _make_jpeg_bytes(), "image/jpeg")},
        data={"consent_accepted": "false", "consent_version": settings.BIOMETRIC_CONSENT_VERSION},
    )
    assert no_consent_res.status_code == 400
    assert no_consent_res.json()["error"]["code"] == "BIOMETRIC_CONSENT_REQUIRED"


@pytest.mark.asyncio
async def test_face_registration_lifecycle_rls_and_non_exposure(
    async_client, test_tenant, migrator_conn, monkeypatch
):
    # Use deterministic 5-landmark detector + real ArcFace ONNX embedder for HTTP roundtrip
    stub_pipeline = BiometricPipeline(detector=_SingleFaceStubDetector())
    monkeypatch.setattr(
        "app.api.v1.endpoints.face_registration.face_registration_service.register_face",
        lambda **kwargs: FaceRegistrationService.register_face(**kwargs, pipeline=stub_pipeline),
    )

    # Provision two isolated students in INST-TEST
    created = []
    for tag in ("FACE1", "FACE2"):
        u_id = uuid.uuid4()
        p_id = uuid.uuid4()
        suffix = uuid.uuid4().hex[:6]
        email = f"{tag.lower()}.{suffix}@test.classsphere.edu"
        pwd_hash = get_password_hash(test_tenant["test_password"])
        with migrator_conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, %s, %s, %s, %s, true, false);
                """,
                (u_id, test_tenant["institution_id"], test_tenant["department_id"], email, f"Student {tag}", pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'STUDENT');", (u_id,))
            cur.execute(
                """
                INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number)
                VALUES (%s, %s, %s, %s, %s, %s);
                """,
                (
                    p_id,
                    u_id,
                    test_tenant["department_id"],
                    test_tenant["section_a_id"],
                    f"{tag}-{suffix}",
                    f"ENR-{tag}-{suffix}",
                ),
            )
        created.append({"user_id": u_id, "student_id": p_id, "email": email})

    stu1, stu2 = created
    token1 = await _login_token(async_client, test_tenant["institution_id"], stu1["email"], test_tenant["test_password"])
    token2 = await _login_token(async_client, test_tenant["institution_id"], stu2["email"], test_tenant["test_password"])
    h1 = {"Authorization": f"Bearer {token1}"}
    h2 = {"Authorization": f"Bearer {token2}"}

    # 1. Initial status is NOT_REGISTERED
    status_res = await async_client.get("/api/v1/students/face-registration", headers=h1)
    assert status_res.status_code == 200
    assert status_res.json()["is_registered"] is False
    assert status_res.json()["status"] == "NOT_REGISTERED"
    assert status_res.json()["manual_attendance_available"] is True

    # 2. Register face with consent
    reg_res = await async_client.post(
        "/api/v1/students/face-registration",
        headers=h1,
        files={"image": ("capture.jpg", _make_jpeg_bytes(), "image/jpeg")},
        data={"consent_accepted": "true", "consent_version": settings.BIOMETRIC_CONSENT_VERSION},
    )
    assert reg_res.status_code == 200, reg_res.text
    reg_data = reg_res.json()
    assert reg_data["is_registered"] is True
    assert reg_data["status"] == "REGISTERED"
    assert reg_data["embedding_dim"] == 512
    assert reg_data["consent_granted"] is True
    assert reg_data["student_id"] == str(stu1["student_id"])

    # Ensure embeddings/ciphertext are NEVER exposed in API responses
    raw_text = reg_res.text.lower()
    assert "embedding_ciphertext" not in raw_text
    assert "encryption_nonce" not in raw_text

    # Normal student endpoints must also not expose biometric data
    prof_res = await async_client.get("/api/v1/students/profile", headers=h1)
    assert prof_res.status_code == 200
    assert "embedding" not in prof_res.text.lower()

    # 3. Verify encrypted row in PostgreSQL and decrypt via AAD
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT embedding_ciphertext, encryption_nonce, model_name, embedding_dim
            FROM student_face_registrations
            WHERE student_id = %s;
            """,
            (stu1["student_id"],),
        )
        db_row = cur.fetchone()
        assert db_row is not None
        assert db_row["embedding_dim"] == 512
        assert len(bytes(db_row["encryption_nonce"])) == 12
        decrypted = decrypt_embedding(
            bytes(db_row["embedding_ciphertext"]),
            bytes(db_row["encryption_nonce"]),
            institution_id=test_tenant["institution_id"],
            student_id=stu1["student_id"],
            model_name=db_row["model_name"],
        )
        assert decrypted.shape == (512,)
        assert abs(float(np.linalg.norm(decrypted)) - 1.0) < 1e-4

        cur.execute(
            "SELECT action FROM biometric_consent_audit_logs WHERE student_id = %s ORDER BY created_at;",
            (stu1["student_id"],),
        )
        assert [r["action"] for r in cur.fetchall()] == ["CONSENT_AND_REGISTER"]

    # 4. RLS isolation: student 2 still sees NOT_REGISTERED
    status2 = await async_client.get("/api/v1/students/face-registration", headers=h2)
    assert status2.status_code == 200
    assert status2.json()["is_registered"] is False

    # 5. Delete registration & confirm removal + audit log
    del_res = await async_client.delete("/api/v1/students/face-registration", headers=h1)
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] is True
    assert del_res.json()["status"] == "NOT_REGISTERED"
    assert del_res.json()["manual_attendance_available"] is True

    after_del = await async_client.get("/api/v1/students/face-registration", headers=h1)
    assert after_del.status_code == 200
    assert after_del.json()["is_registered"] is False

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT 1 FROM student_face_registrations WHERE student_id = %s;", (stu1["student_id"],))
        assert cur.fetchone() is None
        cur.execute(
            "SELECT action FROM biometric_consent_audit_logs WHERE student_id = %s ORDER BY created_at;",
            (stu1["student_id"],),
        )
        assert [r["action"] for r in cur.fetchall()] == ["CONSENT_AND_REGISTER", "DELETE_BIOMETRIC_DATA"]
