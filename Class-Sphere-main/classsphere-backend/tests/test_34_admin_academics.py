"""
Test Suite 34: Task 5, Stage 5 — Admin Academic Management.

Covers:
1. RBAC (`401` unauthenticated, `403` STUDENT/FACULTY/HOD, `405` DELETE disallowed).
2. Batch CRUD, year range checks, case-insensitive duplicates + concurrent creation,
   dependency protection on deactivation, and inactive-parent reactivation blocks.
3. Section CRUD, same-department batch checks, case-insensitive duplicates + concurrency,
   active-student & IN_PROGRESS session deactivation guards, and historical preservation.
4. Subject CRUD, uppercase normalization, concurrent duplicate rejection, and IN_PROGRESS guard.
5. Student Academic Profile provisioning & safeguarded lifecycle:
   - Role & active user & same-department section checks.
   - Global enrollment uniqueness (case-normalized, zero cross-tenant PII leak) & section roll uniqueness.
   - Provisioned student signs in and reaches `/api/v1/students/dashboard` & `/profile`.
   - Section transfer blocked during IN_PROGRESS sessions; historical attendance/disputes require
     `confirm_section_transfer=true` and preserve records.
   - Roll number change blocked during IN_PROGRESS sessions; section `activity_events` trigger
     seat-index telemetry impact investigation (`confirm_roll_number_change=true`).
6. Faculty Academic Profile provisioning & safeguards:
   - Allows FACULTY/HOD roles; rejects STUDENT/ADMIN/cross-dept/inactive.
   - Employee code uniqueness & max_weekly_hours bounds (`1..40`).
   - Provisioned faculty signs in and accesses `/api/v1/faculty/dashboard` & `/timetable`.
   - Deactivation blocked when assigned to IN_PROGRESS session; preserves historical slots.
7. Cryptographic audit ledger chain verification + no-op PATCH audit suppression.
8. HOD Timetable integration: inactive section/subject/faculty rejected on DRAFT slot edits,
   while historical PUBLISHED versions and sessions remain intact.
9. Cross-tenant isolation & INST-DEMO immutability.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import date
from types import SimpleNamespace

import pytest

from app.core.database import AsyncSessionLocal, set_tenant_context
from app.core.security import get_password_hash
from app.services import audit_ledger_service
from app.services.auth_service import DEV_INSTITUTION_ID
from tests.conftest import purge_institution_records


async def _login(async_client, institution_id: uuid.UUID, email: str, password: str) -> str:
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
def acad_mgmt_fixture(migrator_conn, demo_institution_id, demo_department_id):
    suffix = uuid.uuid4().hex[:8].upper()
    pwd = "AcadStage5Pass!2026"
    pwd_hash = get_password_hash(pwd)

    dev_code = "INST-DEV"
    dev_inst_id = DEV_INSTITUTION_ID
    dev_domain = f"dev-acad.{suffix.lower()}.classsphere.edu"

    dept_cse = uuid.uuid4()
    dept_ece = uuid.uuid4()
    dept_inactive = uuid.uuid4()

    room_cse = uuid.uuid4()
    batch_seed = uuid.uuid4()
    sec_seed_a = uuid.uuid4()
    sec_seed_b = uuid.uuid4()
    sec_in_prog = uuid.uuid4()
    subj_seed = uuid.uuid4()

    admin_uid = uuid.uuid4()
    hod_uid = uuid.uuid4()
    fac_provisioned_uid = uuid.uuid4()
    fac_provisioned_pid = uuid.uuid4()
    fac_unprov_uid = uuid.uuid4()
    fac_hod_dual_uid = uuid.uuid4()
    fac_inactive_uid = uuid.uuid4()

    stu_provisioned_uid = uuid.uuid4()
    stu_provisioned_pid = uuid.uuid4()
    stu_unprov_1_uid = uuid.uuid4()
    stu_unprov_2_uid = uuid.uuid4()
    stu_inactive_uid = uuid.uuid4()
    stu_ece_uid = uuid.uuid4()
    demo_marked_stu_uid = uuid.uuid4()

    tv_pub_id = uuid.uuid4()
    slot_pub_id = uuid.uuid4()
    slot_inprog_id = uuid.uuid4()
    sess_pub_id = uuid.uuid4()
    att_sess_id = uuid.uuid4()
    att_rec_id = uuid.uuid4()
    dispute_id = uuid.uuid4()
    sess_inprog_id = uuid.uuid4()
    act_event_id = uuid.uuid4()

    # Cross-tenant isolation fixture
    foreign_code = f"INST-ACD-F-{suffix[:6]}"
    foreign_inst_id = uuid.uuid4()
    foreign_domain = f"foreign-acad.{suffix.lower()}.classsphere.edu"
    foreign_dept_id = uuid.uuid4()
    foreign_batch_id = uuid.uuid4()
    foreign_sec_id = uuid.uuid4()
    foreign_admin_uid = uuid.uuid4()
    foreign_stu_uid = uuid.uuid4()
    foreign_stu_pid = uuid.uuid4()
    foreign_enrollment = f"FOREIGN-ENR-{suffix}"

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT id FROM institutions WHERE code = %s;", (dev_code,))
        assert cur.fetchone() is None, "INST-DEV unexpectedly pre-exists before Stage 5 test."

        cur.execute(
            "SELECT COUNT(*) AS batches FROM academic_batches ab JOIN departments d ON d.id = ab.department_id WHERE d.institution_id = %s;",
            (demo_institution_id,),
        )
        demo_batch_count = cur.fetchone()["batches"]
        cur.execute(
            "SELECT COUNT(*) AS secs FROM sections s JOIN departments d ON d.id = s.department_id WHERE d.institution_id = %s;",
            (demo_institution_id,),
        )
        demo_sec_count = cur.fetchone()["secs"]
        cur.execute(
            "SELECT COUNT(*) AS subjs FROM subjects s JOIN departments d ON d.id = s.department_id WHERE d.institution_id = %s;",
            (demo_institution_id,),
        )
        demo_subj_count = cur.fetchone()["subjs"]
        cur.execute(
            "SELECT COUNT(*) AS stus FROM student_profiles sp JOIN departments d ON d.id = sp.department_id WHERE d.institution_id = %s;",
            (demo_institution_id,),
        )
        demo_stu_count = cur.fetchone()["stus"]
        cur.execute(
            "SELECT COUNT(*) AS facs FROM faculty_profiles fp JOIN departments d ON d.id = fp.department_id WHERE d.institution_id = %s;",
            (demo_institution_id,),
        )
        demo_fac_count = cur.fetchone()["facs"]

        # Create isolated INST-DEV
        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, %s, 'Stage 5 Dev University', %s, 'Asia/Kolkata', true);
            """,
            (dev_inst_id, dev_code, dev_domain),
        )
        cur.execute(
            """
            INSERT INTO departments (id, institution_id, code, name, is_active)
            VALUES
                (%s, %s, 'CSE', 'Computer Science', true),
                (%s, %s, 'ECE', 'Electronics Engineering', true),
                (%s, %s, 'ARCH', 'Archived Architecture', false);
            """,
            (dept_cse, dev_inst_id, dept_ece, dev_inst_id, dept_inactive, dev_inst_id),
        )

        # Users & Roles
        users_to_insert = [
            (admin_uid, dev_inst_id, None, f"admin.s5.{suffix.lower()}@dev.edu", "Stage5 Admin", True, False, ["ADMIN"]),
            (hod_uid, dev_inst_id, dept_cse, f"hod.s5.{suffix.lower()}@dev.edu", "CSE HOD", True, False, ["HOD"]),
            (fac_provisioned_uid, dev_inst_id, dept_cse, f"fac1.s5.{suffix.lower()}@dev.edu", "Dr Seed Faculty", True, False, ["FACULTY"]),
            (fac_unprov_uid, dev_inst_id, dept_cse, f"fac2.s5.{suffix.lower()}@dev.edu", "Dr New Faculty", True, False, ["FACULTY"]),
            (fac_hod_dual_uid, dev_inst_id, dept_ece, f"dual.s5.{suffix.lower()}@dev.edu", "Prof Dual HOD", True, False, ["HOD", "FACULTY"]),
            (fac_inactive_uid, dev_inst_id, dept_cse, f"fac.inact.{suffix.lower()}@dev.edu", "Inactive Faculty", False, False, ["FACULTY"]),
            (stu_provisioned_uid, dev_inst_id, dept_cse, f"stu1.s5.{suffix.lower()}@dev.edu", "Seed Student", True, False, ["STUDENT"]),
            (stu_unprov_1_uid, dev_inst_id, dept_cse, f"stu2.s5.{suffix.lower()}@dev.edu", "New Student One", True, False, ["STUDENT"]),
            (stu_unprov_2_uid, dev_inst_id, dept_cse, f"stu3.s5.{suffix.lower()}@dev.edu", "New Student Two", True, False, ["STUDENT"]),
            (stu_inactive_uid, dev_inst_id, dept_cse, f"stu.inact.{suffix.lower()}@dev.edu", "Inactive Student", False, False, ["STUDENT"]),
            (stu_ece_uid, dev_inst_id, dept_ece, f"stu.ece.{suffix.lower()}@dev.edu", "ECE Student", True, False, ["STUDENT"]),
            (demo_marked_stu_uid, dev_inst_id, dept_cse, f"stu.demo.{suffix.lower()}@dev.edu", "Demo Guard Student", True, True, ["STUDENT"]),
        ]
        for uid, iid, did, email, name, active, demo_flag, roles in users_to_insert:
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
                """,
                (uid, iid, did, email, name, pwd_hash, active, demo_flag),
            )
            for r in roles:
                cur.execute(
                    "INSERT INTO user_roles (id, user_id, role) VALUES (%s, %s, %s);",
                    (uuid.uuid4(), uid, r),
                )

        # Seed room, batch, sections, subject, faculty profile, student profile + historical & in-progress ops
        cur.execute(
            """
            INSERT INTO classrooms (id, department_id, room_number, building, floor, desk_capacity, has_camera, is_active)
            VALUES (%s, %s, 'C-301', 'Block C', 3, 60, true, true);
            """,
            (room_cse, dept_cse),
        )
        cur.execute(
            """
            INSERT INTO academic_batches (id, department_id, name, start_year, end_year, is_active)
            VALUES (%s, %s, 'Seed Batch 2025-2029', 2025, 2029, true);
            """,
            (batch_seed, dept_cse),
        )
        cur.execute(
            """
            INSERT INTO sections (id, department_id, batch_id, name, is_active)
            VALUES
                (%s, %s, %s, 'SEC-HIST', true),
                (%s, %s, %s, 'SEC-TARGET', true),
                (%s, %s, %s, 'SEC-LIVE', true);
            """,
            (
                sec_seed_a, dept_cse, batch_seed,
                sec_seed_b, dept_cse, batch_seed,
                sec_in_prog, dept_cse, batch_seed,
            ),
        )
        cur.execute(
            """
            INSERT INTO subjects (id, department_id, code, name, credits, syllabus_version, is_active)
            VALUES (%s, %s, 'CS500', 'Seed Distributed Systems', 4, '2026-V1', true);
            """,
            (subj_seed, dept_cse),
        )
        cur.execute(
            """
            INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours, is_active)
            VALUES (%s, %s, %s, 'FAC-SEED-01', 'Associate Professor', 16, true);
            """,
            (fac_provisioned_pid, fac_provisioned_uid, dept_cse),
        )
        cur.execute(
            """
            INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status)
            VALUES (%s, %s, %s, %s, 'R-020', %s, 'ACTIVE');
            """,
            (stu_provisioned_pid, stu_provisioned_uid, dept_cse, sec_seed_a, f"ENR-SEED-{suffix}"),
        )

        # Published timetable, historical completed session + attendance + dispute + activity_event, AND live IN_PROGRESS session
        cur.execute(
            """
            INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status, published_at, created_by_user_id)
            VALUES (%s, %s, 1, 'Fall 2026', 'PUBLISHED', CURRENT_TIMESTAMP, %s);
            """,
            (tv_pub_id, dept_cse, hod_uid),
        )
        cur.execute(
            """
            INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, 'MONDAY', '[540,600)'),
                (%s, %s, %s, %s, %s, %s, %s, 'TUESDAY', '[600,660)');
            """,
            (
                slot_pub_id, dept_cse, tv_pub_id, fac_provisioned_pid, room_cse, subj_seed, sec_seed_a,
                slot_inprog_id, dept_cse, tv_pub_id, fac_provisioned_pid, room_cse, subj_seed, sec_in_prog,
            ),
        )
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
            VALUES
                (%s, %s, %s, %s, %s, %s, 'COMPLETED', false),
                (%s, %s, %s, %s, %s, %s, 'IN_PROGRESS', false);
            """,
            (
                sess_pub_id, dept_cse, slot_pub_id, fac_provisioned_pid, room_cse, date(2026, 12, 1),
                sess_inprog_id, dept_cse, slot_inprog_id, fac_provisioned_pid, room_cse, date(2026, 12, 8),
            ),
        )
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES (%s, %s, %s, 0, 0, 0, 1, true);
            """,
            (att_sess_id, dept_cse, sess_pub_id),
        )
        cur.execute(
            """
            INSERT INTO attendance_records (id, attendance_session_id, student_id, status, manual_override)
            VALUES (%s, %s, %s, 'ABSENT', false);
            """,
            (att_rec_id, att_sess_id, stu_provisioned_pid),
        )
        cur.execute(
            """
            INSERT INTO attendance_disputes (id, department_id, attendance_record_id, student_id, status, student_reason)
            VALUES (%s, %s, %s, %s, 'SUBMITTED', 'I attended via front bench.');
            """,
            (dispute_id, dept_cse, att_rec_id, stu_provisioned_pid),
        )
        cur.execute(
            """
            INSERT INTO activity_events (id, department_id, class_session_id, event_code, event_timestamp, location_marker, is_demo_fixture)
            VALUES (%s, %s, %s, 'TALKING', CURRENT_TIMESTAMP, 'D-A1', false);
            """,
            (act_event_id, dept_cse, sess_pub_id),
        )

        # Foreign Tenant for Cross-Tenant Isolation & Global Enrollment Conflict Test
        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, %s, 'Foreign Acad University', %s, 'Asia/Kolkata', true);
            """,
            (foreign_inst_id, foreign_code, foreign_domain),
        )
        cur.execute(
            """
            INSERT INTO departments (id, institution_id, code, name, is_active)
            VALUES (%s, %s, 'F-CS', 'Foreign CS', true);
            """,
            (foreign_dept_id, foreign_inst_id),
        )
        cur.execute(
            """
            INSERT INTO academic_batches (id, department_id, name, start_year, end_year, is_active)
            VALUES (%s, %s, 'Foreign Batch', 2026, 2030, true);
            """,
            (foreign_batch_id, foreign_dept_id),
        )
        cur.execute(
            """
            INSERT INTO sections (id, department_id, batch_id, name, is_active)
            VALUES (%s, %s, %s, 'F-A', true);
            """,
            (foreign_sec_id, foreign_dept_id, foreign_batch_id),
        )
        for uid, email, name, r in [
            (foreign_admin_uid, f"f.admin.{suffix.lower()}@foreign.edu", "Foreign Admin", "ADMIN"),
            (foreign_stu_uid, f"f.stu.{suffix.lower()}@foreign.edu", "Foreign Student", "STUDENT"),
        ]:
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active)
                VALUES (%s, %s, %s, %s, %s, %s, true);
                """,
                (uid, foreign_inst_id, None if r == "ADMIN" else foreign_dept_id, email, name, pwd_hash),
            )
            cur.execute(
                "INSERT INTO user_roles (id, user_id, role) VALUES (%s, %s, %s);",
                (uuid.uuid4(), uid, r),
            )
        cur.execute(
            """
            INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status)
            VALUES (%s, %s, %s, %s, 'F-001', %s, 'ACTIVE');
            """,
            (foreign_stu_pid, foreign_stu_uid, foreign_dept_id, foreign_sec_id, foreign_enrollment),
        )

    try:
        yield {
            "password": pwd,
            "dev_inst_id": dev_inst_id,
            "dev_code": dev_code,
            "dept_cse": dept_cse,
            "dept_ece": dept_ece,
            "dept_inactive": dept_inactive,
            "room_cse": room_cse,
            "batch_seed": batch_seed,
            "sec_seed_a": sec_seed_a,
            "sec_seed_b": sec_seed_b,
            "sec_in_prog": sec_in_prog,
            "subj_seed": subj_seed,
            "tv_pub_id": tv_pub_id,
            "admin_uid": admin_uid,
            "admin_email": f"admin.s5.{suffix.lower()}@dev.edu",
            "hod_email": f"hod.s5.{suffix.lower()}@dev.edu",
            "fac_prov_pid": fac_provisioned_pid,
            "fac_prov_email": f"fac1.s5.{suffix.lower()}@dev.edu",
            "fac_unprov_uid": fac_unprov_uid,
            "fac_unprov_email": f"fac2.s5.{suffix.lower()}@dev.edu",
            "fac_hod_dual_uid": fac_hod_dual_uid,
            "fac_inactive_uid": fac_inactive_uid,
            "stu_prov_pid": stu_provisioned_pid,
            "stu_prov_email": f"stu1.s5.{suffix.lower()}@dev.edu",
            "stu_unprov_1_uid": stu_unprov_1_uid,
            "stu_unprov_1_email": f"stu2.s5.{suffix.lower()}@dev.edu",
            "stu_unprov_2_uid": stu_unprov_2_uid,
            "stu_inactive_uid": stu_inactive_uid,
            "stu_ece_uid": stu_ece_uid,
            "demo_marked_stu_uid": demo_marked_stu_uid,
            "sess_inprog_id": sess_inprog_id,
            "att_rec_id": att_rec_id,
            "dispute_id": dispute_id,
            "foreign_inst_id": foreign_inst_id,
            "foreign_code": foreign_code,
            "foreign_dept_id": foreign_dept_id,
            "foreign_batch_id": foreign_batch_id,
            "foreign_sec_id": foreign_sec_id,
            "foreign_admin_email": f"f.admin.{suffix.lower()}@foreign.edu",
            "foreign_enrollment": foreign_enrollment,
            "demo_institution_id": demo_institution_id,
            "demo_department_id": demo_department_id,
            "demo_counts": (demo_batch_count, demo_sec_count, demo_subj_count, demo_stu_count, demo_fac_count),
            "suffix": suffix,
        }
    finally:
        with migrator_conn.cursor() as cur:
            purge_institution_records(cur, dev_code)
            purge_institution_records(cur, foreign_code)
            cur.execute("SELECT id FROM institutions WHERE code = %s;", (dev_code,))
            assert cur.fetchone() is None
            cur.execute("SELECT id FROM institutions WHERE code = %s;", (foreign_code,))
            assert cur.fetchone() is None

            cur.execute(
                "SELECT COUNT(*) AS batches FROM academic_batches ab JOIN departments d ON d.id = ab.department_id WHERE d.institution_id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone()["batches"] == demo_batch_count
            cur.execute(
                "SELECT COUNT(*) AS secs FROM sections s JOIN departments d ON d.id = s.department_id WHERE d.institution_id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone()["secs"] == demo_sec_count
            cur.execute(
                "SELECT COUNT(*) AS subjs FROM subjects s JOIN departments d ON d.id = s.department_id WHERE d.institution_id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone()["subjs"] == demo_subj_count
            cur.execute(
                "SELECT COUNT(*) AS stus FROM student_profiles sp JOIN departments d ON d.id = sp.department_id WHERE d.institution_id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone()["stus"] == demo_stu_count
            cur.execute(
                "SELECT COUNT(*) AS facs FROM faculty_profiles fp JOIN departments d ON d.id = fp.department_id WHERE d.institution_id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone()["facs"] == demo_fac_count


@pytest.mark.asyncio
async def test_stage5_rbac_and_no_hard_delete(async_client, acad_mgmt_fixture):
    f = acad_mgmt_fixture
    pwd = f["password"]
    stu_tok = await _login(async_client, f["dev_inst_id"], f["stu_prov_email"], pwd)
    fac_tok = await _login(async_client, f["dev_inst_id"], f["fac_prov_email"], pwd)
    hod_tok = await _login(async_client, f["dev_inst_id"], f["hod_email"], pwd)
    adm_tok = await _login(async_client, f["dev_inst_id"], f["admin_email"], pwd)

    # Unauthenticated -> 401/403
    for path in (
        "/api/v1/admin/academics/batches",
        "/api/v1/admin/academics/sections",
        "/api/v1/admin/academics/subjects",
        "/api/v1/admin/academics/faculty",
        "/api/v1/admin/academics/students",
        "/api/v1/admin/academics/unprovisioned-users",
    ):
        assert (await async_client.get(path)).status_code in (401, 403)
        for tok in (stu_tok, fac_tok, hod_tok):
            res = await async_client.get(path, headers={"Authorization": f"Bearer {tok}"})
            assert res.status_code == 403, f"Expected 403 for {path}: {res.text}"

    # No hard DELETE endpoints exposed
    for path in (
        f"/api/v1/admin/academics/batches/{f['batch_seed']}",
        f"/api/v1/admin/academics/sections/{f['sec_seed_a']}",
        f"/api/v1/admin/academics/subjects/{f['subj_seed']}",
        f"/api/v1/admin/academics/faculty/{f['fac_prov_pid']}",
        f"/api/v1/admin/academics/students/{f['stu_prov_pid']}",
    ):
        del_res = await async_client.delete(path, headers={"Authorization": f"Bearer {adm_tok}"})
        assert del_res.status_code == 405


@pytest.mark.asyncio
async def test_stage5_batches_sections_subjects_crud_concurrency_and_guards(
    async_client, acad_mgmt_fixture
):
    f = acad_mgmt_fixture
    adm_tok = await _login(async_client, f["dev_inst_id"], f["admin_email"], f["password"])
    headers = {"Authorization": f"Bearer {adm_tok}"}

    # 1. Batch year validation & inactive dept check
    bad_years = await async_client.post(
        "/api/v1/admin/academics/batches",
        headers=headers,
        json={"department_id": str(f["dept_cse"]), "name": "Bad Batch", "start_year": 2030, "end_year": 2026},
    )
    assert bad_years.status_code == 422

    inact_dept_batch = await async_client.post(
        "/api/v1/admin/academics/batches",
        headers=headers,
        json={"department_id": str(f["dept_inactive"]), "name": "Arch Batch", "start_year": 2026, "end_year": 2030},
    )
    assert inact_dept_batch.status_code == 409
    assert inact_dept_batch.json()["error"]["code"] == "DEPARTMENT_INACTIVE"

    # Concurrent duplicate case-insensitive batch creation
    r1, r2 = await asyncio.gather(
        async_client.post(
            "/api/v1/admin/academics/batches",
            headers=headers,
            json={"department_id": str(f["dept_cse"]), "name": "Batch 2026", "start_year": 2026, "end_year": 2030},
        ),
        async_client.post(
            "/api/v1/admin/academics/batches",
            headers=headers,
            json={"department_id": str(f["dept_cse"]), "name": "batch 2026", "start_year": 2026, "end_year": 2030},
        ),
    )
    assert sorted([r1.status_code, r2.status_code]) == [201, 409]
    created_batch = r1.json() if r1.status_code == 201 else r2.json()
    conflict_batch = r2.json() if r1.status_code == 201 else r1.json()
    assert conflict_batch["error"]["code"] == "BATCH_NAME_EXISTS"
    batch_id = created_batch["id"]

    # Seed batch cannot be deactivated while active sections/students exist
    block_deact_batch = await async_client.patch(
        f"/api/v1/admin/academics/batches/{f['batch_seed']}",
        headers=headers,
        json={"is_active": False},
    )
    assert block_deact_batch.status_code == 409
    assert block_deact_batch.json()["error"]["code"] == "BATCH_HAS_ACTIVE_DEPENDENCIES"

    # 2. Section CRUD: cross-department batch rejected -> 404; concurrent duplicate -> 201 + 409
    cross_dept_sec = await async_client.post(
        "/api/v1/admin/academics/sections",
        headers=headers,
        json={"department_id": str(f["dept_ece"]), "batch_id": batch_id, "name": "ECE-1"},
    )
    assert cross_dept_sec.status_code == 404
    assert cross_dept_sec.json()["error"]["code"] == "BATCH_NOT_FOUND"

    s1, s2 = await asyncio.gather(
        async_client.post(
            "/api/v1/admin/academics/sections",
            headers=headers,
            json={"department_id": str(f["dept_cse"]), "batch_id": batch_id, "name": "CSE-Alpha"},
        ),
        async_client.post(
            "/api/v1/admin/academics/sections",
            headers=headers,
            json={"department_id": str(f["dept_cse"]), "batch_id": batch_id, "name": "cse-alpha"},
        ),
    )
    assert sorted([s1.status_code, s2.status_code]) == [201, 409]
    sec_created = s1.json() if s1.status_code == 201 else s2.json()
    sec_conflict = s2.json() if s1.status_code == 201 else s1.json()
    assert sec_conflict["error"]["code"] == "SECTION_NAME_EXISTS"
    new_sec_id = sec_created["id"]

    # Seed section with active student cannot be deactivated
    blk_sec_stu = await async_client.patch(
        f"/api/v1/admin/academics/sections/{f['sec_seed_a']}",
        headers=headers,
        json={"is_active": False},
    )
    assert blk_sec_stu.status_code == 409
    assert blk_sec_stu.json()["error"]["code"] == "SECTION_HAS_ACTIVE_STUDENTS"

    # Section with IN_PROGRESS session (zero students) cannot be deactivated either
    blk_sec_live = await async_client.patch(
        f"/api/v1/admin/academics/sections/{f['sec_in_prog']}",
        headers=headers,
        json={"is_active": False},
    )
    assert blk_sec_live.status_code == 409
    assert blk_sec_live.json()["error"]["code"] == "SECTION_HAS_IN_PROGRESS_SESSION"

    # Unused section CAN be deactivated, then batch CAN be deactivated cleanly, and reactivating section fails while batch is inactive
    deact_new_sec = await async_client.patch(
        f"/api/v1/admin/academics/sections/{new_sec_id}",
        headers=headers,
        json={"is_active": False},
    )
    assert deact_new_sec.status_code == 200
    assert deact_new_sec.json()["is_active"] is False

    deact_batch = await async_client.patch(
        f"/api/v1/admin/academics/batches/{batch_id}",
        headers=headers,
        json={"is_active": False},
    )
    assert deact_batch.status_code == 200
    assert deact_batch.json()["is_active"] is False

    react_sec_fail = await async_client.patch(
        f"/api/v1/admin/academics/sections/{new_sec_id}",
        headers=headers,
        json={"is_active": True},
    )
    assert react_sec_fail.status_code == 409
    assert react_sec_fail.json()["error"]["code"] == "BATCH_INACTIVE"

    # Reactivate batch -> then reactivate section
    assert (
        await async_client.patch(
            f"/api/v1/admin/academics/batches/{batch_id}",
            headers=headers,
            json={"is_active": True},
        )
    ).status_code == 200
    assert (
        await async_client.patch(
            f"/api/v1/admin/academics/sections/{new_sec_id}",
            headers=headers,
            json={"is_active": True},
        )
    ).status_code == 200

    # 3. Subjects CRUD, uppercase normalization, concurrent conflict, IN_PROGRESS protection
    sub1, sub2 = await asyncio.gather(
        async_client.post(
            "/api/v1/admin/academics/subjects",
            headers=headers,
            json={"department_id": str(f["dept_cse"]), "code": "cs-610", "name": "Compiler Design", "credits": 4},
        ),
        async_client.post(
            "/api/v1/admin/academics/subjects",
            headers=headers,
            json={"department_id": str(f["dept_cse"]), "code": "CS-610", "name": "Duplicate Compiler", "credits": 4},
        ),
    )
    assert sorted([sub1.status_code, sub2.status_code]) == [201, 409]
    created_subj = sub1.json() if sub1.status_code == 201 else sub2.json()
    assert created_subj["code"] == "CS-610"
    new_subj_id = created_subj["id"]

    # Seed subject has an IN_PROGRESS session -> block deactivation
    blk_subj = await async_client.patch(
        f"/api/v1/admin/academics/subjects/{f['subj_seed']}",
        headers=headers,
        json={"is_active": False},
    )
    assert blk_subj.status_code == 409
    assert blk_subj.json()["error"]["code"] == "SUBJECT_HAS_IN_PROGRESS_SESSION"

    # New subject can be deactivated & reactivated cleanly, no-op suppressed
    deact_subj = await async_client.patch(
        f"/api/v1/admin/academics/subjects/{new_subj_id}",
        headers=headers,
        json={"is_active": False},
    )
    assert deact_subj.status_code == 200
    assert deact_subj.json()["audit_recorded"] is True

    noop_subj = await async_client.patch(
        f"/api/v1/admin/academics/subjects/{new_subj_id}",
        headers=headers,
        json={"is_active": False},
    )
    assert noop_subj.status_code == 200
    assert noop_subj.json()["audit_recorded"] is False
    assert noop_subj.json()["audit_block_index"] is None

    # Verify audit ledger chain on CSE department
    async with AsyncSessionLocal() as db:
        async with db.begin():
            await set_tenant_context(
                db,
                tenant_id=f["dev_inst_id"],
                department_id=f["dept_cse"],
                user_id=f["admin_uid"],
                user_role="ADMIN",
            )
            blocks = (
                await db.execute(
                    text_sql := __import__("sqlalchemy").text(
                        """
                        SELECT block_index, previous_hash, payload_hash, ledger_hash, report_metadata
                        FROM administrative_audit_ledger
                        WHERE department_id = :did
                        ORDER BY block_index ASC
                        """
                    ),
                    {"did": str(f["dept_cse"])},
                )
            ).mappings().all()
            assert len(blocks) >= 8
            assert audit_ledger_service.verify_ledger_chain(blocks) is True


@pytest.mark.asyncio
async def test_stage5_student_faculty_provisioning_and_safeguards(
    async_client, acad_mgmt_fixture
):
    f = acad_mgmt_fixture
    adm_tok = await _login(async_client, f["dev_inst_id"], f["admin_email"], f["password"])
    headers = {"Authorization": f"Bearer {adm_tok}"}

    # 1. Unprovisioned users discovery excludes already-provisioned & demo-marked users
    unprov = await async_client.get(
        f"/api/v1/admin/academics/unprovisioned-users?department_id={f['dept_cse']}",
        headers=headers,
    )
    assert unprov.status_code == 200
    unprov_ids = {u["user_id"] for u in unprov.json()["users"]}
    assert str(f["fac_unprov_uid"]) in unprov_ids
    assert str(f["stu_unprov_1_uid"]) in unprov_ids
    assert str(f["demo_marked_stu_uid"]) not in unprov_ids

    # 2. Faculty provisioning validations
    # Reject STUDENT user
    bad_role_fac = await async_client.post(
        "/api/v1/admin/academics/faculty",
        headers=headers,
        json={
            "department_id": str(f["dept_cse"]),
            "user_id": str(f["stu_unprov_1_uid"]),
            "employee_code": "FAC-BAD-1",
            "designation": "Lecturer",
            "max_weekly_hours": 16,
        },
    )
    assert bad_role_fac.status_code == 409
    assert bad_role_fac.json()["error"]["code"] == "INCOMPATIBLE_USER_ROLE"

    # Reject inactive user
    inact_fac = await async_client.post(
        "/api/v1/admin/academics/faculty",
        headers=headers,
        json={
            "department_id": str(f["dept_cse"]),
            "user_id": str(f["fac_inactive_uid"]),
            "employee_code": "FAC-BAD-2",
            "designation": "Lecturer",
            "max_weekly_hours": 16,
        },
    )
    assert inact_fac.status_code == 409
    assert inact_fac.json()["error"]["code"] == "USER_INACTIVE"

    # Reject duplicate employee code case-insensitively
    dup_emp_fac = await async_client.post(
        "/api/v1/admin/academics/faculty",
        headers=headers,
        json={
            "department_id": str(f["dept_cse"]),
            "user_id": str(f["fac_unprov_uid"]),
            "employee_code": "fac-seed-01",
            "designation": "Assistant Professor",
            "max_weekly_hours": 18,
        },
    )
    assert dup_emp_fac.status_code == 409
    assert dup_emp_fac.json()["error"]["code"] == "EMPLOYEE_CODE_EXISTS"

    # Reject out-of-range weekly hours (1..40)
    bad_hours = await async_client.post(
        "/api/v1/admin/academics/faculty",
        headers=headers,
        json={
            "department_id": str(f["dept_cse"]),
            "user_id": str(f["fac_unprov_uid"]),
            "employee_code": "FAC-NEW-02",
            "designation": "Assistant Professor",
            "max_weekly_hours": 45,
        },
    )
    assert bad_hours.status_code == 422

    # Valid provisioning succeeds for both FACULTY and dual HOD+FACULTY user
    prov_fac = await async_client.post(
        "/api/v1/admin/academics/faculty",
        headers=headers,
        json={
            "department_id": str(f["dept_cse"]),
            "user_id": str(f["fac_unprov_uid"]),
            "employee_code": "fac-new-02",
            "designation": "Assistant Professor",
            "max_weekly_hours": 20,
        },
    )
    assert prov_fac.status_code == 201, prov_fac.text
    prov_fac_body = prov_fac.json()
    assert prov_fac_body["employee_code"] == "FAC-NEW-02"
    assert prov_fac_body["audit_recorded"] is True
    new_fac_pid = prov_fac_body["id"]

    prov_dual = await async_client.post(
        "/api/v1/admin/academics/faculty",
        headers=headers,
        json={
            "department_id": str(f["dept_ece"]),
            "user_id": str(f["fac_hod_dual_uid"]),
            "employee_code": "ECE-HOD-01",
            "designation": "Professor & HOD",
            "max_weekly_hours": 12,
        },
    )
    assert prov_dual.status_code == 201

    # Provisioned faculty can now sign in and load faculty dashboard & timetable
    fac_tok = await _login(async_client, f["dev_inst_id"], f["fac_unprov_email"], f["password"])
    assert (await async_client.get("/api/v1/faculty/dashboard", headers={"Authorization": f"Bearer {fac_tok}"})).status_code == 200
    assert (await async_client.get("/api/v1/faculty/timetable", headers={"Authorization": f"Bearer {fac_tok}"})).status_code == 200

    # Faculty assigned to IN_PROGRESS session cannot be deactivated
    blk_fac_live = await async_client.patch(
        f"/api/v1/admin/academics/faculty/{f['fac_prov_pid']}",
        headers=headers,
        json={"is_active": False},
    )
    assert blk_fac_live.status_code == 409
    assert blk_fac_live.json()["error"]["code"] == "FACULTY_HAS_IN_PROGRESS_SESSION"

    # Unassigned new faculty CAN be deactivated cleanly
    deact_new_fac = await async_client.patch(
        f"/api/v1/admin/academics/faculty/{new_fac_pid}",
        headers=headers,
        json={"is_active": False},
    )
    assert deact_new_fac.status_code == 200
    assert deact_new_fac.json()["is_active"] is False

    # 3. Student provisioning validations
    # Reject cross-department student enrollment
    bad_dept_stu = await async_client.post(
        "/api/v1/admin/academics/students",
        headers=headers,
        json={
            "department_id": str(f["dept_cse"]),
            "user_id": str(f["stu_ece_uid"]),
            "section_id": str(f["sec_seed_b"]),
            "roll_number": "R-001",
            "enrollment_number": f"ENR-ECE-{f['suffix']}",
        },
    )
    assert bad_dept_stu.status_code == 409
    assert bad_dept_stu.json()["error"]["code"] == "USER_DEPARTMENT_MISMATCH"

    # Reject cross-tenant global enrollment collision without leaking foreign identity details
    global_dup_stu = await async_client.post(
        "/api/v1/admin/academics/students",
        headers=headers,
        json={
            "department_id": str(f["dept_cse"]),
            "user_id": str(f["stu_unprov_1_uid"]),
            "section_id": str(f["sec_seed_b"]),
            "roll_number": "R-001",
            "enrollment_number": f["foreign_enrollment"].lower(),
        },
    )
    assert global_dup_stu.status_code == 409
    assert global_dup_stu.json()["error"]["code"] == "ENROLLMENT_NUMBER_EXISTS"
    assert "foreign" not in global_dup_stu.json()["error"]["message"].lower()

    # Reject duplicate roll number in same section
    dup_roll_stu = await async_client.post(
        "/api/v1/admin/academics/students",
        headers=headers,
        json={
            "department_id": str(f["dept_cse"]),
            "user_id": str(f["stu_unprov_1_uid"]),
            "section_id": str(f["sec_seed_a"]),
            "roll_number": "r-020",
            "enrollment_number": f"ENR-UNIQ1-{f['suffix']}",
        },
    )
    assert dup_roll_stu.status_code == 409
    assert dup_roll_stu.json()["error"]["code"] == "ROLL_NUMBER_EXISTS"

    # Valid student provisioning succeeds cleanly
    prov_stu = await async_client.post(
        "/api/v1/admin/academics/students",
        headers=headers,
        json={
            "department_id": str(f["dept_cse"]),
            "user_id": str(f["stu_unprov_1_uid"]),
            "section_id": str(f["sec_seed_a"]),
            "roll_number": "r-010",
            "enrollment_number": f"enr-new1-{f['suffix'].lower()}",
        },
    )
    assert prov_stu.status_code == 201, prov_stu.text
    prov_stu_body = prov_stu.json()
    assert prov_stu_body["roll_number"] == "R-010"
    assert prov_stu_body["enrollment_number"] == f"ENR-NEW1-{f['suffix']}"
    new_stu_pid = prov_stu_body["id"]

    # Newly provisioned student can now sign in and open Student Dashboard & Profile
    stu_tok = await _login(async_client, f["dev_inst_id"], f["stu_unprov_1_email"], f["password"])
    sdash = await async_client.get("/api/v1/students/dashboard", headers={"Authorization": f"Bearer {stu_tok}"})
    assert sdash.status_code == 200, sdash.text
    sprof = await async_client.get("/api/v1/students/profile", headers={"Authorization": f"Bearer {stu_tok}"})
    assert sprof.status_code == 200
    assert sprof.json()["section_name"] == "SEC-HIST"

    # 4. Student Safeguards: Transfer & Roll-Number Telemetry Check & Academic Status
    # A) Block transfer into SEC-LIVE because SEC-LIVE has an IN_PROGRESS session
    xfer_live_blk = await async_client.patch(
        f"/api/v1/admin/academics/students/{new_stu_pid}",
        headers=headers,
        json={"section_id": str(f["sec_in_prog"]), "confirm_section_transfer": True},
    )
    assert xfer_live_blk.status_code == 409
    assert xfer_live_blk.json()["error"]["code"] == "SECTION_TRANSFER_BLOCKED_IN_PROGRESS"

    # B) Roll-number change in SEC-HIST (which has activity_events) investigates seat index (0 -> 1)
    roll_warn = await async_client.patch(
        f"/api/v1/admin/academics/students/{new_stu_pid}",
        headers=headers,
        json={"roll_number": "R-030"},
    )
    assert roll_warn.status_code == 409
    assert roll_warn.json()["error"]["code"] == "ROLL_NUMBER_TELEMETRY_CONFIRMATION_REQUIRED"
    assert roll_warn.json()["error"]["details"][0]["old_seat_index"] == 0
    assert roll_warn.json()["error"]["details"][0]["new_seat_index"] == 1
    assert roll_warn.json()["error"]["details"][0]["activity_events_count"] >= 1

    roll_confirm = await async_client.patch(
        f"/api/v1/admin/academics/students/{new_stu_pid}",
        headers=headers,
        json={"roll_number": "R-030", "confirm_roll_number_change": True},
    )
    assert roll_confirm.status_code == 200
    assert roll_confirm.json()["roll_number"] == "R-030"
    assert len(roll_confirm.json()["impact_warnings"]) == 1

    # C) Seed Student has historical attendance record & dispute + section telemetry -> transfer requires confirmation
    xfer_hist_warn = await async_client.patch(
        f"/api/v1/admin/academics/students/{f['stu_prov_pid']}",
        headers=headers,
        json={"section_id": str(f["sec_seed_b"])},
    )
    assert xfer_hist_warn.status_code == 409
    assert xfer_hist_warn.json()["error"]["code"] == "SECTION_TRANSFER_CONFIRMATION_REQUIRED"
    assert xfer_hist_warn.json()["error"]["details"][0]["attendance_records_count"] == 1
    assert xfer_hist_warn.json()["error"]["details"][0]["disputes_count"] == 1

    xfer_hist_ok = await async_client.patch(
        f"/api/v1/admin/academics/students/{f['stu_prov_pid']}",
        headers=headers,
        json={"section_id": str(f["sec_seed_b"]), "confirm_section_transfer": True},
    )
    assert xfer_hist_ok.status_code == 200
    assert xfer_hist_ok.json()["section_id"] == str(f["sec_seed_b"])
    assert xfer_hist_ok.json()["attendance_records_count"] == 1
    assert xfer_hist_ok.json()["disputes_count"] == 1

    # Academic status transitions preserve historical counts
    alumni_res = await async_client.patch(
        f"/api/v1/admin/academics/students/{f['stu_prov_pid']}",
        headers=headers,
        json={"academic_status": "ALUMNI"},
    )
    assert alumni_res.status_code == 200
    assert alumni_res.json()["academic_status"] == "ALUMNI"
    assert alumni_res.json()["attendance_records_count"] == 1


@pytest.mark.asyncio
async def test_stage5_timetable_integration_isolation_and_demo_guard(
    async_client, acad_mgmt_fixture
):
    f = acad_mgmt_fixture
    adm_tok = await _login(async_client, f["dev_inst_id"], f["admin_email"], f["password"])
    hod_tok = await _login(async_client, f["dev_inst_id"], f["hod_email"], f["password"])
    foreign_adm_tok = await _login(async_client, f["foreign_inst_id"], f["foreign_admin_email"], f["password"])

    adm_headers = {"Authorization": f"Bearer {adm_tok}"}
    hod_headers = {"Authorization": f"Bearer {hod_tok}"}
    foreign_headers = {"Authorization": f"Bearer {foreign_adm_tok}"}

    # 1. Create fresh active + inactive section & subject & faculty in CSE
    batch_res = await async_client.post(
        "/api/v1/admin/academics/batches",
        headers=adm_headers,
        json={"department_id": str(f["dept_cse"]), "name": "Timetable Integration Batch", "start_year": 2026, "end_year": 2030},
    )
    assert batch_res.status_code == 201
    b_id = batch_res.json()["id"]

    sec_inact_res = await async_client.post(
        "/api/v1/admin/academics/sections",
        headers=adm_headers,
        json={"department_id": str(f["dept_cse"]), "batch_id": b_id, "name": "SEC-OFF", "is_active": False},
    )
    assert sec_inact_res.status_code == 201
    sec_inact_id = sec_inact_res.json()["id"]

    subj_inact_res = await async_client.post(
        "/api/v1/admin/academics/subjects",
        headers=adm_headers,
        json={"department_id": str(f["dept_cse"]), "code": "CS999", "name": "Retired Elective", "credits": 3, "is_active": False},
    )
    assert subj_inact_res.status_code == 201
    subj_inact_id = subj_inact_res.json()["id"]

    # 2. HOD workspace catalog includes active flags and published version slots remain intact
    ws = await async_client.get("/api/v1/hod/timetable/workspace", headers=hod_headers)
    assert ws.status_code == 200
    ws_body = ws.json()
    assert any(s["id"] == sec_inact_id and s["is_active"] is False for s in ws_body["catalog"]["sections"])
    assert any(sb["id"] == subj_inact_id and sb["is_active"] is False for sb in ws_body["catalog"]["subjects"])

    # Create a DRAFT version and verify HOD slot validation rejects inactive section & inactive subject
    draft_res = await async_client.post(
        "/api/v1/hod/timetable/versions",
        headers=hod_headers,
        json={"academic_term": "Spring 2027"},
    )
    assert draft_res.status_code == 201
    draft_id = draft_res.json()["id"]

    bad_sec_slot = await async_client.post(
        f"/api/v1/hod/timetable/versions/{draft_id}/slots",
        headers=hod_headers,
        json={
            "faculty_id": str(f["fac_prov_pid"]),
            "room_id": str(f["room_cse"]),
            "subject_id": str(f["subj_seed"]),
            "section_id": sec_inact_id,
            "day_of_week": "WEDNESDAY",
            "start_minute": 540,
            "end_minute": 600,
        },
    )
    assert bad_sec_slot.status_code == 400
    assert bad_sec_slot.json()["error"]["code"] == "INACTIVE_SECTION_REFERENCE"

    bad_subj_slot = await async_client.post(
        f"/api/v1/hod/timetable/versions/{draft_id}/slots",
        headers=hod_headers,
        json={
            "faculty_id": str(f["fac_prov_pid"]),
            "room_id": str(f["room_cse"]),
            "subject_id": subj_inact_id,
            "section_id": str(f["sec_seed_b"]),
            "day_of_week": "WEDNESDAY",
            "start_minute": 540,
            "end_minute": 600,
        },
    )
    assert bad_subj_slot.status_code == 400
    assert bad_subj_slot.json()["error"]["code"] == "INACTIVE_SUBJECT_REFERENCE"

    # Existing published HOD timetable & dispute workflows continue unaffected
    assert (await async_client.get("/api/v1/hod/timetable", headers=hod_headers)).status_code == 200
    assert (await async_client.get("/api/v1/hod/attendance/disputes", headers=hod_headers)).status_code == 200

    # 3. Cross-tenant isolation: foreign admin gets 404 on INST-DEV resources
    assert (
        await async_client.patch(
            f"/api/v1/admin/academics/batches/{b_id}",
            headers=foreign_headers,
            json={"name": "Hijack"},
        )
    ).status_code == 404
    assert (
        await async_client.patch(
            f"/api/v1/admin/academics/students/{f['stu_prov_pid']}",
            headers=foreign_headers,
            json={"academic_status": "SUSPENDED"},
        )
    ).status_code == 404

    # 4. Demo-fixture user protection (`is_demo_fixture = True`)
    demo_stu_attempt = await async_client.post(
        "/api/v1/admin/academics/students",
        headers=adm_headers,
        json={
            "department_id": str(f["dept_cse"]),
            "user_id": str(f["demo_marked_stu_uid"]),
            "section_id": str(f["sec_seed_b"]),
            "roll_number": "DEMO-1",
            "enrollment_number": f"DEMO-ENR-{f['suffix']}",
        },
    )
    assert demo_stu_attempt.status_code == 403
    assert demo_stu_attempt.json()["error"]["code"] == "DEMO_FIXTURE_IMMUTABLE"
