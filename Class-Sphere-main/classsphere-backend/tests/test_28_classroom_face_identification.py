"""
Test Suite 28: Phase 3B Classroom Student Identification, Assignment & Benchmarks.

Covers:
1. Default feature flag gating (BIOMETRIC_IDENTIFICATION_ENABLED=False -> 503),
   provisional calibration guard (BIOMETRIC_THRESHOLDS_CALIBRATED=False -> zero MATCHED),
   and Settings validators.
2. Aspect-preserving ROI resizing bounds & cap enforcement.
3. Exact rectangular Kuhn-Munkres (Hungarian) 1:1 optimality, deterministic tie-handling,
   and real wall-clock runtime benchmarks on (15x50, 45x60, 80x100).
4. Classification rules: MATCHED, UNCERTAIN (AMBIGUOUS_MARGIN, BELOW_MATCH_THRESHOLD,
   PROVISIONAL_CALIBRATION_ONLY, BIPARTITE_COMPETITION, COLUMN_COMPETITION_AMBIGUOUS),
   and UNKNOWN, including winner & loser behavior under column competition.
5. YuNet full-resolution affine alignment -> ArcFace embedding + failure modes + buffer zeroing.
6. Endpoint RBAC, server-derived session/section lookup, ignored client overrides,
   no nested begin/commit, no set_class_session_context on denied requests,
   malformed/tampered biometric template resilience, non-exposure of sensitive payloads,
   and live PostgreSQL Migration 0011 RLS end-to-end verification under an isolated tenant.
"""
from __future__ import annotations

import itertools
import json
import time
import uuid
from types import SimpleNamespace

import cv2
import httpx
import numpy as np
import pytest
from pydantic import ValidationError
from sqlalchemy import text

from app.core.config import Settings, settings
from app.core.dependencies import (
    AuthenticatedUser,
    get_authenticated_db_session,
    get_current_active_user,
)
from app.core.security import get_password_hash
from app.main import app
from app.services.biometric_crypto import encrypt_embedding
from app.services.biometric_pipeline import ARCFACE_DST_POINTS, DetectedFace
from app.services.classroom_identification_service import (
    AuthorizedGalleryStudent,
    ClassroomIdentificationService,
    _zero_array,
    classify_assigned_faces,
    classroom_identification_service,
    compute_roi_resize_dimensions,
    solve_rectangular_hungarian,
)
from tests.conftest import purge_institution_records


def _make_patterned_classroom_image(
    width: int = 640,
    height: int = 480,
    *,
    blur_sigma: float = 0.0,
) -> bytes:
    """Create a valid high-contrast JPEG image containing textured regions for face boxes."""
    img = np.full((height, width, 3), (125, 130, 140), dtype=np.uint8)
    rng = np.random.default_rng(12345)

    # High-contrast facial patterns at two fixed boxes so aligned patches have non-zero texture.
    for (cx, cy) in ((200, 220), (430, 220)):
        noise = rng.integers(-25, 25, size=(160, 140, 3), dtype=np.int16)
        patch = np.clip(165 + noise, 0, 255).astype(np.uint8)
        img[cy - 80 : cy + 80, cx - 70 : cx + 70] = patch
        cv2.circle(img, (cx - 24, cy - 18), 9, (35, 35, 35), -1)
        cv2.circle(img, (cx + 24, cy - 18), 9, (35, 35, 35), -1)
        cv2.line(img, (cx, cy - 12), (cx, cy + 16), (60, 60, 60), 3)
        cv2.ellipse(img, (cx, cy + 36), (22, 8), 0, 0, 180, (45, 45, 45), 3)

    if blur_sigma > 0.0:
        img = cv2.GaussianBlur(img, (31, 31), blur_sigma)

    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    assert ok
    return buf.tobytes()


def _make_aligned_112_from_box(
    image_bytes: bytes,
    box_center: tuple[int, int] = (200, 220),
) -> np.ndarray:
    """Warp the synthetic face box identically to Phase 3B full-image YuNet->ArcFace alignment."""
    bgr = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert bgr is not None
    cx, cy = box_center
    src_pts = np.array(
        [
            [cx - 24, cy - 18],
            [cx + 24, cy - 18],
            [cx, cy + 10],
            [cx - 18, cy + 36],
            [cx + 18, cy + 36],
        ],
        dtype=np.float32,
    )
    affine_m, _ = cv2.estimateAffinePartial2D(src_pts, ARCFACE_DST_POINTS, method=cv2.LMEDS)
    assert affine_m is not None
    return cv2.warpAffine(bgr, affine_m, (112, 112), flags=cv2.INTER_LINEAR)


def _student(idx: int) -> AuthorizedGalleryStudent:
    return AuthorizedGalleryStudent(
        student_id=uuid.UUID(f"00000000-0000-0000-0000-{idx:012d}"),
        full_name=f"Student {idx}",
        roll_number=f"R{idx:03d}",
        enrollment_number=f"EN{idx:04d}",
    )


def _fake_yolo_session_for_boxes(boxes_xywhc: list[tuple[float, float, float, float, float]], width: int = 640, height: int = 480):
    """Build a minimal ONNXRuntime-shaped YOLO stub outputting exact letterboxed boxes."""
    input_size = settings.YOLO_FACE_INPUT_SIZE
    scale = min(input_size / width, input_size / height)
    pad_w = (input_size - width * scale) / 2.0
    pad_h = (input_size - height * scale) / 2.0

    raw = np.zeros((1, 5, 8400), dtype=np.float32)
    for idx, (x, y, w, h, conf) in enumerate(boxes_xywhc):
        cx = (x + w / 2.0) * scale + pad_w
        cy = (y + h / 2.0) * scale + pad_h
        raw[0, 0, idx] = cx
        raw[0, 1, idx] = cy
        raw[0, 2, idx] = w * scale
        raw[0, 3, idx] = h * scale
        raw[0, 4, idx] = conf

    class _StubYoloSession:
        def get_providers(self):
            return ["CPUExecutionProvider"]

        def run(self, _outputs, _inputs):
            return [raw]

    return _StubYoloSession(), "images", "output0"


def _scrub_check_no_sensitive_fields(payload_dict: dict) -> None:
    serialized = json.dumps(payload_dict)
    for forbidden in (
        "embedding",
        "embedding_ciphertext",
        "encryption_nonce",
        "encryption_key_id",
        "crop_data_url",
        "raw_vector",
        "plaintext",
    ):
        assert forbidden not in serialized, f"Sensitive or banned field leaked in response: {forbidden}"


# ---------------------------------------------------------------------------
# 1. Config, Thresholds & ROI Resizing Unit Tests
# ---------------------------------------------------------------------------

def test_phase3b_config_defaults_and_validators():
    """BIOMETRIC_IDENTIFICATION_ENABLED & BIOMETRIC_THRESHOLDS_CALIBRATED default to False."""
    fresh = Settings()
    assert fresh.BIOMETRIC_IDENTIFICATION_ENABLED is False
    assert fresh.BIOMETRIC_THRESHOLDS_CALIBRATED is False

    with pytest.raises(ValidationError):
        Settings(BIOMETRIC_UNCERTAIN_THRESHOLD=0.70, BIOMETRIC_MATCH_THRESHOLD=0.50)

    with pytest.raises(ValidationError):
        Settings(YOLO_FACE_CONF_THRESHOLD=0.05)

    with pytest.raises(ValidationError):
        Settings(YOLO_FACE_IOU_THRESHOLD=0.95)


def test_roi_resize_preserves_aspect_and_respects_caps():
    """Small ROIs upscale to min>=160 preserving aspect; extreme aspects cap at BIOMETRIC_MAX_ROI_DIM."""
    # Small square face 40x40 -> upscaled 4x to 160x160
    w, h, scale = compute_roi_resize_dimensions(40, 40, min_dim=160, max_dim=640)
    assert (w, h) == (160, 160)
    assert scale == pytest.approx(4.0)

    # Extreme aspect 40x300: 4x would make height=1200 > 640 -> capped so long side == 640
    w2, h2, _ = compute_roi_resize_dimensions(40, 300, min_dim=160, max_dim=640)
    assert h2 == 640
    assert w2 == round(40 * (640 / 300))
    assert max(w2, h2) <= 640

    # Normal ROI 240x280 -> unchanged
    w3, h3, scale3 = compute_roi_resize_dimensions(240, 280, min_dim=160, max_dim=640)
    assert (w3, h3) == (240, 280)
    assert scale3 == 1.0

    # Oversized ROI 800x600 -> scaled down proportionally so max side == 640
    w4, h4, _ = compute_roi_resize_dimensions(800, 600, min_dim=160, max_dim=640)
    assert (w4, h4) == (640, 480)


# ---------------------------------------------------------------------------
# 2. Rectangular Kuhn-Munkres (Hungarian) Optimality, Determinism & Benchmarks
# ---------------------------------------------------------------------------

def _bruteforce_best_assignment_weight(score_matrix: np.ndarray, tau_uncertain: float) -> float:
    f, g = score_matrix.shape
    best = 0.0
    cols = list(range(g)) + [-1] * f
    for perm in set(itertools.permutations(cols, f)):
        used_students = [c for c in perm if c >= 0]
        if len(used_students) != len(set(used_students)):
            continue
        total = 0.0
        valid = True
        for r, c in enumerate(perm):
            if c >= 0:
                if score_matrix[r, c] < tau_uncertain:
                    valid = False
                    break
                total += float(score_matrix[r, c])
        if valid and total > best:
            best = total
    return best


def test_rectangular_hungarian_matches_bruteforce_and_is_deterministic():
    """Verify exact maximum-weight optimality across F < G, F == G, F > G and tie stability."""
    assert solve_rectangular_hungarian(np.empty((0, 4), dtype=np.float32), 0.30) == {}
    assert solve_rectangular_hungarian(np.empty((4, 0), dtype=np.float32), 0.30) == {}

    rng = np.random.default_rng(7)
    for f, g in ((3, 4), (4, 3), (4, 4)):
        mat = rng.uniform(0.10, 0.90, size=(f, g)).astype(np.float64)
        sol = solve_rectangular_hungarian(mat, 0.30)
        assert len(set(sol.values())) == len(sol)  # strict 1:1 injectivity
        sol_weight = sum(float(mat[r, c]) for r, c in sol.items())
        for r, c in sol.items():
            assert mat[r, c] >= 0.30
        bf_weight = _bruteforce_best_assignment_weight(mat, 0.30)
        assert sol_weight == pytest.approx(bf_weight, abs=1e-9)

    # Exact score tie: row 0 must win col 0 deterministically across repeated invocations.
    tied = np.array([[0.72, 0.10], [0.72, 0.10]], dtype=np.float64)
    first = solve_rectangular_hungarian(tied, 0.30)
    for _ in range(5):
        assert solve_rectangular_hungarian(tied, 0.30) == first
    assert first == {0: 0}


def test_rectangular_hungarian_benchmark(capsys):
    """Benchmark actual solver execution times at classroom dimensions."""
    rng = np.random.default_rng(99)
    timings_ms: dict[str, float] = {}
    for f, g in ((15, 50), (45, 60), (80, 100)):
        mat = rng.uniform(0.05, 0.90, size=(f, g)).astype(np.float32)
        t0 = time.perf_counter()
        sol = solve_rectangular_hungarian(mat, 0.30)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        timings_ms[f"{f}x{g}"] = round(elapsed_ms, 2)
        assert len(set(sol.values())) == len(sol)
        assert elapsed_ms < 2000.0  # generous regression guard only

    print("HUNGARIAN_BENCHMARK_MS:", timings_ms)
    captured = capsys.readouterr()
    assert "HUNGARIAN_BENCHMARK_MS" in captured.out


# ---------------------------------------------------------------------------
# 3. Outcome Classification, Provisional Guard & Column Competition
# ---------------------------------------------------------------------------

def test_classification_provisional_never_emits_matched_and_calibrated_rules():
    """Enforce provisional cap, calibrated MATCHED, row margin, column competition, and UNKNOWN."""
    students = [_student(1), _student(2), _student(3)]

    # Clear match on S1 (0.85 vs 0.25)
    clear_scores = np.array([[0.85, 0.25, 0.10]], dtype=np.float64)

    prov = classify_assigned_faces(
        clear_scores,
        students,
        match_threshold=0.45,
        uncertain_threshold=0.30,
        ambiguity_margin=0.08,
        column_competition_margin=0.08,
        thresholds_calibrated=False,
    )
    assert prov[0].outcome == "UNCERTAIN"
    assert prov[0].reason_code == "PROVISIONAL_CALIBRATION_ONLY"
    assert prov[0].matched_student is None
    assert len(prov[0].candidates) == 1
    assert prov[0].candidates[0].student_id == students[0].student_id

    cal = classify_assigned_faces(
        clear_scores,
        students,
        match_threshold=0.45,
        uncertain_threshold=0.30,
        ambiguity_margin=0.08,
        column_competition_margin=0.08,
        thresholds_calibrated=True,
    )
    assert cal[0].outcome == "MATCHED"
    assert cal[0].reason_code == "MATCH_CONFIRMED"
    assert cal[0].matched_student is not None
    assert cal[0].matched_student.student_id == students[0].student_id
    assert cal[0].matched_student.margin_to_second == pytest.approx(0.60, abs=1e-4)

    # Single student gallery (G=1): margin_to_second is None and still matches if calibrated.
    single_cal = classify_assigned_faces(
        np.array([[0.70]], dtype=np.float64),
        [students[0]],
        match_threshold=0.45,
        uncertain_threshold=0.30,
        ambiguity_margin=0.08,
        column_competition_margin=0.08,
        thresholds_calibrated=True,
    )
    assert single_cal[0].outcome == "MATCHED"
    assert single_cal[0].matched_student.margin_to_second is None

    # Column competition: Face 0 (0.62) and Face 1 (0.58) both target S1 (gap 0.04 < 0.08).
    # BOTH winner (COLUMN_COMPETITION_AMBIGUOUS) and loser (BIPARTITE_COMPETITION) stay UNCERTAIN!
    col_comp = classify_assigned_faces(
        np.array(
            [
                [0.62, 0.12, 0.10],
                [0.58, 0.11, 0.10],
            ],
            dtype=np.float64,
        ),
        students,
        match_threshold=0.45,
        uncertain_threshold=0.30,
        ambiguity_margin=0.08,
        column_competition_margin=0.08,
        thresholds_calibrated=True,
    )
    assert col_comp[0].outcome == "UNCERTAIN"
    assert col_comp[0].reason_code == "COLUMN_COMPETITION_AMBIGUOUS"
    assert col_comp[1].outcome == "UNCERTAIN"
    assert col_comp[1].reason_code == "BIPARTITE_COMPETITION"

    # Displaced second-choice prevention: Face 0 wins S1 (0.85); Face 1 preferred S1 (0.50 > 0.48)
    # so Hungarian gives Face 1 S2 (0.48), which MUST stay UNCERTAIN (BIPARTITE_COMPETITION).
    displaced = classify_assigned_faces(
        np.array(
            [
                [0.85, 0.46, 0.10],
                [0.50, 0.48, 0.10],
            ],
            dtype=np.float64,
        ),
        students,
        match_threshold=0.45,
        uncertain_threshold=0.30,
        ambiguity_margin=0.08,
        column_competition_margin=0.08,
        thresholds_calibrated=True,
    )
    assert displaced[0].outcome == "MATCHED"
    assert displaced[0].matched_student.student_id == students[0].student_id
    assert displaced[1].outcome == "UNCERTAIN"
    assert displaced[1].reason_code == "BIPARTITE_COMPETITION"
    assert displaced[1].matched_student is None

    # Row ambiguity + below match threshold + unknown face
    mixed = classify_assigned_faces(
        np.array(
            [
                [0.60, 0.56, 0.10],  # row 0 -> S1 (0.60), gap 0.04 < 0.08 -> AMBIGUOUS_MARGIN
                [0.10, 0.05, 0.37],  # row 1 -> S3 (0.37) < 0.45 -> BELOW_MATCH_THRESHOLD
                [0.21, 0.18, 0.10],  # row 2 -> < 0.30 uncertain_threshold -> UNKNOWN
            ],
            dtype=np.float64,
        ),
        students,
        match_threshold=0.45,
        uncertain_threshold=0.30,
        ambiguity_margin=0.08,
        column_competition_margin=0.08,
        thresholds_calibrated=True,
    )
    assert mixed[0].outcome == "UNCERTAIN" and mixed[0].reason_code == "AMBIGUOUS_MARGIN"
    assert mixed[1].outcome == "UNCERTAIN" and mixed[1].reason_code == "BELOW_MATCH_THRESHOLD"
    assert mixed[2].outcome == "UNKNOWN" and mixed[2].reason_code == "BELOW_UNCERTAIN_THRESHOLD"
    assert mixed[2].candidates == []

    # Empty gallery -> UNKNOWN (EMPTY_GALLERY)
    empty_gal = classify_assigned_faces(
        np.empty((1, 0), dtype=np.float64),
        [],
        match_threshold=0.45,
        uncertain_threshold=0.30,
        ambiguity_margin=0.08,
        column_competition_margin=0.08,
        thresholds_calibrated=True,
    )
    assert empty_gal[0].outcome == "UNKNOWN"
    assert empty_gal[0].reason_code == "EMPTY_GALLERY"
    assert empty_gal[0].candidates == []


# ---------------------------------------------------------------------------
# 4. Full-Image YuNet Alignment, Real ArcFace & Buffer Cleanup
# ---------------------------------------------------------------------------

def test_alignment_pipeline_failure_modes_and_real_arcface_warp():
    """Verify FACE_TOO_SMALL, LANDMARKS_UNAVAILABLE, IMAGE_TOO_BLURRY, and full-image warp->ArcFace."""
    svc = ClassroomIdentificationService()
    yunet, embedder = svc._ensure_recognition_models()

    sharp_bytes = _make_patterned_classroom_image(640, 480, blur_sigma=0.0)
    sharp_bgr = cv2.imdecode(np.frombuffer(sharp_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    blurry_bytes = _make_patterned_classroom_image(640, 480, blur_sigma=9.0)
    blurry_bgr = cv2.imdecode(np.frombuffer(blurry_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)

    # 1. Too small
    res_small = svc._align_and_embed_yolo_face(sharp_bgr, (100, 100, 16, 16), yunet, embedder)
    assert res_small.alignment_status == "FACE_TOO_SMALL"
    assert res_small.embedding is None

    # 2. Blank uniform corner -> LANDMARKS_UNAVAILABLE
    blank_bgr = np.full((320, 320, 3), 120, dtype=np.uint8)
    res_nolm = svc._align_and_embed_yolo_face(blank_bgr, (80, 80, 100, 100), yunet, embedder)
    assert res_nolm.alignment_status == "LANDMARKS_UNAVAILABLE"

    # Deterministic ROI YuNet double returning clean 5pt landmarks for synthetic box (200, 220)
    class _StubYunet:
        def detect(self, roi_img: np.ndarray):
            rh, rw = roi_img.shape[:2]
            lm = np.array(
                [
                    [rw * 0.40, rh * 0.42],
                    [rw * 0.60, rh * 0.42],
                    [rw * 0.50, rh * 0.53],
                    [rw * 0.42, rh * 0.65],
                    [rw * 0.58, rh * 0.65],
                ],
                dtype=np.float32,
            )
            return [DetectedFace(bbox=(int(rw * 0.14), int(rh * 0.14), int(rw * 0.72), int(rh * 0.72)), confidence=0.95, landmarks_5pt=lm)]

    # 3. Real blur gate rejection on blurred classroom photo
    res_blur = svc._align_and_embed_yolo_face(blurry_bgr, (130, 140, 140, 160), _StubYunet(), embedder)
    assert res_blur.alignment_status == "IMAGE_TOO_BLURRY"
    assert res_blur.face_quality_score is not None and res_blur.face_quality_score < settings.BIOMETRIC_CLASSROOM_MIN_SHARPNESS
    assert res_blur.embedding is None

    # 4. Real full-image warp + ArcFace embedding extraction on sharp textured box
    res_ok = svc._align_and_embed_yolo_face(sharp_bgr, (130, 140, 140, 160), _StubYunet(), embedder)
    assert res_ok.alignment_status == "ALIGNED"
    assert res_ok.embedding is not None
    assert res_ok.embedding.shape == (512,)
    assert np.linalg.norm(res_ok.embedding) == pytest.approx(1.0, abs=1e-3)
    _zero_array(res_ok.embedding)
    assert np.all(res_ok.embedding == 0.0)


def test_zero_array_handles_readonly_and_cleanup():
    writable = np.ones((8,), dtype=np.float32)
    readonly = np.ones((8,), dtype=np.float32)
    readonly.setflags(write=False)
    _zero_array(writable)
    _zero_array(readonly)  # must not raise
    _zero_array(None)
    assert np.all(writable == 0.0)


# ---------------------------------------------------------------------------
# 5. FastAPI Endpoint Security, Guards & Transaction Reuse (In-Memory)
# ---------------------------------------------------------------------------

class _SpyResult:
    def __init__(self, *, first_row=None, all_rows=None, scalar_val=None):
        self._first = first_row
        self._all = all_rows or []
        self._scalar = scalar_val

    def mappings(self):
        return self

    def first(self):
        return self._first

    def all(self):
        return self._all

    def scalar_one(self):
        return self._scalar


class _SpyAuthSession:
    """AsyncSession test double verifying single-tx reuse, zero mutations, and conditional RLS binding."""

    def __init__(
        self,
        *,
        faculty_profile_id=None,
        sess_row=None,
        total_enrolled=0,
        gallery_rows=None,
    ):
        self.faculty_profile_id = faculty_profile_id
        self.sess_row = sess_row
        self.total_enrolled = total_enrolled
        self.gallery_rows = gallery_rows or []
        self.set_class_session_calls: list[str] = []
        self.sql_log: list[str] = []

    def in_transaction(self) -> bool:
        return True

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        self.sql_log.append(sql)
        if "app.current_class_session_id" in sql:
            bound = next(iter((params or {}).values()), None)
            self.set_class_session_calls.append(str(bound))
            return _SpyResult()
        if "FROM faculty_profiles" in sql:
            row = {"faculty_profile_id": self.faculty_profile_id} if self.faculty_profile_id else None
            return _SpyResult(first_row=row)
        if "FROM class_sessions cs" in sql:
            return _SpyResult(first_row=self.sess_row)
        if "SELECT COUNT(*) AS total_enrolled" in sql:
            return _SpyResult(scalar_val=self.total_enrolled)
        if "FROM student_face_registrations sfr" in sql:
            return _SpyResult(all_rows=self.gallery_rows)
        raise AssertionError(f"Unexpected SQL executed: {sql}")

    async def begin(self):
        raise AssertionError("Nested begin() is forbidden!")

    async def begin_nested(self):
        raise AssertionError("Savepoint begin_nested() is forbidden!")

    async def commit(self):
        raise AssertionError("Service must not commit request transaction!")

    async def rollback(self):
        raise AssertionError("Service must not rollback request transaction!")


@pytest.mark.asyncio
async def test_endpoint_status_disabled_flag_and_rbac_isolation(monkeypatch):
    """Verify status route, 503 disabled default, FACULTY-only guard, and zero session RLS leak."""
    inst_id = uuid.uuid4()
    dept_id = uuid.uuid4()
    fac_user_id = uuid.uuid4()
    fac_profile_id = uuid.uuid4()
    session_id = uuid.uuid4()
    section_id = uuid.uuid4()

    spy_db = _SpyAuthSession(
        faculty_profile_id=fac_profile_id,
        sess_row={
            "class_session_id": session_id,
            "department_id": dept_id,
            "timetable_slot_id": uuid.uuid4(),
            "actual_faculty_id": fac_profile_id,
            "session_status": "IN_PROGRESS",
            "section_id": section_id,
            "section_name": "CSE-A",
            "subject_code": "CS301",
            "subject_name": "Distributed Systems",
            "is_finalized": False,
        },
    )
    active_user = AuthenticatedUser(
        id=fac_user_id,
        institution_id=inst_id,
        department_id=dept_id,
        role="FACULTY",
        email="fac@test.edu",
        full_name="Prof Test",
        is_active=True,
    )

    async def _override_user():
        return active_user

    async def _override_db():
        yield spy_db

    app.dependency_overrides[get_current_active_user] = _override_user
    app.dependency_overrides[get_authenticated_db_session] = _override_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Default status endpoint -> disabled & provisional
            st_resp = await client.get("/api/v1/faculty/face-identification/status")
            assert st_resp.status_code == 200
            st_data = st_resp.json()
            assert st_data["identification_enabled"] is False
            assert st_data["thresholds_calibrated"] is False
            assert st_data["calibration_status"] == "PROVISIONAL_UNVALIDATED"

            # 2. Default identify POST -> 503 BIOMETRIC_IDENTIFICATION_DISABLED, no DB/RLS touched
            img_bytes = _make_patterned_classroom_image()
            dis_resp = await client.post(
                f"/api/v1/faculty/attendance/{session_id}/identify",
                files={"image": ("class.jpg", img_bytes, "image/jpeg")},
            )
            assert dis_resp.status_code == 503
            assert dis_resp.json()["error"]["code"] == "BIOMETRIC_IDENTIFICATION_DISABLED"
            assert spy_db.set_class_session_calls == []
            assert spy_db.sql_log == []

            # 3. Enable identification while keeping thresholds provisional; HOD must be 403!
            monkeypatch.setattr(settings, "BIOMETRIC_IDENTIFICATION_ENABLED", True)
            monkeypatch.setattr(settings, "BIOMETRIC_THRESHOLDS_CALIBRATED", False)
            active_user.role = "HOD"
            hod_resp = await client.post(
                f"/api/v1/faculty/attendance/{session_id}/identify",
                files={"image": ("class.jpg", img_bytes, "image/jpeg")},
            )
            assert hod_resp.status_code == 403
            assert hod_resp.json()["error"]["code"] == "FACULTY_ROLE_REQUIRED"
            assert spy_db.set_class_session_calls == []

            # 4. Non-assigned FACULTY -> 403, must NOT call set_class_session_context
            active_user.role = "FACULTY"
            spy_db.sess_row["actual_faculty_id"] = uuid.uuid4()
            other_fac_resp = await client.post(
                f"/api/v1/faculty/attendance/{session_id}/identify",
                files={"image": ("class.jpg", img_bytes, "image/jpeg")},
            )
            assert other_fac_resp.status_code == 403
            assert other_fac_resp.json()["error"]["code"] == "SESSION_NOT_ASSIGNED_TO_FACULTY"
            assert spy_db.set_class_session_calls == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_endpoint_corrupt_crypto_server_thresholds_and_buffer_cleanup_on_error(monkeypatch):
    """Verify server threshold overrides ignored, corrupt ciphertext safely skipped, and RAM zeroed on error."""
    inst_id = uuid.uuid4()
    dept_id = uuid.uuid4()
    fac_user_id = uuid.uuid4()
    fac_profile_id = uuid.uuid4()
    session_id = uuid.uuid4()
    section_id = uuid.uuid4()
    student_good_id = uuid.uuid4()
    student_corrupt_id = uuid.uuid4()

    img_bytes = _make_patterned_classroom_image()
    aligned_112 = _make_aligned_112_from_box(img_bytes, (200, 220))
    _yunet, embedder = classroom_identification_service._ensure_recognition_models()
    real_emb = embedder.embed_aligned_face(aligned_112)
    ct_good, nonce_good, _ = encrypt_embedding(
        real_emb,
        institution_id=inst_id,
        student_id=student_good_id,
        model_name=settings.ARCFACE_MODEL_NAME,
    )
    # Tamper ciphertext to force InvalidTag on student_corrupt_id
    ct_bad = bytearray(ct_good)
    ct_bad[0] ^= 0xFF

    gallery_rows = [
        {
            "student_id": min(student_good_id, student_corrupt_id),
            "full_name": "Good Student" if student_good_id < student_corrupt_id else "Tampered Student",
            "roll_number": "CS001",
            "enrollment_number": "E001",
            "institution_id": inst_id,
            "model_name": settings.ARCFACE_MODEL_NAME,
            "embedding_ciphertext": ct_good if student_good_id < student_corrupt_id else bytes(ct_bad),
            "encryption_nonce": nonce_good,
        },
        {
            "student_id": max(student_good_id, student_corrupt_id),
            "full_name": "Tampered Student" if student_good_id < student_corrupt_id else "Good Student",
            "roll_number": "CS002",
            "enrollment_number": "E002",
            "institution_id": inst_id,
            "model_name": settings.ARCFACE_MODEL_NAME,
            "embedding_ciphertext": bytes(ct_bad) if student_good_id < student_corrupt_id else ct_good,
            "encryption_nonce": nonce_good,
        },
    ]

    spy_db = _SpyAuthSession(
        faculty_profile_id=fac_profile_id,
        sess_row={
            "class_session_id": session_id,
            "department_id": dept_id,
            "timetable_slot_id": uuid.uuid4(),
            "actual_faculty_id": fac_profile_id,
            "session_status": "IN_PROGRESS",
            "section_id": section_id,
            "section_name": "CSE-B",
            "subject_code": "CS401",
            "subject_name": "Operating Systems",
            "is_finalized": False,
        },
        total_enrolled=2,
        gallery_rows=gallery_rows,
    )
    active_user = AuthenticatedUser(
        id=fac_user_id,
        institution_id=inst_id,
        department_id=dept_id,
        role="FACULTY",
        email="fac@test.edu",
        full_name="Prof Test",
        is_active=True,
    )

    # Stub YOLO output to box (130, 140, 140, 160) & ROI YuNet to return 5 landmarks.
    monkeypatch.setattr(
        "app.services.classroom_identification_service.yolo_face_detector._ensure_session",
        lambda: _fake_yolo_session_for_boxes([(130, 140, 140, 160, 0.92)]),
    )

    class _StubYunet:
        def detect(self, roi_img: np.ndarray):
            rh, rw = roi_img.shape[:2]
            lm = np.array(
                [
                    [rw * 0.40, rh * 0.42],
                    [rw * 0.60, rh * 0.42],
                    [rw * 0.50, rh * 0.53],
                    [rw * 0.42, rh * 0.65],
                    [rw * 0.58, rh * 0.65],
                ],
                dtype=np.float32,
            )
            return [DetectedFace(bbox=(int(rw * 0.14), int(rh * 0.14), int(rw * 0.72), int(rh * 0.72)), confidence=0.95, landmarks_5pt=lm)]

    monkeypatch.setattr(classroom_identification_service, "_classroom_yunet", _StubYunet())
    monkeypatch.setattr(settings, "BIOMETRIC_IDENTIFICATION_ENABLED", True)
    monkeypatch.setattr(settings, "BIOMETRIC_THRESHOLDS_CALIBRATED", False)

    async def _override_user():
        return active_user

    async def _override_db():
        yield spy_db

    app.dependency_overrides[get_current_active_user] = _override_user
    app.dependency_overrides[get_authenticated_db_session] = _override_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Supply malicious client spoofed section_id + confidence_threshold=0.05 + iou_threshold=0.01
            resp = await client.post(
                f"/api/v1/faculty/attendance/{session_id}/identify?section_id={uuid.uuid4()}",
                data={"section_id": str(uuid.uuid4()), "confidence_threshold": "0.05", "iou_threshold": "0.01"},
                files={"image": ("classroom.jpg", img_bytes, "image/jpeg")},
            )
            assert resp.status_code == 200
            data = resp.json()
            _scrub_check_no_sensitive_fields(data)
            assert data["section_name"] == "CSE-B"
            assert data["attendance_modified"] is False
            assert data["calibration_status"] == "PROVISIONAL_UNVALIDATED"
            assert data["thresholds"]["yolo_confidence_threshold"] == settings.YOLO_FACE_CONF_THRESHOLD
            assert data["thresholds"]["yolo_iou_threshold"] == settings.YOLO_FACE_IOU_THRESHOLD
            # Tampered student safely skipped; valid student still decrypts cleanly.
            assert data["summary"]["registered_consented_count"] == 1
            assert data["summary"]["matched_count"] == 0
            assert data["summary"]["uncertain_count"] == 1
            assert data["detections"][0]["outcome"] == "UNCERTAIN"
            assert data["detections"][0]["reason_code"] == "PROVISIONAL_CALIBRATION_ONLY"
            assert spy_db.set_class_session_calls == [str(session_id)]

            # Verify finally zeroed gallery buffers even if threadpool fails unexpectedly
            captured_gallery_refs: list[np.ndarray] = []

            def _failing_vision(**kwargs):
                captured_gallery_refs.extend(kwargs["gallery_vectors"])
                raise RuntimeError("Synthetic pipeline crash")

            monkeypatch.setattr(classroom_identification_service, "_run_vision_and_matching", _failing_vision)
            with pytest.raises(RuntimeError, match="Synthetic pipeline crash"):
                await classroom_identification_service.identify_session_faces(
                    session=spy_db,
                    current_user=active_user,
                    session_id=str(session_id),
                    image_bytes=img_bytes,
                    content_type="image/jpeg",
                )
            assert len(captured_gallery_refs) == 1
            assert np.all(captured_gallery_refs[0] == 0.0)
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 6. End-to-End PostgreSQL + Migration 0011 RLS Integration Tests
# ---------------------------------------------------------------------------

def _purge_3b_tenant(cur) -> None:
    cur.execute("SELECT id FROM institutions WHERE code = 'INST-3B-TEST';")
    row = cur.fetchone()
    if row:
        inst_id = row["id"]
        cur.execute("DELETE FROM biometric_consent_audit_logs WHERE institution_id = %s;", (inst_id,))
        cur.execute("DELETE FROM student_face_registrations WHERE institution_id = %s;", (inst_id,))
    purge_institution_records(cur, "INST-3B-TEST")


@pytest.fixture(scope="module")
def isolated_3b_pg_fixture(migrator_conn):
    """
    Create an isolated INST-3B-TEST tenant (leaving INST-DEMO 100% untouched) with:
    - Faculty 1 (actual assigned), Faculty 2 (unassigned)
    - Section A: S1 ACTIVE REGISTERED+CONSENTED, S2 ACTIVE REVOKED, S3 SUSPENDED REGISTERED+CONSENTED
    - Section B: S4 ACTIVE REGISTERED+CONSENTED
    - Live IN_PROGRESS unfinalized session (with 1 pre-existing attendance_records row),
      COMPLETED session, and finalized IN_PROGRESS session.
    """
    img_bytes = _make_patterned_classroom_image()
    aligned_112 = _make_aligned_112_from_box(img_bytes, (200, 220))
    _yunet, embedder = classroom_identification_service._ensure_recognition_models()
    s1_vec = embedder.embed_aligned_face(aligned_112)

    s4_vec = -s1_vec.copy()
    s4_vec /= np.linalg.norm(s4_vec)

    with migrator_conn.cursor() as cur:
        _purge_3b_tenant(cur)

        inst_id = uuid.uuid4()
        dept_id = uuid.uuid4()
        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, 'INST-3B-TEST', 'Phase 3B Verification Institute', 'p3b.test.edu', 'Asia/Kolkata', true);
            """,
            (inst_id,),
        )
        cur.execute(
            """
            INSERT INTO departments (id, institution_id, code, name, is_active)
            VALUES (%s, %s, 'P3B-CSE', 'Phase 3B CSE Dept', true);
            """,
            (dept_id, inst_id),
        )
        room_id = uuid.uuid4()
        subj_id = uuid.uuid4()
        batch_id = uuid.uuid4()
        sec_a_id = uuid.uuid4()
        sec_b_id = uuid.uuid4()
        cur.execute("INSERT INTO classrooms (id, department_id, room_number, building, desk_capacity) VALUES (%s, %s, 'B-301', 'Block B', 60);", (room_id, dept_id))
        cur.execute("INSERT INTO subjects (id, department_id, code, name, credits) VALUES (%s, %s, 'CS3B1', 'Computer Vision Systems', 4);", (subj_id, dept_id))
        cur.execute("INSERT INTO academic_batches (id, department_id, name, start_year, end_year) VALUES (%s, %s, 'Batch 3B', 2026, 2027);", (batch_id, dept_id))
        cur.execute("INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, 'SEC-3B-A'), (%s, %s, %s, 'SEC-3B-B');", (sec_a_id, dept_id, batch_id, sec_b_id, dept_id, batch_id))

        pwd_hash = get_password_hash("Phase3BTestPass!")

        fac1_u, fac1_p = uuid.uuid4(), uuid.uuid4()
        fac2_u, fac2_p = uuid.uuid4(), uuid.uuid4()
        for uid, pid, email, name, code in (
            (fac1_u, fac1_p, "fac1.p3b@test.edu", "Prof Assigned", "F3B-01"),
            (fac2_u, fac2_p, "fac2.p3b@test.edu", "Prof Foreign", "F3B-02"),
        ):
            cur.execute("INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active) VALUES (%s, %s, %s, %s, %s, %s, true);", (uid, inst_id, dept_id, email, name, pwd_hash))
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'FACULTY');", (uid,))
            cur.execute("INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, is_active) VALUES (%s, %s, %s, %s, 'Assistant Professor', true);", (pid, uid, dept_id, code))

        s1_u, s1_p = uuid.uuid4(), uuid.uuid4()
        s2_u, s2_p = uuid.uuid4(), uuid.uuid4()
        s3_u, s3_p = uuid.uuid4(), uuid.uuid4()
        s4_u, s4_p = uuid.uuid4(), uuid.uuid4()
        s5_u, s5_p = uuid.uuid4(), uuid.uuid4()
        students_spec = (
            (s1_u, s1_p, sec_a_id, "s1.p3b@test.edu", "Consented Active S1", "3B001", "EN3B001", "ACTIVE"),
            (s2_u, s2_p, sec_a_id, "s2.p3b@test.edu", "Revoked Active S2", "3B002", "EN3B002", "ACTIVE"),
            (s3_u, s3_p, sec_a_id, "s3.p3b@test.edu", "Suspended S3", "3B003", "EN3B003", "SUSPENDED"),
            (s4_u, s4_p, sec_b_id, "s4.p3b@test.edu", "Other Section S4", "3B004", "EN3B004", "ACTIVE"),
            (s5_u, s5_p, sec_a_id, "s5.p3b@test.edu", "Legacy Model Active S5", "3B005", "EN3B005", "ACTIVE"),
        )
        for uid, pid, sec_id, email, name, roll, enr, status_val in students_spec:
            cur.execute("INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active) VALUES (%s, %s, %s, %s, %s, %s, true);", (uid, inst_id, dept_id, email, name, pwd_hash))
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'STUDENT');", (uid,))
            cur.execute("INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status) VALUES (%s, %s, %s, %s, %s, %s, %s);", (pid, uid, dept_id, sec_id, roll, enr, status_val))

        for pid, vec, reg_status, reg_model in (
            (s1_p, s1_vec, "REGISTERED", settings.ARCFACE_MODEL_NAME),
            (s2_p, s4_vec, "REVOKED", settings.ARCFACE_MODEL_NAME),
            (s3_p, s4_vec, "REGISTERED", settings.ARCFACE_MODEL_NAME),
            (s4_p, s4_vec, "REGISTERED", settings.ARCFACE_MODEL_NAME),
            (s5_p, s1_vec, "REGISTERED", "arcface-legacy-v0"),
        ):
            ct, nonce, key_id = encrypt_embedding(vec, institution_id=inst_id, student_id=pid, model_name=reg_model)
            cur.execute(
                """
                INSERT INTO student_face_registrations (
                    institution_id, department_id, student_id, consent_granted, consent_version, consented_at,
                    model_name, embedding_dim, embedding_ciphertext, encryption_nonce, encryption_key_id,
                    face_quality_score, status
                )
                VALUES (%s, %s, %s, true, %s, CURRENT_TIMESTAMP, %s, 512, %s, %s, %s, 0.9100, %s);
                """,
                (inst_id, dept_id, pid, settings.BIOMETRIC_CONSENT_VERSION, reg_model, ct, nonce, key_id, reg_status),
            )

        ttv_id = uuid.uuid4()
        slot_id = uuid.uuid4()
        cur.execute(
            "INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status) VALUES (%s, %s, 9102, 'Phase3B-Test', 'PUBLISHED');",
            (ttv_id, dept_id),
        )
        cur.execute(
            """
            INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'SATURDAY', '[540,600)'::int4range);
            """,
            (slot_id, dept_id, ttv_id, fac1_p, room_id, subj_id, sec_a_id),
        )

        live_cs_id = uuid.uuid4()
        done_cs_id = uuid.uuid4()
        fin_cs_id = uuid.uuid4()
        cur.execute("INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture) VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false);", (live_cs_id, dept_id, slot_id, fac1_p, room_id))
        cur.execute("INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture) VALUES (%s, %s, %s, %s, %s, CURRENT_DATE - 1, 'COMPLETED', false);", (done_cs_id, dept_id, slot_id, fac1_p, room_id))
        cur.execute("INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture) VALUES (%s, %s, %s, %s, %s, CURRENT_DATE + 1, 'IN_PROGRESS', false);", (fin_cs_id, dept_id, slot_id, fac1_p, room_id))

        live_att_id = uuid.uuid4()
        fin_att_id = uuid.uuid4()
        cur.execute("INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized) VALUES (%s, %s, %s, 0, 0, 1, 2, false);", (live_att_id, dept_id, live_cs_id))
        cur.execute("INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized, finalized_at) VALUES (%s, %s, %s, 2, 0, 0, 2, true, CURRENT_TIMESTAMP);", (fin_att_id, dept_id, fin_cs_id))
        cur.execute("INSERT INTO attendance_records (id, attendance_session_id, student_id, status, confidence_score) VALUES (%s, %s, %s, 'UNVERIFIED', 0.0);", (uuid.uuid4(), live_att_id, s1_p))

    fixture_data = {
        "inst_id": inst_id,
        "dept_id": dept_id,
        "fac1_u": fac1_u,
        "fac2_u": fac2_u,
        "s1_p": s1_p,
        "live_cs_id": live_cs_id,
        "done_cs_id": done_cs_id,
        "fin_cs_id": fin_cs_id,
        "img_bytes": img_bytes,
    }
    try:
        yield fixture_data
    finally:
        with migrator_conn.cursor() as cur:
            _purge_3b_tenant(cur)


@pytest.mark.asyncio
async def test_postgresql_rls_end_to_end_identification_and_zero_attendance_mutation(
    isolated_3b_pg_fixture,
    migrator_conn,
    monkeypatch,
):
    """End-to-end test over real JWT + PostgreSQL (classsphere_app + Migration 0011 RLS) without dependency overrides."""
    fx = isolated_3b_pg_fixture

    monkeypatch.setattr(
        "app.services.classroom_identification_service.yolo_face_detector._ensure_session",
        lambda: _fake_yolo_session_for_boxes([(130, 140, 140, 160, 0.94)]),
    )

    class _StubYunet:
        def detect(self, roi_img: np.ndarray):
            rh, rw = roi_img.shape[:2]
            lm = np.array(
                [
                    [rw * 0.40, rh * 0.42],
                    [rw * 0.60, rh * 0.42],
                    [rw * 0.50, rh * 0.53],
                    [rw * 0.42, rh * 0.65],
                    [rw * 0.58, rh * 0.65],
                ],
                dtype=np.float32,
            )
            return [DetectedFace(bbox=(int(rw * 0.14), int(rh * 0.14), int(rw * 0.72), int(rh * 0.72)), confidence=0.95, landmarks_5pt=lm)]

    monkeypatch.setattr(classroom_identification_service, "_classroom_yunet", _StubYunet())
    monkeypatch.setattr(settings, "BIOMETRIC_IDENTIFICATION_ENABLED", True)

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt FROM attendance_records;")
        att_records_before = cur.fetchone()["cnt"]
        cur.execute("SELECT COUNT(*) AS cnt FROM attendance_sessions;")
        att_sessions_before = cur.fetchone()["cnt"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        login1 = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "fac1.p3b@test.edu",
                "password": "Phase3BTestPass!",
                "institution_id": str(fx["inst_id"]),
            },
        )
        assert login1.status_code == 200, login1.text
        fac1_headers = {"Authorization": f"Bearer {login1.json()['access_token']}"}

        login2 = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "fac2.p3b@test.edu",
                "password": "Phase3BTestPass!",
                "institution_id": str(fx["inst_id"]),
            },
        )
        assert login2.status_code == 200, login2.text
        fac2_headers = {"Authorization": f"Bearer {login2.json()['access_token']}"}

        # 1. Provisional mode against real PostgreSQL under Migration 0011 RLS
        monkeypatch.setattr(settings, "BIOMETRIC_THRESHOLDS_CALIBRATED", False)
        r_prov = await client.post(
            f"/api/v1/faculty/attendance/{fx['live_cs_id']}/identify",
            headers=fac1_headers,
            files={"image": ("class.jpg", fx["img_bytes"], "image/jpeg")},
        )
        assert r_prov.status_code == 200, r_prov.text
        d_prov = r_prov.json()
        _scrub_check_no_sensitive_fields(d_prov)
        assert d_prov["calibration_status"] == "PROVISIONAL_UNVALIDATED"
        assert d_prov["attendance_modified"] is False
        assert d_prov["summary"]["total_enrolled"] == 3  # S1, S2 & S5 active in Section A; S3 SUSPENDED excluded; S4 Sec B excluded
        assert d_prov["summary"]["registered_consented_count"] == 1  # S1 only (S2 REVOKED, S5 legacy model_name excluded)
        assert d_prov["summary"]["matched_count"] == 0
        assert d_prov["summary"]["uncertain_count"] == 1
        assert d_prov["detections"][0]["outcome"] == "UNCERTAIN"
        assert d_prov["detections"][0]["reason_code"] == "PROVISIONAL_CALIBRATION_ONLY"
        assert str(d_prov["detections"][0]["candidates"][0]["student_id"]) == str(fx["s1_p"])
        assert d_prov["detections"][0]["candidates"][0]["similarity_score"] >= 0.90

        # 2. Calibrated mode -> real S1 ArcFace vector matches!
        monkeypatch.setattr(settings, "BIOMETRIC_THRESHOLDS_CALIBRATED", True)
        r_cal = await client.post(
            f"/api/v1/faculty/attendance/{fx['live_cs_id']}/identify",
            headers=fac1_headers,
            files={"image": ("class.jpg", fx["img_bytes"], "image/jpeg")},
        )
        assert r_cal.status_code == 200, r_cal.text
        d_cal = r_cal.json()
        assert d_cal["calibration_status"] == "CALIBRATED"
        assert d_cal["summary"]["matched_count"] == 1
        assert d_cal["detections"][0]["outcome"] == "MATCHED"
        assert str(d_cal["detections"][0]["matched_student"]["student_id"]) == str(fx["s1_p"])

        # 3. Completed and Finalized sessions rejected with 409
        r_done = await client.post(
            f"/api/v1/faculty/attendance/{fx['done_cs_id']}/identify",
            headers=fac1_headers,
            files={"image": ("class.jpg", fx["img_bytes"], "image/jpeg")},
        )
        assert r_done.status_code == 409
        assert r_done.json()["error"]["code"] == "SESSION_NOT_IN_PROGRESS"

        r_fin = await client.post(
            f"/api/v1/faculty/attendance/{fx['fin_cs_id']}/identify",
            headers=fac1_headers,
            files={"image": ("class.jpg", fx["img_bytes"], "image/jpeg")},
        )
        assert r_fin.status_code == 409
        assert r_fin.json()["error"]["code"] == "ATTENDANCE_ALREADY_FINALIZED"

        # 4. Foreign unassigned faculty rejected with 403
        r_foreign = await client.post(
            f"/api/v1/faculty/attendance/{fx['live_cs_id']}/identify",
            headers=fac2_headers,
            files={"image": ("class.jpg", fx["img_bytes"], "image/jpeg")},
        )
        assert r_foreign.status_code == 403
        assert r_foreign.json()["error"]["code"] == "SESSION_NOT_ASSIGNED_TO_FACULTY"

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt FROM attendance_records;")
        att_records_after = cur.fetchone()["cnt"]
        cur.execute("SELECT COUNT(*) AS cnt FROM attendance_sessions;")
        att_sessions_after = cur.fetchone()["cnt"]
        assert att_records_after == att_records_before
        assert att_sessions_after == att_sessions_before
