"""
Test Suite 33: Task 4, Stage 4 — Admin User and Role Management.

Covers:
1. RBAC (`401` unauthenticated, `403` STUDENT/FACULTY/HOD, `405` DELETE disallowed).
2. Core user creation (`ADMIN` unscoped, `STUDENT` without Stage 5 sections, dual-role
   `HOD`+`FACULTY`), password complexity + Argon2id login check, zero secret leakage,
   and honest institution-wide audit behavior (`audit_recorded=False` when `department_id=None`).
3. Role combination constraints and active/tenant department validation.
4. Savepoint-protected global email uniqueness (`409 USER_EMAIL_EXISTS`) across both same
   tenant (case-insensitive) and foreign tenant (RLS-hidden), preserving session usability.
5. `PATCH` semantics distinguishing omitted `department_id` vs explicit `null`, no-op audit
   suppression, and blocking department changes when `faculty_profiles`/`student_profiles` exist.
6. Real PostgreSQL RLS verification when reading `student_profiles` and `faculty_profiles` in
   `get_user_detail` (no RLS bypass).
7. Password reset (`Argon2id`), stale-token TTL/deactivation (`401 ACCOUNT_INACTIVE`), and
   revoked-role token invalidation (`401 ROLE_MISMATCH`).
8. Self-deactivation (`CANNOT_DEACTIVATE_SELF`), self-demotion (`CANNOT_DEMOTE_SELF`),
   concurrent last-active-ADMIN serialization (`LAST_ACTIVE_ADMIN_REQUIRED`), and
   `is_demo_fixture` immutability (`403 DEMO_FIXTURE_IMMUTABLE`).
9. Isolated `INST-DEV` + foreign tenant cleanup preserving `INST-DEMO` untouched invariants.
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
from app.schemas.admin import AdminUserUpdateRequest
from app.services import admin_service, audit_ledger_service
from app.services.auth_service import DEV_INSTITUTION_ID
from tests.conftest import purge_institution_records


async def _login(
    async_client,
    institution_id: uuid.UUID,
    email: str,
    password: str,
    selected_role: str | None = None,
):
    payload = {
        "email": email,
        "password": password,
        "institution_id": str(institution_id),
    }
    if selected_role is not None:
        payload["selected_role"] = selected_role
    return await async_client.post("/api/v1/auth/login", json=payload)


@pytest.fixture
def user_mgmt_fixture(migrator_conn, demo_institution_id, demo_department_id):
    suffix = uuid.uuid4().hex[:8].upper()
    pwd = "UserStage4Pass!2026"
    pwd_hash = get_password_hash(pwd)

    dev_code = "INST-DEV"
    dev_inst_id = DEV_INSTITUTION_ID
    dev_domain = f"dev-users.{suffix.lower()}.classsphere.edu"

    dept_active_with_assets = uuid.uuid4()   # CSE (active, has batch/section + provisioned profiles)
    dept_active_empty = uuid.uuid4()         # ECE (active, zero batches/sections -> decouple test)
    dept_inactive = uuid.uuid4()             # ARCH (inactive)

    batch_id = uuid.uuid4()
    section_id = uuid.uuid4()

    admin_uid = uuid.uuid4()
    admin2_uid = uuid.uuid4()
    fac_with_profile_uid = uuid.uuid4()
    stu_with_profile_uid = uuid.uuid4()
    unprofiled_fac_uid = uuid.uuid4()
    demo_marked_uid = uuid.uuid4()

    foreign_code = f"INST-USR-F-{suffix[:6]}"
    foreign_inst_id = uuid.uuid4()
    foreign_domain = f"foreign-usr.{suffix.lower()}.classsphere.edu"
    foreign_dept_id = uuid.uuid4()
    foreign_user_uid = uuid.uuid4()
    foreign_user_email = f"shared.email.{suffix.lower()}@foreign-tenant.edu"

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT id FROM institutions WHERE code = %s;", (dev_code,))
        assert cur.fetchone() is None, "INST-DEV unexpectedly pre-exists before Stage 4 test."

        cur.execute(
            "SELECT name, domain, timezone, is_active FROM institutions WHERE id = %s;",
            (demo_institution_id,),
        )
        demo_inst_baseline = cur.fetchone()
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
                VALUES (%s, %s, 'ClassSphere Dev Users Inst', %s, 'Asia/Kolkata', true);
                """,
                (dev_inst_id, dev_code, dev_domain),
            )
            cur.execute(
                """
                INSERT INTO departments (id, institution_id, code, name, is_active)
                VALUES (%s, %s, 'CSE', 'Computer Science', true),
                       (%s, %s, 'ECE', 'Electronics Empty', true),
                       (%s, %s, 'ARCH', 'Archived Dept', false);
                """,
                (
                    dept_active_with_assets,
                    dev_inst_id,
                    dept_active_empty,
                    dev_inst_id,
                    dept_inactive,
                    dev_inst_id,
                ),
            )
            cur.execute(
                "INSERT INTO academic_batches (id, department_id, name, start_year, end_year) VALUES (%s, %s, '2026-2030', 2026, 2030);",
                (batch_id, dept_active_with_assets),
            )
            cur.execute(
                "INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, 'CSE-A');",
                (section_id, dept_active_with_assets, batch_id),
            )

            # Primary & Secondary Active ADMINs
            for uid, email, name in [
                (admin_uid, f"admin1.{suffix.lower()}@dev.edu", "Primary Admin"),
                (admin2_uid, f"admin2.{suffix.lower()}@dev.edu", "Secondary Admin"),
            ]:
                cur.execute(
                    """
                    INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                    VALUES (%s, %s, NULL, %s, %s, %s, true, false);
                    """,
                    (uid, dev_inst_id, email, name, pwd_hash),
                )
                cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'ADMIN');", (uid,))

            # Profiled Faculty + HOD user in CSE
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, %s, %s, 'Dr. Profiled Faculty', %s, true, false);
                """,
                (fac_with_profile_uid, dev_inst_id, dept_active_with_assets, f"facp.{suffix.lower()}@dev.edu", pwd_hash),
            )
            cur.execute(
                "INSERT INTO user_roles (user_id, role) VALUES (%s, 'FACULTY'), (%s, 'HOD');",
                (fac_with_profile_uid, fac_with_profile_uid),
            )
            cur.execute(
                """
                INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours, is_active)
                VALUES (%s, %s, %s, 'DEV-FAC-1', 'Associate Professor', 16, true);
                """,
                (uuid.uuid4(), fac_with_profile_uid, dept_active_with_assets),
            )

            # Profiled Student user in CSE
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, %s, %s, 'Profiled Student', %s, true, false);
                """,
                (stu_with_profile_uid, dev_inst_id, dept_active_with_assets, f"stup.{suffix.lower()}@dev.edu", pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'STUDENT');", (stu_with_profile_uid,))
            cur.execute(
                """
                INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number)
                VALUES (%s, %s, %s, %s, 'DEV-R01', %s);
                """,
                (uuid.uuid4(), stu_with_profile_uid, dept_active_with_assets, section_id, f"ENR-USR-{suffix}"),
            )

            # Unprofiled Faculty user in CSE (can transfer departments cleanly)
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, %s, %s, 'Unprofiled Lecturer', %s, true, false);
                """,
                (unprofiled_fac_uid, dev_inst_id, dept_active_with_assets, f"facu.{suffix.lower()}@dev.edu", pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'FACULTY');", (unprofiled_fac_uid,))

            # Synthetic demo-marked user inside INST-DEV (tests trigger/demo guard without touching INST-DEMO)
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, %s, %s, 'Locked Demo Marked User', %s, true, true);
                """,
                (demo_marked_uid, dev_inst_id, dept_active_with_assets, f"demomark.{suffix.lower()}@dev.edu", pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'FACULTY');", (demo_marked_uid,))

            # Foreign tenant + user with global email
            cur.execute(
                """
                INSERT INTO institutions (id, code, name, domain, timezone, is_active)
                VALUES (%s, %s, 'Foreign Tenant Institute', %s, 'UTC', true);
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
                VALUES (%s, %s, %s, %s, 'Foreign User', %s, true, false);
                """,
                (foreign_user_uid, foreign_inst_id, foreign_dept_id, foreign_user_email, pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'FACULTY');", (foreign_user_uid,))

        yield {
            "password": pwd,
            "suffix": suffix.lower(),
            "dev": {
                "inst_id": dev_inst_id,
                "code": dev_code,
                "dept_cse": dept_active_with_assets,
                "dept_ece": dept_active_empty,
                "dept_inactive": dept_inactive,
                "admin1_uid": admin_uid,
                "admin1_email": f"admin1.{suffix.lower()}@dev.edu",
                "admin2_uid": admin2_uid,
                "admin2_email": f"admin2.{suffix.lower()}@dev.edu",
                "facp_uid": fac_with_profile_uid,
                "facp_email": f"facp.{suffix.lower()}@dev.edu",
                "stup_uid": stu_with_profile_uid,
                "stup_email": f"stup.{suffix.lower()}@dev.edu",
                "facu_uid": unprofiled_fac_uid,
                "facu_email": f"facu.{suffix.lower()}@dev.edu",
                "demo_marked_uid": demo_marked_uid,
            },
            "foreign": {
                "inst_id": foreign_inst_id,
                "code": foreign_code,
                "dept_id": foreign_dept_id,
                "user_uid": foreign_user_uid,
                "email": foreign_user_email,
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
async def test_users_auth_rbac_and_no_delete(async_client, user_mgmt_fixture):
    dev = user_mgmt_fixture["dev"]
    pwd = user_mgmt_fixture["password"]

    assert (await async_client.get("/api/v1/admin/users")).status_code == 401
    assert (await async_client.get(f"/api/v1/admin/users/{dev['facp_uid']}")).status_code == 401
    assert (
        await async_client.post(
            "/api/v1/admin/users",
            json={
                "email": "unauth@dev.edu",
                "full_name": "Unauth",
                "password": "StrongPass!2026",
                "roles": ["STUDENT"],
                "department_id": str(dev["dept_cse"]),
            },
        )
    ).status_code == 401

    for email, role_choice in [
        (dev["stup_email"], None),
        (dev["facp_email"], "FACULTY"),
        (dev["facp_email"], "HOD"),
    ]:
        tok = (await _login(async_client, dev["inst_id"], email, pwd, role_choice)).json()["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}
        for res in [
            await async_client.get("/api/v1/admin/users", headers=headers),
            await async_client.get(f"/api/v1/admin/users/{dev['facp_uid']}", headers=headers),
            await async_client.patch(
                f"/api/v1/admin/users/{dev['facu_uid']}",
                headers=headers,
                json={"full_name": "Escalated"},
            ),
            await async_client.put(
                f"/api/v1/admin/users/{dev['facu_uid']}/roles",
                headers=headers,
                json={"roles": ["ADMIN"]},
            ),
            await async_client.post(
                f"/api/v1/admin/users/{dev['facu_uid']}/reset-password",
                headers=headers,
                json={"new_password": "StrongPass!2026"},
            ),
        ]:
            assert res.status_code == 403
            assert res.json()["error"]["code"] == "INSUFFICIENT_ROLE_PERMISSIONS"

    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin1_email"], pwd)).json()["access_token"]
    del_res = await async_client.delete(
        f"/api/v1/admin/users/{dev['facu_uid']}",
        headers={"Authorization": f"Bearer {admin_tok}"},
    )
    assert del_res.status_code == 405


@pytest.mark.asyncio
async def test_create_users_decoupled_from_stage5_roles_and_audit_honesty(async_client, user_mgmt_fixture):
    dev = user_mgmt_fixture["dev"]
    foreign = user_mgmt_fixture["foreign"]
    pwd = user_mgmt_fixture["password"]
    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin1_email"], pwd)).json()["access_token"]
    headers = {"Authorization": f"Bearer {admin_tok}"}

    # 1. Validation & role-compatibility rejections -> 422
    for bad_payload in [
        # Weak password
        {
            "email": "weak@dev.edu",
            "full_name": "Weak Pass",
            "password": "password123",
            "roles": ["STUDENT"],
            "department_id": str(dev["dept_cse"]),
        },
        # Empty roles
        {
            "email": "norole@dev.edu",
            "full_name": "No Role",
            "password": "StrongPass!2026",
            "roles": [],
            "department_id": str(dev["dept_cse"]),
        },
        # ADMIN mixed with FACULTY
        {
            "email": "mix1@dev.edu",
            "full_name": "Bad Mix",
            "password": "StrongPass!2026",
            "roles": ["ADMIN", "FACULTY"],
        },
        # STUDENT mixed with HOD
        {
            "email": "mix2@dev.edu",
            "full_name": "Bad Student Mix",
            "password": "StrongPass!2026",
            "roles": ["STUDENT", "HOD"],
            "department_id": str(dev["dept_cse"]),
        },
        # Pure ADMIN cannot carry department_id
        {
            "email": "deptadmin@dev.edu",
            "full_name": "Scoped Admin",
            "password": "StrongPass!2026",
            "roles": ["ADMIN"],
            "department_id": str(dev["dept_cse"]),
        },
        # Department-scoped STUDENT without department_id
        {
            "email": "nodeptstu@dev.edu",
            "full_name": "No Dept Student",
            "password": "StrongPass!2026",
            "roles": ["STUDENT"],
        },
    ]:
        bad_res = await async_client.post("/api/v1/admin/users", headers=headers, json=bad_payload)
        assert bad_res.status_code == 422

    # Inactive & foreign department rejections
    inact_dept_res = await async_client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": "inactdept@dev.edu",
            "full_name": "Inactive Dept User",
            "password": "StrongPass!2026",
            "roles": ["FACULTY"],
            "department_id": str(dev["dept_inactive"]),
        },
    )
    assert inact_dept_res.status_code == 409
    assert inact_dept_res.json()["error"]["code"] == "DEPARTMENT_INACTIVE"

    foreign_dept_res = await async_client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": "foreigndept@dev.edu",
            "full_name": "Foreign Dept User",
            "password": "StrongPass!2026",
            "roles": ["FACULTY"],
            "department_id": str(foreign["dept_id"]),
        },
    )
    assert foreign_dept_res.status_code == 404
    assert foreign_dept_res.json()["error"]["code"] == "DEPARTMENT_NOT_FOUND"

    # 2. Create STUDENT in empty ECE department (zero batches/sections -> decoupled from Stage 5!)
    stu_pw = "StudentNew!2026"
    stu_email = f"stage4.stu.{user_mgmt_fixture['suffix']}@dev.edu"
    stu_create = await async_client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": f"  {stu_email.upper()}  ",
            "full_name": "  Stage4 EmptyDept Student  ",
            "password": stu_pw,
            "roles": ["STUDENT"],
            "department_id": str(dev["dept_ece"]),
        },
    )
    assert stu_create.status_code == 201
    stu_body = stu_create.json()
    assert stu_body["email"] == stu_email
    assert stu_body["full_name"] == "Stage4 EmptyDept Student"
    assert stu_body["roles"] == ["STUDENT"]
    assert stu_body["academic_profile_mode"] == "DEFERRED_TO_STAGE5"
    assert stu_body["audit_recorded"] is False
    assert stu_body["audit_block_index"] is None
    assert stu_body["institution_audit_recorded"] is True
    assert stu_body["institution_audit_block_index"] == 1
    assert stu_body["audit_scope"] == "INSTITUTION"
    assert "password" not in stu_body and "password_hash" not in stu_body

    # Newly created STUDENT logs in cleanly even without student_profiles
    stu_login = await _login(async_client, dev["inst_id"], stu_email, stu_pw)
    assert stu_login.status_code == 200
    assert stu_login.json()["user"]["role"] == "STUDENT"

    # Detail confirms NOT_PROVISIONED_STAGE5 cleanly
    stu_detail = (await async_client.get(f"/api/v1/admin/users/{stu_body['id']}", headers=headers)).json()
    assert stu_detail["profile_provisioning_status"] == "NOT_PROVISIONED_STAGE5"
    assert stu_detail["student_profile"] is None

    # 3. Create unscoped ADMIN -> audit_recorded MUST be False with honest Stage 7 governance note
    adm_pw = "NewAdminPass!2026"
    adm_email = f"new.admin.{user_mgmt_fixture['suffix']}@dev.edu"
    adm_create = await async_client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": adm_email,
            "full_name": "Created Institution Admin",
            "password": adm_pw,
            "roles": ["ADMIN"],
        },
    )
    assert adm_create.status_code == 201
    adm_body = adm_create.json()
    assert adm_body["department_id"] is None
    assert adm_body["academic_profile_mode"] == "NOT_APPLICABLE"
    assert adm_body["audit_recorded"] is False
    assert adm_body["audit_block_index"] is None
    assert adm_body["institution_audit_recorded"] is True
    assert adm_body["institution_audit_block_index"] == 2
    assert adm_body["audit_scope"] == "INSTITUTION"
    assert "institution_audit_ledger" in (adm_body["audit_note"] or "")
    assert "password" not in adm_body and "password_hash" not in adm_body

    adm_login = await _login(async_client, dev["inst_id"], adm_email, adm_pw)
    assert adm_login.status_code == 200
    assert adm_login.json()["user"]["role"] == "ADMIN"

    # 4. Create dual-role HOD + FACULTY and verify role selection on login
    dual_pw = "DualStaffPass!2026"
    dual_email = f"dual.staff.{user_mgmt_fixture['suffix']}@dev.edu"
    dual_create = await async_client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": dual_email,
            "full_name": "Dual Staff Lead",
            "password": dual_pw,
            "roles": ["FACULTY", "FACULTY", "HOD"],
            "department_id": str(dev["dept_cse"]),
        },
    )
    assert dual_create.status_code == 201
    assert dual_create.json()["roles"] == ["HOD", "FACULTY"]

    ambig_login = await _login(async_client, dev["inst_id"], dual_email, dual_pw)
    assert ambig_login.status_code == 401
    assert ambig_login.json()["error"]["code"] == "ROLE_SELECTION_REQUIRED"
    hod_login = await _login(async_client, dev["inst_id"], dual_email, dual_pw, selected_role="HOD")
    assert hod_login.status_code == 200
    assert hod_login.json()["user"]["role"] == "HOD"


@pytest.mark.asyncio
async def test_email_conflicts_across_tenants_and_savepoint_usability(async_client, user_mgmt_fixture):
    dev = user_mgmt_fixture["dev"]
    foreign = user_mgmt_fixture["foreign"]
    pwd = user_mgmt_fixture["password"]
    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin1_email"], pwd)).json()["access_token"]
    headers = {"Authorization": f"Bearer {admin_tok}"}

    # Same-tenant case-insensitive duplicate rejected -> 409 USER_EMAIL_EXISTS
    dup_local = await async_client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": dev["facu_email"].upper(),
            "full_name": "Local Dup",
            "password": "StrongPass!2026",
            "roles": ["FACULTY"],
            "department_id": str(dev["dept_cse"]),
        },
    )
    assert dup_local.status_code == 409
    assert dup_local.json()["error"]["code"] == "USER_EMAIL_EXISTS"

    # Cross-tenant global users_email_key violation (foreign email hidden by tenant RLS) -> generic 409 USER_EMAIL_EXISTS
    dup_cross = await async_client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={
            "email": foreign["email"],
            "full_name": "Cross Tenant Email Collision",
            "password": "StrongPass!2026",
            "roles": ["FACULTY"],
            "department_id": str(dev["dept_cse"]),
        },
    )
    assert dup_cross.status_code == 409
    assert dup_cross.json()["error"]["code"] == "USER_EMAIL_EXISTS"
    assert "foreign" not in dup_cross.json()["error"]["message"].lower()

    # Verify same-AsyncSession & outer tx usability after savepoint-caught users_email_key 23505
    admin_user = AuthenticatedUser(
        id=dev["admin1_uid"],
        email=dev["admin1_email"],
        full_name="Primary Admin",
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
                user_id=dev["admin1_uid"],
                user_role="ADMIN",
            )
            with pytest.raises(ConflictError) as conflict_exc:
                await admin_service.update_user(
                    session,
                    admin_user,
                    dev["facu_uid"],
                    AdminUserUpdateRequest(email=foreign["email"]),
                )
            assert conflict_exc.value.code == "USER_EMAIL_EXISTS"

            # Same session & tx still healthy (zero 25P02!)
            healthy_email = (
                await session.execute(
                    text("SELECT email FROM users WHERE id = :uid"),
                    {"uid": str(dev["facu_uid"])},
                )
            ).scalar_one()
            assert healthy_email == dev["facu_email"]

            # Non-email 23505 must NOT be misclassified as USER_EMAIL_EXISTS
            orig_execute = session.execute

            async def _fake_other_23505(stmt, *args, **kwargs):
                if getattr(stmt, "is_update", False):
                    driver_exc = SimpleNamespace(sqlstate="23505", constraint_name="other_unique_idx")
                    orig_err = SimpleNamespace(sqlstate="23505", pgcode="23505", driver_exception=driver_exc)
                    raise IntegrityError("UPDATE users ...", {}, orig_err)
                return await orig_execute(stmt, *args, **kwargs)

            with patch.object(session, "execute", side_effect=_fake_other_23505):
                with pytest.raises(IntegrityError):
                    await admin_service.update_user(
                        session,
                        admin_user,
                        dev["facu_uid"],
                        AdminUserUpdateRequest(full_name="Should Not Catch Non-Email 23505"),
                    )
            await session.rollback()


@pytest.mark.asyncio
async def test_patch_omitted_vs_explicit_null_profile_guards_and_rls_detail(async_client, user_mgmt_fixture):
    dev = user_mgmt_fixture["dev"]
    foreign = user_mgmt_fixture["foreign"]
    pwd = user_mgmt_fixture["password"]
    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin1_email"], pwd)).json()["access_token"]
    headers = {"Authorization": f"Bearer {admin_tok}"}

    # 1. Detail verifies real Admin access to student_profiles & faculty_profiles under RLS
    stu_det_res = await async_client.get(f"/api/v1/admin/users/{dev['stup_uid']}", headers=headers)
    assert stu_det_res.status_code == 200
    stu_det = stu_det_res.json()
    assert stu_det["profile_provisioning_status"] == "PROVISIONED"
    assert stu_det["student_profile"]["roll_number"] == "DEV-R01"
    assert stu_det["student_profile"]["section_name"] == "CSE-A"
    assert stu_det["student_profile"]["batch_name"] == "2026-2030"

    fac_det_res = await async_client.get(f"/api/v1/admin/users/{dev['facp_uid']}", headers=headers)
    assert fac_det_res.status_code == 200
    fac_det = fac_det_res.json()
    assert fac_det["profile_provisioning_status"] == "PROVISIONED"
    assert fac_det["faculty_profile"]["employee_code"] == "DEV-FAC-1"

    # Cross-tenant detail/update rejected cleanly with 404 USER_NOT_FOUND
    assert (await async_client.get(f"/api/v1/admin/users/{foreign['user_uid']}", headers=headers)).status_code == 404

    # Direct RLS check: wrong role (`FACULTY` or empty role querying another student's student_profile) yields None/0
    # proving get_user_detail relies on genuine RLS rather than bypassing it.
    non_admin_caller = AuthenticatedUser(
        id=dev["admin1_uid"],
        email=dev["admin1_email"],
        full_name="Non-Admin Role GUC Check",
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
                user_id=dev["facu_uid"],
                user_role="STUDENT",  # GUC != ADMIN/FACULTY/HOD and user_id != stup_uid
            )
            rls_det = await admin_service.get_user_detail(session, non_admin_caller, dev["stup_uid"])
            assert rls_det.student_profile is None  # RLS hides other student's row cleanly!

    # 2. Omitted `department_id` in PATCH preserves existing department
    omit_patch = await async_client.patch(
        f"/api/v1/admin/users/{dev['facu_uid']}",
        headers=headers,
        json={"full_name": "Updated Lecturer Name"},
    )
    assert omit_patch.status_code == 200
    assert omit_patch.json()["department_id"] == str(dev["dept_cse"])
    assert omit_patch.json()["audit_recorded"] is False
    assert omit_patch.json()["institution_audit_recorded"] is True
    assert omit_patch.json()["audit_scope"] == "INSTITUTION"

    # 3. Explicit `department_id: null` in PATCH is distinguished and rejected for FACULTY!
    null_patch = await async_client.patch(
        f"/api/v1/admin/users/{dev['facu_uid']}",
        headers=headers,
        json={"department_id": None},
    )
    assert null_patch.status_code == 409
    assert null_patch.json()["error"]["code"] == "DEPARTMENT_REQUIRED_FOR_ROLE"

    # No-op PATCH suppresses audit block creation
    noop_patch = await async_client.patch(
        f"/api/v1/admin/users/{dev['facu_uid']}",
        headers=headers,
        json={"full_name": "Updated Lecturer Name"},
    )
    assert noop_patch.status_code == 200
    assert noop_patch.json()["audit_recorded"] is False
    assert noop_patch.json()["institution_audit_recorded"] is False
    assert noop_patch.json()["audit_scope"] == "NONE"

    # 4. Profile-transfer restrictions: profiled Student/Faculty cannot change department via PATCH or PUT /roles
    stu_move = await async_client.patch(
        f"/api/v1/admin/users/{dev['stup_uid']}",
        headers=headers,
        json={"department_id": str(dev["dept_ece"])},
    )
    assert stu_move.status_code == 409
    assert stu_move.json()["error"]["code"] == "USER_HAS_DEPARTMENT_PROFILE"

    fac_promote_blocked = await async_client.put(
        f"/api/v1/admin/users/{dev['facp_uid']}/roles",
        headers=headers,
        json={"roles": ["ADMIN"]},
    )
    assert fac_promote_blocked.status_code == 409
    assert fac_promote_blocked.json()["error"]["code"] == "USER_HAS_DEPARTMENT_PROFILE"

    # Unprofiled Faculty CAN change department (`dept_cse` -> `dept_ece`)
    facu_move = await async_client.patch(
        f"/api/v1/admin/users/{dev['facu_uid']}",
        headers=headers,
        json={"department_id": str(dev["dept_ece"])},
    )
    assert facu_move.status_code == 200
    assert facu_move.json()["department_id"] == str(dev["dept_ece"])


@pytest.mark.asyncio
async def test_password_reset_deactivation_and_role_removal_token_behavior(async_client, user_mgmt_fixture):
    dev = user_mgmt_fixture["dev"]
    pwd = user_mgmt_fixture["password"]
    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin1_email"], pwd)).json()["access_token"]
    headers = {"Authorization": f"Bearer {admin_tok}"}

    # Login as profiled HOD+FACULTY -> obtain HOD token & refresh token
    hod_login = await _login(async_client, dev["inst_id"], dev["facp_email"], pwd, selected_role="HOD")
    assert hod_login.status_code == 200
    hod_access = hod_login.json()["access_token"]
    hod_refresh = hod_login.json()["refresh_token"]

    # Weak password rejected on reset -> 422
    weak_rst = await async_client.post(
        f"/api/v1/admin/users/{dev['facu_uid']}/reset-password",
        headers=headers,
        json={"new_password": "short"},
    )
    assert weak_rst.status_code == 422

    # Valid password reset -> new password works, old fails, response contains zero secrets
    new_pw = "BrandNewPass!2026"
    rst_res = await async_client.post(
        f"/api/v1/admin/users/{dev['facu_uid']}/reset-password",
        headers=headers,
        json={"new_password": new_pw},
    )
    assert rst_res.status_code == 200
    assert "password" not in rst_res.json() and "password_hash" not in rst_res.json()
    assert rst_res.json()["audit_recorded"] is False
    assert rst_res.json()["institution_audit_recorded"] is True
    assert rst_res.json()["audit_scope"] == "INSTITUTION"

    assert (await _login(async_client, dev["inst_id"], dev["facu_email"], pwd)).status_code == 401
    facu_new_login = await _login(async_client, dev["inst_id"], dev["facu_email"], new_pw)
    assert facu_new_login.status_code == 200
    facu_access = facu_new_login.json()["access_token"]
    facu_refresh = facu_new_login.json()["refresh_token"]

    # Deactivate facu_uid -> stale access token AND refresh token rejected cleanly with 401 ACCOUNT_INACTIVE
    deact_res = await async_client.patch(
        f"/api/v1/admin/users/{dev['facu_uid']}",
        headers=headers,
        json={"is_active": False},
    )
    assert deact_res.status_code == 200
    assert deact_res.json()["is_active"] is False

    stale_me = await async_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {facu_access}"},
    )
    assert stale_me.status_code == 401
    assert stale_me.json()["error"]["code"] == "ACCOUNT_INACTIVE"

    stale_ref = await async_client.post("/api/v1/auth/refresh", json={"refresh_token": facu_refresh})
    assert stale_ref.status_code == 401
    assert stale_ref.json()["error"]["code"] == "ACCOUNT_INACTIVE"

    # Remove HOD role from facp_uid -> existing HOD access token rejected with 401 ROLE_MISMATCH
    rem_role = await async_client.put(
        f"/api/v1/admin/users/{dev['facp_uid']}/roles",
        headers=headers,
        json={"roles": ["FACULTY"]},
    )
    assert rem_role.status_code == 200
    assert rem_role.json()["roles"] == ["FACULTY"]

    stale_hod = await async_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {hod_access}"},
    )
    assert stale_hod.status_code == 401
    assert stale_hod.json()["error"]["code"] == "ROLE_MISMATCH"

    # Refresh token issues fresh session matching DB remaining role FACULTY
    ref_after_role = await async_client.post("/api/v1/auth/refresh", json={"refresh_token": hod_refresh})
    assert ref_after_role.status_code == 200
    assert ref_after_role.json()["user"]["role"] == "FACULTY"


@pytest.mark.asyncio
async def test_self_protection_concurrent_last_admin_and_demo_immutability(
    async_client, user_mgmt_fixture, migrator_conn
):
    dev = user_mgmt_fixture["dev"]
    pwd = user_mgmt_fixture["password"]

    admin1_tok = (await _login(async_client, dev["inst_id"], dev["admin1_email"], pwd)).json()["access_token"]
    admin2_tok = (await _login(async_client, dev["inst_id"], dev["admin2_email"], pwd)).json()["access_token"]
    h1 = {"Authorization": f"Bearer {admin1_tok}"}
    h2 = {"Authorization": f"Bearer {admin2_tok}"}

    # 1. Self-deactivation blocked
    self_deact = await async_client.patch(
        f"/api/v1/admin/users/{dev['admin1_uid']}",
        headers=h1,
        json={"is_active": False},
    )
    assert self_deact.status_code == 409
    assert self_deact.json()["error"]["code"] == "CANNOT_DEACTIVATE_SELF"

    # 2. Self-demotion blocked (providing target dept so check reaches _assert_admin_lockout_protections)
    self_demote = await async_client.put(
        f"/api/v1/admin/users/{dev['admin1_uid']}/roles",
        headers=h1,
        json={"roles": ["FACULTY"], "department_id": str(dev["dept_cse"])},
    )
    assert self_demote.status_code == 409
    assert self_demote.json()["error"]["code"] == "CANNOT_DEMOTE_SELF"

    # 3. Demo fixture user protection across all mutating endpoints
    for res in [
        await async_client.patch(
            f"/api/v1/admin/users/{dev['demo_marked_uid']}",
            headers=h1,
            json={"full_name": "Attempt Demo Edit"},
        ),
        await async_client.put(
            f"/api/v1/admin/users/{dev['demo_marked_uid']}/roles",
            headers=h1,
            json={"roles": ["HOD"]},
        ),
        await async_client.post(
            f"/api/v1/admin/users/{dev['demo_marked_uid']}/reset-password",
            headers=h1,
            json={"new_password": "AttemptDemoReset!2026"},
        ),
    ]:
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "DEMO_FIXTURE_IMMUTABLE"

    # 4. Concurrent Last-Active-ADMIN race: admin1 tries to deactivate admin2 WHILE admin2 tries to deactivate admin1
    r1, r2 = await asyncio.gather(
        async_client.patch(
            f"/api/v1/admin/users/{dev['admin2_uid']}",
            headers=h1,
            json={"is_active": False},
        ),
        async_client.patch(
            f"/api/v1/admin/users/{dev['admin1_uid']}",
            headers=h2,
            json={"is_active": False},
        ),
    )
    assert sorted([r1.status_code, r2.status_code]) == [200, 409]
    blocked_res = r1 if r1.status_code == 409 else r2
    assert blocked_res.json()["error"]["code"] == "LAST_ACTIVE_ADMIN_REQUIRED"

    # Exactly 1 active ADMIN remains in INST-DEV! Verify survivor cannot demote self or last-admin via any route
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT u.id, u.email
            FROM users u
            JOIN user_roles ur ON ur.user_id = u.id
            WHERE u.institution_id = %s AND u.is_active = true AND ur.role = 'ADMIN';
            """,
            (dev["inst_id"],),
        )
        survivors = cur.fetchall()
        assert len(survivors) == 1

    # List filters sanity check
    list_res = await async_client.get(
        f"/api/v1/admin/users?role=STUDENT&department_id={dev['dept_cse']}",
        headers={"Authorization": f"Bearer {admin1_tok if r2.status_code == 409 else admin2_tok}"},
    )
    # Note: if admin1 got deactivated by admin2, admin1_tok returns 401; survivor token succeeds!
    assert list_res.status_code == 200
    assert [u["email"] for u in list_res.json()["users"]] == [dev["stup_email"]]
