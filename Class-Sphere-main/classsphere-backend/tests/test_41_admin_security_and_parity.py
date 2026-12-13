"""
Test Suite 41: Admin Module Step 3 — Governance Parity, Operational Contracts, Lifecycle & Security.

Covers:
1. Admin Dashboard governance note parity (no stale Stage 7 wording) + preserved operational
   attendance contracts (IN_PROGRESS + COMPLETED, UNVERIFIED included in denominator) and
   department_id RLS isolation.
2. Department lifecycle (list, detail, create with genesis audit, case-insensitive duplicate 409,
   patch with audit chain integrity).
3. User & Role management Mode B auditing (`institution_audit_recorded=True`, `audit_recorded=False`,
   `audit_scope="INSTITUTION"`), preserved `NOT_PROVISIONED_STAGE5` enum, cross-tenant `409 USER_EMAIL_EXISTS`,
   self-deactivation/self-demotion/last-active-ADMIN guards, and password reset verification.
4. Academic batch/section/subject creation + student/faculty profile provisioning transitioning user
   detail `profile_provisioning_status` from `NOT_PROVISIONED_STAGE5` to `PROVISIONED`.
5. Governance & Audit feed (`scope=ALL`), ledger inventory & PostgreSQL append-only privilege posture,
   cryptographic full-chain verification (`overall_integrity_ok=True`), and attendance overrides.
6. Multi-role RBAC (`HOD`/`FACULTY`/`STUDENT` -> `403`) and cross-tenant isolation (`404`).
7. Strict isolation: uses dedicated `INST-ADM41` and `INST-ADM41-FOREIGN` cleaned via
   `purge_institution_records`; never touches `INST-DEMO` or `INST-DEV`.
"""
import uuid

import pytest

from app.core.security import get_password_hash
from tests.conftest import purge_institution_records


INST_CODE = "INST-ADM41"
FOREIGN_INST_CODE = "INST-ADM41-FOREIGN"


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
def admin_security_fixture(migrator_conn):
    tag = uuid.uuid4().hex[:6]
    pwd = "TestPass123!"
    pwd_hash = get_password_hash(pwd)

    inst_id = uuid.uuid4()
    dept1_id = uuid.uuid4()
    dept2_id = uuid.uuid4()
    foreign_inst_id = uuid.uuid4()
    foreign_dept_id = uuid.uuid4()

    admin_uid = uuid.uuid4()
    hod_uid = uuid.uuid4()
    fac_uid, fac_pid = uuid.uuid4(), uuid.uuid4()
    stu_uid, stu_pid = uuid.uuid4(), uuid.uuid4()

    f_admin_uid = uuid.uuid4()
    f_hod_uid = uuid.uuid4()

    room1_id = uuid.uuid4()
    subj1_id = uuid.uuid4()
    batch1_id = uuid.uuid4()
    sec1_id = uuid.uuid4()
    tv1_id = uuid.uuid4()
    slot1_id = uuid.uuid4()

    cs_done_id = uuid.uuid4()
    cs_inprog_id = uuid.uuid4()
    att_done_id = uuid.uuid4()
    att_inprog_id = uuid.uuid4()

    emails = {
        "admin": f"admin.{tag}@adm41.edu",
        "hod": f"hod.{tag}@adm41.edu",
        "fac": f"fac.{tag}@adm41.edu",
        "stu": f"stu.{tag}@adm41.edu",
        "f_admin": f"fadmin.{tag}@foreign41.edu",
        "f_hod": f"fhod.{tag}@foreign41.edu",
    }

    with migrator_conn.cursor() as cur:
        purge_institution_records(cur, INST_CODE)
        purge_institution_records(cur, FOREIGN_INST_CODE)

        cur.execute(
            "INSERT INTO institutions (id, code, name, domain, timezone, is_active) VALUES (%s, %s, 'Admin Step3 Test Inst', %s, 'Asia/Kolkata', true);",
            (inst_id, INST_CODE, f"adm41.{tag}.edu"),
        )
        cur.execute(
            "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'CSE', 'Computer Science', true), (%s, %s, 'ECE', 'Electronics Engineering', true);",
            (dept1_id, inst_id, dept2_id, inst_id),
        )
        cur.execute(
            "INSERT INTO classrooms (id, department_id, room_number, building, desk_capacity) VALUES (%s, %s, 'A-101', 'Main', 60);",
            (room1_id, dept1_id),
        )
        cur.execute(
            "INSERT INTO subjects (id, department_id, code, name, credits, syllabus_version, is_active) VALUES (%s, %s, 'CS101', 'Foundations of Computing', 4, '2026-V1', true);",
            (subj1_id, dept1_id),
        )
        cur.execute(
            "INSERT INTO academic_batches (id, department_id, name, start_year, end_year, is_active) VALUES (%s, %s, 'Batch 2026-2030', 2026, 2030, true);",
            (batch1_id, dept1_id),
        )
        cur.execute(
            "INSERT INTO sections (id, department_id, batch_id, name, is_active) VALUES (%s, %s, %s, 'CSE-A', true);",
            (sec1_id, dept1_id, batch1_id),
        )

        # Users & Roles
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, NULL, %s, 'Institution Admin', %s, true, false),
                   (%s, %s, %s, %s, 'CSE HOD', %s, true, false),
                   (%s, %s, %s, %s, 'CSE Faculty', %s, true, false),
                   (%s, %s, %s, %s, 'CSE Student', %s, true, false);
            """,
            (
                admin_uid, inst_id, emails["admin"], pwd_hash,
                hod_uid, inst_id, dept1_id, emails["hod"], pwd_hash,
                fac_uid, inst_id, dept1_id, emails["fac"], pwd_hash,
                stu_uid, inst_id, dept1_id, emails["stu"], pwd_hash,
            ),
        )
        for uid, role in (
            (admin_uid, "ADMIN"),
            (hod_uid, "HOD"),
            (fac_uid, "FACULTY"),
            (stu_uid, "STUDENT"),
        ):
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, %s);", (uid, role))

        cur.execute(
            "INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours, is_active) VALUES (%s, %s, %s, %s, 'Associate Professor', 16, true);",
            (fac_pid, fac_uid, dept1_id, f"FAC-{tag}"),
        )
        cur.execute(
            "INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status) VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE');",
            (stu_pid, stu_uid, dept1_id, sec1_id, f"26CS-{tag}", f"ENR-{tag}"),
        )

        # Timetable & 2 class sessions (1 COMPLETED finalized + 1 IN_PROGRESS unfinalized)
        cur.execute(
            "INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status, published_at) VALUES (%s, %s, 1, 'Autumn 2026', 'PUBLISHED', NOW());",
            (tv1_id, dept1_id),
        )
        cur.execute(
            "INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes) VALUES (%s, %s, %s, %s, %s, %s, %s, 'MONDAY', '[540,600)'::int4range);",
            (slot1_id, dept1_id, tv1_id, fac_pid, room1_id, subj1_id, sec1_id),
        )
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'COMPLETED', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false);
            """,
            (
                cs_done_id, dept1_id, slot1_id, fac_pid, room1_id,
                cs_inprog_id, dept1_id, slot1_id, fac_pid, room1_id,
            ),
        )
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES (%s, %s, %s, 1, 0, 0, 1, true),
                   (%s, %s, %s, 0, 0, 1, 1, false);
            """,
            (att_done_id, dept1_id, cs_done_id, att_inprog_id, dept1_id, cs_inprog_id),
        )
        cur.execute(
            """
            INSERT INTO attendance_records (id, attendance_session_id, student_id, status, manual_override)
            VALUES (%s, %s, %s, 'PRESENT', false),
                   (%s, %s, %s, 'UNVERIFIED', false);
            """,
            (uuid.uuid4(), att_done_id, stu_pid, uuid.uuid4(), att_inprog_id, stu_pid),
        )

        # Foreign tenant
        cur.execute(
            "INSERT INTO institutions (id, code, name, domain, timezone, is_active) VALUES (%s, %s, 'Foreign Admin Test Inst', %s, 'Asia/Kolkata', true);",
            (foreign_inst_id, FOREIGN_INST_CODE, f"foreign41.{tag}.edu"),
        )
        cur.execute(
            "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'IT', 'Information Technology', true);",
            (foreign_dept_id, foreign_inst_id),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, NULL, %s, 'Foreign Admin', %s, true, false),
                   (%s, %s, %s, %s, 'Foreign HOD', %s, true, false);
            """,
            (f_admin_uid, foreign_inst_id, emails["f_admin"], pwd_hash, f_hod_uid, foreign_inst_id, foreign_dept_id, emails["f_hod"], pwd_hash),
        )
        cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'ADMIN'), (%s, 'HOD');", (f_admin_uid, f_hod_uid))
    migrator_conn.commit()

    try:
        yield {
            "tag": tag,
            "pwd": pwd,
            "inst_id": inst_id,
            "dept1_id": dept1_id,
            "dept2_id": dept2_id,
            "foreign_inst_id": foreign_inst_id,
            "foreign_dept_id": foreign_dept_id,
            "admin_uid": admin_uid,
            "hod_uid": hod_uid,
            "fac_uid": fac_uid,
            "stu_uid": stu_uid,
            "batch1_id": batch1_id,
            "emails": emails,
        }
    finally:
        with migrator_conn.cursor() as cur:
            purge_institution_records(cur, INST_CODE)
            purge_institution_records(cur, FOREIGN_INST_CODE)
        migrator_conn.commit()


@pytest.mark.asyncio
async def test_admin_dashboard_governance_note_and_operational_metrics(
    async_client, admin_security_fixture
):
    fx = admin_security_fixture
    admin_token = await _login(async_client, fx["inst_id"], fx["emails"]["admin"], fx["pwd"])
    headers = {"Authorization": f"Bearer {admin_token}"}

    dash_res = await async_client.get("/api/v1/admin/dashboard", headers=headers)
    assert dash_res.status_code == 200, dash_res.text
    dash = dash_res.json()

    note = dash["audit_governance_note"]
    assert "Governance & Audit (/admin/audit)" in note
    assert "deferred to Stage 7" not in note
    assert "Stage 7" not in note

    kpis = dash["kpis"]
    assert kpis["conducted_sessions"] == 2
    assert kpis["live_sessions_now"] == 1
    assert kpis["finalized_sessions"] == 1
    assert kpis["present_records"] == 1
    assert kpis["unverified_records"] == 1
    assert kpis["total_attendance_records"] == 2
    assert kpis["attendance_capture_rate"] == 100.0
    assert kpis["student_attendance_percentage"] == 50.0

    # Department filter + foreign department RLS guard
    dept_dash = await async_client.get(
        f"/api/v1/admin/dashboard?department_id={fx['dept1_id']}",
        headers=headers,
    )
    assert dept_dash.status_code == 200, dept_dash.text
    assert dept_dash.json()["scope_mode"] == "DEPARTMENT"

    foreign_dept_dash = await async_client.get(
        f"/api/v1/admin/dashboard?department_id={fx['foreign_dept_id']}",
        headers=headers,
    )
    assert foreign_dept_dash.status_code == 404


@pytest.mark.asyncio
async def test_admin_departments_lifecycle_and_conflict(
    async_client, admin_security_fixture
):
    fx = admin_security_fixture
    admin_token = await _login(async_client, fx["inst_id"], fx["emails"]["admin"], fx["pwd"])
    headers = {"Authorization": f"Bearer {admin_token}"}

    list_res = await async_client.get("/api/v1/admin/departments", headers=headers)
    assert list_res.status_code == 200
    assert list_res.json()["total_count"] >= 2

    create_res = await async_client.post(
        "/api/v1/admin/departments",
        headers=headers,
        json={"code": "ME", "name": "Mechanical Engineering", "is_active": True},
    )
    assert create_res.status_code == 201, create_res.text
    created = create_res.json()
    assert created["code"] == "ME"
    assert created["audit_block_index"] == 1

    dup_res = await async_client.post(
        "/api/v1/admin/departments",
        headers=headers,
        json={"code": "me", "name": "Duplicate Mech", "is_active": True},
    )
    assert dup_res.status_code == 409

    patch_res = await async_client.patch(
        f"/api/v1/admin/departments/{created['id']}",
        headers=headers,
        json={"name": "Mechanical & Robotics Engineering"},
    )
    assert patch_res.status_code == 200, patch_res.text
    assert patch_res.json()["audit_block_index"] == 2

    detail_res = await async_client.get(
        f"/api/v1/admin/departments/{created['id']}",
        headers=headers,
    )
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["audit_chain_valid"] is True
    assert detail["audit_modern_status"] == "VERIFIED"
    assert detail["audit_blocks_count"] == 2


@pytest.mark.asyncio
async def test_admin_users_mode_b_audit_and_guards(
    async_client, admin_security_fixture
):
    fx = admin_security_fixture
    admin_token = await _login(async_client, fx["inst_id"], fx["emails"]["admin"], fx["pwd"])
    headers = {"Authorization": f"Bearer {admin_token}"}

    new_stu_email = f"newstu.{fx['tag']}@adm41.edu"
    create_res = await async_client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": new_stu_email,
            "full_name": "New Unprovisioned Student",
            "password": "InitUserPass123!",
            "roles": ["STUDENT"],
            "department_id": str(fx["dept1_id"]),
            "is_active": True,
        },
    )
    assert create_res.status_code == 201, create_res.text
    created_user = create_res.json()
    assert created_user["audit_recorded"] is False
    assert created_user["institution_audit_recorded"] is True
    assert created_user["audit_scope"] == "INSTITUTION"

    detail_res = await async_client.get(
        f"/api/v1/admin/users/{created_user['id']}",
        headers=headers,
    )
    assert detail_res.status_code == 200
    assert detail_res.json()["profile_provisioning_status"] == "NOT_PROVISIONED_STAGE5"

    # Cross-tenant global email conflict returns 409 USER_EMAIL_EXISTS
    f_admin_token = await _login(
        async_client, fx["foreign_inst_id"], fx["emails"]["f_admin"], fx["pwd"]
    )
    dup_email_res = await async_client.post(
        "/api/v1/admin/users",
        headers={"Authorization": f"Bearer {f_admin_token}"},
        json={
            "email": new_stu_email,
            "full_name": "Cross Tenant Dup",
            "password": "InitUserPass123!",
            "roles": ["ADMIN"],
            "department_id": None,
            "is_active": True,
        },
    )
    assert dup_email_res.status_code == 409
    assert dup_email_res.json()["error"]["code"] == "USER_EMAIL_EXISTS"

    # Self-deactivation & self-demotion / last-active-ADMIN guards
    self_deact = await async_client.patch(
        f"/api/v1/admin/users/{fx['admin_uid']}",
        headers=headers,
        json={"is_active": False},
    )
    assert self_deact.status_code in (400, 409)

    self_demote = await async_client.put(
        f"/api/v1/admin/users/{fx['admin_uid']}/roles",
        headers=headers,
        json={"roles": ["HOD"], "department_id": str(fx["dept1_id"])},
    )
    assert self_demote.status_code in (400, 409)

    # Password reset works and emits institution audit event
    reset_res = await async_client.post(
        f"/api/v1/admin/users/{created_user['id']}/reset-password",
        headers=headers,
        json={"new_password": "ResetUserPass456!"},
    )
    assert reset_res.status_code == 200, reset_res.text
    assert reset_res.json()["institution_audit_recorded"] is True
    assert reset_res.json()["audit_scope"] == "INSTITUTION"

    relogin_token = await _login(
        async_client, fx["inst_id"], new_stu_email, "ResetUserPass456!"
    )
    assert relogin_token


@pytest.mark.asyncio
async def test_admin_academics_provisioning_and_audit_parity(
    async_client, admin_security_fixture
):
    fx = admin_security_fixture
    admin_token = await _login(async_client, fx["inst_id"], fx["emails"]["admin"], fx["pwd"])
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Create batch, section, subject
    batch_res = await async_client.post(
        "/api/v1/admin/academics/batches",
        headers=headers,
        json={
            "department_id": str(fx["dept1_id"]),
            "name": f"Batch 2027-{fx['tag']}",
            "start_year": 2027,
            "end_year": 2031,
            "is_active": True,
        },
    )
    assert batch_res.status_code == 201, batch_res.text
    batch_id = batch_res.json()["id"]

    sec_res = await async_client.post(
        "/api/v1/admin/academics/sections",
        headers=headers,
        json={
            "department_id": str(fx["dept1_id"]),
            "batch_id": batch_id,
            "name": "CSE-B",
            "is_active": True,
        },
    )
    assert sec_res.status_code == 201, sec_res.text
    sec_id = sec_res.json()["id"]

    subj_res = await async_client.post(
        "/api/v1/admin/academics/subjects",
        headers=headers,
        json={
            "department_id": str(fx["dept1_id"]),
            "code": f"CS202",
            "name": "Operating Systems",
            "credits": 4,
            "syllabus_version": "2026-V1",
            "is_active": True,
        },
    )
    assert subj_res.status_code == 201, subj_res.text

    # Create unprovisioned student and faculty accounts, then provision them
    stu_create = await async_client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": f"provstu.{fx['tag']}@adm41.edu",
            "full_name": "Provisionable Student",
            "password": "InitUserPass123!",
            "roles": ["STUDENT"],
            "department_id": str(fx["dept1_id"]),
            "is_active": True,
        },
    )
    assert stu_create.status_code == 201
    prov_stu_uid = stu_create.json()["id"]

    fac_create = await async_client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": f"provfac.{fx['tag']}@adm41.edu",
            "full_name": "Provisionable Faculty",
            "password": "InitUserPass123!",
            "roles": ["FACULTY"],
            "department_id": str(fx["dept1_id"]),
            "is_active": True,
        },
    )
    assert fac_create.status_code == 201
    prov_fac_uid = fac_create.json()["id"]

    stu_prov_res = await async_client.post(
        "/api/v1/admin/academics/students",
        headers=headers,
        json={
            "department_id": str(fx["dept1_id"]),
            "user_id": prov_stu_uid,
            "section_id": sec_id,
            "roll_number": f"27CS-{fx['tag']}",
            "enrollment_number": f"ENR27-{fx['tag']}",
            "academic_status": "ACTIVE",
        },
    )
    assert stu_prov_res.status_code == 201, stu_prov_res.text

    fac_prov_res = await async_client.post(
        "/api/v1/admin/academics/faculty",
        headers=headers,
        json={
            "department_id": str(fx["dept1_id"]),
            "user_id": prov_fac_uid,
            "employee_code": f"EMP27-{fx['tag']}",
            "designation": "Assistant Professor",
            "max_weekly_hours": 16,
            "is_active": True,
        },
    )
    assert fac_prov_res.status_code == 201, fac_prov_res.text

    stu_detail = await async_client.get(f"/api/v1/admin/users/{prov_stu_uid}", headers=headers)
    assert stu_detail.status_code == 200
    assert stu_detail.json()["profile_provisioning_status"] == "PROVISIONED"

    # Cross-department batch mismatch rejected when creating section in dept2 with dept1 batch
    bad_sec = await async_client.post(
        "/api/v1/admin/academics/sections",
        headers=headers,
        json={
            "department_id": str(fx["dept2_id"]),
            "batch_id": batch_id,
            "name": "ECE-X",
            "is_active": True,
        },
    )
    assert bad_sec.status_code in (400, 404, 409, 422)


@pytest.mark.asyncio
async def test_admin_audit_events_ledgers_and_verify(
    async_client, admin_security_fixture
):
    fx = admin_security_fixture
    admin_token = await _login(async_client, fx["inst_id"], fx["emails"]["admin"], fx["pwd"])
    headers = {"Authorization": f"Bearer {admin_token}"}

    events_res = await async_client.get(
        "/api/v1/admin/audit/events?scope=ALL&limit=25",
        headers=headers,
    )
    assert events_res.status_code == 200, events_res.text
    events_payload = events_res.json()
    assert events_payload["biometric_consent_excluded"] is True
    scopes = {ev["ledger_scope"] for ev in events_payload["events"]}
    assert "INSTITUTION" in scopes
    assert "DEPARTMENT" in scopes

    ledgers_res = await async_client.get("/api/v1/admin/audit/ledgers", headers=headers)
    assert ledgers_res.status_code == 200, ledgers_res.text
    posture = ledgers_res.json()["privilege_posture"]
    assert len(posture) >= 2
    assert all(p["rls_enabled"] and p["rls_forced"] and p["append_only_verified"] for p in posture)

    verify_res = await async_client.post(
        "/api/v1/admin/audit/verify",
        headers=headers,
        json={"target_scope": "ALL"},
    )
    assert verify_res.status_code == 200, verify_res.text
    assert verify_res.json()["overall_integrity_ok"] is True

    overrides_res = await async_client.get(
        "/api/v1/admin/audit/attendance-overrides",
        headers=headers,
    )
    assert overrides_res.status_code == 200


@pytest.mark.asyncio
async def test_admin_rbac_and_cross_tenant_isolation(
    async_client, admin_security_fixture
):
    fx = admin_security_fixture

    for email_key in ("hod", "fac", "stu"):
        tok = await _login(async_client, fx["inst_id"], fx["emails"][email_key], fx["pwd"])
        h = {"Authorization": f"Bearer {tok}"}
        for path in (
            "/api/v1/admin/dashboard",
            "/api/v1/admin/departments",
            "/api/v1/admin/users",
            "/api/v1/admin/academics/batches",
            "/api/v1/admin/audit/events",
        ):
            r = await async_client.get(path, headers=h)
            assert r.status_code == 403, f"Expected 403 for {email_key} on {path}, got {r.status_code}"

    # Foreign tenant Admin cannot view or verify INST-ADM41 resources
    f_admin_token = await _login(
        async_client, fx["foreign_inst_id"], fx["emails"]["f_admin"], fx["pwd"]
    )
    f_headers = {"Authorization": f"Bearer {f_admin_token}"}

    r_dept = await async_client.get(
        f"/api/v1/admin/departments/{fx['dept1_id']}",
        headers=f_headers,
    )
    assert r_dept.status_code == 404

    r_user = await async_client.get(
        f"/api/v1/admin/users/{fx['stu_uid']}",
        headers=f_headers,
    )
    assert r_user.status_code == 404

    r_verify = await async_client.post(
        "/api/v1/admin/audit/verify",
        headers=f_headers,
        json={"target_scope": "DEPARTMENT", "department_id": str(fx["dept1_id"])},
    )
    assert r_verify.status_code == 404

    f_events = await async_client.get(
        "/api/v1/admin/audit/events?scope=ALL&limit=50",
        headers=f_headers,
    )
    assert f_events.status_code == 200
    for ev in f_events.json()["events"]:
        assert ev["institution_id"] == str(fx["foreign_inst_id"])
