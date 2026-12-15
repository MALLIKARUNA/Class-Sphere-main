"""
Test Suite 38: Stage 11 Phase 3B — Face Attendance End-to-End Integration & Safeguards.

Covers:
1. Default biometric flags remain disabled & uncalibrated (BIOMETRIC_IDENTIFICATION_ENABLED=False,
   BIOMETRIC_THRESHOLDS_CALIBRATED=False).
2. Offline calibration harness computes TAR/FRR/FAR distributions cleanly with explicit
   UNVALIDATED_OFFLINE_REPORT labeling (using synthetic embeddings strictly for software checks).
3. Faculty today-classes startable_slots + POST /api/v1/faculty/attendance/start (both
   timetable_slot_id and SCHEDULED class_session_id), initializing UNVERIFIED roster rows
   for active enrolled students only (never auto-marking ABSENT) with idempotent re-calls.
4. POST /api/v1/faculty/attendance/{session_id}/apply-identifications safeguards:
   - Disabled feature flag rejection (503 BIOMETRIC_IDENTIFICATION_DISABLED)
   - Provisional mode forces manual_override=True and BIOMETRIC_PROVISIONAL_CONFIRMED audit reason
   - Controlled calibrated test confirms MATCHED (manual_override=False) & resolved UNCERTAIN
     (manual_override=True) as PRESENT while leaving unmatched/unconsented students UNVERIFIED
   - Never automatically marks anyone ABSENT
   - Duplicate student_id rejection (409), non-roster/cross-tenant student rejection (422),
     wrong faculty denial (403), cross-tenant session isolation (404), finalized session block (409)
5. INST-DEMO immutability preserved across all test executions.
"""
from __future__ import annotations

from datetime import date, datetime
import uuid

import cv2
import numpy as np
import pytest
from sqlalchemy import text

from app.core.config import settings
from app.core.security import get_password_hash
from app.services.biometric_pipeline import DetectedFace
from app.services.classroom_identification_service import classroom_identification_service
from app.services.yolo_face_detector import YoloFaceDetector, yolo_face_detector
from scripts.calibrate_biometric_thresholds import compute_cosine_similarity_metrics
from tests.conftest import purge_institution_records

_INST_CODE = "INST-P3B-TEST"
_FOREIGN_CODE = "FOREIGN-P3B-TEST"
_WEEKDAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(512).astype(np.float32)
    v /= np.linalg.norm(v)
    return v


def _close_vec(base: np.ndarray, noise_scale: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = base.astype(np.float64) + rng.standard_normal(512) * noise_scale
    v /= np.linalg.norm(v)
    return v.astype(np.float32)


def _sample_jpg(width: int = 320, height: int = 320) -> bytes:
    img = np.full((height, width, 3), (140, 145, 150), dtype=np.uint8)
    rng = np.random.default_rng(77)
    noise = rng.integers(0, 60, size=(height, width, 3), dtype=np.uint8)
    img = cv2.addWeighted(img, 0.7, noise, 0.3, 0)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


async def _login(async_client, inst_id: uuid.UUID, email: str, password: str, role: str | None = None):
    payload = {"email": email, "password": password, "institution_id": str(inst_id)}
    if role:
        payload["selected_role"] = role
    return await async_client.post("/api/v1/auth/login", json=payload)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def phase3b_env(migrator_conn):
    """Creates isolated two-tenant test institutions and cleans up completely afterward."""
    pwd_hash = get_password_hash("TestPass!2026")
    today = date.today()
    today_weekday = _WEEKDAYS[today.weekday()]
    slot_weekday = today_weekday if today_weekday != "SUNDAY" else "MONDAY"

    inst_id = uuid.uuid4()
    foreign_inst_id = uuid.uuid4()
    dept_id = uuid.uuid4()
    foreign_dept_id = uuid.uuid4()

    fac1_uid = uuid.uuid4()
    fac2_uid = uuid.uuid4()
    stu1_uid = uuid.uuid4()
    stu2_uid = uuid.uuid4()
    stu3_uid = uuid.uuid4()
    stu_inactive_uid = uuid.uuid4()
    foreign_fac_uid = uuid.uuid4()

    fac1_pid = uuid.uuid4()
    fac2_pid = uuid.uuid4()
    stu1_pid = uuid.uuid4()
    stu2_pid = uuid.uuid4()
    stu3_pid = uuid.uuid4()
    stu_inactive_pid = uuid.uuid4()
    foreign_fac_pid = uuid.uuid4()

    batch_id = uuid.uuid4()
    sec_id = uuid.uuid4()
    subj_id = uuid.uuid4()
    room_id = uuid.uuid4()
    tt_ver_id = uuid.uuid4()
    slot_a_id = uuid.uuid4()
    slot_b_id = uuid.uuid4()
    scheduled_cs_id = uuid.uuid4()
    completed_cs_id = uuid.uuid4()

    foreign_batch_id = uuid.uuid4()
    foreign_sec_id = uuid.uuid4()
    foreign_subj_id = uuid.uuid4()
    foreign_room_id = uuid.uuid4()
    foreign_tt_id = uuid.uuid4()
    foreign_slot_id = uuid.uuid4()
    foreign_cs_id = uuid.uuid4()
    foreign_att_id = uuid.uuid4()

    with migrator_conn.cursor() as cur:
        cur.execute(
            "DELETE FROM biometric_consent_audit_logs WHERE institution_id IN (SELECT id FROM institutions WHERE code IN (%s, %s) OR domain IN ('stage11-p3b.test.edu', 'stage11-foreign-p3b.test.edu'));",
            (_INST_CODE, _FOREIGN_CODE),
        )
        purge_institution_records(cur, _INST_CODE)
        purge_institution_records(cur, _FOREIGN_CODE)

        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES
                (%s, %s, 'Phase 3B Primary Test Campus', 'stage11-p3b.test.edu', 'Asia/Kolkata', true),
                (%s, %s, 'Phase 3B Foreign Test Campus', 'stage11-foreign-p3b.test.edu', 'Asia/Kolkata', true);
            """,
            (inst_id, _INST_CODE, foreign_inst_id, _FOREIGN_CODE),
        )
        cur.execute(
            """
            INSERT INTO departments (id, institution_id, code, name, is_active)
            VALUES
                (%s, %s, 'CSE', 'Computer Science', true),
                (%s, %s, 'ECE', 'Electronics', true);
            """,
            (dept_id, inst_id, foreign_dept_id, foreign_inst_id),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES
                (%s, %s, %s, 'fac1@p3b.test', 'Faculty One', %s, true, false),
                (%s, %s, %s, 'fac2@p3b.test', 'Faculty Two', %s, true, false),
                (%s, %s, %s, 'stu1@p3b.test', 'Student One', %s, true, false),
                (%s, %s, %s, 'stu2@p3b.test', 'Student Two', %s, true, false),
                (%s, %s, %s, 'stu3@p3b.test', 'Student Three', %s, true, false),
                (%s, %s, %s, 'stu_inactive@p3b.test', 'Student Alumni', %s, false, false),
                (%s, %s, %s, 'foreign_fac@p3b.test', 'Foreign Faculty', %s, true, false);
            """,
            (
                fac1_uid, inst_id, dept_id, pwd_hash,
                fac2_uid, inst_id, dept_id, pwd_hash,
                stu1_uid, inst_id, dept_id, pwd_hash,
                stu2_uid, inst_id, dept_id, pwd_hash,
                stu3_uid, inst_id, dept_id, pwd_hash,
                stu_inactive_uid, inst_id, dept_id, pwd_hash,
                foreign_fac_uid, foreign_inst_id, foreign_dept_id, pwd_hash,
            ),
        )
        cur.execute(
            """
            INSERT INTO user_roles (user_id, role)
            VALUES
                (%s, 'FACULTY'), (%s, 'FACULTY'),
                (%s, 'STUDENT'), (%s, 'STUDENT'), (%s, 'STUDENT'), (%s, 'STUDENT'),
                (%s, 'FACULTY');
            """,
            (fac1_uid, fac2_uid, stu1_uid, stu2_uid, stu3_uid, stu_inactive_uid, foreign_fac_uid),
        )
        cur.execute(
            """
            INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours, is_active)
            VALUES
                (%s, %s, %s, 'P3B-F1', 'Professor', 18, true),
                (%s, %s, %s, 'P3B-F2', 'Lecturer', 18, true),
                (%s, %s, %s, 'FOR-F1', 'Professor', 18, true);
            """,
            (fac1_pid, fac1_uid, dept_id, fac2_pid, fac2_uid, dept_id, foreign_fac_pid, foreign_fac_uid, foreign_dept_id),
        )
        cur.execute(
            """
            INSERT INTO academic_batches (id, department_id, name, start_year, end_year, is_active)
            VALUES (%s, %s, 'P3B Batch 2026', 2026, 2030, true), (%s, %s, 'Foreign Batch', 2026, 2030, true);
            """,
            (batch_id, dept_id, foreign_batch_id, foreign_dept_id),
        )
        cur.execute(
            """
            INSERT INTO sections (id, department_id, batch_id, name, is_active)
            VALUES (%s, %s, %s, 'P3B-A', true), (%s, %s, %s, 'FOR-A', true);
            """,
            (sec_id, dept_id, batch_id, foreign_sec_id, foreign_dept_id, foreign_batch_id),
        )
        cur.execute(
            """
            INSERT INTO subjects (id, department_id, code, name, credits, is_active)
            VALUES (%s, %s, 'CS901', 'Computer Vision Attendance', 4, true), (%s, %s, 'EC901', 'Foreign Subject', 4, true);
            """,
            (subj_id, dept_id, foreign_subj_id, foreign_dept_id),
        )
        cur.execute(
            """
            INSERT INTO classrooms (id, department_id, room_number, building, floor, desk_capacity, has_camera, is_active)
            VALUES (%s, %s, 'P3B-101', 'Block A', 1, 60, true, true), (%s, %s, 'FOR-101', 'Block F', 1, 60, true, true);
            """,
            (room_id, dept_id, foreign_room_id, foreign_dept_id),
        )
        cur.execute(
            """
            INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status)
            VALUES
                (%s, %s, %s, %s, 'P3B-01', 'ENR-P3B-01', 'ACTIVE'),
                (%s, %s, %s, %s, 'P3B-02', 'ENR-P3B-02', 'ACTIVE'),
                (%s, %s, %s, %s, 'P3B-03', 'ENR-P3B-03', 'ACTIVE'),
                (%s, %s, %s, %s, 'P3B-99', 'ENR-P3B-99', 'ALUMNI');
            """,
            (
                stu1_pid, stu1_uid, dept_id, sec_id,
                stu2_pid, stu2_uid, dept_id, sec_id,
                stu3_pid, stu3_uid, dept_id, sec_id,
                stu_inactive_pid, stu_inactive_uid, dept_id, sec_id,
            ),
        )
        cur.execute(
            """
            INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status, published_at, created_by_user_id)
            VALUES
                (%s, %s, 1, 'Fall 2026', 'PUBLISHED', CURRENT_TIMESTAMP, %s),
                (%s, %s, 1, 'Fall 2026', 'PUBLISHED', CURRENT_TIMESTAMP, %s);
            """,
            (tt_ver_id, dept_id, fac1_uid, foreign_tt_id, foreign_dept_id, foreign_fac_uid),
        )
        cur.execute(
            """
            INSERT INTO timetable_slots (id, department_id, timetable_version_id, day_of_week, slot_minutes, subject_id, section_id, room_id, faculty_id)
            VALUES
                (%s, %s, %s, %s, '[540,600)'::int4range, %s, %s, %s, %s),
                (%s, %s, %s, %s, '[600,660)'::int4range, %s, %s, %s, %s),
                (%s, %s, %s, %s, '[540,600)'::int4range, %s, %s, %s, %s);
            """,
            (
                slot_a_id, dept_id, tt_ver_id, slot_weekday, subj_id, sec_id, room_id, fac1_pid,
                slot_b_id, dept_id, tt_ver_id, slot_weekday, subj_id, sec_id, room_id, fac1_pid,
                foreign_slot_id, foreign_dept_id, foreign_tt_id, slot_weekday, foreign_subj_id, foreign_sec_id, foreign_room_id, foreign_fac_pid,
            ),
        )
        # Pre-existing SCHEDULED class_session for slot_b + COMPLETED session for negative tests
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
            VALUES
                (%s, %s, %s, %s, %s, CURRENT_DATE, 'SCHEDULED', false),
                (%s, %s, %s, %s, %s, CURRENT_DATE - 1, 'COMPLETED', false),
                (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false);
            """,
            (
                scheduled_cs_id, dept_id, slot_b_id, fac1_pid, room_id,
                completed_cs_id, dept_id, slot_b_id, fac1_pid, room_id,
                foreign_cs_id, foreign_dept_id, foreign_slot_id, foreign_fac_pid, foreign_room_id,
            ),
        )
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES (%s, %s, %s, 0, 0, 0, 0, false);
            """,
            (foreign_att_id, foreign_dept_id, foreign_cs_id),
        )
    migrator_conn.commit()

    yield {
        "inst_id": inst_id,
        "foreign_inst_id": foreign_inst_id,
        "dept_id": dept_id,
        "today_weekday": today_weekday,
        "slot_weekday": slot_weekday,
        "fac1_uid": fac1_uid,
        "fac2_uid": fac2_uid,
        "stu1_uid": stu1_uid,
        "stu2_uid": stu2_uid,
        "stu3_uid": stu3_uid,
        "stu_inactive_uid": stu_inactive_uid,
        "foreign_fac_uid": foreign_fac_uid,
        "stu1_pid": stu1_pid,
        "stu2_pid": stu2_pid,
        "stu3_pid": stu3_pid,
        "stu_inactive_pid": stu_inactive_pid,
        "slot_a_id": slot_a_id,
        "slot_b_id": slot_b_id,
        "scheduled_cs_id": scheduled_cs_id,
        "completed_cs_id": completed_cs_id,
        "foreign_cs_id": foreign_cs_id,
        "password": "TestPass!2026",
    }

    with migrator_conn.cursor() as cur:
        cur.execute("DELETE FROM biometric_consent_audit_logs WHERE institution_id IN (SELECT id FROM institutions WHERE code IN (%s, %s));", (_INST_CODE, _FOREIGN_CODE))
        purge_institution_records(cur, _INST_CODE)
        purge_institution_records(cur, _FOREIGN_CODE)
    migrator_conn.commit()


def test_default_flags_remain_disabled():
    assert settings.BIOMETRIC_IDENTIFICATION_ENABLED is False
    assert settings.BIOMETRIC_THRESHOLDS_CALIBRATED is False


def test_offline_calibration_harness_reports_unvalidated_metrics():
    g1 = _unit_vec(101)
    g2 = _unit_vec(202)
    report = compute_cosine_similarity_metrics(
        {"S1": g1, "S2": g2},
        [
            ("S1", _close_vec(g1, 0.01, 1)),
            ("S2", _close_vec(g2, 0.01, 2)),
            ("UNKNOWN", _unit_vec(999)),
        ],
        thresholds=(0.30, 0.45, 0.70),
    )
    assert report["calibration_status"] == "UNVALIDATED_OFFLINE_REPORT"
    assert report["gallery_identities"] == 2
    assert report["known_probes"] == 2
    assert report["unknown_probes"] == 1
    assert len(report["threshold_sweep"]) == 3
    row_mid = next(r for r in report["threshold_sweep"] if r["threshold"] == 0.45)
    assert row_mid["tar"] == 1.0
    assert row_mid["far"] == 0.0
    # Confirm runtime flags remained untouched
    assert settings.BIOMETRIC_IDENTIFICATION_ENABLED is False
    assert settings.BIOMETRIC_THRESHOLDS_CALIBRATED is False


async def test_start_attendance_session_from_slot_and_scheduled_session(async_client, phase3b_env, migrator_conn):
    inst_id = phase3b_env["inst_id"]
    fac1_token = (await _login(async_client, inst_id, "fac1@p3b.test", phase3b_env["password"])).json()["access_token"]
    fac2_token = (await _login(async_client, inst_id, "fac2@p3b.test", phase3b_env["password"])).json()["access_token"]
    stu_token = (await _login(async_client, inst_id, "stu1@p3b.test", phase3b_env["password"])).json()["access_token"]
    foreign_token = (
        await _login(async_client, phase3b_env["foreign_inst_id"], "foreign_fac@p3b.test", phase3b_env["password"])
    ).json()["access_token"]

    # RBAC check: student cannot start attendance
    r_stu = await async_client.post(
        "/api/v1/faculty/attendance/start",
        headers=_auth(stu_token),
        json={"class_session_id": str(phase3b_env["scheduled_cs_id"])},
    )
    assert r_stu.status_code == 403

    # Wrong faculty in same department cannot start another faculty's scheduled session
    r_wrong_fac = await async_client.post(
        "/api/v1/faculty/attendance/start",
        headers=_auth(fac2_token),
        json={"class_session_id": str(phase3b_env["scheduled_cs_id"])},
    )
    assert r_wrong_fac.status_code == 403

    # Cross-tenant faculty isolated by RLS
    r_for = await async_client.post(
        "/api/v1/faculty/attendance/start",
        headers=_auth(foreign_token),
        json={"class_session_id": str(phase3b_env["scheduled_cs_id"])},
    )
    assert r_for.status_code == 404

    # Completed session rejected
    r_closed = await async_client.post(
        "/api/v1/faculty/attendance/start",
        headers=_auth(fac1_token),
        json={"class_session_id": str(phase3b_env["completed_cs_id"])},
    )
    assert r_closed.status_code == 409

    # Start scheduled class_session_id -> initializes 3 UNVERIFIED rows (excludes ALUMNI)
    r_start_cs = await async_client.post(
        "/api/v1/faculty/attendance/start",
        headers=_auth(fac1_token),
        json={"class_session_id": str(phase3b_env["scheduled_cs_id"])},
    )
    assert r_start_cs.status_code == 200, r_start_cs.text
    cs_body = r_start_cs.json()
    assert cs_body["session_status"] == "IN_PROGRESS"
    assert cs_body["already_started"] is False
    assert cs_body["total_enrolled"] == 3
    assert cs_body["initialized_unverified_count"] == 3

    # Idempotent repeat start returns already_started=True and preserves roster cleanly
    r_repeat = await async_client.post(
        "/api/v1/faculty/attendance/start",
        headers=_auth(fac1_token),
        json={"class_session_id": str(phase3b_env["scheduled_cs_id"])},
    )
    assert r_repeat.status_code == 200
    assert r_repeat.json()["already_started"] is True

    # Roster shows 3 UNVERIFIED, 0 ABSENT (never auto-ABSENT!)
    r_detail = await async_client.get(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}",
        headers=_auth(fac1_token),
    )
    assert r_detail.status_code == 200
    det = r_detail.json()
    assert det["unverified_count"] == 3
    assert det["absent_count"] == 0
    assert all(rec["status"] == "UNVERIFIED" for rec in det["records"])

    # If today is Mon-Sat, verify today-classes surfaces slot_a_id and starts directly from timetable_slot_id
    if phase3b_env["today_weekday"] != "SUNDAY":
        r_today = await async_client.get("/api/v1/faculty/today-classes", headers=_auth(fac1_token))
        assert r_today.status_code == 200
        startable_ids = {s["timetable_slot_id"] for s in r_today.json().get("startable_slots", [])}
        assert str(phase3b_env["slot_a_id"]) in startable_ids

        r_start_slot = await async_client.post(
            "/api/v1/faculty/attendance/start",
            headers=_auth(fac1_token),
            json={"timetable_slot_id": str(phase3b_env["slot_a_id"])},
        )
        assert r_start_slot.status_code == 200, r_start_slot.text
        slot_body = r_start_slot.json()
        assert slot_body["already_started"] is False
        assert slot_body["initialized_unverified_count"] == 3

        # Confirm slot_a no longer appears under startable_slots once opened
        r_today_after = await async_client.get("/api/v1/faculty/today-classes", headers=_auth(fac1_token))
        assert r_today_after.status_code == 200
        remaining_ids = {s["timetable_slot_id"] for s in r_today_after.json().get("startable_slots", [])}
        assert str(phase3b_env["slot_a_id"]) not in remaining_ids


async def test_apply_identifications_rejected_when_disabled(async_client, phase3b_env):
    inst_id = phase3b_env["inst_id"]
    fac1_token = (await _login(async_client, inst_id, "fac1@p3b.test", phase3b_env["password"])).json()["access_token"]
    await async_client.post(
        "/api/v1/faculty/attendance/start",
        headers=_auth(fac1_token),
        json={"class_session_id": str(phase3b_env["scheduled_cs_id"])},
    )

    assert settings.BIOMETRIC_IDENTIFICATION_ENABLED is False
    r_disabled = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/apply-identifications",
        headers=_auth(fac1_token),
        json={
            "detections": [
                {
                    "student_id": str(phase3b_env["stu1_pid"]),
                    "detection_id": "face-1",
                    "outcome": "MATCHED",
                    "confidence_score": 0.91,
                    "selected_manually": False,
                }
            ]
        },
    )
    assert r_disabled.status_code == 503
    assert r_disabled.json()["error"]["code"] == "BIOMETRIC_IDENTIFICATION_DISABLED"


async def test_phase3b_enroll_identify_apply_and_finalize_e2e(async_client, phase3b_env, monkeypatch, migrator_conn):
    """
    Full workflow with controlled feature-flag test overrides:
    1. Two students enroll consenting face embeddings via real POST /students/face-registration.
    2. Third student stays unenrolled/unconsented.
    3. Faculty starts attendance session -> 3 UNVERIFIED records initialized.
    4. Provisional identify -> forces UNCERTAIN; apply forces manual_override=True.
    5. Calibrated simulation -> returns MATCHED (stu1), UNCERTAIN (stu2 candidate), UNKNOWN (face-3).
    6. Faculty applies MATCHED + resolved UNCERTAIN -> both become PRESENT with confidence_score & audits;
       unmatched stu3 remains UNVERIFIED (NEVER auto-ABSENT).
    7. Faculty finalizes -> further apply/override blocked with 409 SESSION_FINALIZED.
    """
    v1 = _unit_vec(11)
    v2 = _unit_vec(22)
    v3_unknown = _unit_vec(33)

    # Stub only vision extractors with deterministic L2 vectors while running real AES-256-GCM crypto + DB + RLS!
    from app.services import face_registration_service as frs_mod
    from app.services.biometric_pipeline import BiometricExtractionResult

    calls = {"n": 0}

    def _fake_extract(_img_bytes: bytes) -> BiometricExtractionResult:
        calls["n"] += 1
        vec = v1 if calls["n"] == 1 else v2
        return BiometricExtractionResult(embedding=vec, quality_score=0.92, model_name=settings.ARCFACE_MODEL_NAME)

    monkeypatch.setattr(frs_mod.biometric_pipeline, "extract_embedding", _fake_extract)

    inst_id = phase3b_env["inst_id"]
    stu1_token = (await _login(async_client, inst_id, "stu1@p3b.test", phase3b_env["password"])).json()["access_token"]
    stu2_token = (await _login(async_client, inst_id, "stu2@p3b.test", phase3b_env["password"])).json()["access_token"]
    fac1_token = (await _login(async_client, inst_id, "fac1@p3b.test", phase3b_env["password"])).json()["access_token"]

    jpg = _sample_jpg()
    r_reg1 = await async_client.post(
        "/api/v1/students/face-registration",
        headers=_auth(stu1_token),
        files={"image": ("stu1.jpg", jpg, "image/jpeg")},
        data={"consent_accepted": "true", "consent_version": settings.BIOMETRIC_CONSENT_VERSION},
    )
    assert r_reg1.status_code == 200, r_reg1.text
    r_reg2 = await async_client.post(
        "/api/v1/students/face-registration",
        headers=_auth(stu2_token),
        files={"image": ("stu2.jpg", jpg, "image/jpeg")},
        data={"consent_accepted": "true", "consent_version": settings.BIOMETRIC_CONSENT_VERSION},
    )
    assert r_reg2.status_code == 200, r_reg2.text

    # Faculty starts session
    r_start = await async_client.post(
        "/api/v1/faculty/attendance/start",
        headers=_auth(fac1_token),
        json={"class_session_id": str(phase3b_env["scheduled_cs_id"])},
    )
    assert r_start.status_code == 200

    # Enable identification flag under monkeypatch (auto-restored cleanly after test)
    monkeypatch.setattr(settings, "BIOMETRIC_IDENTIFICATION_ENABLED", True)
    monkeypatch.setattr(settings, "BIOMETRIC_THRESHOLDS_CALIBRATED", False)

    # Mock ONNX/YuNet vision inside classroom_identification_service while exercising REAL PostgreSQL gallery + AES decrypt + Hungarian!
    class _StubOrt:
        def get_providers(self):
            return ["CPUExecutionProvider"]

        def run(self, _out, _inp):
            return [np.zeros((1, 5, 1), dtype=np.float32)]

    monkeypatch.setattr(yolo_face_detector, "_ensure_session", lambda: (_StubOrt(), "in", "out"))
    monkeypatch.setattr(
        YoloFaceDetector,
        "postprocess_detections",
        staticmethod(lambda **_kw: [(20, 20, 80, 80, 0.96), (120, 20, 80, 80, 0.94), (220, 20, 80, 80, 0.91)]),
    )
    monkeypatch.setattr(classroom_identification_service, "_ensure_recognition_models", lambda: (object(), object()))

    # Face 1 matches v1 strongly (0.99), face 2 matches v2 slightly ambiguous (~0.41 -> UNCERTAIN under 0.45 match_threshold), face 3 unknown
    align_vecs = [
        _close_vec(v1, 0.005, 501),
        (0.41 * v2.astype(np.float64) + np.sqrt(max(0.0, 1.0 - 0.41**2)) * _unit_vec(888).astype(np.float64)).astype(np.float32),
        v3_unknown,
    ]
    align_iter = {"i": 0}
    from app.services.classroom_identification_service import FaceAlignmentResult

    def _fake_align(*_args, **_kwargs):
        idx = align_iter["i"]
        align_iter["i"] += 1
        vec = align_vecs[idx]
        vec = (vec / np.linalg.norm(vec)).astype(np.float32)
        return FaceAlignmentResult("ALIGNED", 42.5, vec)

    monkeypatch.setattr(classroom_identification_service, "_align_and_embed_yolo_face", _fake_align)

    # Pass A: Uncalibrated -> NEVER emits MATCHED
    r_id_prov = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/identify",
        headers=_auth(fac1_token),
        files={"image": ("room.jpg", jpg, "image/jpeg")},
    )
    assert r_id_prov.status_code == 200, r_id_prov.text
    prov = r_id_prov.json()
    assert prov["calibration_status"] == "PROVISIONAL_UNVALIDATED"
    assert prov["attendance_modified"] is False
    assert prov["summary"]["matched_count"] == 0

    # Even if client submits outcome='MATCHED' while calibrated=False, server enforces manual_override=True
    r_apply_prov = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/apply-identifications",
        headers=_auth(fac1_token),
        json={
            "detections": [
                {
                    "student_id": str(phase3b_env["stu1_pid"]),
                    "detection_id": "face-1",
                    "outcome": "MATCHED",
                    "confidence_score": 0.99,
                    "selected_manually": False,
                }
            ]
        },
    )
    assert r_apply_prov.status_code == 200
    assert r_apply_prov.json()["results"][0]["manual_override"] is True

    # Pass B: Simulated calibrated mode -> face-1 MATCHED, face-2 UNCERTAIN (stu2 candidate), face-3 UNKNOWN
    align_iter["i"] = 0
    monkeypatch.setattr(settings, "BIOMETRIC_THRESHOLDS_CALIBRATED", True)
    r_id_cal = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/identify",
        headers=_auth(fac1_token),
        files={"image": ("room.jpg", jpg, "image/jpeg")},
    )
    assert r_id_cal.status_code == 200, r_id_cal.text
    cal = r_id_cal.json()
    assert cal["calibration_status"] == "CALIBRATED"
    assert cal["summary"]["matched_count"] == 1
    assert cal["summary"]["uncertain_count"] >= 1
    d1, d2, d3 = cal["detections"]
    assert d1["outcome"] == "MATCHED"
    assert d1["matched_student"]["student_id"] == str(phase3b_env["stu1_pid"])
    assert d2["outcome"] == "UNCERTAIN"
    assert any(c["student_id"] == str(phase3b_env["stu2_pid"]) for c in d2["candidates"])
    assert d3["outcome"] == "UNKNOWN"

    # Faculty applies stu1 (MATCHED, selected_manually=False) and stu2 (UNCERTAIN, selected_manually=True), leaving stu3 unclassified
    r_apply = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/apply-identifications",
        headers=_auth(fac1_token),
        json={
            "detections": [
                {
                    "student_id": str(phase3b_env["stu1_pid"]),
                    "detection_id": d1["detection_id"],
                    "outcome": "MATCHED",
                    "confidence_score": d1["matched_student"]["similarity_score"],
                    "selected_manually": False,
                },
                {
                    "student_id": str(phase3b_env["stu2_pid"]),
                    "detection_id": d2["detection_id"],
                    "outcome": "UNCERTAIN",
                    "confidence_score": d2["candidates"][0]["similarity_score"],
                    "selected_manually": True,
                },
            ]
        },
    )
    assert r_apply.status_code == 200, r_apply.text
    applied = r_apply.json()
    assert applied["absent_auto_marked"] is False
    assert applied["present_count"] == 2
    assert applied["unverified_count"] == 1
    assert applied["remaining_unverified_count"] == 1
    assert applied["absent_count"] == 0

    res_by_stu = {r["student_id"]: r for r in applied["results"]}
    assert res_by_stu[str(phase3b_env["stu1_pid"])]["manual_override"] is False
    assert res_by_stu[str(phase3b_env["stu2_pid"])]["manual_override"] is True

    # Verify DB state + attendance_verification_audits directly (including stu3 NEVER auto-marked ABSENT!)
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT ar.student_id, ar.status, ar.confidence_score, ar.manual_override
            FROM attendance_records ar
            JOIN attendance_sessions att ON att.id = ar.attendance_session_id
            WHERE att.class_session_id = %s;
            """,
            (phase3b_env["scheduled_cs_id"],),
        )
        rows = {row["student_id"]: row for row in cur.fetchall()}
        assert rows[phase3b_env["stu1_pid"]]["status"] == "PRESENT"
        assert float(rows[phase3b_env["stu1_pid"]]["confidence_score"]) > 0.90
        assert rows[phase3b_env["stu2_pid"]]["status"] == "PRESENT"
        assert rows[phase3b_env["stu3_pid"]]["status"] == "UNVERIFIED"

        cur.execute(
            """
            SELECT ava.reason, ava.old_status, ava.new_status
            FROM attendance_verification_audits ava
            JOIN attendance_records ar ON ar.id = ava.attendance_record_id
            JOIN attendance_sessions att ON att.id = ar.attendance_session_id
            WHERE att.class_session_id = %s
            ORDER BY ava.created_at ASC;
            """,
            (phase3b_env["scheduled_cs_id"],),
        )
        reasons = [r["reason"] for r in cur.fetchall()]
        assert any("BIOMETRIC_PROVISIONAL_CONFIRMED" in x for x in reasons)
        assert any("BIOMETRIC_MATCH_CONFIRMED" in x for x in reasons)
        assert any("BIOMETRIC_UNCERTAIN_RESOLVED" in x for x in reasons)

    # Finalize attendance session cleanly -> blocks subsequent edits
    r_fin = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/finalize",
        headers=_auth(fac1_token),
    )
    assert r_fin.status_code == 200
    assert r_fin.json()["is_finalized"] is True

    r_after_fin = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/apply-identifications",
        headers=_auth(fac1_token),
        json={
            "detections": [
                {
                    "student_id": str(phase3b_env["stu3_pid"]),
                    "detection_id": "face-x",
                    "outcome": "UNKNOWN",
                    "selected_manually": True,
                }
            ]
        },
    )
    assert r_after_fin.status_code == 409


async def test_apply_identifications_security_and_validation_guards(async_client, phase3b_env, monkeypatch, migrator_conn):
    inst_id = phase3b_env["inst_id"]
    fac1_token = (await _login(async_client, inst_id, "fac1@p3b.test", phase3b_env["password"])).json()["access_token"]
    fac2_token = (await _login(async_client, inst_id, "fac2@p3b.test", phase3b_env["password"])).json()["access_token"]
    stu_token = (await _login(async_client, inst_id, "stu1@p3b.test", phase3b_env["password"])).json()["access_token"]
    foreign_token = (
        await _login(async_client, phase3b_env["foreign_inst_id"], "foreign_fac@p3b.test", phase3b_env["password"])
    ).json()["access_token"]

    await async_client.post(
        "/api/v1/faculty/attendance/start",
        headers=_auth(fac1_token),
        json={"class_session_id": str(phase3b_env["scheduled_cs_id"])},
    )
    monkeypatch.setattr(settings, "BIOMETRIC_IDENTIFICATION_ENABLED", True)

    valid_payload = {
        "detections": [
            {
                "student_id": str(phase3b_env["stu1_pid"]),
                "detection_id": "face-1",
                "outcome": "MATCHED",
                "confidence_score": 0.90,
                "selected_manually": False,
            }
        ]
    }

    # Student forbidden
    assert (
        await async_client.post(
            f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/apply-identifications",
            headers=_auth(stu_token),
            json=valid_payload,
        )
    ).status_code == 403

    # Wrong faculty in same department forbidden
    assert (
        await async_client.post(
            f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/apply-identifications",
            headers=_auth(fac2_token),
            json=valid_payload,
        )
    ).status_code == 403

    # Foreign tenant isolated (RLS -> 404)
    assert (
        await async_client.post(
            f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/apply-identifications",
            headers=_auth(foreign_token),
            json=valid_payload,
        )
    ).status_code == 404

    # Duplicate student_id in batch -> 409 DUPLICATE_STUDENT_IN_BATCH
    r_dup = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/apply-identifications",
        headers=_auth(fac1_token),
        json={
            "detections": [
                {
                    "student_id": str(phase3b_env["stu1_pid"]),
                    "detection_id": "face-1",
                    "outcome": "MATCHED",
                    "confidence_score": 0.90,
                },
                {
                    "student_id": str(phase3b_env["stu1_pid"]),
                    "detection_id": "face-2",
                    "outcome": "UNCERTAIN",
                    "confidence_score": 0.42,
                    "selected_manually": True,
                },
            ]
        },
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["error"]["code"] == "DUPLICATE_STUDENT_IN_BATCH"

    # Foreign / non-roster student -> atomic rollback (stu2 also NOT updated!)
    r_nonroster = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/apply-identifications",
        headers=_auth(fac1_token),
        json={
            "detections": [
                {
                    "student_id": str(phase3b_env["stu2_pid"]),
                    "detection_id": "face-1",
                    "outcome": "MATCHED",
                    "confidence_score": 0.85,
                },
                {
                    "student_id": str(phase3b_env["stu_inactive_pid"]),
                    "detection_id": "face-2",
                    "outcome": "UNKNOWN",
                    "selected_manually": True,
                },
            ]
        },
    )
    assert r_nonroster.status_code == 422
    assert r_nonroster.json()["error"]["code"] == "STUDENT_NOT_IN_SESSION_ROSTER"

    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT ar.status
            FROM attendance_records ar
            JOIN attendance_sessions att ON att.id = ar.attendance_session_id
            WHERE att.class_session_id = %s AND ar.student_id = %s;
            """,
            (phase3b_env["scheduled_cs_id"], phase3b_env["stu2_pid"]),
        )
        assert cur.fetchone()["status"] == "UNVERIFIED"

    # INST-DEMO baseline counts preserved untouched
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM institutions WHERE code = 'INST-DEMO') AS inst,
                (SELECT COUNT(*) FROM users WHERE institution_id = (SELECT id FROM institutions WHERE code = 'INST-DEMO')) AS users,
                (SELECT COUNT(*) FROM student_profiles sp JOIN departments d ON d.id = sp.department_id WHERE d.institution_id = (SELECT id FROM institutions WHERE code = 'INST-DEMO')) AS students;
            """
        )
        demo = cur.fetchone()
        assert demo == {"inst": 1, "users": 99, "students": 93}


async def test_identify_auto_marks_matched_present_only_when_both_flags_true(
    async_client, phase3b_env, monkeypatch, migrator_conn
):
    """
    Verifies Option A automatic PRESENT marking on calibrated identification:
    1. BIOMETRIC_IDENTIFICATION_ENABLED=False -> 503, all students stay UNVERIFIED.
    2. ENABLED=True & CALIBRATED=False -> provisional UNCERTAIN only, attendance_modified=False, all UNVERIFIED.
    3. ENABLED=True & CALIBRATED=True -> MATCHED stu1 auto-marked PRESENT (manual_override=False,
       BIOMETRIC_MATCH_CONFIRMED audit); UNCERTAIN stu2 & undetected stu3 stay UNVERIFIED; 0 ABSENT.
    4. Repeated /identify call prevents duplicates and audit spam (attendance_modified=False, auto_applied_count=0).
    """
    v1 = _unit_vec(101)
    v2 = _unit_vec(202)
    v3_unknown = _unit_vec(303)

    from app.services import face_registration_service as frs_mod
    from app.services.biometric_pipeline import BiometricExtractionResult
    from app.services.classroom_identification_service import FaceAlignmentResult

    calls = {"n": 0}

    def _fake_extract(_img_bytes: bytes) -> BiometricExtractionResult:
        calls["n"] += 1
        vec = v1 if calls["n"] == 1 else v2
        return BiometricExtractionResult(embedding=vec, quality_score=0.93, model_name=settings.ARCFACE_MODEL_NAME)

    monkeypatch.setattr(frs_mod.biometric_pipeline, "extract_embedding", _fake_extract)

    inst_id = phase3b_env["inst_id"]
    stu1_token = (await _login(async_client, inst_id, "stu1@p3b.test", phase3b_env["password"])).json()["access_token"]
    stu2_token = (await _login(async_client, inst_id, "stu2@p3b.test", phase3b_env["password"])).json()["access_token"]
    fac1_token = (await _login(async_client, inst_id, "fac1@p3b.test", phase3b_env["password"])).json()["access_token"]

    # When both flags are false, Student registration reports official_attendance_connected=False
    r_stat_off = await async_client.get("/api/v1/students/face-registration", headers=_auth(stu1_token))
    assert r_stat_off.status_code == 200
    assert r_stat_off.json()["official_attendance_connected"] is False

    jpg = _sample_jpg()
    assert (
        await async_client.post(
            "/api/v1/students/face-registration",
            headers=_auth(stu1_token),
            files={"image": ("s1.jpg", jpg, "image/jpeg")},
            data={"consent_accepted": "true", "consent_version": settings.BIOMETRIC_CONSENT_VERSION},
        )
    ).status_code == 200
    assert (
        await async_client.post(
            "/api/v1/students/face-registration",
            headers=_auth(stu2_token),
            files={"image": ("s2.jpg", jpg, "image/jpeg")},
            data={"consent_accepted": "true", "consent_version": settings.BIOMETRIC_CONSENT_VERSION},
        )
    ).status_code == 200

    assert (
        await async_client.post(
            "/api/v1/faculty/attendance/start",
            headers=_auth(fac1_token),
            json={"class_session_id": str(phase3b_env["scheduled_cs_id"])},
        )
    ).status_code == 200

    class _StubOrt:
        def get_providers(self):
            return ["CPUExecutionProvider"]

        def run(self, _out, _inp):
            return [np.zeros((1, 5, 1), dtype=np.float32)]

    monkeypatch.setattr(yolo_face_detector, "_ensure_session", lambda: (_StubOrt(), "in", "out"))
    monkeypatch.setattr(
        YoloFaceDetector,
        "postprocess_detections",
        staticmethod(lambda **_kw: [(20, 20, 80, 80, 0.96), (120, 20, 80, 80, 0.94), (220, 20, 80, 80, 0.91)]),
    )
    monkeypatch.setattr(classroom_identification_service, "_ensure_recognition_models", lambda: (object(), object()))

    align_vecs = [
        _close_vec(v1, 0.004, 601),
        (0.41 * v2.astype(np.float64) + np.sqrt(max(0.0, 1.0 - 0.41**2)) * _unit_vec(777).astype(np.float64)).astype(np.float32),
        v3_unknown,
    ]
    align_iter = {"i": 0}

    def _fake_align(*_args, **_kwargs):
        idx = align_iter["i"]
        align_iter["i"] += 1
        vec = (align_vecs[idx] / np.linalg.norm(align_vecs[idx])).astype(np.float32)
        return FaceAlignmentResult("ALIGNED", 45.0, vec)

    monkeypatch.setattr(classroom_identification_service, "_align_and_embed_yolo_face", _fake_align)

    # 1. Both flags False -> 503
    monkeypatch.setattr(settings, "BIOMETRIC_IDENTIFICATION_ENABLED", False)
    monkeypatch.setattr(settings, "BIOMETRIC_THRESHOLDS_CALIBRATED", False)
    r_off = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/identify",
        headers=_auth(fac1_token),
        files={"image": ("room.jpg", jpg, "image/jpeg")},
    )
    assert r_off.status_code == 503

    # 2. Identification enabled, thresholds uncalibrated -> no auto PRESENT marking
    monkeypatch.setattr(settings, "BIOMETRIC_IDENTIFICATION_ENABLED", True)
    r_stat_on = await async_client.get("/api/v1/students/face-registration", headers=_auth(stu1_token))
    assert r_stat_on.json()["official_attendance_connected"] is True

    align_iter["i"] = 0
    r_prov = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/identify",
        headers=_auth(fac1_token),
        files={"image": ("room.jpg", jpg, "image/jpeg")},
    )
    assert r_prov.status_code == 200
    assert r_prov.json()["attendance_modified"] is False
    assert r_prov.json()["auto_applied_count"] == 0

    # 3. Both flags True -> MATCHED stu1 auto-marked PRESENT; UNCERTAIN stu2 & undetected stu3 remain UNVERIFIED
    monkeypatch.setattr(settings, "BIOMETRIC_THRESHOLDS_CALIBRATED", True)
    align_iter["i"] = 0
    r_auto = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/identify",
        headers=_auth(fac1_token),
        files={"image": ("room.jpg", jpg, "image/jpeg")},
    )
    assert r_auto.status_code == 200, r_auto.text
    auto_data = r_auto.json()
    assert auto_data["attendance_modified"] is True
    assert auto_data["auto_applied_count"] == 1
    assert auto_data["auto_applied_student_ids"] == [str(phase3b_env["stu1_pid"])]

    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT ar.student_id, ar.status, ar.manual_override
            FROM attendance_records ar
            JOIN attendance_sessions att ON att.id = ar.attendance_session_id
            WHERE att.class_session_id = %s;
            """,
            (phase3b_env["scheduled_cs_id"],),
        )
        rows = {row["student_id"]: row for row in cur.fetchall()}
        assert len(rows) == 3
        assert rows[phase3b_env["stu1_pid"]]["status"] == "PRESENT"
        assert rows[phase3b_env["stu1_pid"]]["manual_override"] is False
        assert rows[phase3b_env["stu2_pid"]]["status"] == "UNVERIFIED"
        assert rows[phase3b_env["stu3_pid"]]["status"] == "UNVERIFIED"
        assert all(r["status"] != "ABSENT" for r in rows.values())

        cur.execute(
            """
            SELECT reason
            FROM attendance_verification_audits ava
            JOIN attendance_records ar ON ar.id = ava.attendance_record_id
            JOIN attendance_sessions att ON att.id = ar.attendance_session_id
            WHERE att.class_session_id = %s;
            """,
            (phase3b_env["scheduled_cs_id"],),
        )
        audits = cur.fetchall()
        assert len(audits) == 1
        assert "BIOMETRIC_MATCH_CONFIRMED" in audits[0]["reason"]

    # 4. Duplicate-photo retry does not create duplicate records or audit spam
    align_iter["i"] = 0
    r_repeat = await async_client.post(
        f"/api/v1/faculty/attendance/{phase3b_env['scheduled_cs_id']}/identify",
        headers=_auth(fac1_token),
        files={"image": ("room.jpg", jpg, "image/jpeg")},
    )
    assert r_repeat.status_code == 200
    assert r_repeat.json()["attendance_modified"] is False
    assert r_repeat.json()["auto_applied_count"] == 0

    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM attendance_verification_audits ava
            JOIN attendance_records ar ON ar.id = ava.attendance_record_id
            JOIN attendance_sessions att ON att.id = ar.attendance_session_id
            WHERE att.class_session_id = %s;
            """,
            (phase3b_env["scheduled_cs_id"],),
        )
        assert cur.fetchone()["cnt"] == 1


def test_calibrate_classroom_probe_extraction_pipeline(tmp_path, monkeypatch):
    """Verify calibration harness evaluates probes through YOLO -> ROI -> YuNet -> ArcFace without portrait fallback."""
    from app.services.biometric_pipeline import BiometricExtractionResult, biometric_pipeline
    from app.services.classroom_identification_service import FaceAlignmentResult
    from scripts.calibrate_biometric_thresholds import run_dataset_calibration

    (tmp_path / "enrolled" / "stu_01").mkdir(parents=True)
    (tmp_path / "probes" / "stu_01").mkdir(parents=True)
    (tmp_path / "probes" / "unknown").mkdir(parents=True)
    jpg = _sample_jpg()
    (tmp_path / "enrolled" / "stu_01" / "ref.jpg").write_bytes(jpg)
    (tmp_path / "probes" / "stu_01" / "class.jpg").write_bytes(jpg)
    (tmp_path / "probes" / "unknown" / "empty.jpg").write_bytes(jpg)

    v_known = _unit_vec(901)
    portrait_calls = {"n": 0}
    classroom_calls = {"n": 0}

    def _portrait_extract(_bytes: bytes) -> BiometricExtractionResult:
        portrait_calls["n"] += 1
        return BiometricExtractionResult(embedding=v_known, quality_score=0.95, model_name=settings.ARCFACE_MODEL_NAME)

    monkeypatch.setattr(biometric_pipeline, "extract_embedding", _portrait_extract)

    class _StubOrt:
        def run(self, _out, _inp):
            return [np.zeros((1, 5, 1), dtype=np.float32)]

    monkeypatch.setattr(yolo_face_detector, "_ensure_session", lambda: (_StubOrt(), "in", "out"))
    monkeypatch.setattr(classroom_identification_service, "_ensure_recognition_models", lambda: (object(), object()))

    # Return 1 YOLO face for probes/stu_01/class.jpg and 0 faces for probes/unknown/empty.jpg
    box_seq = iter([[(20, 20, 80, 80, 0.92)], []])
    monkeypatch.setattr(YoloFaceDetector, "postprocess_detections", staticmethod(lambda **_kw: next(box_seq)))

    def _classroom_align(*_args, **_kwargs):
        classroom_calls["n"] += 1
        return FaceAlignmentResult("ALIGNED", 40.0, _close_vec(v_known, 0.01, 902))

    monkeypatch.setattr(classroom_identification_service, "_align_and_embed_yolo_face", _classroom_align)

    report = run_dataset_calibration(str(tmp_path), probe_mode="classroom")
    assert report["probe_mode"] == "classroom"
    assert report["calibration_status"] == "UNVALIDATED_OFFLINE_REPORT"
    # Portrait extractor ran ONLY for enrolled/ (1 file), NOT for probes/!
    assert portrait_calls["n"] == 1
    assert classroom_calls["n"] == 1
    assert report["known_probes"] == 1
    assert any("NO_YOLO_FACE_DETECTED" in err for err in report["extraction_errors"])


def test_calibrate_group_annotations_hungarian_unknown_and_failures(tmp_path, monkeypatch):
    """
    Verify multi-face group-photo calibration:
    - Matching annotated faces via bbox & interior point to YOLO boxes
    - 1:1 Hungarian assignment across enrolled gallery without duplicate matches
    - Unknown impostor rejection, alignment failure counting, and missed YOLO detection reporting
    """
    from app.services.biometric_pipeline import BiometricExtractionResult, biometric_pipeline
    from app.services.classroom_identification_service import FaceAlignmentResult
    from scripts.calibrate_biometric_thresholds import run_dataset_calibration

    (tmp_path / "enrolled" / "stu_01").mkdir(parents=True)
    (tmp_path / "enrolled" / "stu_02").mkdir(parents=True)
    (tmp_path / "group_photos").mkdir(parents=True)

    jpg = _sample_jpg(width=640, height=480)
    (tmp_path / "enrolled" / "stu_01" / "ref.jpg").write_bytes(jpg)
    (tmp_path / "enrolled" / "stu_02" / "ref.jpg").write_bytes(jpg)
    (tmp_path / "group_photos" / "room1.jpg").write_bytes(jpg)

    import json

    ann = {
        "photos": [
            {
                "image": "group_photos/room1.jpg",
                "faces": [
                    {"student_key": "stu_01", "bbox": [20, 20, 80, 80]},
                    {"student_key": "stu_02", "point": [160, 60]},
                    {"student_key": "unknown", "bbox": [260, 20, 80, 80]},
                    {"student_key": "stu_01", "bbox": [380, 20, 80, 80]},
                    {"student_key": "stu_02", "bbox": [520, 380, 60, 60]},
                ],
            }
        ]
    }
    ann_path = tmp_path / "group_annotations.json"
    ann_path.write_text(json.dumps(ann), encoding="utf-8")

    v1 = _unit_vec(1101)
    v2 = _unit_vec(1202)
    v_unknown = _unit_vec(1303)
    enroll_vecs = iter([v1, v2])

    monkeypatch.setattr(
        biometric_pipeline,
        "extract_embedding",
        lambda _b: BiometricExtractionResult(embedding=next(enroll_vecs), quality_score=0.95, model_name=settings.ARCFACE_MODEL_NAME),
    )

    class _StubOrt:
        def run(self, _out, _inp):
            return [np.zeros((1, 5, 1), dtype=np.float32)]

    monkeypatch.setattr(yolo_face_detector, "_ensure_session", lambda: (_StubOrt(), "in", "out"))
    monkeypatch.setattr(classroom_identification_service, "_ensure_recognition_models", lambda: (object(), object()))
    monkeypatch.setattr(
        YoloFaceDetector,
        "postprocess_detections",
        staticmethod(
            lambda **_kw: [
                (20, 20, 80, 80, 0.96),
                (120, 20, 80, 80, 0.94),
                (260, 20, 80, 80, 0.91),
                (380, 20, 80, 80, 0.85),
            ]
        ),
    )

    # Box 0 -> matches v1, Box 1 -> matches v2, Box 2 -> unknown orthogonal vector, Box 3 -> blurry failure
    def _align_by_bbox(*_args, bbox, **_kwargs):
        bx = bbox[0]
        if bx == 20:
            return FaceAlignmentResult("ALIGNED", 44.0, _close_vec(v1, 0.005, 1401))
        if bx == 120:
            return FaceAlignmentResult("ALIGNED", 41.0, _close_vec(v2, 0.005, 1402))
        if bx == 260:
            return FaceAlignmentResult("ALIGNED", 39.0, v_unknown)
        return FaceAlignmentResult("IMAGE_TOO_BLURRY", 4.1, None)

    monkeypatch.setattr(classroom_identification_service, "_align_and_embed_yolo_face", _align_by_bbox)

    report = run_dataset_calibration(str(tmp_path), group_annotations_path=str(ann_path))
    assert report["calibration_status"] == "UNVALIDATED_OFFLINE_REPORT"
    assert report["probe_mode"] == "group_annotations"
    assert report["group_photos_evaluated"] == 1
    assert report["total_annotated_faces"] == 5
    assert report["missed_yolo_detections"] == 1
    assert report["alignment_failures"] == {"IMAGE_TOO_BLURRY": 1}
    assert report["aligned_probes_count"] == 3
    assert report["known_probes"] == 2
    assert report["unknown_probes"] == 1
    assert report["hungarian_1to1_summary"] == {
        "correct_matches": 2,
        "misidentifications": 0,
        "uncertain_or_missed_known": 0,
        "unknown_rejected": 1,
        "unknown_uncertain": 0,
        "unknown_false_accepts": 0,
        "duplicate_student_assignments": 0,
    }


def test_calibrate_edge_cases_single_identity_margin_and_unknown_uncertain(tmp_path, monkeypatch):
    """
    Verify calibration edge cases:
    1. Fewer than two enrolled identities leaves genuine_margin_p10 as None (never > 1.0 fallback).
    2. Unknown impostor face classified as UNCERTAIN increments unknown_uncertain (not uncertain_or_missed_known).
    """
    import json
    from app.services.biometric_pipeline import BiometricExtractionResult, biometric_pipeline
    from app.services.classroom_identification_service import FaceAlignmentResult
    from scripts.calibrate_biometric_thresholds import compute_cosine_similarity_metrics, run_dataset_calibration

    # 1. Single enrolled identity -> genuine_margin_p10 is None
    v1 = _unit_vec(2101)
    single_report = compute_cosine_similarity_metrics(
        {"stu_01": v1},
        [("stu_01", _close_vec(v1, 0.01, 2102))],
    )
    assert single_report["genuine_margin_p10"] is None

    # 2. Unknown face with similarity ~0.38 (between 0.30 uncertain and 0.45 match) -> unknown_uncertain == 1
    v2 = _unit_vec(2201)
    v_orth = _unit_vec(2301)
    v_orth = v_orth - float(np.dot(v_orth, v2)) * v2
    v_orth = (v_orth / np.linalg.norm(v_orth)).astype(np.float32)
    # Construct unit vector with cos(sim) = 0.38 against v2
    alpha = 0.38
    v_ambiguous_unknown = (alpha * v2 + float(np.sqrt(1.0 - alpha * alpha)) * v_orth).astype(np.float32)
    v_ambiguous_unknown /= float(np.linalg.norm(v_ambiguous_unknown))

    (tmp_path / "enrolled" / "stu_01").mkdir(parents=True)
    (tmp_path / "enrolled" / "stu_02").mkdir(parents=True)
    (tmp_path / "group_photos").mkdir(parents=True)

    jpg = _sample_jpg(width=640, height=480)
    (tmp_path / "enrolled" / "stu_01" / "ref.jpg").write_bytes(jpg)
    (tmp_path / "enrolled" / "stu_02" / "ref.jpg").write_bytes(jpg)
    (tmp_path / "group_photos" / "room2.jpg").write_bytes(jpg)

    ann = {
        "photos": [
            {
                "image": "group_photos/room2.jpg",
                "faces": [
                    {"student_key": "stu_01", "bbox": [20, 20, 80, 80]},
                    {"student_key": "unknown", "bbox": [140, 20, 80, 80]},
                ],
            }
        ]
    }
    ann_path = tmp_path / "group_annotations.json"
    ann_path.write_text(json.dumps(ann), encoding="utf-8")

    enroll_vecs = iter([v1, v2])
    monkeypatch.setattr(
        biometric_pipeline,
        "extract_embedding",
        lambda _b: BiometricExtractionResult(embedding=next(enroll_vecs), quality_score=0.95, model_name=settings.ARCFACE_MODEL_NAME),
    )

    class _StubOrt:
        def run(self, _out, _inp):
            return [np.zeros((1, 5, 1), dtype=np.float32)]

    monkeypatch.setattr(yolo_face_detector, "_ensure_session", lambda: (_StubOrt(), "in", "out"))
    monkeypatch.setattr(classroom_identification_service, "_ensure_recognition_models", lambda: (object(), object()))
    monkeypatch.setattr(
        YoloFaceDetector,
        "postprocess_detections",
        staticmethod(lambda **_kw: [(20, 20, 80, 80, 0.96), (140, 20, 80, 80, 0.92)]),
    )
    monkeypatch.setattr(
        classroom_identification_service,
        "_align_and_embed_yolo_face",
        lambda *_a, bbox, **_kw: FaceAlignmentResult(
            "ALIGNED",
            42.0,
            _close_vec(v1, 0.005, 2401) if bbox[0] == 20 else v_ambiguous_unknown,
        ),
    )

    report = run_dataset_calibration(str(tmp_path), group_annotations_path=str(ann_path))
    assert isinstance(report["genuine_margin_p10"], float)
    assert -2.0 <= report["genuine_margin_p10"] <= 2.0
    assert report["hungarian_1to1_summary"] == {
        "correct_matches": 1,
        "misidentifications": 0,
        "uncertain_or_missed_known": 0,
        "unknown_rejected": 0,
        "unknown_uncertain": 1,
        "unknown_false_accepts": 0,
        "duplicate_student_assignments": 0,
    }
