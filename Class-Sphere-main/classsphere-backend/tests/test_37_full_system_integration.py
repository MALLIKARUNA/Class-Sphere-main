"""
Test Suite 37: Stage 8 — Full System Integration Testing (S8-01 through S8-11).

Drives chronological end-to-end workflows across all 4 ClassSphere roles
(ADMIN -> HOD -> FACULTY -> STUDENT) purely over FastAPI endpoints inside isolated
test tenants (`INST-DEV` & `FOREIGN-SYS`), while verifying `INST-DEMO` baseline
invariants before and after execution.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

import cv2
import numpy as np
import pytest

from app.core.config import settings
from app.core.security import get_password_hash
from app.services.auth_service import DEV_INSTITUTION_ID
from app.services.biometric_pipeline import BiometricPipeline, DetectedFace
from app.services.face_registration_service import FaceRegistrationService
from tests.conftest import purge_institution_records

_DEV_INST_CODE = "INST-DEV"
_FOREIGN_INST_CODE = "FOREIGN-SYS"
_DAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"]


def _today_day_name() -> str:
    return _DAYS[min(datetime.now().weekday(), 5)]


async def _login(
    async_client,
    institution_id: uuid.UUID,
    identifier: str,
    password: str,
    selected_role: str | None = None,
):
    payload = {
        "email": identifier,
        "password": password,
        "institution_id": str(institution_id),
    }
    if selected_role is not None:
        payload["selected_role"] = selected_role
    return await async_client.post("/api/v1/auth/login", json=payload)


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_sample_face_jpg() -> bytes:
    img = np.full((320, 320, 3), (130, 140, 150), dtype=np.uint8)
    cv2.rectangle(img, (80, 70), (240, 250), (170, 160, 155), -1)
    cv2.circle(img, (130, 140), 12, (40, 40, 40), -1)
    cv2.circle(img, (190, 140), 12, (40, 40, 40), -1)
    cv2.line(img, (160, 145), (160, 185), (70, 70, 70), 3)
    cv2.ellipse(img, (160, 210), (26, 10), 0, 0, 180, (55, 55, 55), 3)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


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
        return [
            DetectedFace(
                bbox=(int(cx - 80), int(cy - 90), 160, 180),
                confidence=0.98,
                landmarks_5pt=landmarks,
            )
        ]


@pytest.fixture
def full_system_fixture(migrator_conn):
    """Provisions isolated INST-DEV (minimal Admin seed) + FOREIGN-SYS peer tenant."""
    suffix = uuid.uuid4().hex[:8].upper()
    pwd = "SysPass!2026"
    pwd_hash = get_password_hash(pwd)

    dev_inst_id = DEV_INSTITUTION_ID
    dev_admin_uid = uuid.uuid4()
    dev_admin_email = f"sys.admin.{suffix.lower()}@dev.edu"

    foreign_inst_id = uuid.uuid4()
    foreign_dept_id = uuid.uuid4()
    foreign_admin_uid = uuid.uuid4()
    foreign_hod_uid = uuid.uuid4()
    foreign_stu_uid = uuid.uuid4()
    foreign_admin_email = f"fgn.admin.{suffix.lower()}@foreign.edu"
    foreign_hod_email = f"fgn.hod.{suffix.lower()}@foreign.edu"
    foreign_stu_email = f"fgn.stu.{suffix.lower()}@foreign.edu"

    with migrator_conn.cursor() as cur:
        cur.execute(
            "DELETE FROM biometric_consent_audit_logs WHERE institution_id IN (%s, %s);",
            (dev_inst_id, foreign_inst_id),
        )
        purge_institution_records(cur, _DEV_INST_CODE)
        purge_institution_records(cur, _FOREIGN_INST_CODE)

        # DEV institution + initial Admin only; departments/academics created via APIs
        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, %s, 'Stage 8 System Campus', %s, 'Asia/Kolkata', true);
            """,
            (dev_inst_id, _DEV_INST_CODE, f"sys-dev.{suffix.lower()}.classsphere.edu"),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, NULL, %s, 'System Integration Admin', %s, true, false);
            """,
            (dev_admin_uid, dev_inst_id, dev_admin_email, pwd_hash),
        )
        cur.execute(
            "INSERT INTO user_roles (user_id, role) VALUES (%s, 'ADMIN');",
            (dev_admin_uid,),
        )

        # FOREIGN tenant with Admin + Dept + HOD + Student for isolation tests
        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, %s, 'Foreign System Campus', %s, 'UTC', true);
            """,
            (foreign_inst_id, _FOREIGN_INST_CODE, f"fgn-sys.{suffix.lower()}.classsphere.edu"),
        )
        cur.execute(
            "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'BIO', 'Biology', true);",
            (foreign_dept_id, foreign_inst_id),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES
                (%s, %s, NULL, %s, 'Foreign Sys Admin', %s, true, false),
                (%s, %s, %s, %s, 'Foreign Bio HOD', %s, true, false),
                (%s, %s, %s, %s, 'Foreign Bio Student', %s, true, false);
            """,
            (
                foreign_admin_uid, foreign_inst_id, foreign_admin_email, pwd_hash,
                foreign_hod_uid, foreign_inst_id, foreign_dept_id, foreign_hod_email, pwd_hash,
                foreign_stu_uid, foreign_inst_id, foreign_dept_id, foreign_stu_email, pwd_hash,
            ),
        )
        cur.execute(
            """
            INSERT INTO user_roles (user_id, role)
            VALUES (%s, 'ADMIN'), (%s, 'HOD'), (%s, 'FACULTY'), (%s, 'STUDENT');
            """,
            (foreign_admin_uid, foreign_hod_uid, foreign_hod_uid, foreign_stu_uid),
        )

    try:
        yield {
            "suffix": suffix,
            "password": pwd,
            "dev": {
                "inst_id": dev_inst_id,
                "admin_uid": dev_admin_uid,
                "admin_email": dev_admin_email,
            },
            "foreign": {
                "inst_id": foreign_inst_id,
                "dept_id": foreign_dept_id,
                "admin_uid": foreign_admin_uid,
                "admin_email": foreign_admin_email,
                "hod_email": foreign_hod_email,
                "stu_email": foreign_stu_email,
            },
        }
    finally:
        with migrator_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM biometric_consent_audit_logs WHERE institution_id IN (%s, %s);",
                (dev_inst_id, foreign_inst_id),
            )
            purge_institution_records(cur, _DEV_INST_CODE)
            purge_institution_records(cur, _FOREIGN_INST_CODE)


async def _provision_cse_academic_chain(
    async_client, migrator_conn, fx: dict
) -> dict:
    """
    Drives full Stage 3-5 HTTP onboarding from zero department to published timetable + live session.
    Returns IDs and auth emails for Admin, HOD+FACULTY, Dedicated FACULTY, and Student.
    """
    dev_id = fx["dev"]["inst_id"]
    pwd = fx["password"]
    admin_tok = (await _login(async_client, dev_id, fx["dev"]["admin_email"], pwd)).json()["access_token"]
    ah = _auth_header(admin_tok)

    # 1. Institution update -> Mode B institution ledger #1
    r_inst = await async_client.patch(
        "/api/v1/admin/institution",
        headers=ah,
        json={"name": "ClassSphere Integrated University"},
    )
    assert r_inst.status_code == 200
    assert r_inst.json()["institution_audit_recorded"] is True

    # 2. Departments CSE + ECE -> each gets genesis department ledger block #1
    r_cse = await async_client.post(
        "/api/v1/admin/departments",
        headers=ah,
        json={"code": "cse", "name": "Computer Science & Engineering", "is_active": True},
    )
    assert r_cse.status_code == 201 and r_cse.json()["code"] == "CSE"
    dept_cse_id = r_cse.json()["id"]

    r_ece = await async_client.post(
        "/api/v1/admin/departments",
        headers=ah,
        json={"code": "ece", "name": "Electronics & Communication", "is_active": True},
    )
    assert r_ece.status_code == 201
    dept_ece_id = r_ece.json()["id"]

    # 3. Batch -> Section -> Subjects (active + inactive to guard timetable)
    r_batch = await async_client.post(
        "/api/v1/admin/academics/batches",
        headers=ah,
        json={"department_id": dept_cse_id, "name": "Batch 2026-2030", "start_year": 2026, "end_year": 2030},
    )
    assert r_batch.status_code == 201
    batch_id = r_batch.json()["id"]

    r_sec = await async_client.post(
        "/api/v1/admin/academics/sections",
        headers=ah,
        json={"department_id": dept_cse_id, "batch_id": batch_id, "name": "CSE-A"},
    )
    assert r_sec.status_code == 201
    sec_id = r_sec.json()["id"]

    r_subj = await async_client.post(
        "/api/v1/admin/academics/subjects",
        headers=ah,
        json={"department_id": dept_cse_id, "code": "cs801", "name": "Integrated Systems Engineering", "credits": 4},
    )
    assert r_subj.status_code == 201 and r_subj.json()["code"] == "CS801"
    subj_id = r_subj.json()["id"]

    r_subj_off = await async_client.post(
        "/api/v1/admin/academics/subjects",
        headers=ah,
        json={"department_id": dept_cse_id, "code": "cs999", "name": "Retired Elective", "credits": 2, "is_active": False},
    )
    assert r_subj_off.status_code == 201
    subj_off_id = r_subj_off.json()["id"]

    # 4. Create dual-role HOD+FACULTY, dedicated FACULTY, and STUDENT accounts
    sfx = fx["suffix"].lower()
    hod_email = f"hod.int.{sfx}@dev.edu"
    fac_email = f"fac.int.{sfx}@dev.edu"
    stu_email = f"stu.int.{sfx}@dev.edu"

    r_u_hod = await async_client.post(
        "/api/v1/admin/users",
        headers=ah,
        json={
            "email": hod_email,
            "full_name": "Dr. Integrated HOD",
            "password": pwd,
            "roles": ["HOD", "FACULTY"],
            "department_id": dept_cse_id,
        },
    )
    assert r_u_hod.status_code == 201
    hod_uid = r_u_hod.json()["id"]

    r_u_fac = await async_client.post(
        "/api/v1/admin/users",
        headers=ah,
        json={
            "email": fac_email,
            "full_name": "Prof. Dedicated Faculty",
            "password": pwd,
            "roles": ["FACULTY"],
            "department_id": dept_cse_id,
        },
    )
    assert r_u_fac.status_code == 201
    fac_uid = r_u_fac.json()["id"]

    r_u_stu = await async_client.post(
        "/api/v1/admin/users",
        headers=ah,
        json={
            "email": stu_email,
            "full_name": "Riya Integrated Student",
            "password": pwd,
            "roles": ["STUDENT"],
            "department_id": dept_cse_id,
        },
    )
    assert r_u_stu.status_code == 201
    stu_uid = r_u_stu.json()["id"]

    # Check unprovisioned list includes all 3 before provisioning
    unprov = (await async_client.get(f"/api/v1/admin/academics/unprovisioned-users?department_id={dept_cse_id}", headers=ah)).json()
    unprov_ids = {u["user_id"] for u in unprov["users"]}
    assert {hod_uid, fac_uid, stu_uid}.issubset(unprov_ids)

    # 5. Provision Faculty & Student Profiles
    emp_hod = f"EMP-HOD-{fx['suffix']}"
    emp_fac = f"EMP-FAC-{fx['suffix']}"
    roll_no = f"26CS-{fx['suffix'][:4]}"
    enroll_no = f"ENR-SYS-{fx['suffix']}"

    fp_hod = await async_client.post(
        "/api/v1/admin/academics/faculty",
        headers=ah,
        json={
            "department_id": dept_cse_id,
            "user_id": hod_uid,
            "employee_code": emp_hod,
            "designation": "Head of Department",
            "max_weekly_hours": 14,
        },
    )
    assert fp_hod.status_code == 201
    hod_pid = fp_hod.json()["id"]

    fp_fac = await async_client.post(
        "/api/v1/admin/academics/faculty",
        headers=ah,
        json={
            "department_id": dept_cse_id,
            "user_id": fac_uid,
            "employee_code": emp_fac,
            "designation": "Assistant Professor",
            "max_weekly_hours": 18,
        },
    )
    assert fp_fac.status_code == 201
    fac_pid = fp_fac.json()["id"]

    sp_stu = await async_client.post(
        "/api/v1/admin/academics/students",
        headers=ah,
        json={
            "department_id": dept_cse_id,
            "user_id": stu_uid,
            "section_id": sec_id,
            "roll_number": roll_no,
            "enrollment_number": enroll_no,
        },
    )
    assert sp_stu.status_code == 201
    stu_pid = sp_stu.json()["id"]

    # Confirm unprovisioned queue drained cleanly for CSE
    unprov_after = (await async_client.get(f"/api/v1/admin/academics/unprovisioned-users?department_id={dept_cse_id}", headers=ah)).json()
    assert unprov_after["total_count"] == 0

    # 6. Physical Classroom dependency (Classroom CRUD deferred from Stage 5)
    room_id = str(uuid.uuid4())
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO classrooms (id, department_id, room_number, building, floor, desk_capacity, has_camera, is_active)
            VALUES (%s, %s, 'SYS-301', 'Engineering Block', 3, 60, true, true);
            """,
            (room_id, dept_cse_id),
        )

    return {
        "admin_tok": admin_tok,
        "dept_cse_id": dept_cse_id,
        "dept_ece_id": dept_ece_id,
        "batch_id": batch_id,
        "sec_id": sec_id,
        "subj_id": subj_id,
        "subj_off_id": subj_off_id,
        "room_id": room_id,
        "room_number": "SYS-301",
        "hod_uid": hod_uid,
        "hod_pid": hod_pid,
        "hod_email": hod_email,
        "fac_uid": fac_uid,
        "fac_pid": fac_pid,
        "fac_email": fac_email,
        "emp_fac": emp_fac,
        "stu_uid": stu_uid,
        "stu_pid": stu_pid,
        "stu_email": stu_email,
        "roll_no": roll_no,
        "enroll_no": enroll_no,
    }


@pytest.mark.asyncio
async def test_s8_01_auth_refresh_multirole_and_stale_token_lifecycle(
    async_client, migrator_conn, full_system_fixture
):
    ctx = await _provision_cse_academic_chain(async_client, migrator_conn, full_system_fixture)
    dev_id = full_system_fixture["dev"]["inst_id"]
    pwd = full_system_fixture["password"]

    # 1. Dual-role HOD+FACULTY ambiguous login requires role selection
    ambig = await _login(async_client, dev_id, ctx["hod_email"], pwd)
    assert ambig.status_code == 401
    assert ambig.json()["error"]["code"] == "ROLE_SELECTION_REQUIRED"

    hod_login = await _login(async_client, dev_id, ctx["hod_email"], pwd, selected_role="HOD")
    assert hod_login.status_code == 200
    assert hod_login.json()["user"]["role"] == "HOD"
    hod_access = hod_login.json()["access_token"]
    hod_refresh = hod_login.json()["refresh_token"]

    # Same user selects FACULTY cleanly
    fac_ctx_login = await _login(async_client, dev_id, ctx["hod_email"], pwd, selected_role="FACULTY")
    assert fac_ctx_login.status_code == 200
    assert fac_ctx_login.json()["user"]["role"] == "FACULTY"

    # 2. Alternative login identifiers (roll_number, enrollment_number, employee_code)
    assert (await _login(async_client, dev_id, ctx["roll_no"], pwd)).status_code == 200
    assert (await _login(async_client, dev_id, ctx["enroll_no"], pwd)).status_code == 200
    assert (await _login(async_client, dev_id, ctx["emp_fac"], pwd)).status_code == 200

    # 3. /auth/me, /auth/refresh rotation, and /auth/logout
    me_res = await async_client.get("/api/v1/auth/me", headers=_auth_header(hod_access))
    assert me_res.status_code == 200
    assert me_res.json()["email"] == ctx["hod_email"]

    ref_res = await async_client.post("/api/v1/auth/refresh", json={"refresh_token": hod_refresh})
    assert ref_res.status_code == 200
    assert ref_res.json()["user"]["role"] == "HOD"
    rotated_access = ref_res.json()["access_token"]
    rotated_refresh = ref_res.json()["refresh_token"]

    assert (await async_client.get("/api/v1/hod/dashboard", headers=_auth_header(rotated_access))).status_code == 200

    logout_res = await async_client.post("/api/v1/auth/logout", headers=_auth_header(rotated_access))
    assert logout_res.status_code == 200

    # 4. Revoking HOD role rejects prior HOD access token (ROLE_MISMATCH) while refresh reconciles cleanly to remaining FACULTY role
    demote_hod = await async_client.put(
        f"/api/v1/admin/users/{ctx['hod_uid']}/roles",
        headers=_auth_header(ctx["admin_tok"]),
        json={"roles": ["FACULTY"], "department_id": ctx["dept_cse_id"]},
    )
    assert demote_hod.status_code == 200
    revoked_access = await async_client.get("/api/v1/hod/dashboard", headers=_auth_header(rotated_access))
    assert revoked_access.status_code == 401
    reconciled_ref = await async_client.post("/api/v1/auth/refresh", json={"refresh_token": rotated_refresh})
    assert reconciled_ref.status_code == 200 and reconciled_ref.json()["user"]["role"] == "FACULTY"

    # 5. Deactivate dedicated faculty user via Admin -> access & refresh tokens fail immediately
    fac_login = await _login(async_client, dev_id, ctx["fac_email"], pwd)
    fac_access = fac_login.json()["access_token"]
    fac_refresh = fac_login.json()["refresh_token"]

    deact = await async_client.patch(
        f"/api/v1/admin/users/{ctx['fac_uid']}",
        headers=_auth_header(ctx["admin_tok"]),
        json={"is_active": False},
    )
    assert deact.status_code == 200 and deact.json()["is_active"] is False

    stale_get = await async_client.get("/api/v1/faculty/dashboard", headers=_auth_header(fac_access))
    assert stale_get.status_code == 401
    stale_ref = await async_client.post("/api/v1/auth/refresh", json={"refresh_token": fac_refresh})
    assert stale_ref.status_code == 401
    assert (await async_client.post("/api/v1/auth/refresh", json={"refresh_token": "not.a.jwt"})).status_code == 401


@pytest.mark.asyncio
async def test_s8_02_03_admin_onboarding_academic_provisioning_and_timetable_lifecycle(
    async_client, migrator_conn, full_system_fixture
):
    ctx = await _provision_cse_academic_chain(async_client, migrator_conn, full_system_fixture)
    dev_id = full_system_fixture["dev"]["inst_id"]
    pwd = full_system_fixture["password"]

    hod_tok = (await _login(async_client, dev_id, ctx["hod_email"], pwd, selected_role="HOD")).json()["access_token"]
    fac_tok = (await _login(async_client, dev_id, ctx["fac_email"], pwd)).json()["access_token"]
    stu_tok = (await _login(async_client, dev_id, ctx["stu_email"], pwd)).json()["access_token"]
    hh, fh, sh = _auth_header(hod_tok), _auth_header(fac_tok), _auth_header(stu_tok)

    # 1. HOD workspace exposes newly Admin-provisioned Section, active Subject, Faculty & Room (inactive subject flagged is_active=False)
    ws = (await async_client.get("/api/v1/hod/timetable/workspace", headers=hh)).json()
    assert any(s["id"] == ctx["sec_id"] for s in ws["catalog"]["sections"])
    assert any(f["id"] == ctx["fac_pid"] for f in ws["catalog"]["faculty"])
    assert any(sb["id"] == ctx["subj_id"] for sb in ws["catalog"]["subjects"])
    inactive_sb = next((sb for sb in ws["catalog"]["subjects"] if sb["id"] == ctx["subj_off_id"]), None)
    assert inactive_sb is not None and inactive_sb["is_active"] is False

    # 2. Create DRAFT version -> add valid slot -> conflict rejected -> inactive subject rejected
    v_res = await async_client.post(
        "/api/v1/hod/timetable/versions",
        headers=hh,
        json={"academic_term": "Fall 2026"},
    )
    assert v_res.status_code == 201
    ver_id = v_res.json()["id"]

    today_day = _today_day_name()
    slot_res = await async_client.post(
        f"/api/v1/hod/timetable/versions/{ver_id}/slots",
        headers=hh,
        json={
            "faculty_id": ctx["fac_pid"],
            "room_id": ctx["room_id"],
            "subject_id": ctx["subj_id"],
            "section_id": ctx["sec_id"],
            "day_of_week": today_day,
            "start_minute": 540,
            "end_minute": 600,
        },
    )
    assert slot_res.status_code == 201

    # Overlap with same section/faculty/room -> 409 TIMETABLE_SLOT_CONFLICT
    conflict_slot = await async_client.post(
        f"/api/v1/hod/timetable/versions/{ver_id}/slots",
        headers=hh,
        json={
            "faculty_id": ctx["fac_pid"],
            "room_id": ctx["room_id"],
            "subject_id": ctx["subj_id"],
            "section_id": ctx["sec_id"],
            "day_of_week": today_day,
            "start_minute": 570,
            "end_minute": 630,
        },
    )
    assert conflict_slot.status_code == 409

    # Inactive subject blocked from draft slot (400 INACTIVE_SUBJECT_REFERENCE)
    inactive_slot = await async_client.post(
        f"/api/v1/hod/timetable/versions/{ver_id}/slots",
        headers=hh,
        json={
            "faculty_id": ctx["hod_pid"],
            "room_id": ctx["room_id"],
            "subject_id": ctx["subj_off_id"],
            "section_id": ctx["sec_id"],
            "day_of_week": today_day,
            "start_minute": 600,
            "end_minute": 660,
        },
    )
    assert inactive_slot.status_code == 400
    assert inactive_slot.json()["error"]["code"] == "INACTIVE_SUBJECT_REFERENCE"

    # 3. Version status transitions: DRAFT -> SUBMITTED -> REJECTED -> DRAFT -> PUBLISHED
    assert (await async_client.post(f"/api/v1/hod/timetable/versions/{ver_id}/status", headers=hh, json={"status": "SUBMITTED"})).status_code == 200
    assert (await async_client.post(f"/api/v1/hod/timetable/versions/{ver_id}/status", headers=hh, json={"status": "REJECTED"})).status_code == 200
    assert (await async_client.post(f"/api/v1/hod/timetable/versions/{ver_id}/status", headers=hh, json={"status": "DRAFT"})).status_code == 200

    pub_res = await async_client.post(
        f"/api/v1/hod/timetable/versions/{ver_id}/publish",
        headers=hh,
        json={"notes": "Stage 8 full lifecycle publication"},
    )
    assert pub_res.status_code == 200
    assert pub_res.json()["audit_block_index"] == 9  # Dept(1)+Batch(2)+Sec(3)+Subj(4)+OffSubj(5)+Fac1(6)+Fac2(7)+Stu(8)+Publish(9)

    # 4. Faculty timetable & Student dashboard reflect newly published slot immediately
    fac_tt = (await async_client.get("/api/v1/faculty/timetable", headers=fh)).json()
    assert fac_tt["slot_count"] == 1
    assert fac_tt["slots"][0]["subject_code"] == "CS801"

    stu_dash = (await async_client.get("/api/v1/students/dashboard", headers=sh)).json()
    assert stu_dash["student"]["roll_number"] == ctx["roll_no"]
    if datetime.now().weekday() < 6:
        assert len(stu_dash["today_schedule"]) == 1
        assert stu_dash["today_schedule"][0]["subject_code"] == "CS801"

    # 5. HOD audit logs & timetable published summary confirm chain validity
    hod_tt = await async_client.get("/api/v1/hod/timetable", headers=hh)
    assert hod_tt.status_code == 200
    hod_logs = (await async_client.get("/api/v1/hod/audit-logs", headers=hh)).json()
    assert hod_logs["chain_valid"] is True


@pytest.mark.asyncio
async def test_s8_04_06_faculty_operations_finalization_dispute_and_audit_loop(
    async_client, migrator_conn, full_system_fixture
):
    ctx = await _provision_cse_academic_chain(async_client, migrator_conn, full_system_fixture)
    dev_id = full_system_fixture["dev"]["inst_id"]
    pwd = full_system_fixture["password"]

    hod_tok = (await _login(async_client, dev_id, ctx["hod_email"], pwd, selected_role="HOD")).json()["access_token"]
    fac_tok = (await _login(async_client, dev_id, ctx["fac_email"], pwd)).json()["access_token"]
    stu_tok = (await _login(async_client, dev_id, ctx["stu_email"], pwd)).json()["access_token"]
    hh, fh, sh, ah = _auth_header(hod_tok), _auth_header(fac_tok), _auth_header(stu_tok), _auth_header(ctx["admin_tok"])

    # Create & publish a timetable slot via HOD API
    v_res = await async_client.post("/api/v1/hod/timetable/versions", headers=hh, json={"academic_term": "Fall 2026"})
    ver_id = v_res.json()["id"]
    slot_res = await async_client.post(
        f"/api/v1/hod/timetable/versions/{ver_id}/slots",
        headers=hh,
        json={
            "faculty_id": ctx["fac_pid"],
            "room_id": ctx["room_id"],
            "subject_id": ctx["subj_id"],
            "section_id": ctx["sec_id"],
            "day_of_week": _today_day_name(),
            "start_minute": 540,
            "end_minute": 600,
        },
    )
    slot_id = slot_res.json()["id"]
    assert (await async_client.post(f"/api/v1/hod/timetable/versions/{ver_id}/publish", headers=hh, json={"notes": "Ops publish"})).status_code == 200

    # Open today's class_session, attendance_session, UNVERIFIED attendance_record, and activity telemetry
    cs_id = str(uuid.uuid4())
    att_sess_id = str(uuid.uuid4())
    att_rec_id = str(uuid.uuid4())
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture, started_at)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false, CURRENT_TIMESTAMP);
            """,
            (cs_id, ctx["dept_cse_id"], slot_id, ctx["fac_pid"], ctx["room_id"]),
        )
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES (%s, %s, %s, 0, 0, 1, 1, false);
            """,
            (att_sess_id, ctx["dept_cse_id"], cs_id),
        )
        cur.execute(
            """
            INSERT INTO attendance_records (id, attendance_session_id, student_id, status, confidence_score, manual_override)
            VALUES (%s, %s, %s, 'UNVERIFIED', 0.5900, false);
            """,
            (att_rec_id, att_sess_id, ctx["stu_pid"]),
        )
        cur.execute(
            """
            INSERT INTO activity_events (department_id, class_session_id, event_code, event_timestamp, location_marker, is_demo_fixture)
            VALUES (%s, %s, 'PHONE', CURRENT_TIMESTAMP, 'Desk-A1', false);
            """,
            (ctx["dept_cse_id"], cs_id),
        )

    # 1. Exercise ALL previously untested Faculty read routes
    for path in [
        "/api/v1/faculty/today-classes",
        "/api/v1/faculty/dashboard",
        "/api/v1/faculty/daily-overview",
        f"/api/v1/faculty/class-log/{cs_id}",
        f"/api/v1/faculty/class-dashboard/{cs_id}",
        f"/api/v1/faculty/attendance/{cs_id}",
        f"/api/v1/faculty/activity/{cs_id}",
    ]:
        r = await async_client.get(path, headers=fh)
        assert r.status_code == 200, f"{path} failed: {r.text}"

    # 2. Override attendance UNVERIFIED -> ABSENT, then finalize session -> subsequent override fails 409
    ov_res = await async_client.post(
        f"/api/v1/faculty/attendance/{cs_id}/override",
        headers=fh,
        json={"record_id": att_rec_id, "status": "ABSENT", "reason": "Student arrived after gate closure"},
    )
    assert ov_res.status_code == 200 and ov_res.json()["audited"] is True

    fin_res = await async_client.post(f"/api/v1/faculty/attendance/{cs_id}/finalize", headers=fh)
    assert fin_res.status_code == 200 and fin_res.json()["is_finalized"] is True

    re_fin = await async_client.post(f"/api/v1/faculty/attendance/{cs_id}/finalize", headers=fh)
    assert re_fin.status_code == 409 and re_fin.json()["error"]["code"] == "ALREADY_FINALIZED"

    post_fin_ov = await async_client.post(
        f"/api/v1/faculty/attendance/{cs_id}/override",
        headers=fh,
        json={"record_id": att_rec_id, "status": "PRESENT", "reason": "Attempt after lock"},
    )
    assert post_fin_ov.status_code == 409 and post_fin_ov.json()["error"]["code"] == "SESSION_FINALIZED"

    # Complete class_session so Student can see completed record & dispute cleanly
    with migrator_conn.cursor() as cur:
        cur.execute("UPDATE class_sessions SET status = 'COMPLETED', ended_at = CURRENT_TIMESTAMP WHERE id = %s;", (cs_id,))

    # 3. Exercise Student portal routes & submit Attendance Dispute
    for spath in [
        "/api/v1/students/dashboard",
        "/api/v1/students/class-companion",
        "/api/v1/students/attendance/subject-wise",
        "/api/v1/students/attendance/history",
        "/api/v1/students/activity",
        "/api/v1/students/activity/comparison",
        "/api/v1/students/profile",
    ]:
        r = await async_client.get(spath, headers=sh)
        assert r.status_code == 200, f"{spath} failed: {r.text}"

    disp_create = await async_client.post(
        "/api/v1/students/attendance/disputes",
        headers=sh,
        json={"attendance_record_id": att_rec_id, "student_reason": "I was seated in row 1 when camera moved."},
    )
    assert disp_create.status_code == 201
    disp_id = disp_create.json()["id"]

    # 4. HOD reviews UNDER_REVIEW -> ACCEPTED -> atomic record PRESENT + student notification + audit override
    assert (await async_client.post(f"/api/v1/hod/attendance/disputes/{disp_id}/review", headers=hh, json={"decision": "UNDER_REVIEW"})).status_code == 200
    acc_res = await async_client.post(
        f"/api/v1/hod/attendance/disputes/{disp_id}/review",
        headers=hh,
        json={"decision": "ACCEPTED", "attendance_status": "PRESENT", "resolution_notes": "Confirmed with instructor roster"},
    )
    assert acc_res.status_code == 200

    # Student sees ACCEPTED dispute & marks notifications read via read-all
    stu_hist = (await async_client.get("/api/v1/students/attendance/history", headers=sh)).json()
    assert stu_hist["records"][0]["status"] == "PRESENT"
    notifs = (await async_client.get("/api/v1/notifications", headers=sh)).json()
    assert notifs["unread_count"] >= 1
    assert (await async_client.post("/api/v1/notifications/read-all", headers=sh)).status_code == 200
    assert (await async_client.get("/api/v1/notifications", headers=sh)).json()["unread_count"] == 0

    # 5. Exercise ALL untested HOD governance endpoints + Admin Dashboard + Stage 7 Attendance Overrides
    for hpath in [
        "/api/v1/hod/dashboard",
        "/api/v1/hod/review",
        "/api/v1/hod/faculty-overview",
        "/api/v1/hod/student-overview",
        "/api/v1/hod/class-overview",
        "/api/v1/hod/activity-overview",
        "/api/v1/hod/admin-review",
    ]:
        r = await async_client.get(hpath, headers=hh)
        assert r.status_code == 200, f"{hpath} failed: {r.text}"

    admin_review = (await async_client.get("/api/v1/hod/admin-review", headers=hh)).json()
    assert len(admin_review["attendance_audits"]) == 2

    admin_dash = (await async_client.get("/api/v1/admin/dashboard", headers=ah)).json()
    assert admin_dash["kpis"]["present_records"] == 1
    assert admin_dash["kpis"]["pending_attendance_disputes"] == 0

    adm_ov = (await async_client.get("/api/v1/admin/audit/attendance-overrides", headers=ah)).json()
    assert adm_ov["total_count"] == 2


@pytest.mark.asyncio
async def test_s8_05_student_biometric_boundary_and_default_guards(
    async_client, migrator_conn, full_system_fixture, monkeypatch
):
    ctx = await _provision_cse_academic_chain(async_client, migrator_conn, full_system_fixture)
    dev_id = full_system_fixture["dev"]["inst_id"]
    pwd = full_system_fixture["password"]

    stub_pipeline = BiometricPipeline(detector=_SingleFaceStubDetector())
    monkeypatch.setattr(
        "app.api.v1.endpoints.face_registration.face_registration_service.register_face",
        lambda **kwargs: FaceRegistrationService.register_face(**kwargs, pipeline=stub_pipeline),
    )

    fac_tok = (await _login(async_client, dev_id, ctx["fac_email"], pwd)).json()["access_token"]
    stu_tok = (await _login(async_client, dev_id, ctx["stu_email"], pwd)).json()["access_token"]
    sh, fh, ah = _auth_header(stu_tok), _auth_header(fac_tok), _auth_header(ctx["admin_tok"])

    # 1. Student registers face with explicit consent -> non-exposure of ciphertext/keys
    reg_res = await async_client.post(
        "/api/v1/students/face-registration",
        headers=sh,
        files={"image": ("face.jpg", _make_sample_face_jpg(), "image/jpeg")},
        data={"consent_accepted": "true", "consent_version": settings.BIOMETRIC_CONSENT_VERSION},
    )
    assert reg_res.status_code == 200, reg_res.text
    assert reg_res.json()["is_registered"] is True
    assert "embedding_ciphertext" not in reg_res.text and "encryption_nonce" not in reg_res.text

    # 2. Identification remains disabled by default (503) & status reports flag accurately
    id_status = (await async_client.get("/api/v1/faculty/face-identification/status", headers=fh)).json()
    assert id_status["identification_enabled"] is False
    id_post = await async_client.post(
        f"/api/v1/faculty/attendance/{uuid.uuid4()}/identify",
        headers=fh,
        files={"image": ("classroom.jpg", _make_sample_face_jpg(), "image/jpeg")},
    )
    assert id_post.status_code == 503

    # 3. Biometric consent logs excluded from Admin Dashboard & Audit endpoints + zero embeddings leaked
    dash = await async_client.get("/api/v1/admin/dashboard", headers=ah)
    assert dash.status_code == 200
    assert dash.json()["kpis"]["biometric_registered_students"] == 1
    assert "embedding_ciphertext" not in dash.text and "encryption_key_id" not in dash.text

    ev = (await async_client.get("/api/v1/admin/audit/events?scope=ALL", headers=ah)).json()
    assert ev["biometric_consent_excluded"] is True
    assert not any(e["event_type"] == "CONSENT_AND_REGISTER" for e in ev["events"])

    # Delete registration cleanly
    assert (await async_client.delete("/api/v1/students/face-registration", headers=sh)).status_code == 200


@pytest.mark.asyncio
async def test_s8_07_safety_incident_and_sos_state_machine_e2e(
    async_client, migrator_conn, full_system_fixture
):
    ctx = await _provision_cse_academic_chain(async_client, migrator_conn, full_system_fixture)
    dev_id = full_system_fixture["dev"]["inst_id"]
    pwd = full_system_fixture["password"]

    hod_tok = (await _login(async_client, dev_id, ctx["hod_email"], pwd, selected_role="HOD")).json()["access_token"]
    fac_tok = (await _login(async_client, dev_id, ctx["fac_email"], pwd)).json()["access_token"]
    stu_tok = (await _login(async_client, dev_id, ctx["stu_email"], pwd)).json()["access_token"]
    hh, fh, sh = _auth_header(hod_tok), _auth_header(fac_tok), _auth_header(stu_tok)

    # 1. Student triggers SOS -> visible in student/active, faculty alerts, and /incidents
    sos_create = await async_client.post(
        "/api/v1/students/sos",
        headers=sh,
        json={
            "incident_type": "FELL",
            "room_id": ctx["room_id"],
            "location_description": ctx["room_number"],
            "notes": "Fainted near podium",
        },
    )
    assert sos_create.status_code == 201
    sos_id = sos_create.json()["id"]
    assert sos_create.json()["status"] == "REPORTED"

    assert len((await async_client.get("/api/v1/students/sos/active", headers=sh)).json()) == 1
    fac_alerts = (await async_client.get("/api/v1/faculty/alerts", headers=fh)).json()
    assert any(i["id"] == sos_id for i in fac_alerts["incidents"])

    # 2. Enforce ALLOWED_INCIDENT_TRANSITIONS on SOS
    # Skip REPORTED -> EXTERNAL_HANDOFF_PENDING rejected (409)
    bad_skip = await async_client.post(
        f"/api/v1/incidents/{sos_id}/escalate",
        headers=fh,
        json={"source": "SOS", "status": "EXTERNAL_HANDOFF_PENDING"},
    )
    assert bad_skip.status_code == 409 and bad_skip.json()["error"]["code"] == "INVALID_INCIDENT_TRANSITION"

    # Invalid SOS status string (e.g. 'RESOLVED' instead of 'CAMPUS_RESOLVED') -> 409 INVALID_INCIDENT_STATUS
    bad_status = await async_client.post(
        f"/api/v1/incidents/{sos_id}/resolve",
        headers=hh,
        json={"source": "SOS", "status": "RESOLVED"},
    )
    assert bad_status.status_code == 409 and bad_status.json()["error"]["code"] == "INVALID_INCIDENT_STATUS"

    # Valid step 1: REPORTED -> ACKNOWLEDGED
    ack = await async_client.post(f"/api/v1/incidents/{sos_id}/acknowledge", headers=fh, json={"source": "SOS", "notes": "Responding"})
    assert ack.status_code == 200 and ack.json()["status"] == "ACKNOWLEDGED"

    # Duplicate ACKNOWLEDGED -> ACKNOWLEDGED blocked 409
    dup_ack = await async_client.post(f"/api/v1/incidents/{sos_id}/acknowledge", headers=fh, json={"source": "SOS"})
    assert dup_ack.status_code == 409

    # Valid step 2 & 3: ACKNOWLEDGED -> ESCALATION_REQUESTED -> EXTERNAL_HANDOFF_PENDING
    esc = await async_client.post(f"/api/v1/incidents/{sos_id}/escalate", headers=fh, json={"source": "SOS"})
    assert esc.status_code == 200 and esc.json()["status"] == "ESCALATION_REQUESTED"

    pend = await async_client.post(
        f"/api/v1/incidents/{sos_id}/escalate",
        headers=hh,
        json={"source": "SOS", "status": "EXTERNAL_HANDOFF_PENDING", "notes": "Dispatched 112 EMS"},
    )
    assert pend.status_code == 200 and pend.json()["status"] == "EXTERNAL_HANDOFF_PENDING"

    # Custody confirmation without mandatory metadata blocked 409 CUSTODY_METADATA_REQUIRED
    no_custody = await async_client.post(
        f"/api/v1/incidents/{sos_id}/escalate",
        headers=hh,
        json={"source": "SOS", "status": "EXTERNAL_HANDOFF_CONFIRMED"},
    )
    assert no_custody.status_code == 409 and no_custody.json()["error"]["code"] == "CUSTODY_METADATA_REQUIRED"

    # Custody confirmation WITH required metadata succeeds and persists columns
    with_custody = await async_client.post(
        f"/api/v1/incidents/{sos_id}/escalate",
        headers=hh,
        json={
            "source": "SOS",
            "status": "EXTERNAL_HANDOFF_CONFIRMED",
            "notes": "Transferred to EMS ambulance team",
            "external_agency_name": "City EMS Dispatch",
            "external_dispatch_ref": "CAD-SYS-904",
            "external_officer_name": "Lead Paramedic K. Rao",
        },
    )
    assert with_custody.status_code == 200
    assert with_custody.json()["external_dispatch_ref"] == "CAD-SYS-904"

    # Final resolution EXTERNAL_HANDOFF_CONFIRMED -> CAMPUS_RESOLVED, then terminal state rejects reverse transition
    res_sos = await async_client.post(f"/api/v1/incidents/{sos_id}/resolve", headers=hh, json={"source": "SOS"})
    assert res_sos.status_code == 200 and res_sos.json()["status"] == "CAMPUS_RESOLVED"

    rev_sos = await async_client.post(f"/api/v1/incidents/{sos_id}/acknowledge", headers=hh, json={"source": "SOS"})
    assert rev_sos.status_code == 409

    # Check complete SOS escalation history
    hist_sos = (await async_client.get(f"/api/v1/incidents/{sos_id}/history?source=SOS", headers=hh)).json()
    assert [h["stage"] for h in hist_sos["history"]] == [
        "INITIAL_REPORT",
        "ACKNOWLEDGED",
        "ESCALATION_REQUESTED",
        "EXTERNAL_HANDOFF_PENDING",
        "EXTERNAL_HANDOFF_CONFIRMED",
        "CAMPUS_RESOLVED",
    ]

    # 3. Also test ALERT transition sequence (ACTIVE -> ACKNOWLEDGED -> RESOLVED; reverse blocked)
    alert_id = str(uuid.uuid4())
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO alerts (id, department_id, alert_code, severity, status, title, description)
            VALUES (%s, %s, %s, 'HIGH', 'ACTIVE', 'Obstruction Detected', 'Feed check');
            """,
            (alert_id, ctx["dept_cse_id"], f"ALT-{full_system_fixture['suffix']}"),
        )
    assert any(i["id"] == alert_id for i in (await async_client.get("/api/v1/incidents", headers=hh)).json())
    assert (await async_client.post(f"/api/v1/incidents/{alert_id}/acknowledge", headers=fh, json={"source": "ALERT"})).status_code == 200
    assert (await async_client.post(f"/api/v1/incidents/{alert_id}/resolve", headers=hh, json={"source": "ALERT"})).status_code == 200
    assert (await async_client.post(f"/api/v1/incidents/{alert_id}/acknowledge", headers=hh, json={"source": "ALERT"})).status_code == 409


@pytest.mark.asyncio
async def test_s8_08_09_11_cross_role_cross_tenant_rls_and_deactivation_failures(
    async_client, migrator_conn, full_system_fixture
):
    ctx = await _provision_cse_academic_chain(async_client, migrator_conn, full_system_fixture)
    dev_id = full_system_fixture["dev"]["inst_id"]
    fgn = full_system_fixture["foreign"]
    pwd = full_system_fixture["password"]

    hod_tok = (await _login(async_client, dev_id, ctx["hod_email"], pwd, selected_role="HOD")).json()["access_token"]
    fac_tok = (await _login(async_client, dev_id, ctx["fac_email"], pwd)).json()["access_token"]
    stu_tok = (await _login(async_client, dev_id, ctx["stu_email"], pwd)).json()["access_token"]
    fgn_admin_tok = (await _login(async_client, fgn["inst_id"], fgn["admin_email"], pwd)).json()["access_token"]
    fgn_hod_tok = (await _login(async_client, fgn["inst_id"], fgn["hod_email"], pwd, selected_role="HOD")).json()["access_token"]
    fgn_stu_tok = (await _login(async_client, fgn["inst_id"], fgn["stu_email"], pwd)).json()["access_token"]

    ah = _auth_header(ctx["admin_tok"])
    hh, fh, sh = _auth_header(hod_tok), _auth_header(fac_tok), _auth_header(stu_tok)

    # 1. Cross-role boundaries
    assert (await async_client.get("/api/v1/admin/dashboard", headers=sh)).status_code == 403
    assert (await async_client.get("/api/v1/admin/dashboard", headers=fh)).status_code == 403
    assert (await async_client.get("/api/v1/admin/dashboard", headers=hh)).status_code == 403
    assert (await async_client.get("/api/v1/hod/dashboard", headers=sh)).status_code == 403
    assert (await async_client.get("/api/v1/hod/dashboard", headers=fh)).status_code == 403
    assert (await async_client.get("/api/v1/incidents", headers=sh)).status_code == 403
    assert (await async_client.get("/api/v1/students/dashboard", headers=ah)).status_code == 403

    # Unscoped ADMIN calling /hod/dashboard returns clean 404 DEPARTMENT_MISSING (never 500)
    adm_hod = await async_client.get("/api/v1/hod/dashboard", headers=ah)
    assert adm_hod.status_code == 404 and adm_hod.json()["error"]["code"] == "DEPARTMENT_MISSING"

    # Unscoped ADMIN calling /faculty/dashboard returns clean 403/404 without crash
    adm_fac = await async_client.get("/api/v1/faculty/dashboard", headers=ah)
    assert adm_fac.status_code in (403, 404)

    # 2. Cross-tenant RLS isolation across every console
    assert (await async_client.get(f"/api/v1/admin/departments/{ctx['dept_cse_id']}", headers=_auth_header(fgn_admin_tok))).status_code == 404
    assert (await async_client.get(f"/api/v1/admin/users/{ctx['stu_uid']}", headers=_auth_header(fgn_admin_tok))).status_code == 404
    assert (await async_client.get(f"/api/v1/admin/audit/events?department_id={ctx['dept_cse_id']}", headers=_auth_header(fgn_admin_tok))).status_code == 404

    fgn_hod_students = (await async_client.get("/api/v1/hod/student-overview", headers=_auth_header(fgn_hod_tok))).json()
    assert fgn_hod_students["total"] == 0
    assert (await async_client.get("/api/v1/students/dashboard", headers=_auth_header(fgn_stu_tok))).status_code in (200, 404)

    # 3. Department deactivation propagation check (CSE -> is_active=false)
    deact_dept = await async_client.patch(
        f"/api/v1/admin/departments/{ctx['dept_cse_id']}",
        headers=ah,
        json={"is_active": False},
    )
    assert deact_dept.status_code == 200 and deact_dept.json()["is_active"] is False

    dash_after = (await async_client.get("/api/v1/admin/dashboard", headers=ah)).json()
    assert dash_after["kpis"]["inactive_departments"] == 1

    # Existing Student / Faculty / HOD endpoints never raise 500 when their department is inactive
    for role_tok, endpoint in [
        (stu_tok, "/api/v1/students/dashboard"),
        (fac_tok, "/api/v1/faculty/dashboard"),
        (hod_tok, "/api/v1/hod/dashboard"),
    ]:
        r = await async_client.get(endpoint, headers=_auth_header(role_tok))
        assert r.status_code < 500

    # 4. Guardrail failures (invalid cursor 400, large offset 400)
    assert (await async_client.get("/api/v1/admin/audit/events?cursor=bad!!", headers=ah)).status_code == 400
    assert (await async_client.get("/api/v1/admin/audit/events?offset=501", headers=ah)).status_code == 400


@pytest.mark.asyncio
async def test_s8_10_dual_ledger_integrity_snapshot_preservation_and_demo_invariants(
    async_client, migrator_conn, full_system_fixture, demo_institution_id, demo_department_id
):
    ctx = await _provision_cse_academic_chain(async_client, migrator_conn, full_system_fixture)
    dev_id = full_system_fixture["dev"]["inst_id"]
    admin_email = full_system_fixture["dev"]["admin_email"]
    ah = _auth_header(ctx["admin_tok"])

    # Mutate acting admin's mutable user record AFTER generating Stage 1-5 audit blocks
    with migrator_conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET full_name = 'Post-Audit Mutated Admin' WHERE id = %s;",
            (full_system_fixture["dev"]["admin_uid"],),
        )

    # 1. Verify Mode B split: institution vs department ledgers + full cryptographic verify
    ledgers = (await async_client.get("/api/v1/admin/audit/ledgers", headers=ah)).json()
    assert ledgers["institution_ledger"]["total_blocks"] >= 4
    assert len(ledgers["privilege_posture"]) == 3
    assert all(p["append_only_verified"] is True for p in ledgers["privilege_posture"])

    ver = (await async_client.post("/api/v1/admin/audit/verify", headers=ah, json={"target_scope": "ALL"})).json()
    assert ver["overall_integrity_ok"] is True
    assert all(r["anomaly_blocks"] == 0 for r in ver["results"])

    # 2. Walk unified cursor pagination forward & backward preserving immutable snapshot name
    p1 = (await async_client.get("/api/v1/admin/audit/events?scope=ALL&limit=5", headers=ah)).json()
    assert p1["has_more"] is True and p1["biometric_consent_excluded"] is True
    assert all(
        e["historical_actor_name"] == "System Integration Admin" and e["historical_actor_email"] == admin_email
        for e in p1["events"]
    )
    p2 = (await async_client.get(f"/api/v1/admin/audit/events?scope=ALL&limit=5&cursor={p1['next_cursor']}&direction=next", headers=ah)).json()
    assert p2["has_prev"] is True
    back = (await async_client.get(f"/api/v1/admin/audit/events?scope=ALL&limit=5&cursor={p2['prev_cursor']}&direction=prev", headers=ah)).json()
    assert [e["row_id"] for e in back["events"]] == [e["row_id"] for e in p1["events"]]

    # 3. Verify INST-DEMO remains 100% unmodified
    with migrator_conn.cursor() as cur:
        checks = [
            ("SELECT COUNT(*) AS c FROM institutions WHERE code = 'INST-DEMO';", (), 1),
            ("SELECT COUNT(*) AS c FROM departments WHERE institution_id = %s;", (demo_institution_id,), 2),
            ("SELECT COUNT(*) AS c FROM users WHERE institution_id = %s;", (demo_institution_id,), 99),
            ("SELECT COUNT(*) AS c FROM academic_batches ab JOIN departments d ON d.id = ab.department_id WHERE d.institution_id = %s;", (demo_institution_id,), 1),
            ("SELECT COUNT(*) AS c FROM sections s JOIN departments d ON d.id = s.department_id WHERE d.institution_id = %s;", (demo_institution_id,), 2),
            ("SELECT COUNT(*) AS c FROM subjects sub JOIN departments d ON d.id = sub.department_id WHERE d.institution_id = %s;", (demo_institution_id,), 5),
            ("SELECT COUNT(*) AS c FROM faculty_profiles fp JOIN departments d ON d.id = fp.department_id WHERE d.institution_id = %s;", (demo_institution_id,), 5),
            ("SELECT COUNT(*) AS c FROM student_profiles sp JOIN departments d ON d.id = sp.department_id WHERE d.institution_id = %s;", (demo_institution_id,), 93),
            ("SELECT COUNT(*) AS c FROM administrative_audit_ledger WHERE department_id = %s;", (demo_department_id,), 3),
            ("SELECT COUNT(*) AS c FROM institution_audit_ledger WHERE institution_id = %s;", (demo_institution_id,), 0),
        ]
        for q, p, expected in checks:
            cur.execute(q, p)
            assert cur.fetchone()["c"] == expected
