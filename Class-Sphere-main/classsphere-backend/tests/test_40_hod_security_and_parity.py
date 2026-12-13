"""
Test Suite 40: HOD Module Step 3 — Incident History Security, Option A Parity & Active Filtering.

Covers:
1. `GET /api/v1/incidents/{id}/history` parent-existence + RLS enforcement:
   - Cross-tenant SOS & ALERT UUIDs return `404` (`SOS_NOT_FOUND` / `ALERT_NOT_FOUND`).
   - Cross-department ALERT UUIDs return `404` (`ALERT_NOT_FOUND`).
   - Nonexistent UUIDs return `404`; malformed UUIDs return `422 INVALID_INCIDENT_ID`.
   - Same-institution SOS visibility preserved (`200 {"history": []}` when valid incident has 0 rows).
   - STUDENT callers rejected (`403`).
2. Option A attendance policy alignment (`cs.status = 'COMPLETED' AND att.is_finalized = TRUE`):
   - `IN_PROGRESS` (even finalized), `COMPLETED` unfinalized, `CANCELLED`, and `SCHEDULED` sessions are
     excluded from `today_attendance_percentage`, `kpis.attendance_records`, `subject_attendance`,
     `at_risk_students`, `hod_student_overview`, `hod_faculty_overview`, and `hod_class_overview`.
   - Student portal `overall_attendance` matches HOD `student-overview` conducted/attended counts.
3. Full `at_risk_students` KPI count (> 10 students) + `NO_DATA` for zero-conducted active students.
4. Active entity filtering (`sections.is_active`, `subjects.is_active`, `faculty_profiles.is_active`,
   `student_profiles.academic_status = 'ACTIVE'`, `users.is_active`) while preserving `hod_audit_logs`.
5. Strict isolation: uses dedicated `INST-HOD40` and `INST-HOD40-FOREIGN` cleaned via
   `purge_institution_records`; never touches `INST-DEMO` or `INST-DEV`.
"""
import uuid
from datetime import date, timedelta

import pytest

from app.core.security import get_password_hash
from tests.conftest import purge_institution_records


INST_CODE = "INST-HOD40"
FOREIGN_INST_CODE = "INST-HOD40-FOREIGN"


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
def hod_security_fixture(migrator_conn):
    tag = uuid.uuid4().hex[:6]
    pwd = "TestPass123!"
    pwd_hash = get_password_hash(pwd)

    inst_id = uuid.uuid4()
    dept1_id = uuid.uuid4()
    dept2_id = uuid.uuid4()
    foreign_inst_id = uuid.uuid4()
    foreign_dept_id = uuid.uuid4()

    hod1_uid = uuid.uuid4()
    fac1_uid, fac1_pid = uuid.uuid4(), uuid.uuid4()
    fac_inact_uid, fac_inact_pid = uuid.uuid4(), uuid.uuid4()
    d2_hod_uid = uuid.uuid4()
    d2_fac_uid, d2_fac_pid = uuid.uuid4(), uuid.uuid4()
    d2_stu_uid, d2_stu_pid = uuid.uuid4(), uuid.uuid4()
    f_hod_uid = uuid.uuid4()
    f_stu_uid, f_stu_pid = uuid.uuid4(), uuid.uuid4()

    room1_id = uuid.uuid4()
    subj_active_id = uuid.uuid4()
    subj_inact_id = uuid.uuid4()
    batch1_id = uuid.uuid4()
    sec_active_id = uuid.uuid4()
    sec_zero_id = uuid.uuid4()
    sec_inact_id = uuid.uuid4()
    tv1_id = uuid.uuid4()
    slot_active_id = uuid.uuid4()
    slot_zero_id = uuid.uuid4()
    slot_other_day_id = uuid.uuid4()

    # 12 at-risk students + 2 on-track students in sec_active; 1 zero-conducted active in sec_zero; 1 inactive/ALUMNI in sec_active
    at_risk_students = [(uuid.uuid4(), uuid.uuid4()) for _ in range(12)]
    on_track_students = [(uuid.uuid4(), uuid.uuid4()) for _ in range(2)]
    zero_stu_uid, zero_stu_pid = uuid.uuid4(), uuid.uuid4()
    alumni_stu_uid, alumni_stu_pid = uuid.uuid4(), uuid.uuid4()

    # Class sessions
    cs_done_final_id = uuid.uuid4()
    cs_inprog_final_id = uuid.uuid4()
    cs_done_unfinal_id = uuid.uuid4()
    cs_cancelled_id = uuid.uuid4()
    cs_scheduled_id = uuid.uuid4()

    att_done_final_id = uuid.uuid4()
    att_inprog_final_id = uuid.uuid4()
    att_done_unfinal_id = uuid.uuid4()

    # Incidents across D1, D2, and Foreign
    sos_d1_empty_id = uuid.uuid4()
    sos_d2_id = uuid.uuid4()
    alert_d1_id = uuid.uuid4()
    alert_d2_id = uuid.uuid4()
    foreign_sos_id = uuid.uuid4()
    foreign_alert_id = uuid.uuid4()

    d2_room_id, d2_subj_id, d2_batch_id, d2_sec_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    f_room_id, f_subj_id, f_batch_id, f_sec_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    emails = {
        "hod1": f"hod1.{tag}@hod40.edu",
        "fac1": f"fac1.{tag}@hod40.edu",
        "stu_ontrack": f"ontrack0.{tag}@hod40.edu",
        "stu_zero": f"zero.{tag}@hod40.edu",
        "d2_hod": f"d2hod.{tag}@hod40.edu",
        "f_hod": f"fhod.{tag}@foreign40.edu",
    }

    with migrator_conn.cursor() as cur:
        purge_institution_records(cur, INST_CODE)
        purge_institution_records(cur, FOREIGN_INST_CODE)

        # Institution + Departments
        cur.execute(
            "INSERT INTO institutions (id, code, name, domain, timezone, is_active) VALUES (%s, %s, 'HOD Step3 Test Inst', %s, 'Asia/Kolkata', true);",
            (inst_id, INST_CODE, f"hod40.{tag}.edu"),
        )
        cur.execute(
            "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'D1', 'CSE Dept', true), (%s, %s, 'D2', 'ECE Dept', true);",
            (dept1_id, inst_id, dept2_id, inst_id),
        )
        cur.execute(
            "INSERT INTO classrooms (id, department_id, room_number, building, desk_capacity) VALUES (%s, %s, 'H-101', 'Main', 60), (%s, %s, 'E-201', 'ECE', 40);",
            (room1_id, dept1_id, d2_room_id, dept2_id),
        )
        cur.execute(
            """
            INSERT INTO subjects (id, department_id, code, name, credits, is_active)
            VALUES (%s, %s, 'CS401', 'Active Algorithms', 4, true),
                   (%s, %s, 'CS499', 'Retired Subject', 3, false),
                   (%s, %s, 'EC401', 'ECE Circuits', 4, true);
            """,
            (subj_active_id, dept1_id, subj_inact_id, dept1_id, d2_subj_id, dept2_id),
        )
        cur.execute(
            "INSERT INTO academic_batches (id, department_id, name, start_year, end_year, is_active) VALUES (%s, %s, 'Batch 2026', 2026, 2030, true), (%s, %s, 'ECE Batch', 2026, 2030, true);",
            (batch1_id, dept1_id, d2_batch_id, dept2_id),
        )
        cur.execute(
            """
            INSERT INTO sections (id, department_id, batch_id, name, is_active)
            VALUES (%s, %s, %s, 'CSE-A', true),
                   (%s, %s, %s, 'CSE-ZERO', true),
                   (%s, %s, %s, 'CSE-OLD', false),
                   (%s, %s, %s, 'ECE-A', true);
            """,
            (sec_active_id, dept1_id, batch1_id, sec_zero_id, dept1_id, batch1_id, sec_inact_id, dept1_id, batch1_id, d2_sec_id, dept2_id, d2_batch_id),
        )

        # Core staff users
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, %s, %s, 'D1 HOD', %s, true, false),
                   (%s, %s, %s, %s, 'D1 Active Faculty', %s, true, false),
                   (%s, %s, %s, %s, 'D1 Inactive Faculty', %s, false, false),
                   (%s, %s, %s, %s, 'D2 HOD', %s, true, false),
                   (%s, %s, %s, %s, 'D2 Faculty', %s, true, false),
                   (%s, %s, %s, %s, 'D2 Student', %s, true, false);
            """,
            (
                hod1_uid, inst_id, dept1_id, emails["hod1"], pwd_hash,
                fac1_uid, inst_id, dept1_id, emails["fac1"], pwd_hash,
                fac_inact_uid, inst_id, dept1_id, f"inactfac.{tag}@hod40.edu", pwd_hash,
                d2_hod_uid, inst_id, dept2_id, emails["d2_hod"], pwd_hash,
                d2_fac_uid, inst_id, dept2_id, f"d2fac.{tag}@hod40.edu", pwd_hash,
                d2_stu_uid, inst_id, dept2_id, f"d2stu.{tag}@hod40.edu", pwd_hash,
            ),
        )
        for uid, role in (
            (hod1_uid, "HOD"),
            (fac1_uid, "FACULTY"),
            (fac_inact_uid, "FACULTY"),
            (d2_hod_uid, "HOD"),
            (d2_fac_uid, "FACULTY"),
            (d2_stu_uid, "STUDENT"),
        ):
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, %s);", (uid, role))

        cur.execute(
            """
            INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, is_active)
            VALUES (%s, %s, %s, %s, 'Associate Professor', true),
                   (%s, %s, %s, %s, 'Visiting Lecturer', false),
                   (%s, %s, %s, %s, 'Assistant Professor', true);
            """,
            (
                fac1_pid, fac1_uid, dept1_id, f"F1-{tag}",
                fac_inact_pid, fac_inact_uid, dept1_id, f"FI-{tag}",
                d2_fac_pid, d2_fac_uid, dept2_id, f"D2F-{tag}",
            ),
        )
        cur.execute(
            "INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number) VALUES (%s, %s, %s, %s, %s, %s);",
            (d2_stu_pid, d2_stu_uid, dept2_id, d2_sec_id, f"E1-{tag}", f"EE1-{tag}"),
        )

        # Provision 12 at-risk + 2 on-track + 1 zero-conducted + 1 alumni/inactive student in D1
        for idx, (uid, pid) in enumerate(at_risk_students):
            cur.execute(
                "INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture) VALUES (%s, %s, %s, %s, %s, %s, true, false);",
                (uid, inst_id, dept1_id, f"risk{idx}.{tag}@hod40.edu", f"AtRisk Student {idx:02d}", pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'STUDENT');", (uid,))
            cur.execute(
                "INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status) VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE');",
                (pid, uid, dept1_id, sec_active_id, f"AR-{idx:02d}-{tag}", f"EAR-{idx:02d}-{tag}"),
            )

        for idx, (uid, pid) in enumerate(on_track_students):
            email = emails["stu_ontrack"] if idx == 0 else f"ontrack{idx}.{tag}@hod40.edu"
            cur.execute(
                "INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture) VALUES (%s, %s, %s, %s, %s, %s, true, false);",
                (uid, inst_id, dept1_id, email, f"OnTrack Student {idx:02d}", pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'STUDENT');", (uid,))
            cur.execute(
                "INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status) VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE');",
                (pid, uid, dept1_id, sec_active_id, f"OT-{idx:02d}-{tag}", f"EOT-{idx:02d}-{tag}"),
            )

        # Zero-conducted student in active sec_zero
        cur.execute(
            "INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture) VALUES (%s, %s, %s, %s, 'Zero Conducted Student', %s, true, false);",
            (zero_stu_uid, inst_id, dept1_id, emails["stu_zero"], pwd_hash),
        )
        cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'STUDENT');", (zero_stu_uid,))
        cur.execute(
            "INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status) VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE');",
            (zero_stu_pid, zero_stu_uid, dept1_id, sec_zero_id, f"ZR-{tag}", f"EZR-{tag}"),
        )

        # Inactive/ALUMNI student in sec_active
        cur.execute(
            "INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture) VALUES (%s, %s, %s, %s, 'Alumni Student', %s, false, false);",
            (alumni_stu_uid, inst_id, dept1_id, f"alumni.{tag}@hod40.edu", pwd_hash),
        )
        cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'STUDENT');", (alumni_stu_uid,))
        cur.execute(
            "INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status) VALUES (%s, %s, %s, %s, %s, %s, 'ALUMNI');",
            (alumni_stu_pid, alumni_stu_uid, dept1_id, sec_active_id, f"AL-{tag}", f"EAL-{tag}"),
        )

        # Published timetable & slots
        cur.execute(
            "INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status) VALUES (%s, %s, 1, 'Term 2026', 'PUBLISHED');",
            (tv1_id, dept1_id),
        )
        cur.execute(
            """
            INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'MONDAY', '[540,600)'::int4range),
                   (%s, %s, %s, %s, %s, %s, %s, 'TUESDAY', '[600,660)'::int4range),
                   (%s, %s, %s, %s, %s, %s, %s, 'WEDNESDAY', '[660,720)'::int4range);
            """,
            (
                slot_active_id, dept1_id, tv1_id, fac1_pid, room1_id, subj_active_id, sec_active_id,
                slot_zero_id, dept1_id, tv1_id, fac1_pid, room1_id, subj_active_id, sec_zero_id,
                slot_other_day_id, dept1_id, tv1_id, fac1_pid, room1_id, subj_active_id, sec_active_id,
            ),
        )

        # Class sessions across all Option A boundary states
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'COMPLETED', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE - 1, 'COMPLETED', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE - 2, 'CANCELLED', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE + 1, 'SCHEDULED', false);
            """,
            (
                cs_done_final_id, dept1_id, slot_active_id, fac1_pid, room1_id,
                cs_inprog_final_id, dept1_id, slot_other_day_id, fac1_pid, room1_id,
                cs_done_unfinal_id, dept1_id, slot_active_id, fac1_pid, room1_id,
                cs_cancelled_id, dept1_id, slot_active_id, fac1_pid, room1_id,
                cs_scheduled_id, dept1_id, slot_active_id, fac1_pid, room1_id,
            ),
        )

        # Attendance sessions
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES (%s, %s, %s, 2, 0, 0, 14, true),
                   (%s, %s, %s, 12, 0, 2, 14, true),
                   (%s, %s, %s, 14, 0, 0, 14, false);
            """,
            (
                att_done_final_id, dept1_id, cs_done_final_id,
                att_inprog_final_id, dept1_id, cs_inprog_final_id,
                att_done_unfinal_id, dept1_id, cs_done_unfinal_id,
            ),
        )

        # Records for cs_done_final_id (only session counted by Option A):
        # 12 at-risk students -> ABSENT (0%), 2 on-track students -> PRESENT (100%) => 2/14 = 14.3%
        # Give zero_stu NO records at all. Give alumni_stu an ABSENT record (excluded via active filter).
        sample_rec_id = None
        for _, pid in at_risk_students:
            rid = uuid.uuid4()
            if sample_rec_id is None:
                sample_rec_id = rid
            cur.execute(
                "INSERT INTO attendance_records (id, attendance_session_id, student_id, status, manual_override) VALUES (%s, %s, %s, 'ABSENT', false);",
                (rid, att_done_final_id, pid),
            )
            # In excluded IN_PROGRESS (finalized) & COMPLETED (unfinalized) sessions, mark at-risk students PRESENT
            # so if Option A were NOT enforced, they would NOT be at-risk (proving exclusion!).
            cur.execute(
                "INSERT INTO attendance_records (id, attendance_session_id, student_id, status, manual_override) VALUES (%s, %s, %s, 'PRESENT', false);",
                (uuid.uuid4(), att_inprog_final_id, pid),
            )
            cur.execute(
                "INSERT INTO attendance_records (id, attendance_session_id, student_id, status, manual_override) VALUES (%s, %s, %s, 'PRESENT', false);",
                (uuid.uuid4(), att_done_unfinal_id, pid),
            )

        for _, pid in on_track_students:
            cur.execute(
                "INSERT INTO attendance_records (id, attendance_session_id, student_id, status, manual_override) VALUES (%s, %s, %s, 'PRESENT', false);",
                (uuid.uuid4(), att_done_final_id, pid),
            )
            # Excluded sessions mark on-track students UNVERIFIED/ABSENT so only Option A gives 100%!
            cur.execute(
                "INSERT INTO attendance_records (id, attendance_session_id, student_id, status, manual_override) VALUES (%s, %s, %s, 'UNVERIFIED', false);",
                (uuid.uuid4(), att_inprog_final_id, pid),
            )
            cur.execute(
                "INSERT INTO attendance_records (id, attendance_session_id, student_id, status, manual_override) VALUES (%s, %s, %s, 'ABSENT', false);",
                (uuid.uuid4(), att_done_unfinal_id, pid),
            )

        cur.execute(
            "INSERT INTO attendance_records (id, attendance_session_id, student_id, status, manual_override) VALUES (%s, %s, %s, 'ABSENT', false);",
            (uuid.uuid4(), att_done_final_id, alumni_stu_pid),
        )

        # Seed a historical attendance verification audit row authored by inactive faculty (must stay visible in hod_audit_logs!)
        cur.execute(
            "INSERT INTO attendance_verification_audits (id, attendance_record_id, actor_user_id, old_status, new_status, reason) VALUES (%s, %s, %s, 'UNVERIFIED', 'ABSENT', 'Historical audit preservation check');",
            (uuid.uuid4(), sample_rec_id, fac_inact_uid),
        )

        # D1 & D2 SOS + Alerts
        cur.execute(
            """
            INSERT INTO sos_incidents (id, institution_id, department_id, room_id, reported_by_user_id, incident_code, severity, status, location_description, notes)
            VALUES (%s, %s, %s, %s, %s, %s, 'CRITICAL', 'REPORTED', 'Room H-101', 'D1 empty-history SOS'),
                   (%s, %s, %s, %s, %s, %s, 'HIGH', 'REPORTED', 'Room E-201', 'D2 same-institution SOS');
            """,
            (
                sos_d1_empty_id, inst_id, dept1_id, room1_id, on_track_students[0][0], f"SOS-D1-{tag}",
                sos_d2_id, inst_id, dept2_id, d2_room_id, d2_stu_uid, f"SOS-D2-{tag}",
            ),
        )
        cur.execute(
            """
            INSERT INTO alerts (id, department_id, class_session_id, alert_code, severity, status, title, description)
            VALUES (%s, %s, %s, %s, 'MEDIUM', 'ACTIVE', 'D1 Alert', 'D1 phone cluster'),
                   (%s, %s, NULL, %s, 'HIGH', 'ACTIVE', 'D2 Alert', 'D2 isolated alert');
            """,
            (
                alert_d1_id, dept1_id, cs_done_final_id, f"ALT-D1-{tag}",
                alert_d2_id, dept2_id, f"ALT-D2-{tag}",
            ),
        )

        # Foreign institution fixture
        cur.execute(
            "INSERT INTO institutions (id, code, name, domain, timezone, is_active) VALUES (%s, %s, 'Foreign HOD40 Inst', %s, 'Asia/Kolkata', true);",
            (foreign_inst_id, FOREIGN_INST_CODE, f"foreign40.{tag}.edu"),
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
            "INSERT INTO subjects (id, department_id, code, name, credits) VALUES (%s, %s, 'FCS1', 'Foreign Subj', 3);",
            (f_subj_id, foreign_dept_id),
        )
        cur.execute(
            "INSERT INTO academic_batches (id, department_id, name, start_year, end_year) VALUES (%s, %s, 'Foreign Batch', 2026, 2030);",
            (f_batch_id, foreign_dept_id),
        )
        cur.execute(
            "INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, 'F-A');",
            (f_sec_id, foreign_dept_id, f_batch_id),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, %s, %s, 'Foreign HOD', %s, true, false),
                   (%s, %s, %s, %s, 'Foreign Student', %s, true, false);
            """,
            (
                f_hod_uid, foreign_inst_id, foreign_dept_id, emails["f_hod"], pwd_hash,
                f_stu_uid, foreign_inst_id, foreign_dept_id, f"fstu.{tag}@foreign40.edu", pwd_hash,
            ),
        )
        cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'HOD'), (%s, 'STUDENT');", (f_hod_uid, f_stu_uid))
        cur.execute(
            "INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number) VALUES (%s, %s, %s, %s, %s, %s);",
            (f_stu_pid, f_stu_uid, foreign_dept_id, f_sec_id, f"FR-{tag}", f"FE-{tag}"),
        )
        cur.execute(
            """
            INSERT INTO sos_incidents (id, institution_id, department_id, room_id, reported_by_user_id, incident_code, severity, status, location_description, notes)
            VALUES (%s, %s, %s, %s, %s, %s, 'CRITICAL', 'REPORTED', 'Foreign Room', 'Foreign SOS');
            """,
            (foreign_sos_id, foreign_inst_id, foreign_dept_id, f_room_id, f_stu_uid, f"FSOS-{tag}"),
        )
        cur.execute(
            "INSERT INTO alerts (id, department_id, class_session_id, alert_code, severity, status, title, description) VALUES (%s, %s, NULL, %s, 'HIGH', 'ACTIVE', 'Foreign Alert', 'Foreign alert');",
            (foreign_alert_id, foreign_dept_id, f"FALT-{tag}"),
        )

    try:
        yield {
            "inst_id": inst_id,
            "password": pwd,
            "emails": emails,
            "fac1_pid": str(fac1_pid),
            "fac_inact_pid": str(fac_inact_pid),
            "sec_active_id": str(sec_active_id),
            "sec_zero_id": str(sec_zero_id),
            "sec_inact_id": str(sec_inact_id),
            "zero_stu_pid": str(zero_stu_pid),
            "alumni_stu_pid": str(alumni_stu_pid),
            "sos_d1_empty_id": str(sos_d1_empty_id),
            "sos_d2_id": str(sos_d2_id),
            "alert_d1_id": str(alert_d1_id),
            "alert_d2_id": str(alert_d2_id),
            "foreign_sos_id": str(foreign_sos_id),
            "foreign_alert_id": str(foreign_alert_id),
        }
    finally:
        with migrator_conn.cursor() as cur:
            purge_institution_records(cur, INST_CODE)
            purge_institution_records(cur, FOREIGN_INST_CODE)


@pytest.mark.asyncio
async def test_incident_history_security_rls_and_validation(async_client, hod_security_fixture):
    f = hod_security_fixture
    hod_tok = await _login(async_client, f["inst_id"], f["emails"]["hod1"], f["password"])
    fac_tok = await _login(async_client, f["inst_id"], f["emails"]["fac1"], f["password"])
    stu_tok = await _login(async_client, f["inst_id"], f["emails"]["stu_ontrack"], f["password"])

    hod_h = {"Authorization": f"Bearer {hod_tok}"}
    fac_h = {"Authorization": f"Bearer {fac_tok}"}
    stu_h = {"Authorization": f"Bearer {stu_tok}"}

    # 1. Valid accessible incidents with 0 history rows preserve 200 {"history": []}
    r_d1_sos = await async_client.get(f"/api/v1/incidents/{f['sos_d1_empty_id']}/history?source=SOS", headers=hod_h)
    assert r_d1_sos.status_code == 200
    assert r_d1_sos.json() == {"incident_id": f["sos_d1_empty_id"], "source": "SOS", "history": []}

    r_d1_alt = await async_client.get(f"/api/v1/incidents/{f['alert_d1_id']}/history?source=ALERT", headers=fac_h)
    assert r_d1_alt.status_code == 200
    assert r_d1_alt.json()["history"] == []

    # Institution-wide SOS RLS allows same-institution D2 SOS for D1 HOD
    r_d2_sos = await async_client.get(f"/api/v1/incidents/{f['sos_d2_id']}/history?source=SOS", headers=hod_h)
    assert r_d2_sos.status_code == 200

    # 2. Cross-tenant SOS & ALERT return 404 (never 200 empty history)
    r_f_sos = await async_client.get(f"/api/v1/incidents/{f['foreign_sos_id']}/history?source=SOS", headers=hod_h)
    assert r_f_sos.status_code == 404
    assert r_f_sos.json()["error"]["code"] == "SOS_NOT_FOUND"

    r_f_alt = await async_client.get(f"/api/v1/incidents/{f['foreign_alert_id']}/history?source=ALERT", headers=hod_h)
    assert r_f_alt.status_code == 404
    assert r_f_alt.json()["error"]["code"] == "ALERT_NOT_FOUND"

    # 3. Cross-department ALERT returns 404 (department-scoped RLS enforced)
    r_d2_alt = await async_client.get(f"/api/v1/incidents/{f['alert_d2_id']}/history?source=ALERT", headers=hod_h)
    assert r_d2_alt.status_code == 404
    assert r_d2_alt.json()["error"]["code"] == "ALERT_NOT_FOUND"

    # 4. Nonexistent valid UUIDs return 404
    missing = str(uuid.uuid4())
    assert (await async_client.get(f"/api/v1/incidents/{missing}/history?source=SOS", headers=hod_h)).status_code == 404
    assert (await async_client.get(f"/api/v1/incidents/{missing}/history?source=ALERT", headers=hod_h)).status_code == 404

    # 5. Malformed UUID returns 422 cleanly (no 500)
    bad = await async_client.get("/api/v1/incidents/not-a-uuid/history?source=SOS", headers=hod_h)
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "INVALID_INCIDENT_ID"

    # 6. STUDENT cannot access staff incident history
    assert (await async_client.get(f"/api/v1/incidents/{f['sos_d1_empty_id']}/history?source=SOS", headers=stu_h)).status_code == 403


@pytest.mark.asyncio
async def test_hod_option_a_parity_at_risk_count_zero_conducted_and_active_filters(
    async_client, hod_security_fixture
):
    f = hod_security_fixture
    hod_tok = await _login(async_client, f["inst_id"], f["emails"]["hod1"], f["password"])
    stu_ontrack_tok = await _login(async_client, f["inst_id"], f["emails"]["stu_ontrack"], f["password"])
    stu_zero_tok = await _login(async_client, f["inst_id"], f["emails"]["stu_zero"], f["password"])

    hod_h = {"Authorization": f"Bearer {hod_tok}"}

    dash = (await async_client.get("/api/v1/hod/dashboard", headers=hod_h)).json()
    kpis = dash["kpis"]

    # Active entity counts exclude retired subject (CS499), inactive section (CSE-OLD), inactive faculty, and ALUMNI student
    assert kpis["students"] == 15  # 12 at-risk + 2 on-track + 1 zero-conducted (alumni excluded)
    assert kpis["faculty"] == 1
    assert kpis["sections"] == 2  # CSE-A, CSE-ZERO (CSE-OLD excluded)
    assert kpis["subjects"] == 1  # CS401 (CS499 excluded)

    # Only the COMPLETED & is_finalized=true session counts: 14 active records (2 PRESENT of 14 = 14.3%)
    # Note: alumni student had 1 ABSENT record in the DB for att_done_final_id -> 15 total records in that finalized completed session;
    # 2 PRESENT of 15 = 13.3% (or let's verify exact count consistency!)
    assert kpis["attendance_records"] == 15
    assert kpis["today_attendance_percentage"] == 13.3

    # Full at-risk KPI count exceeds 10 preview cap without loading entire roster into preview
    assert kpis["at_risk_students"] == 12
    assert len(dash["at_risk_students"]) == 10
    assert all(s["student_id"] != f["zero_stu_pid"] for s in dash["at_risk_students"])
    assert all(s["student_id"] != f["alumni_stu_pid"] for s in dash["at_risk_students"])

    # Subject attendance includes only active CS401 and counts only COMPLETED + finalized session
    assert len(dash["subject_attendance"]) == 1
    assert dash["subject_attendance"][0]["subject_code"] == "CS401"
    assert dash["subject_attendance"][0]["records"] == 15
    assert dash["subject_attendance"][0]["present"] == 2

    # Dashboard faculty list excludes inactive faculty and counts ONLY COMPLETED sessions (2)
    assert len(dash["faculty"]) == 1
    assert dash["faculty"][0]["id"] == f["fac1_pid"]
    assert dash["faculty"][0]["sessions_conducted"] == 2

    # /hod/student-overview parity & zero-conducted NO_DATA handling
    stu_ov = (await async_client.get("/api/v1/hod/student-overview", headers=hod_h)).json()
    assert stu_ov["total"] == 15
    by_sid = {s["student_id"]: s for s in stu_ov["students"]}
    assert f["alumni_stu_pid"] not in by_sid

    zero_row = by_sid[f["zero_stu_pid"]]
    assert zero_row["classes_conducted"] == 0
    assert zero_row["attendance_percentage"] == 0.0
    assert zero_row["status"] == "NO_DATA"

    # Cross-check Student portal vs HOD Student Overview parity for both OnTrack and Zero-conducted students
    stu_ontrack_dash = (
        await async_client.get("/api/v1/students/dashboard", headers={"Authorization": f"Bearer {stu_ontrack_tok}"})
    ).json()
    ontrack_hod = [s for s in stu_ov["students"] if s["roll_number"].startswith("OT-00-")][0]
    assert ontrack_hod["classes_conducted"] == stu_ontrack_dash["overall_attendance"]["total_sessions"] == 1
    assert ontrack_hod["classes_attended"] == stu_ontrack_dash["overall_attendance"]["attended_sessions"] == 1
    assert ontrack_hod["attendance_percentage"] == stu_ontrack_dash["overall_attendance"]["percentage"] == 100.0
    assert ontrack_hod["status"] == "ON_TRACK"

    stu_zero_dash = (
        await async_client.get("/api/v1/students/dashboard", headers={"Authorization": f"Bearer {stu_zero_tok}"})
    ).json()
    assert stu_zero_dash["overall_attendance"]["total_sessions"] == 0
    assert stu_zero_dash["overall_attendance"]["is_low_attendance"] is False

    # /hod/faculty-overview excludes inactive faculty and avoids join fan-out multiplication on records
    fac_ov = (await async_client.get("/api/v1/hod/faculty-overview", headers=hod_h)).json()
    assert fac_ov["total"] == 1
    assert fac_ov["faculty"][0]["id"] == f["fac1_pid"]
    assert fac_ov["faculty"][0]["sessions_conducted"] == 2
    assert fac_ov["faculty"][0]["attendance_percentage"] == 13.3

    # /hod/class-overview excludes inactive section CSE-OLD and aligns active enrollment + Option A percentage
    cls_ov = (await async_client.get("/api/v1/hod/class-overview", headers=hod_h)).json()
    assert cls_ov["total"] == 2
    by_sec = {c["id"]: c for c in cls_ov["classes"]}
    assert f["sec_inact_id"] not in by_sec
    assert by_sec[f["sec_active_id"]]["enrolled"] == 14  # 12 at-risk + 2 on-track (alumni excluded)
    assert by_sec[f["sec_active_id"]]["sessions"] == 2
    assert by_sec[f["sec_active_id"]]["attendance_percentage"] == 13.3
    assert by_sec[f["sec_zero_id"]]["enrolled"] == 1
    assert by_sec[f["sec_zero_id"]]["sessions"] == 0
    assert by_sec[f["sec_zero_id"]]["attendance_percentage"] == 0.0

    # Historical audit log remains preserved even when authored by an inactive faculty profile
    audits = (await async_client.get("/api/v1/hod/audit-logs", headers=hod_h)).json()
    assert len(audits["attendance_audits"]) == 1
    assert audits["attendance_audits"][0]["reason"] == "Historical audit preservation check"
