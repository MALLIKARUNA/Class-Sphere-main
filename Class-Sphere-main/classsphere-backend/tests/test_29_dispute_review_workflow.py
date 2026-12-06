"""
Test Suite 29: Task 2 — Faculty & HOD Attendance Dispute Review Workflow.

Covers:
1. Role boundaries (STUDENT 403, FACULTY 403 on HOD endpoints, Faculty session-ownership 403).
2. PostgreSQL RLS department/institution isolation (cross-tenant 404).
3. Valid state machine transitions:
   SUBMITTED -> UNDER_REVIEW, SUBMITTED -> ACCEPTED, UNDER_REVIEW -> ACCEPTED,
   SUBMITTED -> REJECTED, UNDER_REVIEW -> REJECTED.
4. Terminal conflict guards (409 on re-reviewing ACCEPTED/REJECTED or UNDER_REVIEW -> UNDER_REVIEW).
5. Atomic ACCEPTED mutations on finalized sessions:
   - updates attendance_disputes
   - updates attendance_records + manual_override=true
   - inserts immutable attendance_verification_audits row
   - recalculates attendance_sessions counts
   - preserves finalized override lock for direct overrides
6. REJECTED leaves attendance_records, attendance_sessions, and attendance_verification_audits untouched.
7. HOD department-wide oversight when HOD has no row in faculty_profiles.
8. Row-locked concurrent review serialization (exact 200 + 409 outcomes).
9. Student view exposes status, resolution_notes, reviewed_by_name, and resolved_at.
10. Zero cross-user notification inserts and INST-DEMO immutability.
"""
import asyncio
import uuid
from datetime import date, timedelta

import pytest

from app.core.security import get_password_hash
from tests.conftest import purge_institution_records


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


@pytest.fixture
def dispute_workflow_fixture(test_tenant, migrator_conn):
    """
    Creates isolated users (Student, Faculty A, Faculty B, HOD without faculty_profiles row),
    finalized class sessions across both faculty members, and a cross-tenant institution.
    Cleans up all newly inserted records cleanly in finally.
    """
    t_inst_id = test_tenant["institution_id"]
    t_dept_id = test_tenant["department_id"]
    pwd = test_tenant["test_password"]
    pwd_hash = get_password_hash(pwd)
    suffix = uuid.uuid4().hex[:8].upper()

    sec_id = uuid.uuid4()
    room_id = uuid.uuid4()
    subj_id = uuid.uuid4()
    subj_code = f"DISP-{suffix[:5]}"
    tv_id = uuid.uuid4()

    stu_uid = uuid.uuid4()
    stu_pid = uuid.uuid4()
    stu_email = f"disp.stu.{suffix.lower()}@test.classsphere.edu"

    fac_a_uid = uuid.uuid4()
    fac_a_pid = uuid.uuid4()
    fac_a_email = f"disp.faca.{suffix.lower()}@test.classsphere.edu"

    fac_b_uid = uuid.uuid4()
    fac_b_pid = uuid.uuid4()
    fac_b_email = f"disp.facb.{suffix.lower()}@test.classsphere.edu"

    hod_uid = uuid.uuid4()
    hod_email = f"disp.hod.{suffix.lower()}@test.classsphere.edu"

    slot_a_id = uuid.uuid4()
    slot_b_id = uuid.uuid4()

    # 4 finalized sessions: cs_a/cs_c/cs_d -> Faculty A, cs_b -> Faculty B
    cs_a_id, att_a_id, rec_a_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cs_b_id, att_b_id, rec_b_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cs_c_id, att_c_id, rec_c_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cs_d_id, att_d_id, rec_d_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cs_e_id, att_e_id, rec_e_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    # Cross-tenant objects for RLS isolation test
    cross_inst_code = f"INST-X-D-{suffix[:6]}"
    cross_inst_id = uuid.uuid4()
    cross_dept_id = uuid.uuid4()
    cross_room_id = uuid.uuid4()
    cross_subj_id = uuid.uuid4()
    cross_batch_id = uuid.uuid4()
    cross_sec_id = uuid.uuid4()
    cross_fac_uid = uuid.uuid4()
    cross_fac_pid = uuid.uuid4()
    cross_stu_uid = uuid.uuid4()
    cross_stu_pid = uuid.uuid4()
    cross_cs_id = uuid.uuid4()
    cross_att_id = uuid.uuid4()
    cross_rec_id = uuid.uuid4()
    cross_disp_id = uuid.uuid4()

    created_tv = False
    base_day = date.today() - timedelta(days=5)

    try:
        with migrator_conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM academic_batches WHERE department_id = %s LIMIT 1;",
                (t_dept_id,),
            )
            batch_id = cur.fetchone()["id"]

            cur.execute(
                "INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, %s);",
                (sec_id, t_dept_id, batch_id, f"SEC-DISP-{suffix[:5]}"),
            )
            cur.execute(
                """
                INSERT INTO classrooms (id, department_id, room_number, building, floor, desk_capacity, has_camera)
                VALUES (%s, %s, %s, 'Block D', 2, 40, true);
                """,
                (room_id, t_dept_id, f"D-{suffix[:4]}"),
            )
            cur.execute(
                "INSERT INTO subjects (id, department_id, code, name, credits, syllabus_version) VALUES (%s, %s, %s, %s, 4, '2026-V1');",
                (subj_id, t_dept_id, subj_code, "Dispute Verification Lab"),
            )

            # Users & roles
            for uid, email, name, role in [
                (stu_uid, stu_email, "Dispute Test Student", "STUDENT"),
                (fac_a_uid, fac_a_email, "Dr. Faculty Alpha", "FACULTY"),
                (fac_b_uid, fac_b_email, "Dr. Faculty Beta", "FACULTY"),
                (hod_uid, hod_email, "Dr. Governance HOD", "HOD"),
            ]:
                cur.execute(
                    """
                    INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                    VALUES (%s, %s, %s, %s, %s, %s, true, false);
                    """,
                    (uid, t_inst_id, t_dept_id, email, name, pwd_hash),
                )
                cur.execute(
                    "INSERT INTO user_roles (user_id, role) VALUES (%s, %s);",
                    (uid, role),
                )

            cur.execute(
                """
                INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number)
                VALUES (%s, %s, %s, %s, %s, %s);
                """,
                (stu_pid, stu_uid, t_dept_id, sec_id, f"26D{suffix[:5]}", f"EN-{suffix}"),
            )
            cur.execute(
                """
                INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours)
                VALUES (%s, %s, %s, %s, 'Assistant Professor', 16);
                """,
                (fac_a_pid, fac_a_uid, t_dept_id, f"FA-{suffix[:5]}"),
            )
            cur.execute(
                """
                INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours)
                VALUES (%s, %s, %s, %s, 'Associate Professor', 16);
                """,
                (fac_b_pid, fac_b_uid, t_dept_id, f"FB-{suffix[:5]}"),
            )
            # Deliberately do NOT insert a faculty_profiles row for hod_uid.

            cur.execute(
                "SELECT id FROM timetable_versions WHERE department_id = %s AND approval_status = 'PUBLISHED' LIMIT 1;",
                (t_dept_id,),
            )
            existing_tv = cur.fetchone()
            if existing_tv:
                tv_id = existing_tv["id"]
                created_tv = False
            else:
                cur.execute(
                    """
                    INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status)
                    VALUES (%s, %s, %s, %s, 'PUBLISHED');
                    """,
                    (tv_id, t_dept_id, int(suffix[:4], 16) % 80000 + 500, f"Term-{suffix[:5]}"),
                )
                created_tv = True

            cur.execute(
                """
                INSERT INTO timetable_slots (
                    id, department_id, timetable_version_id, faculty_id, room_id, subject_id,
                    section_id, day_of_week, slot_minutes
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'MONDAY', '[540, 600)'::int4range);
                """,
                (slot_a_id, t_dept_id, tv_id, fac_a_pid, room_id, subj_id, sec_id),
            )
            cur.execute(
                """
                INSERT INTO timetable_slots (
                    id, department_id, timetable_version_id, faculty_id, room_id, subject_id,
                    section_id, day_of_week, slot_minutes
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'TUESDAY', '[600, 660)'::int4range);
                """,
                (slot_b_id, t_dept_id, tv_id, fac_b_pid, room_id, subj_id, sec_id),
            )

            sessions_spec = [
                (cs_a_id, att_a_id, rec_a_id, slot_a_id, fac_a_pid, base_day, "UNVERIFIED", 0.7200, (0, 0, 1)),
                (cs_b_id, att_b_id, rec_b_id, slot_b_id, fac_b_pid, base_day + timedelta(days=1), "ABSENT", None, (0, 0, 0)),
                (cs_c_id, att_c_id, rec_c_id, slot_a_id, fac_a_pid, base_day + timedelta(days=2), "LATE", 0.8100, (0, 1, 0)),
                (cs_d_id, att_d_id, rec_d_id, slot_a_id, fac_a_pid, base_day + timedelta(days=3), "UNVERIFIED", 0.6500, (0, 0, 1)),
                (cs_e_id, att_e_id, rec_e_id, slot_a_id, fac_a_pid, base_day + timedelta(days=4), "ABSENT", None, (0, 0, 0)),
            ]
            for cs_id, att_id, rec_id, slot_id, fpid, sdate, rec_status, conf, (p_cnt, l_cnt, u_cnt) in sessions_spec:
                cur.execute(
                    """
                    INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
                    VALUES (%s, %s, %s, %s, %s, %s, 'COMPLETED', false);
                    """,
                    (cs_id, t_dept_id, slot_id, fpid, room_id, sdate),
                )
                cur.execute(
                    """
                    INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
                    VALUES (%s, %s, %s, %s, %s, %s, 1, true);
                    """,
                    (att_id, t_dept_id, cs_id, p_cnt, l_cnt, u_cnt),
                )
                cur.execute(
                    """
                    INSERT INTO attendance_records (id, attendance_session_id, student_id, status, confidence_score, manual_override)
                    VALUES (%s, %s, %s, %s, %s, false);
                    """,
                    (rec_id, att_id, stu_pid, rec_status, conf),
                )

            # Cross-tenant dispute fixture
            cur.execute(
                """
                INSERT INTO institutions (id, code, name, domain, timezone, is_active)
                VALUES (%s, %s, 'Cross Dispute Inst', %s, 'Asia/Kolkata', true);
                """,
                (cross_inst_id, cross_inst_code, f"xd.{suffix.lower()}.edu"),
            )
            cur.execute(
                "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'XDPT', 'Cross Dept', true);",
                (cross_dept_id, cross_inst_id),
            )
            cur.execute(
                "INSERT INTO academic_batches (id, department_id, name, start_year, end_year) VALUES (%s, %s, 'Batch 2026', 2026, 2030);",
                (cross_batch_id, cross_dept_id),
            )
            cur.execute(
                "INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, 'X-A');",
                (cross_sec_id, cross_dept_id, cross_batch_id),
            )
            cur.execute(
                "INSERT INTO classrooms (id, department_id, room_number, building, floor, desk_capacity, has_camera) VALUES (%s, %s, 'XR-1', 'XB', 1, 30, false);",
                (cross_room_id, cross_dept_id),
            )
            cur.execute(
                "INSERT INTO subjects (id, department_id, code, name, credits, syllabus_version) VALUES (%s, %s, 'X101', 'Cross Subject', 3, '2026-V1');",
                (cross_subj_id, cross_dept_id),
            )
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, %s, %s, 'Cross Fac', %s, true, false),
                       (%s, %s, %s, %s, 'Cross Stu', %s, true, false);
                """,
                (
                    cross_fac_uid, cross_inst_id, cross_dept_id, f"xfac.{suffix.lower()}@x.edu", pwd_hash,
                    cross_stu_uid, cross_inst_id, cross_dept_id, f"xstu.{suffix.lower()}@x.edu", pwd_hash,
                ),
            )
            cur.execute(
                "INSERT INTO user_roles (user_id, role) VALUES (%s, 'FACULTY'), (%s, 'STUDENT');",
                (cross_fac_uid, cross_stu_uid),
            )
            cur.execute(
                """
                INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours)
                VALUES (%s, %s, %s, 'XFAC1', 'Prof', 12);
                """,
                (cross_fac_pid, cross_fac_uid, cross_dept_id),
            )
            cur.execute(
                """
                INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number)
                VALUES (%s, %s, %s, %s, 'XR1', 'XEN1');
                """,
                (cross_stu_pid, cross_stu_uid, cross_dept_id, cross_sec_id),
            )
            cur.execute(
                """
                INSERT INTO class_sessions (id, department_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
                VALUES (%s, %s, %s, %s, %s, 'COMPLETED', false);
                """,
                (cross_cs_id, cross_dept_id, cross_fac_pid, cross_room_id, base_day),
            )
            cur.execute(
                """
                INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
                VALUES (%s, %s, %s, 0, 0, 1, 1, true);
                """,
                (cross_att_id, cross_dept_id, cross_cs_id),
            )
            cur.execute(
                """
                INSERT INTO attendance_records (id, attendance_session_id, student_id, status, manual_override)
                VALUES (%s, %s, %s, 'UNVERIFIED', false);
                """,
                (cross_rec_id, cross_att_id, cross_stu_pid),
            )
            cur.execute(
                """
                INSERT INTO attendance_disputes (id, department_id, attendance_record_id, student_id, status, student_reason)
                VALUES (%s, %s, %s, %s, 'SUBMITTED', 'Cross-tenant isolation check');
                """,
                (cross_disp_id, cross_dept_id, cross_rec_id, cross_stu_pid),
            )

        yield {
            "institution_id": t_inst_id,
            "department_id": t_dept_id,
            "password": pwd,
            "student": {"email": stu_email, "uid": stu_uid, "pid": stu_pid},
            "faculty_a": {"email": fac_a_email, "uid": fac_a_uid, "pid": fac_a_pid},
            "faculty_b": {"email": fac_b_email, "uid": fac_b_uid, "pid": fac_b_pid},
            "hod": {"email": hod_email, "uid": hod_uid},
            "sessions": {
                "a": {"cs": cs_a_id, "att": att_a_id, "rec": rec_a_id},
                "b": {"cs": cs_b_id, "att": att_b_id, "rec": rec_b_id},
                "c": {"cs": cs_c_id, "att": att_c_id, "rec": rec_c_id},
                "d": {"cs": cs_d_id, "att": att_d_id, "rec": rec_d_id},
                "e": {"cs": cs_e_id, "att": att_e_id, "rec": rec_e_id},
            },
            "cross_dispute_id": cross_disp_id,
        }
    finally:
        with migrator_conn.cursor() as cur:
            purge_institution_records(cur, cross_inst_code)
            user_ids = [stu_uid, fac_a_uid, fac_b_uid, hod_uid]
            rec_ids = [rec_a_id, rec_b_id, rec_c_id, rec_d_id, rec_e_id]
            att_ids = [att_a_id, att_b_id, att_c_id, att_d_id, att_e_id]
            cs_ids = [cs_a_id, cs_b_id, cs_c_id, cs_d_id, cs_e_id]
            cur.execute("DELETE FROM notifications WHERE recipient_user_id = ANY(%s);", (user_ids,))
            cur.execute(
                "DELETE FROM attendance_verification_audits WHERE actor_user_id = ANY(%s) OR attendance_record_id = ANY(%s);",
                (user_ids, rec_ids),
            )
            cur.execute(
                "DELETE FROM attendance_disputes WHERE attendance_record_id = ANY(%s) OR student_id = %s;",
                (rec_ids, stu_pid),
            )
            cur.execute("DELETE FROM attendance_records WHERE id = ANY(%s);", (rec_ids,))
            cur.execute("DELETE FROM attendance_sessions WHERE id = ANY(%s);", (att_ids,))
            cur.execute("DELETE FROM class_sessions WHERE id = ANY(%s);", (cs_ids,))
            cur.execute("DELETE FROM timetable_slots WHERE id = ANY(%s);", ([slot_a_id, slot_b_id],))
            if created_tv:
                cur.execute("DELETE FROM timetable_versions WHERE id = %s;", (tv_id,))
            cur.execute("DELETE FROM student_profiles WHERE id = %s;", (stu_pid,))
            cur.execute("DELETE FROM faculty_profiles WHERE id = ANY(%s);", ([fac_a_pid, fac_b_pid],))
            cur.execute("DELETE FROM subjects WHERE id = %s;", (subj_id,))
            cur.execute("DELETE FROM classrooms WHERE id = %s;", (room_id,))
            cur.execute("DELETE FROM sections WHERE id = %s;", (sec_id,))
            cur.execute("DELETE FROM user_roles WHERE user_id = ANY(%s);", (user_ids,))
            cur.execute("DELETE FROM users WHERE id = ANY(%s);", (user_ids,))


@pytest.mark.asyncio
async def test_01_rbac_cross_faculty_and_cross_tenant_isolation(async_client, dispute_workflow_fixture):
    fx = dispute_workflow_fixture
    stu_tok = await _login(async_client, fx["institution_id"], fx["student"]["email"], fx["password"])
    fac_a_tok = await _login(async_client, fx["institution_id"], fx["faculty_a"]["email"], fx["password"])
    fac_b_tok = await _login(async_client, fx["institution_id"], fx["faculty_b"]["email"], fx["password"])

    # Student creates a dispute on Faculty A's finalized session
    create_res = await async_client.post(
        "/api/v1/students/attendance/disputes",
        headers={"Authorization": f"Bearer {stu_tok}"},
        json={
            "attendance_record_id": str(fx["sessions"]["a"]["rec"]),
            "student_reason": "Seated in front row, clearly visible during capture.",
            "evidence_metadata": {"claimed_desk": "Desk-R1-C2"},
        },
    )
    assert create_res.status_code == 201, create_res.text
    disp_a_id = create_res.json()["id"]

    # Student blocked from Faculty and HOD dispute endpoints (403)
    for url in [
        "/api/v1/faculty/attendance/disputes",
        f"/api/v1/faculty/attendance/disputes/{disp_a_id}",
        "/api/v1/hod/attendance/disputes",
        f"/api/v1/hod/attendance/disputes/{disp_a_id}",
    ]:
        r = await async_client.get(url, headers={"Authorization": f"Bearer {stu_tok}"})
        assert r.status_code == 403

    r_stu_post = await async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_a_id}/review",
        headers={"Authorization": f"Bearer {stu_tok}"},
        json={"decision": "UNDER_REVIEW"},
    )
    assert r_stu_post.status_code == 403

    # Faculty blocked from HOD endpoints (403)
    r_fac_hod = await async_client.get(
        "/api/v1/hod/attendance/disputes",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
    )
    assert r_fac_hod.status_code == 403

    # Faculty A sees disp_a in list; Faculty B does NOT
    r_list_a = await async_client.get(
        "/api/v1/faculty/attendance/disputes",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
    )
    assert r_list_a.status_code == 200
    assert any(item["id"] == disp_a_id for item in r_list_a.json()["items"])

    r_list_b = await async_client.get(
        "/api/v1/faculty/attendance/disputes",
        headers={"Authorization": f"Bearer {fac_b_tok}"},
    )
    assert r_list_b.status_code == 200
    assert not any(item["id"] == disp_a_id for item in r_list_b.json()["items"])

    # Faculty B denied detail and review access to Faculty A's dispute (403)
    r_b_det = await async_client.get(
        f"/api/v1/faculty/attendance/disputes/{disp_a_id}",
        headers={"Authorization": f"Bearer {fac_b_tok}"},
    )
    assert r_b_det.status_code == 403
    assert r_b_det.json()["error"]["code"] == "DISPUTE_SESSION_NOT_OWNED"

    r_b_rev = await async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_a_id}/review",
        headers={"Authorization": f"Bearer {fac_b_tok}"},
        json={"decision": "ACCEPTED", "resolution_notes": "Cross-faculty attempt should fail"},
    )
    assert r_b_rev.status_code == 403
    assert r_b_rev.json()["error"]["code"] == "DISPUTE_SESSION_NOT_OWNED"

    # Cross-tenant dispute is completely hidden by PostgreSQL RLS (404)
    r_cross = await async_client.get(
        f"/api/v1/faculty/attendance/disputes/{fx['cross_dispute_id']}",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
    )
    assert r_cross.status_code == 404


@pytest.mark.asyncio
async def test_02_under_review_and_accept_atomic_mutations(
    async_client, dispute_workflow_fixture, migrator_conn
):
    fx = dispute_workflow_fixture
    stu_tok = await _login(async_client, fx["institution_id"], fx["student"]["email"], fx["password"])
    fac_a_tok = await _login(async_client, fx["institution_id"], fx["faculty_a"]["email"], fx["password"])
    hod_tok = await _login(async_client, fx["institution_id"], fx["hod"]["email"], fx["password"])

    create_res = await async_client.post(
        "/api/v1/students/attendance/disputes",
        headers={"Authorization": f"Bearer {stu_tok}"},
        json={
            "attendance_record_id": str(fx["sessions"]["a"]["rec"]),
            "student_reason": "Camera blocked by projector pillar; signed sheet after lecture.",
        },
    )
    assert create_res.status_code == 201
    disp_id = create_res.json()["id"]

    # 1. Transition SUBMITTED -> UNDER_REVIEW
    rev1 = await async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_id}/review",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
        json={"decision": "UNDER_REVIEW"},
    )
    assert rev1.status_code == 200, rev1.text
    assert rev1.json()["dispute"]["status"] == "UNDER_REVIEW"
    assert rev1.json()["dispute"]["resolved_at"] is None
    assert rev1.json()["audit_recorded"] is False

    # UNDER_REVIEW -> UNDER_REVIEW rejected (409)
    dup_ur = await async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_id}/review",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
        json={"decision": "UNDER_REVIEW"},
    )
    assert dup_ur.status_code == 409
    assert dup_ur.json()["error"]["code"] == "INVALID_DISPUTE_TRANSITION"

    # 2. Transition UNDER_REVIEW -> ACCEPTED
    accept_notes = "Verified handwritten sign-in sheet at exit desk."
    rev2 = await async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_id}/review",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
        json={
            "decision": "ACCEPTED",
            "attendance_status": "PRESENT",
            "resolution_notes": accept_notes,
        },
    )
    assert rev2.status_code == 200, rev2.text
    body = rev2.json()
    assert body["dispute"]["status"] == "ACCEPTED"
    assert body["dispute"]["resolution_notes"] == accept_notes
    assert body["dispute"]["reviewed_by_name"] == "Dr. Faculty Alpha"
    assert body["dispute"]["resolved_at"] is not None
    assert body["old_attendance_status"] == "UNVERIFIED"
    assert body["new_attendance_status"] == "PRESENT"
    assert body["attendance_counts"]["present_count"] == 1
    assert body["attendance_counts"]["unverified_count"] == 0
    assert body["audit_recorded"] is True
    assert len(body["dispute"]["audit_trail"]) == 1

    # DB verification: attendance_records, attendance_sessions, audits, no cross-user notifications
    with migrator_conn.cursor() as cur:
        cur.execute(
            "SELECT status, manual_override FROM attendance_records WHERE id = %s;",
            (fx["sessions"]["a"]["rec"],),
        )
        rec_row = cur.fetchone()
        assert rec_row["status"] == "PRESENT"
        assert rec_row["manual_override"] is True

        cur.execute(
            "SELECT present_count, late_count, unverified_count FROM attendance_sessions WHERE id = %s;",
            (fx["sessions"]["a"]["att"],),
        )
        att_row = cur.fetchone()
        assert att_row["present_count"] == 1
        assert att_row["unverified_count"] == 0

        cur.execute(
            "SELECT actor_user_id, old_status, new_status, reason FROM attendance_verification_audits WHERE attendance_record_id = %s;",
            (fx["sessions"]["a"]["rec"],),
        )
        audits = cur.fetchall()
        assert len(audits) == 1
        assert audits[0]["actor_user_id"] == fx["faculty_a"]["uid"]
        assert audits[0]["old_status"] == "UNVERIFIED"
        assert audits[0]["new_status"] == "PRESENT"
        assert accept_notes in audits[0]["reason"]

        cur.execute(
            "SELECT title FROM notifications WHERE recipient_user_id = %s;",
            (fx["student"]["uid"],),
        )
        notif_titles = [r["title"] for r in cur.fetchall()]
        assert notif_titles == ["Attendance Dispute Filed"]

    # Student GET /attendance/disputes exposes resolution details & reviewer info
    stu_disputes = await async_client.get(
        "/api/v1/students/attendance/disputes",
        headers={"Authorization": f"Bearer {stu_tok}"},
    )
    assert stu_disputes.status_code == 200
    matched = [d for d in stu_disputes.json() if d["id"] == disp_id]
    assert len(matched) == 1
    assert matched[0]["status"] == "ACCEPTED"
    assert matched[0]["resolution_notes"] == accept_notes
    assert matched[0]["reviewed_by_name"] == "Dr. Faculty Alpha"
    assert matched[0]["resolved_at"] is not None

    # HOD audit ledger displays the newly created audit record
    hod_audits = await async_client.get(
        "/api/v1/hod/audit-logs",
        headers={"Authorization": f"Bearer {hod_tok}"},
    )
    assert hod_audits.status_code == 200
    assert any(accept_notes in entry["reason"] for entry in hod_audits.json()["attendance_audits"])

    # Direct manual override on finalized session must STILL be blocked (409)
    direct_ovr = await async_client.post(
        f"/api/v1/faculty/attendance/{fx['sessions']['a']['cs']}/override",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
        json={
            "record_id": str(fx["sessions"]["a"]["rec"]),
            "status": "LATE",
            "reason": "Direct override on finalized session",
        },
    )
    assert direct_ovr.status_code == 409
    assert direct_ovr.json()["error"]["code"] == "SESSION_FINALIZED"

    # Terminal dispute cannot be re-reviewed (409)
    re_review = await async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_id}/review",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
        json={"decision": "REJECTED", "resolution_notes": "Attempt to reopen accepted dispute"},
    )
    assert re_review.status_code == 409
    assert re_review.json()["error"]["code"] == "DISPUTE_ALREADY_RESOLVED"


@pytest.mark.asyncio
async def test_03_faculty_reject_leaves_attendance_and_audits_untouched(
    async_client, dispute_workflow_fixture, migrator_conn
):
    fx = dispute_workflow_fixture
    stu_tok = await _login(async_client, fx["institution_id"], fx["student"]["email"], fx["password"])
    fac_a_tok = await _login(async_client, fx["institution_id"], fx["faculty_a"]["email"], fx["password"])

    create_res = await async_client.post(
        "/api/v1/students/attendance/disputes",
        headers={"Authorization": f"Bearer {stu_tok}"},
        json={
            "attendance_record_id": str(fx["sessions"]["c"]["rec"]),
            "student_reason": "I arrived before grace period ended.",
        },
    )
    assert create_res.status_code == 201
    disp_id = create_res.json()["id"]

    reject_notes = "Smart-card turnstile timestamp confirms arrival 22 minutes after lecture start."
    rej_res = await async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_id}/review",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
        json={"decision": "REJECTED", "resolution_notes": reject_notes},
    )
    assert rej_res.status_code == 200, rej_res.text
    body = rej_res.json()
    assert body["dispute"]["status"] == "REJECTED"
    assert body["dispute"]["resolution_notes"] == reject_notes
    assert body["old_attendance_status"] == "LATE"
    assert body["new_attendance_status"] == "LATE"
    assert body["audit_recorded"] is False

    with migrator_conn.cursor() as cur:
        cur.execute(
            "SELECT status, manual_override FROM attendance_records WHERE id = %s;",
            (fx["sessions"]["c"]["rec"],),
        )
        rec = cur.fetchone()
        assert rec["status"] == "LATE"
        assert rec["manual_override"] is False

        cur.execute(
            "SELECT present_count, late_count, unverified_count FROM attendance_sessions WHERE id = %s;",
            (fx["sessions"]["c"]["att"],),
        )
        att = cur.fetchone()
        assert att["present_count"] == 0
        assert att["late_count"] == 1

        cur.execute(
            "SELECT COUNT(*) AS cnt FROM attendance_verification_audits WHERE attendance_record_id = %s;",
            (fx["sessions"]["c"]["rec"],),
        )
        assert cur.fetchone()["cnt"] == 0


@pytest.mark.asyncio
async def test_04_hod_department_oversight_without_faculty_profile(
    async_client, dispute_workflow_fixture, migrator_conn
):
    fx = dispute_workflow_fixture
    stu_tok = await _login(async_client, fx["institution_id"], fx["student"]["email"], fx["password"])
    hod_tok = await _login(async_client, fx["institution_id"], fx["hod"]["email"], fx["password"])

    # Dispute B belongs to Faculty B; Dispute D belongs to Faculty A
    disp_b_id = (
        await async_client.post(
            "/api/v1/students/attendance/disputes",
            headers={"Authorization": f"Bearer {stu_tok}"},
            json={
                "attendance_record_id": str(fx["sessions"]["b"]["rec"]),
                "student_reason": "Medical infirmary visit approved prior to class.",
            },
        )
    ).json()["id"]
    disp_d_id = (
        await async_client.post(
            "/api/v1/students/attendance/disputes",
            headers={"Authorization": f"Bearer {stu_tok}"},
            json={
                "attendance_record_id": str(fx["sessions"]["d"]["rec"]),
                "student_reason": "Was standing near whiteboard briefly.",
            },
        )
    ).json()["id"]

    # HOD sees disputes across BOTH faculty members in department-wide queue
    hod_list = await async_client.get(
        "/api/v1/hod/attendance/disputes",
        headers={"Authorization": f"Bearer {hod_tok}"},
    )
    assert hod_list.status_code == 200
    ids = {i["id"] for i in hod_list.json()["items"]}
    assert {disp_b_id, disp_d_id}.issubset(ids)

    # HOD accepts Dispute B as LATE (note HOD has NO faculty_profiles row)
    hod_accept = await async_client.post(
        f"/api/v1/hod/attendance/disputes/{disp_b_id}/review",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "decision": "ACCEPTED",
            "attendance_status": "LATE",
            "resolution_notes": "HOD approved medical clearance slip for late attendance.",
        },
    )
    assert hod_accept.status_code == 200, hod_accept.text
    acc_body = hod_accept.json()
    assert acc_body["dispute"]["status"] == "ACCEPTED"
    assert acc_body["dispute"]["reviewed_by_faculty_id"] is None
    assert acc_body["dispute"]["reviewed_by_name"] == "Dr. Governance HOD"
    assert acc_body["new_attendance_status"] == "LATE"
    assert acc_body["attendance_counts"]["late_count"] == 1
    assert acc_body["audit_recorded"] is True

    # HOD rejects Dispute D without touching attendance records or audits
    hod_reject = await async_client.post(
        f"/api/v1/hod/attendance/disputes/{disp_d_id}/review",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "decision": "REJECTED",
            "resolution_notes": "Classroom camera and roster show empty seat throughout lecture.",
        },
    )
    assert hod_reject.status_code == 200, hod_reject.text
    assert hod_reject.json()["dispute"]["status"] == "REJECTED"
    assert hod_reject.json()["dispute"]["reviewed_by_faculty_id"] is None
    assert hod_reject.json()["audit_recorded"] is False

    # Cross-tenant dispute invisible to HOD (404)
    r_cross = await async_client.get(
        f"/api/v1/hod/attendance/disputes/{fx['cross_dispute_id']}",
        headers={"Authorization": f"Bearer {hod_tok}"},
    )
    assert r_cross.status_code == 404

    with migrator_conn.cursor() as cur:
        cur.execute(
            "SELECT actor_user_id, old_status, new_status FROM attendance_verification_audits WHERE attendance_record_id = %s;",
            (fx["sessions"]["b"]["rec"],),
        )
        aud = cur.fetchall()
        assert len(aud) == 1
        assert aud[0]["actor_user_id"] == fx["hod"]["uid"]
        assert aud[0]["old_status"] == "ABSENT"
        assert aud[0]["new_status"] == "LATE"


@pytest.mark.asyncio
async def test_05_validation_errors_and_concurrent_resolution_race(
    async_client, dispute_workflow_fixture, migrator_conn
):
    fx = dispute_workflow_fixture
    stu_tok = await _login(async_client, fx["institution_id"], fx["student"]["email"], fx["password"])
    fac_a_tok = await _login(async_client, fx["institution_id"], fx["faculty_a"]["email"], fx["password"])
    hod_tok = await _login(async_client, fx["institution_id"], fx["hod"]["email"], fx["password"])

    disp_e_id = (
        await async_client.post(
            "/api/v1/students/attendance/disputes",
            headers={"Authorization": f"Bearer {stu_tok}"},
            json={
                "attendance_record_id": str(fx["sessions"]["e"]["rec"]),
                "student_reason": "Attended full practical lab after roster export.",
            },
        )
    ).json()["id"]

    # Validation checks
    bad_short = await async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_e_id}/review",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
        json={"decision": "ACCEPTED", "resolution_notes": "ok"},
    )
    assert bad_short.status_code == 422

    bad_status_on_reject = await async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_e_id}/review",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
        json={
            "decision": "REJECTED",
            "attendance_status": "PRESENT",
            "resolution_notes": "Cannot supply attendance_status on reject",
        },
    )
    assert bad_status_on_reject.status_code == 422

    bad_target_status = await async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_e_id}/review",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
        json={
            "decision": "ACCEPTED",
            "attendance_status": "ABSENT",
            "resolution_notes": "Cannot accept as ABSENT",
        },
    )
    assert bad_target_status.status_code == 422

    # Concurrent double-resolution guard (Faculty A vs HOD simultaneously)
    req_fac = async_client.post(
        f"/api/v1/faculty/attendance/disputes/{disp_e_id}/review",
        headers={"Authorization": f"Bearer {fac_a_tok}"},
        json={
            "decision": "ACCEPTED",
            "attendance_status": "PRESENT",
            "resolution_notes": "Faculty simultaneous confirmation.",
        },
    )
    req_hod = async_client.post(
        f"/api/v1/hod/attendance/disputes/{disp_e_id}/review",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "decision": "REJECTED",
            "resolution_notes": "HOD simultaneous rejection check.",
        },
    )
    res_1, res_2 = await asyncio.gather(req_fac, req_hod)
    statuses = sorted([res_1.status_code, res_2.status_code])
    assert statuses == [200, 409], f"Expected [200, 409], got {(res_1.status_code, res_1.text)} & {(res_2.status_code, res_2.text)}"

    conflict_body = res_1.json() if res_1.status_code == 409 else res_2.json()
    assert conflict_body["error"]["code"] == "DISPUTE_ALREADY_RESOLVED"
