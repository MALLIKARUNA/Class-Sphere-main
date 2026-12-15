"""
Test Suite 39: Faculty Module Step 3 — Session Ownership Security & KPI Parity.

Covers:
1. Session ownership authorization across `/class-log/{id}`, `/class-dashboard/{id}`,
   `/attendance/{id}`, `/attendance/{id}/override`, `/attendance/{id}/finalize`,
   and `/activity/{id}` (including when `activity_events` has 0 rows).
2. FACULTY without faculty profile or assigned to another faculty's session receives
   `403 SESSION_NOT_ASSIGNED_TO_FACULTY`; nonexistent, cross-department, and cross-tenant
   sessions return `404 SESSION_NOT_FOUND`; invalid UUIDs return `422 INVALID_SESSION_ID`.
3. HOD (including without faculty profile row) and ADMIN retain department/institution access.
4. Faculty dashboard `pending_reviews` excludes finalized sessions and CANCELLED sessions.
5. `attendance_session_detail` sets `pending_reviews_count = 0` on finalized sessions while
   preserving `unverified_count`, falls back `closed_at` to `att.finalized_at` when `cs.ended_at`
   is NULL, prefers `cs.ended_at` when present, and `_session_item()` exposes `is_finalized`.
6. Isolation guarantee: uses dedicated ephemeral institutions cleaned via `purge_institution_records`,
   never touching `INST-DEMO` or `INST-DEV`.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.core.security import get_password_hash
from tests.conftest import purge_institution_records


INST_CODE = "INST-FAC39"
FOREIGN_INST_CODE = "INST-FAC39-FOREIGN"


async def _login(async_client, institution_id, email: str, password: str) -> str:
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


@pytest.fixture(scope="module")
def faculty_security_fixture(migrator_conn):
    """
    Provisions isolated INST-FAC39 (2 departments: D1, D2) and INST-FAC39-FOREIGN.
    Leaves INST-DEMO and INST-DEV untouched.
    """
    tag = uuid.uuid4().hex[:6]
    pwd = "TestPass123!"
    pwd_hash = get_password_hash(pwd)

    inst_id = uuid.uuid4()
    dept1_id = uuid.uuid4()
    dept2_id = uuid.uuid4()
    foreign_inst_id = uuid.uuid4()
    foreign_dept_id = uuid.uuid4()

    fac1_uid, fac1_pid = uuid.uuid4(), uuid.uuid4()
    fac2_uid, fac2_pid = uuid.uuid4(), uuid.uuid4()
    hod_uid = uuid.uuid4()
    admin_uid = uuid.uuid4()
    dept1_admin_uid = uuid.uuid4()
    stu_uid, stu_pid = uuid.uuid4(), uuid.uuid4()
    d2_fac_uid, d2_fac_pid = uuid.uuid4(), uuid.uuid4()
    d2_stu_uid, d2_stu_pid = uuid.uuid4(), uuid.uuid4()
    f_fac_uid, f_fac_pid = uuid.uuid4(), uuid.uuid4()
    f_stu_uid, f_stu_pid = uuid.uuid4(), uuid.uuid4()

    room1_id, room2_id = uuid.uuid4(), uuid.uuid4()
    subj1_id = uuid.uuid4()
    batch1_id, sec1_id = uuid.uuid4(), uuid.uuid4()
    tv1_id = uuid.uuid4()
    slot1_id, slot2_id = uuid.uuid4(), uuid.uuid4()

    # Dept 1 sessions for Faculty 1 and Faculty 2
    sess_f1_open_id = uuid.uuid4()
    att_f1_open_id = uuid.uuid4()
    rec_f1_open_id = uuid.uuid4()

    sess_f1_final_inprog_id = uuid.uuid4()
    att_f1_final_inprog_id = uuid.uuid4()
    rec_f1_final_inprog_id = uuid.uuid4()

    sess_f1_final_ended_id = uuid.uuid4()
    att_f1_final_ended_id = uuid.uuid4()
    rec_f1_final_ended_id = uuid.uuid4()

    sess_f1_cancel_id = uuid.uuid4()
    att_f1_cancel_id = uuid.uuid4()
    rec_f1_cancel_id = uuid.uuid4()

    sess_f1_noatt_id = uuid.uuid4()

    sess_f2_open_id = uuid.uuid4()
    att_f2_open_id = uuid.uuid4()
    rec_f2_open_id = uuid.uuid4()

    # Dept 2 and Foreign session IDs
    d2_room_id, d2_subj_id, d2_batch_id, d2_sec_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    d2_tv_id, d2_slot_id, d2_sess_id, d2_att_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    f_room_id, f_subj_id, f_batch_id, f_sec_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    f_tv_id, f_slot_id, f_sess_id, f_att_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    ended_ts = datetime.now(timezone.utc) - timedelta(hours=2)
    finalized_ts = datetime.now(timezone.utc) - timedelta(hours=1)

    with migrator_conn.cursor() as cur:
        purge_institution_records(cur, INST_CODE)
        purge_institution_records(cur, FOREIGN_INST_CODE)

        # Primary test institution + 2 departments
        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, %s, 'Faculty Step3 Test Inst', %s, 'Asia/Kolkata', true);
            """,
            (inst_id, INST_CODE, f"fac39.{tag}.edu"),
        )
        cur.execute(
            """
            INSERT INTO departments (id, institution_id, code, name, is_active)
            VALUES (%s, %s, 'D1', 'Department One', true),
                   (%s, %s, 'D2', 'Department Two', true);
            """,
            (dept1_id, inst_id, dept2_id, inst_id),
        )
        cur.execute(
            """
            INSERT INTO classrooms (id, department_id, room_number, building, desk_capacity)
            VALUES (%s, %s, 'R-101', 'Main', 40),
                   (%s, %s, 'R-102', 'Main', 40),
                   (%s, %s, 'D2-201', 'Annex', 40);
            """,
            (room1_id, dept1_id, room2_id, dept1_id, d2_room_id, dept2_id),
        )
        cur.execute(
            """
            INSERT INTO subjects (id, department_id, code, name, credits)
            VALUES (%s, %s, 'CS391', 'Systems Security', 4),
                   (%s, %s, 'D2391', 'Dept Two Course', 3);
            """,
            (subj1_id, dept1_id, d2_subj_id, dept2_id),
        )
        cur.execute(
            """
            INSERT INTO academic_batches (id, department_id, name, start_year, end_year)
            VALUES (%s, %s, 'Batch 2026', 2026, 2027),
                   (%s, %s, 'D2 Batch 2026', 2026, 2027);
            """,
            (batch1_id, dept1_id, d2_batch_id, dept2_id),
        )
        cur.execute(
            """
            INSERT INTO sections (id, department_id, batch_id, name)
            VALUES (%s, %s, %s, 'SEC-A'),
                   (%s, %s, %s, 'D2-SEC-A');
            """,
            (sec1_id, dept1_id, batch1_id, d2_sec_id, dept2_id, d2_batch_id),
        )

        # Users
        emails = {
            "fac1": f"fac1.{tag}@fac39.edu",
            "fac2": f"fac2.{tag}@fac39.edu",
            "hod": f"hod.{tag}@fac39.edu",
            "admin": f"admin.{tag}@fac39.edu",
            "dept1_admin": f"d1admin.{tag}@fac39.edu",
            "stu": f"stu.{tag}@fac39.edu",
            "d2_fac": f"d2fac.{tag}@fac39.edu",
            "d2_stu": f"d2stu.{tag}@fac39.edu",
            "f_fac": f"ffac.{tag}@foreign39.edu",
        }
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, %s, %s, 'Faculty One', %s, true, false),
                   (%s, %s, %s, %s, 'Faculty Two', %s, true, false),
                   (%s, %s, %s, %s, 'HOD One', %s, true, false),
                   (%s, %s, NULL, %s, 'Admin One', %s, true, false),
                   (%s, %s, %s, %s, 'Dept1 Admin', %s, true, false),
                   (%s, %s, %s, %s, 'Student One', %s, true, false),
                   (%s, %s, %s, %s, 'Dept2 Faculty', %s, true, false),
                   (%s, %s, %s, %s, 'Dept2 Student', %s, true, false);
            """,
            (
                fac1_uid, inst_id, dept1_id, emails["fac1"], pwd_hash,
                fac2_uid, inst_id, dept1_id, emails["fac2"], pwd_hash,
                hod_uid, inst_id, dept1_id, emails["hod"], pwd_hash,
                admin_uid, inst_id, emails["admin"], pwd_hash,
                dept1_admin_uid, inst_id, dept1_id, emails["dept1_admin"], pwd_hash,
                stu_uid, inst_id, dept1_id, emails["stu"], pwd_hash,
                d2_fac_uid, inst_id, dept2_id, emails["d2_fac"], pwd_hash,
                d2_stu_uid, inst_id, dept2_id, emails["d2_stu"], pwd_hash,
            ),
        )
        for uid, role in (
            (fac1_uid, "FACULTY"),
            (fac2_uid, "FACULTY"),
            (hod_uid, "HOD"),
            (admin_uid, "ADMIN"),
            (dept1_admin_uid, "ADMIN"),
            (stu_uid, "STUDENT"),
            (d2_fac_uid, "FACULTY"),
            (d2_stu_uid, "STUDENT"),
        ):
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, %s);", (uid, role))

        cur.execute(
            """
            INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation)
            VALUES (%s, %s, %s, %s, 'Assistant Professor'),
                   (%s, %s, %s, %s, 'Associate Professor'),
                   (%s, %s, %s, %s, 'Lecturer');
            """,
            (
                fac1_pid, fac1_uid, dept1_id, f"F1-{tag}",
                fac2_pid, fac2_uid, dept1_id, f"F2-{tag}",
                d2_fac_pid, d2_fac_uid, dept2_id, f"D2F-{tag}",
            ),
        )
        cur.execute(
            """
            INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number)
            VALUES (%s, %s, %s, %s, %s, %s),
                   (%s, %s, %s, %s, %s, %s);
            """,
            (
                stu_pid, stu_uid, dept1_id, sec1_id, f"R1-{tag}", f"E1-{tag}",
                d2_stu_pid, d2_stu_uid, dept2_id, d2_sec_id, f"D2R-{tag}", f"D2E-{tag}",
            ),
        )

        # Timetable versions and slots
        cur.execute(
            """
            INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status)
            VALUES (%s, %s, 1, 'Term 2026', 'PUBLISHED'),
                   (%s, %s, 1, 'Term 2026', 'PUBLISHED');
            """,
            (tv1_id, dept1_id, d2_tv_id, dept2_id),
        )
        cur.execute(
            """
            INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'MONDAY', '[540,600)'::int4range),
                   (%s, %s, %s, %s, %s, %s, %s, 'TUESDAY', '[600,660)'::int4range),
                   (%s, %s, %s, %s, %s, %s, %s, 'MONDAY', '[540,600)'::int4range);
            """,
            (
                slot1_id, dept1_id, tv1_id, fac1_pid, room1_id, subj1_id, sec1_id,
                slot2_id, dept1_id, tv1_id, fac2_pid, room2_id, subj1_id, sec1_id,
                d2_slot_id, dept2_id, d2_tv_id, d2_fac_pid, d2_room_id, d2_subj_id, d2_sec_id,
            ),
        )

        # Class sessions covering open, finalized-in-progress (ended_at NULL), finalized-ended, cancelled, and no-attendance
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, ended_at, is_demo_fixture)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', NULL, false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', NULL, false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE - 1, 'COMPLETED', %s, false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE - 2, 'CANCELLED', NULL, false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE, 'SCHEDULED', NULL, false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', NULL, false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', NULL, false);
            """,
            (
                sess_f1_open_id, dept1_id, slot1_id, fac1_pid, room1_id,
                sess_f1_final_inprog_id, dept1_id, slot1_id, fac1_pid, room1_id,
                sess_f1_final_ended_id, dept1_id, slot1_id, fac1_pid, room1_id, ended_ts,
                sess_f1_cancel_id, dept1_id, slot1_id, fac1_pid, room1_id,
                sess_f1_noatt_id, dept1_id, slot1_id, fac1_pid, room1_id,
                sess_f2_open_id, dept1_id, slot2_id, fac2_pid, room2_id,
                d2_sess_id, dept2_id, d2_slot_id, d2_fac_pid, d2_room_id,
            ),
        )

        # Attendance sessions & records (intentionally NO activity_events rows to test empty-event ownership)
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized, finalized_at)
            VALUES (%s, %s, %s, 0, 0, 1, 1, false, NULL),
                   (%s, %s, %s, 0, 0, 1, 1, true, %s),
                   (%s, %s, %s, 1, 0, 0, 1, true, %s),
                   (%s, %s, %s, 0, 0, 1, 1, false, NULL),
                   (%s, %s, %s, 0, 0, 1, 1, false, NULL),
                   (%s, %s, %s, 0, 0, 0, 1, false, NULL);
            """,
            (
                att_f1_open_id, dept1_id, sess_f1_open_id,
                att_f1_final_inprog_id, dept1_id, sess_f1_final_inprog_id, finalized_ts,
                att_f1_final_ended_id, dept1_id, sess_f1_final_ended_id, finalized_ts,
                att_f1_cancel_id, dept1_id, sess_f1_cancel_id,
                att_f2_open_id, dept1_id, sess_f2_open_id,
                d2_att_id, dept2_id, d2_sess_id,
            ),
        )
        cur.execute(
            """
            INSERT INTO attendance_records (id, attendance_session_id, student_id, status, confidence_score, manual_override)
            VALUES (%s, %s, %s, 'UNVERIFIED', NULL, false),
                   (%s, %s, %s, 'UNVERIFIED', NULL, false),
                   (%s, %s, %s, 'PRESENT', 0.9100, false),
                   (%s, %s, %s, 'UNVERIFIED', NULL, false),
                   (%s, %s, %s, 'UNVERIFIED', NULL, false);
            """,
            (
                rec_f1_open_id, att_f1_open_id, stu_pid,
                rec_f1_final_inprog_id, att_f1_final_inprog_id, stu_pid,
                rec_f1_final_ended_id, att_f1_final_ended_id, stu_pid,
                rec_f1_cancel_id, att_f1_cancel_id, stu_pid,
                rec_f2_open_id, att_f2_open_id, stu_pid,
            ),
        )

        # Foreign institution fixture for cross-tenant isolation tests
        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, %s, 'Foreign Test Inst 39', %s, 'Asia/Kolkata', true);
            """,
            (foreign_inst_id, FOREIGN_INST_CODE, f"foreign39.{tag}.edu"),
        )
        cur.execute(
            "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'FD1', 'Foreign Dept', true);",
            (foreign_dept_id, foreign_inst_id),
        )
        cur.execute(
            "INSERT INTO classrooms (id, department_id, room_number, building, desk_capacity) VALUES (%s, %s, 'F-101', 'Foreign', 30);",
            (f_room_id, foreign_dept_id),
        )
        cur.execute(
            "INSERT INTO subjects (id, department_id, code, name, credits) VALUES (%s, %s, 'FCS101', 'Foreign Subj', 3);",
            (f_subj_id, foreign_dept_id),
        )
        cur.execute(
            "INSERT INTO academic_batches (id, department_id, name, start_year, end_year) VALUES (%s, %s, 'Foreign Batch', 2026, 2027);",
            (f_batch_id, foreign_dept_id),
        )
        cur.execute(
            "INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, 'F-A');",
            (f_sec_id, foreign_dept_id, f_batch_id),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, %s, %s, 'Foreign Faculty', %s, true, false);
            """,
            (f_fac_uid, foreign_inst_id, foreign_dept_id, emails["f_fac"], pwd_hash),
        )
        cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'FACULTY');", (f_fac_uid,))
        cur.execute(
            "INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation) VALUES (%s, %s, %s, %s, 'Professor');",
            (f_fac_pid, f_fac_uid, foreign_dept_id, f"FF-{tag}"),
        )
        cur.execute(
            "INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status) VALUES (%s, %s, 1, 'Term 2026', 'PUBLISHED');",
            (f_tv_id, foreign_dept_id),
        )
        cur.execute(
            """
            INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'MONDAY', '[540,600)'::int4range);
            """,
            (f_slot_id, foreign_dept_id, f_tv_id, f_fac_pid, f_room_id, f_subj_id, f_sec_id),
        )
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false);
            """,
            (f_sess_id, foreign_dept_id, f_slot_id, f_fac_pid, f_room_id),
        )
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES (%s, %s, %s, 0, 0, 0, 0, false);
            """,
            (f_att_id, foreign_dept_id, f_sess_id),
        )

    try:
        yield {
            "inst_id": inst_id,
            "dept1_id": dept1_id,
            "fac1_pid": fac1_pid,
            "subj1_id": subj1_id,
            "sec1_id": sec1_id,
            "room1_id": room1_id,
            "stu_uid": stu_uid,
            "stu_pid": stu_pid,
            "password": pwd,
            "emails": emails,
            "sess_f1_open_id": str(sess_f1_open_id),
            "rec_f1_open_id": str(rec_f1_open_id),
            "sess_f1_final_inprog_id": str(sess_f1_final_inprog_id),
            "sess_f1_final_ended_id": str(sess_f1_final_ended_id),
            "sess_f1_cancel_id": str(sess_f1_cancel_id),
            "sess_f1_noatt_id": str(sess_f1_noatt_id),
            "sess_f2_open_id": str(sess_f2_open_id),
            "rec_f2_open_id": str(rec_f2_open_id),
            "d2_sess_id": str(d2_sess_id),
            "f_sess_id": str(f_sess_id),
            "ended_ts": ended_ts,
            "finalized_ts": finalized_ts,
        }
    finally:
        with migrator_conn.cursor() as cur:
            purge_institution_records(cur, INST_CODE)
            purge_institution_records(cur, FOREIGN_INST_CODE)


@pytest.mark.asyncio
async def test_cross_faculty_session_ownership_enforced_across_all_endpoints(
    async_client, migrator_conn, faculty_security_fixture
):
    f = faculty_security_fixture
    fac2_token = await _login(async_client, f["inst_id"], f["emails"]["fac2"], f["password"])
    headers = {"Authorization": f"Bearer {fac2_token}"}

    # 1. Cross-faculty reads (including sess_f1_open with 0 activity_events and sess_f1_noatt without attendance)
    for target in (f["sess_f1_open_id"], f["sess_f1_noatt_id"]):
        for path in (
            f"/api/v1/faculty/class-log/{target}",
            f"/api/v1/faculty/class-dashboard/{target}",
            f"/api/v1/faculty/attendance/{target}",
            f"/api/v1/faculty/activity/{target}",
        ):
            res = await async_client.get(path, headers=headers)
            assert res.status_code == 403, f"Expected 403 on {path}, got {res.status_code}: {res.text}"
            assert res.json()["error"]["code"] == "SESSION_NOT_ASSIGNED_TO_FACULTY"

    # 2. Cross-faculty override mutation rejected before touching DB or audit trail
    ov_res = await async_client.post(
        f"/api/v1/faculty/attendance/{f['sess_f1_open_id']}/override",
        headers=headers,
        json={"record_id": f["rec_f1_open_id"], "status": "PRESENT", "reason": "Unauthorized probe"},
    )
    assert ov_res.status_code == 403
    assert ov_res.json()["error"]["code"] == "SESSION_NOT_ASSIGNED_TO_FACULTY"

    # 3. Cross-faculty finalize rejected before changing finalized state
    fin_res = await async_client.post(
        f"/api/v1/faculty/attendance/{f['sess_f1_open_id']}/finalize",
        headers=headers,
    )
    assert fin_res.status_code == 403
    assert fin_res.json()["error"]["code"] == "SESSION_NOT_ASSIGNED_TO_FACULTY"

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT status, manual_override FROM attendance_records WHERE id = %s;", (f["rec_f1_open_id"],))
        rec_row = cur.fetchone()
        assert rec_row["status"] == "UNVERIFIED"
        assert rec_row["manual_override"] is False
        cur.execute("SELECT is_finalized FROM attendance_sessions WHERE class_session_id = %s;", (f["sess_f1_open_id"],))
        assert cur.fetchone()["is_finalized"] is False
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM attendance_verification_audits WHERE attendance_record_id = %s;",
            (f["rec_f1_open_id"],),
        )
        assert cur.fetchone()["cnt"] == 0


@pytest.mark.asyncio
async def test_cross_department_cross_tenant_nonexistent_and_invalid_session_ids(
    async_client, faculty_security_fixture
):
    f = faculty_security_fixture
    fac1_token = await _login(async_client, f["inst_id"], f["emails"]["fac1"], f["password"])
    hod_token = await _login(async_client, f["inst_id"], f["emails"]["hod"], f["password"])
    admin_token = await _login(async_client, f["inst_id"], f["emails"]["admin"], f["password"])

    missing_id = str(uuid.uuid4())
    for token, targets in (
        (fac1_token, [f["d2_sess_id"], f["f_sess_id"], missing_id]),
        (hod_token, [f["d2_sess_id"], f["f_sess_id"], missing_id]),
        (admin_token, [f["f_sess_id"], missing_id]),
    ):
        headers = {"Authorization": f"Bearer {token}"}
        for target in targets:
            for path in (
                f"/api/v1/faculty/class-log/{target}",
                f"/api/v1/faculty/class-dashboard/{target}",
                f"/api/v1/faculty/attendance/{target}",
                f"/api/v1/faculty/activity/{target}",
            ):
                res = await async_client.get(path, headers=headers)
                assert res.status_code == 404, f"Expected 404 on {path}, got {res.status_code}: {res.text}"
                assert res.json()["error"]["code"] == "SESSION_NOT_FOUND"

    # Malformed session IDs return 422 cleanly (no 500 DataError)
    fac1_headers = {"Authorization": f"Bearer {fac1_token}"}
    for path in (
        "/api/v1/faculty/class-log/not-a-uuid",
        "/api/v1/faculty/attendance/not-a-uuid",
        "/api/v1/faculty/activity/not-a-uuid",
    ):
        res = await async_client.get(path, headers=fac1_headers)
        assert res.status_code == 422, res.text
        assert res.json()["error"]["code"] == "INVALID_SESSION_ID"


@pytest.mark.asyncio
async def test_hod_and_admin_retain_scoped_access_without_faculty_profile(
    async_client, faculty_security_fixture
):
    f = faculty_security_fixture
    hod_token = await _login(async_client, f["inst_id"], f["emails"]["hod"], f["password"])
    admin_token = await _login(async_client, f["inst_id"], f["emails"]["admin"], f["password"])
    dept1_admin_token = await _login(async_client, f["inst_id"], f["emails"]["dept1_admin"], f["password"])

    # HOD (with no faculty_profiles row) can inspect both Fac1 and Fac2 sessions in D1 (even with 0 activity_events)
    hod_headers = {"Authorization": f"Bearer {hod_token}"}
    for target in (f["sess_f1_open_id"], f["sess_f2_open_id"]):
        for path in (
            f"/api/v1/faculty/class-log/{target}",
            f"/api/v1/faculty/class-dashboard/{target}",
            f"/api/v1/faculty/attendance/{target}",
            f"/api/v1/faculty/activity/{target}",
        ):
            res = await async_client.get(path, headers=hod_headers)
            assert res.status_code == 200, f"HOD failed on {path}: {res.text}"
    assert (await async_client.get(f"/api/v1/faculty/activity/{f['sess_f1_open_id']}", headers=hod_headers)).json()["total_events"] == 0

    # Department-scoped ADMIN can inspect sessions inside D1 and fails closed (404) on D2 and foreign tenants
    d1_admin_headers = {"Authorization": f"Bearer {dept1_admin_token}"}
    for target in (f["sess_f1_open_id"], f["sess_f2_open_id"]):
        assert (await async_client.get(f"/api/v1/faculty/class-log/{target}", headers=d1_admin_headers)).status_code == 200
        assert (await async_client.get(f"/api/v1/faculty/attendance/{target}", headers=d1_admin_headers)).status_code == 200
    for blocked in (f["d2_sess_id"], f["f_sess_id"]):
        res = await async_client.get(f"/api/v1/faculty/class-log/{blocked}", headers=d1_admin_headers)
        assert res.status_code == 404
        assert res.json()["error"]["code"] == "SESSION_NOT_FOUND"

    # Unscoped ADMIN (department_id=NULL) fails closed under PostgreSQL department RLS
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    unscoped_res = await async_client.get(f"/api/v1/faculty/class-log/{f['sess_f1_open_id']}", headers=admin_headers)
    assert unscoped_res.status_code == 404
    assert unscoped_res.json()["error"]["code"] == "SESSION_NOT_FOUND"



@pytest.mark.asyncio
async def test_pending_reviews_closed_at_fallback_and_is_finalized_parity(
    async_client, faculty_security_fixture
):
    f = faculty_security_fixture
    fac1_token = await _login(async_client, f["inst_id"], f["emails"]["fac1"], f["password"])
    headers = {"Authorization": f"Bearer {fac1_token}"}

    # 1. Faculty dashboard pending_reviews counts ONLY unfinalized non-cancelled sessions (1),
    # ignoring UNVERIFIED rows inside finalized (sess_f1_final_inprog) and CANCELLED (sess_f1_cancel) sessions.
    dash = await async_client.get("/api/v1/faculty/dashboard", headers=headers)
    assert dash.status_code == 200, dash.text
    assert dash.json()["kpis"]["pending_reviews"] == 1

    # 2. Today's classes + ClassLog expose `is_finalized` on `_session_item`
    today = await async_client.get("/api/v1/faculty/today-classes", headers=headers)
    assert today.status_code == 200, today.text
    by_id = {c["id"]: c for c in today.json()["classes"]}
    assert by_id[f["sess_f1_open_id"]]["is_finalized"] is False
    assert by_id[f["sess_f1_final_inprog_id"]]["is_finalized"] is True

    log_final = await async_client.get(
        f"/api/v1/faculty/class-log/{f['sess_f1_final_inprog_id']}", headers=headers
    )
    assert log_final.status_code == 200, log_final.text
    assert log_final.json()["session"]["is_finalized"] is True

    # 3. Attendance detail parity:
    # - Open unfinalized session: closed_at=None, pending_reviews_count=1, unverified_count=1
    open_detail = (
        await async_client.get(f"/api/v1/faculty/attendance/{f['sess_f1_open_id']}", headers=headers)
    ).json()
    assert open_detail["is_finalized"] is False
    assert open_detail["closed_at"] is None
    assert open_detail["unverified_count"] == 1
    assert open_detail["pending_reviews_count"] == 1

    # - Finalized IN_PROGRESS session (ended_at IS NULL, finalized_at populated):
    #   pending_reviews_count=0 while unverified_count=1 remains intact, closed_at falls back to finalized_at
    final_inprog = (
        await async_client.get(f"/api/v1/faculty/attendance/{f['sess_f1_final_inprog_id']}", headers=headers)
    ).json()
    assert final_inprog["status"] == "FINALIZED"
    assert final_inprog["is_finalized"] is True
    assert final_inprog["unverified_count"] == 1
    assert final_inprog["pending_reviews_count"] == 0
    assert datetime.fromisoformat(final_inprog["closed_at"]) == f["finalized_ts"]

    # - Finalized COMPLETED session (both ended_at and finalized_at populated): closed_at prefers cs.ended_at
    final_ended = (
        await async_client.get(f"/api/v1/faculty/attendance/{f['sess_f1_final_ended_id']}", headers=headers)
    ).json()
    assert datetime.fromisoformat(final_ended["closed_at"]) == f["ended_ts"]

    # 4. Assigned faculty can override & finalize own open session; pending_reviews drops to 0
    ov = await async_client.post(
        f"/api/v1/faculty/attendance/{f['sess_f1_open_id']}/override",
        headers=headers,
        json={
            "record_id": f["rec_f1_open_id"],
            "status": "PRESENT",
            "reason": "Verified visually during review",
        },
    )
    assert ov.status_code == 200, ov.text

    fin = await async_client.post(
        f"/api/v1/faculty/attendance/{f['sess_f1_open_id']}/finalize",
        headers=headers,
    )
    assert fin.status_code == 200, fin.text
    assert fin.json()["is_finalized"] is True

    dash_after = await async_client.get("/api/v1/faculty/dashboard", headers=headers)
    assert dash_after.status_code == 200
    assert dash_after.json()["kpis"]["pending_reviews"] == 0


@pytest.mark.asyncio
async def test_faculty_sos_governance_restrictions_and_alert_ownership(
    async_client, migrator_conn, faculty_security_fixture
):
    f = faculty_security_fixture
    tag = uuid.uuid4().hex[:6]
    sos_id = uuid.uuid4()
    alt_f1_id = uuid.uuid4()
    alt_f2_id = uuid.uuid4()
    alt_dept_id = uuid.uuid4()

    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sos_incidents (id, institution_id, department_id, room_id, reported_by_user_id, incident_code, severity, status, location_description, notes)
            VALUES (%s, %s, %s, %s, %s, %s, 'CRITICAL', 'REPORTED', 'Room 101', 'Faculty SOS test');
            """,
            (sos_id, f["inst_id"], f["dept1_id"], f["room1_id"], f["stu_uid"], f"SOS39-{tag}"),
        )
        cur.execute(
            """
            INSERT INTO alerts (id, department_id, class_session_id, alert_code, severity, status, title, description)
            VALUES (%s, %s, %s, %s, 'HIGH', 'ACTIVE', 'Fac1 Session Alert', 'Own session alert'),
                   (%s, %s, %s, %s, 'HIGH', 'ACTIVE', 'Fac2 Session Alert', 'Other faculty session alert'),
                   (%s, %s, NULL, %s, 'MEDIUM', 'ACTIVE', 'Dept Broadcast Alert', 'Department-wide safety notice');
            """,
            (
                alt_f1_id, f["dept1_id"], f["sess_f1_open_id"], f"ALTF1-{tag}",
                alt_f2_id, f["dept1_id"], f["sess_f2_open_id"], f"ALTF2-{tag}",
                alt_dept_id, f["dept1_id"], f"ALTDEPT-{tag}",
            ),
        )

    fac1_token = await _login(async_client, f["inst_id"], f["emails"]["fac1"], f["password"])
    hod_token = await _login(async_client, f["inst_id"], f["emails"]["hod"], f["password"])
    fac1_h = {"Authorization": f"Bearer {fac1_token}"}
    hod_h = {"Authorization": f"Bearer {hod_token}"}

    # 1. Faculty sees own session alert, department broadcast alert, and SOS, but NOT fac2's private session alert
    alerts_res = await async_client.get("/api/v1/faculty/alerts", headers=fac1_h)
    assert alerts_res.status_code == 200, alerts_res.text
    alert_ids = {a["id"] for a in alerts_res.json()["alerts"]}
    inc_ids = {i["id"] for i in alerts_res.json()["incidents"]}
    assert str(alt_f1_id) in alert_ids and str(alt_dept_id) in alert_ids
    assert str(alt_f2_id) not in alert_ids and str(alt_f2_id) not in inc_ids
    assert str(sos_id) in inc_ids

    all_inc_res = await async_client.get("/api/v1/incidents", headers=fac1_h)
    assert all_inc_res.status_code == 200
    all_inc_ids = {i["id"] for i in all_inc_res.json()}
    assert str(alt_f2_id) not in all_inc_ids

    # 2. Cross-faculty session alert history & transitions rejected with 403
    for method, path, body in (
        ("GET", f"/api/v1/incidents/{alt_f2_id}/history?source=ALERT", None),
        ("POST", f"/api/v1/incidents/{alt_f2_id}/acknowledge", {"source": "ALERT"}),
        ("POST", f"/api/v1/incidents/{alt_f2_id}/resolve", {"source": "ALERT"}),
    ):
        res = await async_client.request(method, path, headers=fac1_h, json=body)
        assert res.status_code == 403, f"Expected 403 for {method} {path}: {res.text}"
        assert res.json()["error"]["code"] == "ALERT_SESSION_NOT_OWNED"

    # 3. Faculty can acknowledge and resolve own session alert and department-wide alert; duplicate resolve is 409
    assert (await async_client.post(f"/api/v1/incidents/{alt_f1_id}/acknowledge", headers=fac1_h, json={"source": "ALERT"})).status_code == 200
    assert (await async_client.post(f"/api/v1/incidents/{alt_f1_id}/resolve", headers=fac1_h, json={"source": "ALERT"})).status_code == 200
    assert (await async_client.post(f"/api/v1/incidents/{alt_dept_id}/resolve", headers=fac1_h, json={"source": "ALERT"})).status_code == 200
    assert (await async_client.post(f"/api/v1/incidents/{alt_dept_id}/resolve", headers=fac1_h, json={"source": "ALERT"})).status_code == 409

    # 4. Faculty can acknowledge and escalate SOS, but CANNOT perform governance-only SOS transitions
    assert (await async_client.post(f"/api/v1/incidents/{sos_id}/acknowledge", headers=fac1_h, json={"source": "SOS"})).status_code == 200
    assert (await async_client.post(f"/api/v1/incidents/{sos_id}/escalate", headers=fac1_h, json={"source": "SOS"})).status_code == 200

    for forbidden_target in ("EXTERNAL_HANDOFF_PENDING", "EXTERNAL_HANDOFF_CONFIRMED", "CAMPUS_RESOLVED"):
        blocked = await async_client.post(
            f"/api/v1/incidents/{sos_id}/resolve",
            headers=fac1_h,
            json={"source": "SOS", "status": forbidden_target},
        )
        assert blocked.status_code == 403, blocked.text
        assert blocked.json()["error"]["code"] == "FACULTY_SOS_GOVERNANCE_RESTRICTED"

    # HOD retains full SOS governance workflow
    assert (
        await async_client.post(
            f"/api/v1/incidents/{sos_id}/escalate",
            headers=hod_h,
            json={"source": "SOS", "status": "EXTERNAL_HANDOFF_PENDING"},
        )
    ).status_code == 200
    assert (
        await async_client.post(
            f"/api/v1/incidents/{sos_id}/resolve",
            headers=hod_h,
            json={"source": "SOS", "status": "CAMPUS_RESOLVED"},
        )
    ).status_code == 200


@pytest.mark.asyncio
async def test_face_detection_mandatory_active_session_and_upload_guards(
    async_client, migrator_conn, faculty_security_fixture
):
    import cv2
    import numpy as np
    from app.core.config import settings

    f = faculty_security_fixture
    open_sess_id = uuid.uuid4()
    open_att_id = uuid.uuid4()
    comp_unfin_sess_id = uuid.uuid4()

    with migrator_conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM timetable_slots WHERE department_id = %s AND faculty_id = %s LIMIT 1;",
            (f["dept1_id"], f["fac1_pid"]),
        )
        slot_id = cur.fetchone()["id"]
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, ended_at, is_demo_fixture)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', NULL, false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE - 1, 'COMPLETED', now(), false);
            """,
            (
                open_sess_id, f["dept1_id"], slot_id, f["fac1_pid"], f["room1_id"],
                comp_unfin_sess_id, f["dept1_id"], slot_id, f["fac1_pid"], f["room1_id"],
            ),
        )
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES (%s, %s, %s, 0, 0, 0, 1, false);
            """,
            (open_att_id, f["dept1_id"], open_sess_id),
        )

    ok, buf = cv2.imencode(".jpg", np.full((240, 320, 3), 180, dtype=np.uint8))
    assert ok
    valid_jpeg = buf.tobytes()

    fac1_token = await _login(async_client, f["inst_id"], f["emails"]["fac1"], f["password"])
    stu_token = await _login(async_client, f["inst_id"], f["emails"]["stu"], f["password"])
    headers = {"Authorization": f"Bearer {fac1_token}"}
    stu_headers = {"Authorization": f"Bearer {stu_token}"}

    # 1. Missing session_id rejected with 422
    missing_sid = await async_client.post(
        "/api/v1/faculty/face-detection",
        headers=headers,
        files={"image": ("test.jpg", valid_jpeg, "image/jpeg")},
    )
    assert missing_sid.status_code == 422, missing_sid.text

    # 2. Unauthenticated & STUDENT role rejected
    assert (
        await async_client.post(
            "/api/v1/faculty/face-detection",
            data={"session_id": str(open_sess_id)},
            files={"image": ("test.jpg", valid_jpeg, "image/jpeg")},
        )
    ).status_code == 401
    assert (
        await async_client.post(
            "/api/v1/faculty/face-detection",
            headers=stu_headers,
            data={"session_id": str(open_sess_id)},
            files={"image": ("test.jpg", valid_jpeg, "image/jpeg")},
        )
    ).status_code == 403

    # 3. Cross-faculty session_id rejected cleanly before image parsing (403)
    cross = await async_client.post(
        "/api/v1/faculty/face-detection",
        headers=headers,
        data={"session_id": f["sess_f2_open_id"]},
        files={"image": ("test.jpg", b"not-used-because-auth-fails", "image/jpeg")},
    )
    assert cross.status_code == 403, cross.text
    assert cross.json()["error"]["code"] == "SESSION_NOT_ASSIGNED_TO_FACULTY"

    # 4. Unknown, cross-department, and cross-tenant sessions return 404 SESSION_NOT_FOUND
    for inaccessible_id in (str(uuid.uuid4()), f["d2_sess_id"], f["f_sess_id"]):
        not_found = await async_client.post(
            "/api/v1/faculty/face-detection",
            headers=headers,
            data={"session_id": inaccessible_id},
            files={"image": ("test.jpg", b"not-used", "image/jpeg")},
        )
        assert not_found.status_code == 404, not_found.text
        assert not_found.json()["error"]["code"] == "SESSION_NOT_FOUND"

    # 5. SCHEDULED, COMPLETED, and CANCELLED sessions return 409 SESSION_NOT_IN_PROGRESS
    for non_active_id in (f["sess_f1_noatt_id"], str(comp_unfin_sess_id), f["sess_f1_cancel_id"]):
        inactive = await async_client.post(
            "/api/v1/faculty/face-detection",
            headers=headers,
            data={"session_id": non_active_id},
            files={"image": ("test.jpg", b"not-used", "image/jpeg")},
        )
        assert inactive.status_code == 409, inactive.text
        assert inactive.json()["error"]["code"] == "SESSION_NOT_IN_PROGRESS"

    # 6. Finalized attendance returns 409 ATTENDANCE_ALREADY_FINALIZED
    fin_res = await async_client.post(
        "/api/v1/faculty/face-detection",
        headers=headers,
        data={"session_id": f["sess_f1_final_inprog_id"]},
        files={"image": ("test.jpg", b"not-used", "image/jpeg")},
    )
    assert fin_res.status_code == 409, fin_res.text
    assert fin_res.json()["error"]["code"] == "ATTENDANCE_ALREADY_FINALIZED"

    # 7. Upload size > 10 MB rejected with 413 and unsupported MIME rejected with 422 on valid active session
    oversized = b"x" * (settings.CLASSROOM_MAX_IMAGE_BYTES + 1024)
    big_res = await async_client.post(
        "/api/v1/faculty/face-detection",
        headers=headers,
        data={"session_id": str(open_sess_id)},
        files={"image": ("huge.jpg", oversized, "image/jpeg")},
    )
    assert big_res.status_code == 413, big_res.text
    assert big_res.json()["error"]["code"] == "IMAGE_TOO_LARGE"

    bad_mime = await async_client.post(
        "/api/v1/faculty/face-detection",
        headers=headers,
        data={"session_id": str(open_sess_id)},
        files={"image": ("doc.pdf", valid_jpeg, "application/pdf")},
    )
    assert bad_mime.status_code == 422, bad_mime.text
    assert bad_mime.json()["error"]["code"] == "UNSUPPORTED_IMAGE_TYPE"

    # 8. Owned, active, unfinalized IN_PROGRESS session succeeds (HTTP 200)
    ok_res = await async_client.post(
        "/api/v1/faculty/face-detection",
        headers=headers,
        data={"session_id": str(open_sess_id)},
        files={"image": ("classroom.jpg", valid_jpeg, "image/jpeg")},
    )
    assert ok_res.status_code == 200, ok_res.text
    assert ok_res.json()["image_width"] == 320
    assert ok_res.json()["image_height"] == 240


@pytest.mark.asyncio
async def test_faculty_profile_roster_trend_metadata_and_face_readiness(
    async_client, migrator_conn, faculty_security_fixture
):
    f = faculty_security_fixture
    tag = uuid.uuid4().hex[:6]
    live_sess_id = uuid.uuid4()
    live_att_id = uuid.uuid4()
    live_rec1_id = uuid.uuid4()
    live_rec2_id = uuid.uuid4()
    stu2_uid = uuid.uuid4()
    stu2_pid = uuid.uuid4()
    slot_id = uuid.uuid4()

    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO faculty_subject_allocations (id, department_id, faculty_id, subject_id, section_id, academic_term)
            VALUES (%s, %s, %s, %s, %s, 'Term 2026')
            ON CONFLICT DO NOTHING;
            """,
            (uuid.uuid4(), f["dept1_id"], f["fac1_pid"], f["subj1_id"], f["sec1_id"]),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, %s, %s, 'Student Two Unregistered', %s, true, false);
            """,
            (stu2_uid, f["inst_id"], f["dept1_id"], f"stu2.{tag}@fac39.edu", get_password_hash(f["password"])),
        )
        cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'STUDENT');", (stu2_uid,))
        cur.execute(
            """
            INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number)
            VALUES (%s, %s, %s, %s, %s, %s);
            """,
            (stu2_pid, stu2_uid, f["dept1_id"], f["sec1_id"], f"R39-2-{tag}", f"E39-2-{tag}"),
        )
        cur.execute(
            "SELECT id FROM timetable_slots WHERE department_id = %s AND faculty_id = %s LIMIT 1;",
            (f["dept1_id"], f["fac1_pid"]),
        )
        slot_id = cur.fetchone()["id"]
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, ended_at, is_demo_fixture)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', NULL, false);
            """,
            (live_sess_id, f["dept1_id"], slot_id, f["fac1_pid"], f["room1_id"]),
        )
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES (%s, %s, %s, 0, 0, 2, 2, false);
            """,
            (live_att_id, f["dept1_id"], live_sess_id),
        )
        cur.execute(
            """
            INSERT INTO attendance_records (id, attendance_session_id, student_id, status, confidence_score, manual_override)
            VALUES (%s, %s, %s, 'UNVERIFIED', NULL, false),
                   (%s, %s, %s, 'UNVERIFIED', NULL, false);
            """,
            (live_rec1_id, live_att_id, f["stu_pid"], live_rec2_id, live_att_id, stu2_pid),
        )
        cur.execute(
            """
            INSERT INTO student_face_registrations (
                id, institution_id, department_id, student_id, status, model_name,
                embedding_dim, embedding_ciphertext, encryption_nonce, encryption_key_id,
                consent_granted, consent_version, consented_at
            )
            VALUES (
                %s, %s, %s, %s, 'REGISTERED', 'arcface-w600k-r50-onnx',
                512, %s, %s, 'dev-aes256-v1',
                true, '2026-phase1-v1', now()
            )
            ON CONFLICT (student_id) DO NOTHING;
            """,
            (uuid.uuid4(), f["inst_id"], f["dept1_id"], f["stu_pid"], b"enc-bytes", b"123456789012"),
        )

    fac1_token = await _login(async_client, f["inst_id"], f["emails"]["fac1"], f["password"])
    stu_token = await _login(async_client, f["inst_id"], f["emails"]["stu"], f["password"])
    fac1_h = {"Authorization": f"Bearer {fac1_token}"}
    stu_h = {"Authorization": f"Bearer {stu_token}"}

    # 1. Faculty profile & Student RBAC guard
    prof = await async_client.get("/api/v1/faculty/profile", headers=fac1_h)
    assert prof.status_code == 200, prof.text
    pdata = prof.json()
    assert pdata["email"] == f["emails"]["fac1"]
    assert pdata["department_code"] == "D1"
    assert len(pdata["allocated_subjects"]) >= 1
    assert pdata["allocated_subjects"][0]["subject_code"] == "CS391"
    assert (await async_client.get("/api/v1/faculty/profile", headers=stu_h)).status_code == 403

    # 2. Assigned roster strictly scoped without contact/biometric fields
    roster = await async_client.get("/api/v1/faculty/roster", headers=fac1_h)
    assert roster.status_code == 200, roster.text
    rdata = roster.json()
    assert len(rdata["classes"]) >= 1
    names = {s["full_name"] for s in rdata["classes"][0]["students"]}
    assert {"Student One", "Student Two Unregistered"}.issubset(names)
    stu_entry = rdata["classes"][0]["students"][0]
    assert "email" not in stu_entry
    assert "embedding_ciphertext" not in stu_entry

    # 3. Dashboard trend ordered newest first and excludes CANCELLED session
    dash = await async_client.get("/api/v1/faculty/dashboard", headers=fac1_h)
    assert dash.status_code == 200
    trend = dash.json()["attendance_trend"]
    trend_ids = [t["session_id"] for t in trend]
    assert f["sess_f1_cancel_id"] not in trend_ids
    trend_dates = [t["session_date"] for t in trend]
    assert trend_dates == sorted(trend_dates, reverse=True)

    # 4. Attendance metadata separation & 0011-compliant boolean face_registered_ready
    live_att = (await async_client.get(f"/api/v1/faculty/attendance/{live_sess_id}", headers=fac1_h)).json()
    assert live_att["detected_faces_count"] is None
    assert live_att["total_enrolled"] == 2
    by_sid = {r["student_id"]: r for r in live_att["records"]}
    assert by_sid[str(f["stu_pid"])]["face_registered_ready"] is True
    assert by_sid[str(stu2_pid)]["face_registered_ready"] is False
    assert "embedding_ciphertext" not in by_sid[str(f["stu_pid"])]
    assert "encryption_key_id" not in by_sid[str(f["stu_pid"])]

    final_att = (await async_client.get(f"/api/v1/faculty/attendance/{f['sess_f1_final_ended_id']}", headers=fac1_h)).json()
    assert final_att["detected_faces_count"] is None
    assert final_att["records"][0]["face_registered_ready"] is None
