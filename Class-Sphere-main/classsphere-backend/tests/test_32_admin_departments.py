"""
Test Suite 32: Task 4, Stage 3 — Admin Department Management.

Covers:
1. RBAC boundaries (`401` unauthenticated, `403` STUDENT/FACULTY/HOD, `200`/`201` ADMIN).
2. Department creation (`201`), code uppercase normalization, input validation (`422`),
   eager commit visibility, and **atomic rollback** when genesis audit ledger insertion fails.
3. Concurrency-safe case-insensitive duplicate department code rejection (`409 DEPARTMENT_CODE_EXISTS`
   across concurrent `asyncio.gather` `"concurrent-cs"` vs `"CONCURRENT-CS"`), post-`409` same-session
   usability without `25P02`, non-code `23505` non-misclassification, and cross-tenant code allowance.
4. Department list/search/is_active filtering with non-duplicated user & active-user counts for
   multi-role users (`HOD` + `FACULTY`).
5. Verified tenant + department RLS enforcement for detail counts (`academic_batches`, `sections`,
   `subjects`, `classrooms`, `faculty_profiles`, `student_profiles`) and `administrative_audit_ledger`
   reads, plus foreign-tenant `404` isolation.
6. Edit code/name, activate/deactivate workflow, **no-op PATCH audit suppression**, no hard delete
   (`405`), and full cryptographic audit-chain continuity across create -> edit -> deactivate -> reactivate.
7. Strict `INST-DEV` + foreign tenant teardown in `finally` preserving `INST-DEMO` invariants.
"""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.database import AsyncSessionLocal, set_tenant_context
from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import ConflictError, NotFoundError
from app.core.security import get_password_hash
from app.schemas.admin import AdminDepartmentCreateRequest, AdminDepartmentUpdateRequest
from app.services import admin_service, audit_ledger_service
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
def dept_mgmt_fixture(migrator_conn, demo_institution_id, demo_department_id):
    suffix = uuid.uuid4().hex[:8].upper()
    pwd = "DeptStage3Pass!2026"
    pwd_hash = get_password_hash(pwd)

    dev_code = "INST-DEV"
    dev_inst_id = DEV_INSTITUTION_ID
    dev_domain = f"dev-dept.{suffix.lower()}.classsphere.edu"

    dept_a = uuid.uuid4()  # CSE with full cohort/academic assets & multi-role HOD+FACULTY
    dept_b = uuid.uuid4()  # ECE inactive department with 1 inactive user

    batch_id = uuid.uuid4()
    section_id = uuid.uuid4()
    subject_id = uuid.uuid4()
    room_id = uuid.uuid4()

    admin_uid = uuid.uuid4()
    hod_fac_uid = uuid.uuid4()
    hod_fac_pid = uuid.uuid4()
    stu_uid = uuid.uuid4()
    stu_pid = uuid.uuid4()
    inactive_uid = uuid.uuid4()

    foreign_code = f"INST-DEPT-F-{suffix[:6]}"
    foreign_inst_id = uuid.uuid4()
    foreign_domain = f"foreign-dept.{suffix.lower()}.classsphere.edu"
    foreign_dept_id = uuid.uuid4()
    foreign_admin_uid = uuid.uuid4()

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT id FROM institutions WHERE code = %s;", (dev_code,))
        assert cur.fetchone() is None, "INST-DEV unexpectedly pre-exists before Stage 3 test."

        cur.execute(
            "SELECT name, domain, timezone, is_active FROM institutions WHERE id = %s;",
            (demo_institution_id,),
        )
        demo_inst_baseline = cur.fetchone()
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM departments WHERE institution_id = %s;",
            (demo_institution_id,),
        )
        demo_dept_baseline = cur.fetchone()["cnt"]
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM users WHERE institution_id = %s;",
            (demo_institution_id,),
        )
        demo_user_baseline = cur.fetchone()["cnt"]
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM timetable_slots WHERE department_id = %s;",
            (demo_department_id,),
        )
        demo_slot_baseline = cur.fetchone()["cnt"]

    try:
        with migrator_conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO institutions (id, code, name, domain, timezone, is_active)
                VALUES (%s, %s, 'ClassSphere Dev Departments', %s, 'Asia/Kolkata', true);
                """,
                (dev_inst_id, dev_code, dev_domain),
            )
            cur.execute(
                """
                INSERT INTO departments (id, institution_id, code, name, is_active)
                VALUES (%s, %s, 'CSE', 'Computer Science & Engineering', true),
                       (%s, %s, 'ECE', 'Electronics & Communication', false);
                """,
                (dept_a, dev_inst_id, dept_b, dev_inst_id),
            )
            cur.execute(
                "INSERT INTO academic_batches (id, department_id, name, start_year, end_year) VALUES (%s, %s, '2026-2030', 2026, 2030);",
                (batch_id, dept_a),
            )
            cur.execute(
                "INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, 'CSE-A');",
                (section_id, dept_a, batch_id),
            )
            cur.execute(
                """
                INSERT INTO subjects (id, department_id, code, name, credits, syllabus_version)
                VALUES (%s, %s, 'CS301', 'Operating Systems', 4, '2026-V1');
                """,
                (subject_id, dept_a),
            )
            cur.execute(
                """
                INSERT INTO classrooms (id, department_id, room_number, building, floor, desk_capacity, has_camera, is_active)
                VALUES (%s, %s, 'C-301', 'Block C', 3, 60, true, true);
                """,
                (room_id, dept_a),
            )

            # Institution-wide ADMIN
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, NULL, %s, 'Dev Admin', %s, true, false);
                """,
                (admin_uid, dev_inst_id, f"admin.{suffix.lower()}@dev.edu", pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'ADMIN');", (admin_uid,))

            # Dual-role HOD + FACULTY active user in dept_a
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, %s, %s, 'Dr. Dual Role', %s, true, false);
                """,
                (hod_fac_uid, dev_inst_id, dept_a, f"hodfac.{suffix.lower()}@dev.edu", pwd_hash),
            )
            cur.execute(
                "INSERT INTO user_roles (user_id, role) VALUES (%s, 'HOD'), (%s, 'FACULTY');",
                (hod_fac_uid, hod_fac_uid),
            )
            cur.execute(
                """
                INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours, is_active)
                VALUES (%s, %s, %s, 'DEV-F01', 'Professor', 16, true);
                """,
                (hod_fac_pid, hod_fac_uid, dept_a),
            )

            # Active student in dept_a
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, %s, %s, 'Dev Student', %s, true, false);
                """,
                (stu_uid, dev_inst_id, dept_a, f"stu.{suffix.lower()}@dev.edu", pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'STUDENT');", (stu_uid,))
            cur.execute(
                """
                INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number)
                VALUES (%s, %s, %s, %s, 'DEV-S01', %s);
                """,
                (stu_pid, stu_uid, dept_a, section_id, f"ENR-DEV-{suffix}"),
            )

            # Inactive faculty user in dept_a to verify active_users_count vs users_count
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, %s, %s, 'Inactive User', %s, false, false);
                """,
                (inactive_uid, dev_inst_id, dept_a, f"inactive.{suffix.lower()}@dev.edu", pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'FACULTY');", (inactive_uid,))

            # Foreign tenant (has its own 'CSE' department to prove cross-tenant code allowance + isolation)
            cur.execute(
                """
                INSERT INTO institutions (id, code, name, domain, timezone, is_active)
                VALUES (%s, %s, 'Foreign University', %s, 'UTC', true);
                """,
                (foreign_inst_id, foreign_code, foreign_domain),
            )
            cur.execute(
                """
                INSERT INTO departments (id, institution_id, code, name, is_active)
                VALUES (%s, %s, 'CSE', 'Foreign CSE', true);
                """,
                (foreign_dept_id, foreign_inst_id),
            )
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, NULL, %s, 'Foreign Admin', %s, true, false);
                """,
                (foreign_admin_uid, foreign_inst_id, f"fadmin.{suffix.lower()}@foreign.edu", pwd_hash),
            )
            cur.execute(
                "INSERT INTO user_roles (user_id, role) VALUES (%s, 'ADMIN');",
                (foreign_admin_uid,),
            )

        yield {
            "password": pwd,
            "dev": {
                "inst_id": dev_inst_id,
                "code": dev_code,
                "dept_a": dept_a,
                "dept_b": dept_b,
                "admin_uid": admin_uid,
                "admin_email": f"admin.{suffix.lower()}@dev.edu",
                "hod_fac_email": f"hodfac.{suffix.lower()}@dev.edu",
                "stu_email": f"stu.{suffix.lower()}@dev.edu",
            },
            "foreign": {
                "inst_id": foreign_inst_id,
                "code": foreign_code,
                "dept_id": foreign_dept_id,
                "admin_email": f"fadmin.{suffix.lower()}@foreign.edu",
            },
        }
    finally:
        with migrator_conn.cursor() as cur:
            purge_institution_records(cur, dev_code)
            purge_institution_records(cur, foreign_code)

            cur.execute(
                "SELECT name, domain, timezone, is_active FROM institutions WHERE id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone() == demo_inst_baseline
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM departments WHERE institution_id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone()["cnt"] == demo_dept_baseline
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE institution_id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone()["cnt"] == demo_user_baseline
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM timetable_slots WHERE department_id = %s;",
                (demo_department_id,),
            )
            assert cur.fetchone()["cnt"] == demo_slot_baseline


@pytest.mark.asyncio
async def test_departments_auth_and_rbac(async_client, dept_mgmt_fixture):
    dev = dept_mgmt_fixture["dev"]
    pwd = dept_mgmt_fixture["password"]

    assert (await async_client.get("/api/v1/admin/departments")).status_code == 401
    assert (
        await async_client.post(
            "/api/v1/admin/departments",
            json={"code": "MECH", "name": "Mechanical Engineering"},
        )
    ).status_code == 401
    assert (await async_client.get(f"/api/v1/admin/departments/{dev['dept_a']}")).status_code == 401
    assert (
        await async_client.patch(
            f"/api/v1/admin/departments/{dev['dept_a']}",
            json={"name": "Hijacked Name"},
        )
    ).status_code == 401

    # Non-ADMIN roles rejected cleanly with 403
    for email, selected_role in [
        (dev["stu_email"], None),
        (dev["hod_fac_email"], "FACULTY"),
        (dev["hod_fac_email"], "HOD"),
    ]:
        login_res = await async_client.post(
            "/api/v1/auth/login",
            json={
                "email": email,
                "password": pwd,
                "institution_id": str(dev["inst_id"]),
                **({"selected_role": selected_role} if selected_role else {}),
            },
        )
        assert login_res.status_code == 200
        tok = login_res.json()["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}

        for res in [
            await async_client.get("/api/v1/admin/departments", headers=headers),
            await async_client.post(
                "/api/v1/admin/departments",
                headers=headers,
                json={"code": "MECH", "name": "Mechanical Engineering"},
            ),
            await async_client.get(f"/api/v1/admin/departments/{dev['dept_a']}", headers=headers),
            await async_client.patch(
                f"/api/v1/admin/departments/{dev['dept_a']}",
                headers=headers,
                json={"name": "Role Escalation"},
            ),
        ]:
            assert res.status_code == 403
            assert res.json()["error"]["code"] == "INSUFFICIENT_ROLE_PERMISSIONS"

    # Hard delete does not exist (405 Method Not Allowed)
    admin_tok = await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)
    del_res = await async_client.delete(
        f"/api/v1/admin/departments/{dev['dept_a']}",
        headers={"Authorization": f"Bearer {admin_tok}"},
    )
    assert del_res.status_code == 405


@pytest.mark.asyncio
async def test_create_department_validation_atomicity_and_genesis_audit(
    async_client, dept_mgmt_fixture, migrator_conn
):
    dev = dept_mgmt_fixture["dev"]
    admin_tok = await _login(async_client, dev["inst_id"], dev["admin_email"], dept_mgmt_fixture["password"])
    headers = {"Authorization": f"Bearer {admin_tok}"}

    # Validation errors -> 422
    for bad_payload in [
        {"code": "A", "name": "Too Short Code"},
        {"code": "BAD CODE!", "name": "Invalid Space"},
        {"code": "   ", "name": "Whitespace Code"},
        {"code": "MECH", "name": "X"},
    ]:
        bad_res = await async_client.post("/api/v1/admin/departments", headers=headers, json=bad_payload)
        assert bad_res.status_code == 422

    # Case-insensitive duplicate rejected against existing 'CSE'
    dup_res = await async_client.post(
        "/api/v1/admin/departments",
        headers=headers,
        json={"code": "  cse  ", "name": "Duplicate CS"},
    )
    assert dup_res.status_code == 409
    assert dup_res.json()["error"]["code"] == "DEPARTMENT_CODE_EXISTS"

    # Valid normalized create commits eagerly and writes Genesis block #1
    create_res = await async_client.post(
        "/api/v1/admin/departments",
        headers=headers,
        json={"code": "  ai-ml_1 ", "name": "  Artificial Intelligence & ML  "},
    )
    assert create_res.status_code == 201
    created = create_res.json()
    assert created["code"] == "AI-ML_1"
    assert created["name"] == "Artificial Intelligence & ML"
    assert created["is_active"] is True
    assert created["audit_block_index"] == 1
    assert len(created["audit_ledger_hash"]) == 64

    # Immediate sequential GET sees committed department
    list_res = await async_client.get("/api/v1/admin/departments", headers=headers)
    assert list_res.status_code == 200
    codes = {d["code"] for d in list_res.json()["departments"]}
    assert "AI-ML_1" in codes

    # Atomic rollback test: if genesis audit ledger insertion fails, department insert rolls back too
    admin_user = AuthenticatedUser(
        id=dev["admin_uid"],
        email=dev["admin_email"],
        full_name="Dev Admin",
        role="ADMIN",
        institution_id=dev["inst_id"],
        department_id=None,
        is_active=True,
    )
    with patch.object(
        audit_ledger_service,
        "append_ledger_block",
        side_effect=RuntimeError("Simulated audit ledger failure"),
    ):
        with pytest.raises(RuntimeError, match="Simulated audit ledger failure"):
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    await set_tenant_context(
                        session,
                        dev["inst_id"],
                        department_id=None,
                        user_id=dev["admin_uid"],
                        user_role="ADMIN",
                    )
                    await admin_service.create_department(
                        session=session,
                        current_user=admin_user,
                        payload=AdminDepartmentCreateRequest(
                            code="ATOMIC",
                            name="Atomic Rollback Check",
                        ),
                    )

    with migrator_conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM departments WHERE institution_id = %s AND code = 'ATOMIC';",
            (dev["inst_id"],),
        )
        assert cur.fetchone() is None


@pytest.mark.asyncio
async def test_concurrent_duplicate_code_and_409_session_usability(
    async_client, dept_mgmt_fixture, migrator_conn
):
    dev = dept_mgmt_fixture["dev"]
    foreign = dept_mgmt_fixture["foreign"]
    pwd = dept_mgmt_fixture["password"]

    dev_tok = await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)
    foreign_tok = await _login(async_client, foreign["inst_id"], foreign["admin_email"], pwd)

    # Cross-tenant department code reuse is permitted: 'ECE' or new 'MECH' across separate tenants
    dev_mech, foreign_mech = await asyncio.gather(
        async_client.post(
            "/api/v1/admin/departments",
            headers={"Authorization": f"Bearer {dev_tok}"},
            json={"code": "MECH", "name": "Dev Mechanical"},
        ),
        async_client.post(
            "/api/v1/admin/departments",
            headers={"Authorization": f"Bearer {foreign_tok}"},
            json={"code": "MECH", "name": "Foreign Mechanical"},
        ),
    )
    assert dev_mech.status_code == 201
    assert foreign_mech.status_code == 201

    # Concurrent duplicate creation with mixed cases inside same institution -> exact [201, 409]
    r1, r2 = await asyncio.gather(
        async_client.post(
            "/api/v1/admin/departments",
            headers={"Authorization": f"Bearer {dev_tok}"},
            json={"code": "concurrent-cs", "name": "Concurrent CS One"},
        ),
        async_client.post(
            "/api/v1/admin/departments",
            headers={"Authorization": f"Bearer {dev_tok}"},
            json={"code": "CONCURRENT-CS", "name": "Concurrent CS Two"},
        ),
    )
    assert sorted([r1.status_code, r2.status_code]) == [201, 409]
    conflict_res = r1 if r1.status_code == 409 else r2
    assert conflict_res.json()["error"]["code"] == "DEPARTMENT_CODE_EXISTS"

    with migrator_conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM departments WHERE institution_id = %s AND UPPER(code) = 'CONCURRENT-CS';",
            (dev["inst_id"],),
        )
        assert cur.fetchone()["cnt"] == 1

    # Even if a legacy lowercase row existed in DB, case-insensitive advisory lock blocks duplicate
    legacy_id = uuid.uuid4()
    with migrator_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'legacy', 'Legacy Mixed Case', true);",
            (legacy_id, dev["inst_id"]),
        )
    legacy_dup = await async_client.post(
        "/api/v1/admin/departments",
        headers={"Authorization": f"Bearer {dev_tok}"},
        json={"code": "LEGACY", "name": "Conflicting Uppercase"},
    )
    assert legacy_dup.status_code == 409
    assert legacy_dup.json()["error"]["code"] == "DEPARTMENT_CODE_EXISTS"

    # Same-AsyncSession usability after savepoint-caught uq_dept_institution_code 23505 ConflictError
    admin_user = AuthenticatedUser(
        id=dev["admin_uid"],
        email=dev["admin_email"],
        full_name="Dev Admin",
        role="ADMIN",
        institution_id=dev["inst_id"],
        department_id=None,
        is_active=True,
    )
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(
                session,
                dev["inst_id"],
                department_id=None,
                user_id=dev["admin_uid"],
                user_role="ADMIN",
            )
            with pytest.raises(ConflictError) as exc_info:
                await admin_service.update_department(
                    session,
                    admin_user,
                    dev["dept_b"],
                    AdminDepartmentUpdateRequest(code="CSE"),
                )
            assert exc_info.value.code == "DEPARTMENT_CODE_EXISTS"

            # Outer transaction remains un-aborted and usable
            healthy = (
                await session.execute(
                    text("SELECT code FROM departments WHERE id = :id"),
                    {"id": str(dev["dept_b"])},
                )
            ).scalar_one()
            assert healthy == "ECE"

            # Non-code 23505 IntegrityError is NOT misclassified as DEPARTMENT_CODE_EXISTS
            orig_execute = session.execute

            async def _fake_non_code_23505(stmt, *args, **kwargs):
                if getattr(stmt, "is_update", False):
                    driver_exc = SimpleNamespace(sqlstate="23505", constraint_name="some_other_unique_key")
                    orig_err = SimpleNamespace(sqlstate="23505", pgcode="23505", driver_exception=driver_exc)
                    raise IntegrityError("UPDATE departments ...", {}, orig_err)
                return await orig_execute(stmt, *args, **kwargs)

            with patch.object(session, "execute", side_effect=_fake_non_code_23505):
                with pytest.raises(IntegrityError):
                    await admin_service.update_department(
                        session,
                        admin_user,
                        dev["dept_b"],
                        AdminDepartmentUpdateRequest(name="Renamed ECE"),
                    )
            await session.rollback()


@pytest.mark.asyncio
async def test_list_search_filter_and_non_duplicated_user_counts(async_client, dept_mgmt_fixture):
    dev = dept_mgmt_fixture["dev"]
    admin_tok = await _login(async_client, dev["inst_id"], dev["admin_email"], dept_mgmt_fixture["password"])
    headers = {"Authorization": f"Bearer {admin_tok}"}

    res = await async_client.get("/api/v1/admin/departments", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["total_count"] == 2
    assert body["active_count"] == 1
    assert body["inactive_count"] == 1

    by_code = {d["code"]: d for d in body["departments"]}
    # Dual-role HOD+FACULTY (active) + active STUDENT + inactive FACULTY = 3 total, 2 active!
    assert by_code["CSE"]["users_count"] == 3
    assert by_code["CSE"]["active_users_count"] == 2
    assert by_code["CSE"]["hod_count"] == 1
    assert by_code["CSE"]["faculty_count"] == 2
    assert by_code["CSE"]["student_count"] == 1

    assert by_code["ECE"]["users_count"] == 0
    assert by_code["ECE"]["active_users_count"] == 0
    assert by_code["ECE"]["is_active"] is False

    # Search by partial name / code
    search_res = await async_client.get("/api/v1/admin/departments?search=electronics", headers=headers)
    assert search_res.status_code == 200
    assert [d["code"] for d in search_res.json()["departments"]] == ["ECE"]
    assert search_res.json()["total_count"] == 2

    # Filter by is_active
    act_res = await async_client.get("/api/v1/admin/departments?is_active=true", headers=headers)
    assert [d["code"] for d in act_res.json()["departments"]] == ["CSE"]
    inact_res = await async_client.get("/api/v1/admin/departments?is_active=false", headers=headers)
    assert [d["code"] for d in inact_res.json()["departments"]] == ["ECE"]


@pytest.mark.asyncio
async def test_department_detail_rls_counts_and_cross_tenant_isolation(
    async_client, dept_mgmt_fixture, migrator_conn
):
    dev = dept_mgmt_fixture["dev"]
    foreign = dept_mgmt_fixture["foreign"]
    admin_tok = await _login(async_client, dev["inst_id"], dev["admin_email"], dept_mgmt_fixture["password"])
    headers = {"Authorization": f"Bearer {admin_tok}"}

    detail_res = await async_client.get(f"/api/v1/admin/departments/{dev['dept_a']}", headers=headers)
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["code"] == "CSE"
    assert detail["users_count"] == 3
    assert detail["active_users_count"] == 2
    # Verified department-RLS child counts
    assert detail["batches_count"] == 1
    assert detail["sections_count"] == 1
    assert detail["subjects_count"] == 1
    assert detail["classrooms_count"] == 1
    assert detail["faculty_profiles_count"] == 1
    assert detail["student_profiles_count"] == 1
    assert detail["audit_chain_valid"] is True

    # Foreign tenant lookups rejected with 404 without mutating foreign record or GUC
    f_get = await async_client.get(f"/api/v1/admin/departments/{foreign['dept_id']}", headers=headers)
    assert f_get.status_code == 404
    assert f_get.json()["error"]["code"] == "DEPARTMENT_NOT_FOUND"

    f_patch = await async_client.patch(
        f"/api/v1/admin/departments/{foreign['dept_id']}",
        headers=headers,
        json={"name": "Cross Tenant Attack"},
    )
    assert f_patch.status_code == 404
    assert f_patch.json()["error"]["code"] == "DEPARTMENT_NOT_FOUND"

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT name FROM departments WHERE id = %s;", (foreign["dept_id"],))
        assert cur.fetchone()["name"] == "Foreign CSE"

    # Direct service check confirms GUC restoration after foreign department rejection
    admin_user = AuthenticatedUser(
        id=dev["admin_uid"],
        email=dev["admin_email"],
        full_name="Dev Admin",
        role="ADMIN",
        institution_id=dev["inst_id"],
        department_id=None,
        is_active=True,
    )
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(
                session,
                dev["inst_id"],
                department_id=None,
                user_id=dev["admin_uid"],
                user_role="ADMIN",
            )
            with pytest.raises(NotFoundError):
                await admin_service.get_department_detail(session, admin_user, foreign["dept_id"])
            guc = (
                await session.execute(
                    text("SELECT COALESCE(current_setting('app.current_department_id', true), '')")
                )
            ).scalar_one()
            assert guc == ""


@pytest.mark.asyncio
async def test_update_noop_activation_deactivation_and_audit_chain_continuity(
    async_client, dept_mgmt_fixture
):
    dev = dept_mgmt_fixture["dev"]
    admin_tok = await _login(async_client, dev["inst_id"], dev["admin_email"], dept_mgmt_fixture["password"])
    headers = {"Authorization": f"Bearer {admin_tok}"}

    # 1. Create BIO -> genesis block #1
    c_res = await async_client.post(
        "/api/v1/admin/departments",
        headers=headers,
        json={"code": "bio", "name": "Bio Engineering"},
    )
    assert c_res.status_code == 201
    bio = c_res.json()
    bio_id = bio["id"]
    assert bio["audit_block_index"] == 1

    # Empty PATCH rejected (422)
    empty_patch = await async_client.patch(
        f"/api/v1/admin/departments/{bio_id}",
        headers=headers,
        json={},
    )
    assert empty_patch.status_code == 422

    # 2. No-op PATCH must NOT create an audit block
    noop_res = await async_client.patch(
        f"/api/v1/admin/departments/{bio_id}",
        headers=headers,
        json={"code": "  bio ", "name": "Bio Engineering", "is_active": True},
    )
    assert noop_res.status_code == 200
    assert noop_res.json()["audit_block_index"] is None

    # 3. Edit code and name -> block #2
    edit_res = await async_client.patch(
        f"/api/v1/admin/departments/{bio_id}",
        headers=headers,
        json={"code": "bioe", "name": "Biomedical Engineering"},
    )
    assert edit_res.status_code == 200
    assert edit_res.json()["code"] == "BIOE"
    assert edit_res.json()["name"] == "Biomedical Engineering"
    assert edit_res.json()["audit_block_index"] == 2

    # 4. Deactivate -> block #3
    deact_res = await async_client.patch(
        f"/api/v1/admin/departments/{bio_id}",
        headers=headers,
        json={"is_active": False},
    )
    assert deact_res.status_code == 200
    assert deact_res.json()["is_active"] is False
    assert deact_res.json()["audit_block_index"] == 3

    # 5. Reactivate -> block #4
    react_res = await async_client.patch(
        f"/api/v1/admin/departments/{bio_id}",
        headers=headers,
        json={"is_active": True},
    )
    assert react_res.status_code == 200
    assert react_res.json()["is_active"] is True
    assert react_res.json()["audit_block_index"] == 4

    # Detail verifies unbroken 4-block cryptographic hash chain inside RLS scope
    det_res = await async_client.get(f"/api/v1/admin/departments/{bio_id}", headers=headers)
    assert det_res.status_code == 200
    det = det_res.json()
    assert det["audit_blocks_count"] == 4
    assert det["audit_chain_valid"] is True
    events = [a["event"] for a in det["recent_audits"]]
    assert events == [
        "DEPARTMENT_STATUS_CHANGED",
        "DEPARTMENT_STATUS_CHANGED",
        "DEPARTMENT_UPDATED",
        "DEPARTMENT_CREATED",
    ]
    # Verify chain independently using shared audit_ledger_service
    chronological = list(reversed(det["recent_audits"]))
    assert audit_ledger_service.verify_ledger_chain(chronological) is True
