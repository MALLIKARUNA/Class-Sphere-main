"""
Test Suite 36: Stage 7 — Governance & Audit (Mode B Architecture).

Verifies:
1. RBAC (`401` unauthenticated, `403` STUDENT/FACULTY/HOD) & strict cross-tenant RLS isolation.
2. Live PostgreSQL `aclexplode` catalog privilege inspection (`PUBLIC` = 0, `classsphere_app` = INSERT/SELECT only,
   FORCE RLS) and runtime DML denials (`UPDATE`/`DELETE`/`TRUNCATE` -> `42501`) across all three audit tables.
3. Mode B Strict Unscoped-Actor Rule across ALL `/admin/users*` endpoints + `PATCH /admin/institution`,
   plus all 7 department/role transition permutations and preservation of department-scoped producers.
4. Transaction rollback atomicity, `ON DELETE RESTRICT` foreign-key protection, and concurrent append safety.
5. Legacy `:` seed compatibility (zero false outage on `INST-DEMO` CSE + HOD `chain_valid` verification),
   canonical JSON `report_metadata` tampering detection, and disallowed legacy format rejection in `institution_audit_ledger`.
6. Immutable historical actor snapshots (surviving subsequent user profile mutations) without silent user backfill,
   plus explicit exclusion of `biometric_consent_audit_logs`.
7. Bounded cursor pagination (`next` / `prev`), microsecond tie-breaking across ledgers, live-insert handling,
   malformed cursor / large offset (`> 500`) rejections, and attendance-override audit feed filtering.
8. Migration `0014` offline `--sql` and online `DO $$` downgrade guard aborting on non-empty audit tables.
9. Complete `INST-DEMO` baseline preservation.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import subprocess
import sys
import uuid

import psycopg
import pytest
from psycopg import errors as pg_errors

from app.core.config import settings
from app.core.database import AsyncSessionLocal, set_tenant_context
from app.core.dependencies import AuthenticatedUser
from app.core.security import get_password_hash
from app.schemas.admin_audit import AdminAuditVerifyRequest
from app.services import admin_audit_service, admin_service, audit_ledger_service, portal_service
from app.services.auth_service import DEV_INSTITUTION_ID
from tests.conftest import purge_institution_records

_DEV_INST_CODE = "INST-DEV"
_FOREIGN_INST_CODE = "FOREIGN-AUD"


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
def stage7_audit_fixture(migrator_conn):
    suffix = uuid.uuid4().hex[:8].upper()
    pwd = "AuditPass!2026"
    pwd_hash = get_password_hash(pwd)

    dev_inst_id = DEV_INSTITUTION_ID
    dev_dept_cse = uuid.uuid4()
    dev_dept_ece = uuid.uuid4()

    dev_admin_uid = uuid.uuid4()
    dev_hod_uid = uuid.uuid4()
    dev_fac_unprof_uid = uuid.uuid4()
    dev_stu_uid = uuid.uuid4()

    dev_hod_pid = uuid.uuid4()
    dev_stu_pid = uuid.uuid4()
    dev_batch_cse = uuid.uuid4()
    dev_sec_cse = uuid.uuid4()
    dev_subj_cse = uuid.uuid4()
    dev_room_cse = uuid.uuid4()
    dev_tt_cse = uuid.uuid4()
    dev_slot_cse = uuid.uuid4()
    dev_sess_cse = uuid.uuid4()
    dev_att_sess_cse = uuid.uuid4()
    dev_att_rec_cse = uuid.uuid4()
    dev_override_cse_id = uuid.uuid4()

    foreign_inst_id = uuid.uuid4()
    foreign_dept_id = uuid.uuid4()
    foreign_admin_uid = uuid.uuid4()

    with migrator_conn.cursor() as cur:
        cur.execute("DELETE FROM biometric_consent_audit_logs WHERE institution_id IN (%s, %s);", (dev_inst_id, foreign_inst_id))
        purge_institution_records(cur, _DEV_INST_CODE)
        purge_institution_records(cur, _FOREIGN_INST_CODE)

        # 1. DEV Institution + CSE, ECE
        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, %s, 'Stage 7 Dev Institution', %s, 'Asia/Kolkata', true);
            """,
            (dev_inst_id, _DEV_INST_CODE, f"audit-dev.{suffix.lower()}.classsphere.edu"),
        )
        cur.execute(
            """
            INSERT INTO departments (id, institution_id, code, name, is_active)
            VALUES
                (%s, %s, 'CSE', 'Computer Science & Engineering', true),
                (%s, %s, 'ECE', 'Electronics & Communication', true);
            """,
            (dev_dept_cse, dev_inst_id, dev_dept_ece, dev_inst_id),
        )

        admin_email = f"audit.admin.{suffix.lower()}@dev.edu"
        hod_email = f"audit.hod.{suffix.lower()}@dev.edu"
        fac_email = f"audit.fac.{suffix.lower()}@dev.edu"
        stu_email = f"audit.stu.{suffix.lower()}@dev.edu"

        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES
                (%s, %s, NULL, %s, 'Original Admin Actor', %s, true, false),
                (%s, %s, %s, %s, 'Dr. Dev HOD', %s, true, false),
                (%s, %s, %s, %s, 'Unprofiled Faculty Member', %s, true, false),
                (%s, %s, %s, %s, 'Dev Student', %s, true, false);
            """,
            (
                dev_admin_uid, dev_inst_id, admin_email, pwd_hash,
                dev_hod_uid, dev_inst_id, dev_dept_cse, hod_email, pwd_hash,
                dev_fac_unprof_uid, dev_inst_id, dev_dept_cse, fac_email, pwd_hash,
                dev_stu_uid, dev_inst_id, dev_dept_cse, stu_email, pwd_hash,
            ),
        )
        cur.execute(
            """
            INSERT INTO user_roles (user_id, role)
            VALUES (%s, 'ADMIN'), (%s, 'HOD'), (%s, 'FACULTY'), (%s, 'FACULTY'), (%s, 'STUDENT');
            """,
            (dev_admin_uid, dev_hod_uid, dev_hod_uid, dev_fac_unprof_uid, dev_stu_uid),
        )

        cur.execute(
            """
            INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours, is_active)
            VALUES (%s, %s, %s, %s, 'HOD', 16, true);
            """,
            (dev_hod_pid, dev_hod_uid, dev_dept_cse, f"FAC-{suffix}"),
        )
        cur.execute(
            "INSERT INTO academic_batches (id, department_id, name, start_year, end_year, is_active) VALUES (%s, %s, 'Batch 2026-2030', 2026, 2030, true);",
            (dev_batch_cse, dev_dept_cse),
        )
        cur.execute(
            "INSERT INTO sections (id, department_id, batch_id, name, is_active) VALUES (%s, %s, %s, 'CSE-A', true);",
            (dev_sec_cse, dev_dept_cse, dev_batch_cse),
        )
        cur.execute(
            "INSERT INTO subjects (id, department_id, code, name, credits, is_active) VALUES (%s, %s, 'CS701', 'Governance Systems', 4, true);",
            (dev_subj_cse, dev_dept_cse),
        )
        cur.execute(
            "INSERT INTO classrooms (id, department_id, room_number, building, floor, desk_capacity, has_camera, is_active) VALUES (%s, %s, 'A-101', 'Main', 1, 60, true, true);",
            (dev_room_cse, dev_dept_cse),
        )
        cur.execute(
            """
            INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status)
            VALUES (%s, %s, %s, %s, 'AUD-01', %s, 'ACTIVE');
            """,
            (dev_stu_pid, dev_stu_uid, dev_dept_cse, dev_sec_cse, f"ENR-AUD-{suffix}"),
        )
        cur.execute(
            """
            INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status, created_by_user_id)
            VALUES (%s, %s, 1, 'Fall 2026', 'DRAFT', %s);
            """,
            (dev_tt_cse, dev_dept_cse, dev_hod_uid),
        )
        cur.execute(
            """
            INSERT INTO timetable_slots (id, department_id, timetable_version_id, day_of_week, slot_minutes, subject_id, section_id, room_id, faculty_id)
            VALUES (%s, %s, %s, 'MONDAY', '[540,600)'::int4range, %s, %s, %s, %s);
            """,
            (dev_slot_cse, dev_dept_cse, dev_tt_cse, dev_subj_cse, dev_sec_cse, dev_room_cse, dev_hod_pid),
        )
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture, started_at)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'COMPLETED', false, CURRENT_TIMESTAMP);
            """,
            (dev_sess_cse, dev_dept_cse, dev_slot_cse, dev_hod_pid, dev_room_cse),
        )
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES (%s, %s, %s, 1, 0, 0, 1, true);
            """,
            (dev_att_sess_cse, dev_dept_cse, dev_sess_cse),
        )
        cur.execute(
            """
            INSERT INTO attendance_records (id, attendance_session_id, student_id, status, confidence_score, manual_override)
            VALUES (%s, %s, %s, 'PRESENT', 0.9600, true);
            """,
            (dev_att_rec_cse, dev_att_sess_cse, dev_stu_pid),
        )
        cur.execute(
            """
            INSERT INTO attendance_verification_audits (id, attendance_record_id, actor_user_id, old_status, new_status, reason)
            VALUES (%s, %s, %s, 'UNVERIFIED', 'PRESENT', 'Verified face near back row');
            """,
            (dev_override_cse_id, dev_att_rec_cse, dev_hod_uid),
        )
        cur.execute(
            """
            INSERT INTO biometric_consent_audit_logs (institution_id, department_id, student_id, actor_user_id, action, consent_version, model_name)
            VALUES (%s, %s, %s, %s, 'CONSENT_AND_REGISTER', 'v1.0', 'arcface_r50');
            """,
            (dev_inst_id, dev_dept_cse, dev_stu_pid, dev_stu_uid),
        )

        # 2. Foreign Tenant
        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, %s, 'Foreign Audit University', %s, 'UTC', true);
            """,
            (foreign_inst_id, _FOREIGN_INST_CODE, f"foreign-aud.{suffix.lower()}.classsphere.edu"),
        )
        cur.execute(
            "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'BIO', 'Biology', true);",
            (foreign_dept_id, foreign_inst_id),
        )
        foreign_admin_email = f"foreign.admin.{suffix.lower()}@foreign.edu"
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, NULL, %s, 'Foreign Admin', %s, true, false);
            """,
            (foreign_admin_uid, foreign_inst_id, foreign_admin_email, pwd_hash),
        )
        cur.execute(
            "INSERT INTO user_roles (user_id, role) VALUES (%s, 'ADMIN');",
            (foreign_admin_uid,),
        )

    try:
        yield {
            "suffix": suffix,
            "password": pwd,
            "dev": {
                "inst_id": dev_inst_id,
                "dept_cse": dev_dept_cse,
                "dept_ece": dev_dept_ece,
                "admin_uid": dev_admin_uid,
                "admin_email": admin_email,
                "hod_uid": dev_hod_uid,
                "hod_email": hod_email,
                "fac_uid": dev_fac_unprof_uid,
                "fac_email": fac_email,
                "stu_uid": dev_stu_uid,
                "stu_email": stu_email,
                "tt_cse": dev_tt_cse,
                "override_id": dev_override_cse_id,
            },
            "foreign": {
                "inst_id": foreign_inst_id,
                "dept_id": foreign_dept_id,
                "admin_uid": foreign_admin_uid,
                "admin_email": foreign_admin_email,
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


@pytest.mark.asyncio
async def test_stage7_rbac_and_cross_tenant_rls_isolation(async_client, app_conn, migrator_conn, stage7_audit_fixture):
    dev = stage7_audit_fixture["dev"]
    foreign = stage7_audit_fixture["foreign"]
    pwd = stage7_audit_fixture["password"]

    # 1. Unauthenticated -> 401
    for method, path in [
        ("GET", "/api/v1/admin/audit/events"),
        ("GET", "/api/v1/admin/audit/ledgers"),
        ("POST", "/api/v1/admin/audit/verify"),
        ("GET", "/api/v1/admin/audit/attendance-overrides"),
    ]:
        r = await async_client.request(method, path, json={} if method == "POST" else None)
        assert r.status_code == 401

    # 2. Non-ADMIN roles -> 403
    for email, sel_role in [
        (dev["stu_email"], None),
        (dev["fac_email"], None),
        (dev["hod_email"], "HOD"),
    ]:
        tok = (await _login(async_client, dev["inst_id"], email, pwd, selected_role=sel_role)).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}
        assert (await async_client.get("/api/v1/admin/audit/events", headers=h)).status_code == 403
        assert (await async_client.get("/api/v1/admin/audit/ledgers", headers=h)).status_code == 403
        assert (await async_client.post("/api/v1/admin/audit/verify", headers=h, json={})).status_code == 403
        assert (await async_client.get("/api/v1/admin/audit/attendance-overrides", headers=h)).status_code == 403

    dev_tok = (await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)).json()["access_token"]
    fgn_tok = (await _login(async_client, foreign["inst_id"], foreign["admin_email"], pwd)).json()["access_token"]
    dev_h = {"Authorization": f"Bearer {dev_tok}"}
    fgn_h = {"Authorization": f"Bearer {fgn_tok}"}

    # Generate one DEV event so DEV has records while FOREIGN stays empty
    patch_res = await async_client.patch("/api/v1/admin/institution", headers=dev_h, json={"name": "Stage 7 RBAC Renamed"})
    assert patch_res.status_code == 200
    assert patch_res.json()["institution_audit_recorded"] is True

    # 3. Foreign department_id returns 404 DEPARTMENT_NOT_FOUND
    r_fdept = await async_client.get(f"/api/v1/admin/audit/events?department_id={foreign['dept_id']}", headers=dev_h)
    assert r_fdept.status_code == 404
    assert r_fdept.json()["error"]["code"] == "DEPARTMENT_NOT_FOUND"

    r_fver = await async_client.post(
        "/api/v1/admin/audit/verify",
        headers=dev_h,
        json={"target_scope": "DEPARTMENT", "department_id": str(foreign["dept_id"])},
    )
    assert r_fver.status_code == 404

    r_fov = await async_client.get(
        f"/api/v1/admin/audit/attendance-overrides?department_id={foreign['dept_id']}",
        headers=dev_h,
    )
    assert r_fov.status_code == 404

    # 4. Foreign ADMIN cannot see DEV records
    f_events = (await async_client.get("/api/v1/admin/audit/events", headers=fgn_h)).json()
    assert f_events["total_count"] == 0
    assert f_events["events"] == []

    # 5. Direct classsphere_app PostgreSQL RLS & composite FK enforcement
    with app_conn.cursor() as cur:
        # Foreign tenant SELECT hides DEV rows
        cur.execute("SELECT set_config('app.current_tenant_id', %s, true);", (str(foreign["inst_id"]),))
        cur.execute("SELECT set_config('app.current_user_role', 'ADMIN', true);")
        cur.execute("SELECT COUNT(*) AS cnt FROM institution_audit_ledger WHERE institution_id = %s;", (dev["inst_id"],))
        assert cur.fetchone()["cnt"] == 0

        # Non-ADMIN role denied SELECT
        cur.execute("SELECT set_config('app.current_tenant_id', %s, true);", (str(dev["inst_id"]),))
        cur.execute("SELECT set_config('app.current_user_role', 'HOD', true);")
        cur.execute("SELECT COUNT(*) AS cnt FROM institution_audit_ledger;")
        assert cur.fetchone()["cnt"] == 0

        # Non-ADMIN role denied INSERT -> 42501 InsufficientPrivilege
        cur.execute("SAVEPOINT sp_non_admin_ins;")
        with pytest.raises(pg_errors.InsufficientPrivilege):
            cur.execute(
                """
                INSERT INTO institution_audit_ledger (
                    institution_id, actor_user_id, actor_email, actor_full_name, actor_role,
                    block_index, previous_hash, payload_hash, ledger_hash, event_type, report_metadata
                )
                VALUES (%s, %s, %s, 'Spoof', 'ADMIN', 99, %s, %s, %s, 'SPOOF', '{}'::jsonb);
                """,
                (dev["inst_id"], dev["admin_uid"], dev["admin_email"], "0" * 64, "a" * 64, "b" * 64),
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_non_admin_ins;")

        # Composite FK blocks cross-tenant target_user_id even when RLS allows ADMIN role (raises 42501 RLS WITH CHECK or 23503 FK)
        cur.execute("SELECT set_config('app.current_tenant_id', %s, true);", (str(dev["inst_id"]),))
        cur.execute("SELECT set_config('app.current_user_role', 'ADMIN', true);")
        cur.execute("SELECT set_config('app.current_user_id', %s, true);", (str(dev["admin_uid"]),))
        cur.execute("SAVEPOINT sp_cross_fk;")
        with pytest.raises((pg_errors.InsufficientPrivilege, pg_errors.ForeignKeyViolation)):
            cur.execute(
                """
                INSERT INTO institution_audit_ledger (
                    institution_id, actor_user_id, actor_email, actor_full_name, actor_role,
                    block_index, previous_hash, payload_hash, ledger_hash, event_type, target_user_id, report_metadata
                )
                VALUES (%s, %s, %s, 'Admin', 'ADMIN', 99, %s, %s, %s, 'CROSS', %s, '{}'::jsonb);
                """,
                (dev["inst_id"], dev["admin_uid"], dev["admin_email"], "0" * 64, "c" * 64, "d" * 64, foreign["admin_uid"]),
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_cross_fk;")

    # 6. ON DELETE RESTRICT FK enforcement prevents deleting referenced institution or actor user
    with psycopg.connect(
        f"host={settings.POSTGRES_SERVER} port={settings.POSTGRES_PORT} dbname={settings.POSTGRES_DB} user={settings.MIGRATOR_USER} password={settings.MIGRATOR_PASSWORD}",
        autocommit=False,
        row_factory=psycopg.rows.dict_row,
    ) as mconn:
        with mconn.cursor() as mcur:
            mcur.execute("SAVEPOINT sp_restrict_user;")
            with pytest.raises((pg_errors.RestrictViolation, pg_errors.ForeignKeyViolation)):
                mcur.execute("DELETE FROM users WHERE id = %s;", (dev["admin_uid"],))
            mcur.execute("ROLLBACK TO SAVEPOINT sp_restrict_user;")

            mcur.execute("SAVEPOINT sp_restrict_inst;")
            with pytest.raises((pg_errors.RestrictViolation, pg_errors.ForeignKeyViolation)):
                mcur.execute("DELETE FROM institutions WHERE id = %s;", (dev["inst_id"],))
            mcur.execute("ROLLBACK TO SAVEPOINT sp_restrict_inst;")
        mconn.rollback()


@pytest.mark.asyncio
async def test_postgresql_append_only_privileges_and_public_acl_across_three_tables(async_client, app_conn, stage7_audit_fixture):
    dev = stage7_audit_fixture["dev"]
    pwd = stage7_audit_fixture["password"]

    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)).json()["access_token"]
    h = {"Authorization": f"Bearer {admin_tok}"}

    # Ensure both ledgers + overrides have at least one record
    await async_client.patch("/api/v1/admin/institution", headers=h, json={"timezone": "UTC"})

    # 1. Verify aclexplode catalog ACLs via DB
    with app_conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                c.relname AS table_name,
                c.relrowsecurity AS rls_enabled,
                c.relforcerowsecurity AS rls_forced,
                pg_get_userbyid(c.relowner) AS owner,
                (
                    SELECT COALESCE(array_agg(DISTINCT g.priv ORDER BY g.priv), ARRAY[]::text[])
                    FROM (
                        SELECT a.privilege_type::text AS priv
                        FROM aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner))) a
                        WHERE a.grantee = 0
                    ) g
                ) AS public_grants,
                (
                    SELECT COALESCE(array_agg(DISTINCT g.priv ORDER BY g.priv), ARRAY[]::text[])
                    FROM (
                        SELECT a.privilege_type::text AS priv
                        FROM aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner))) a
                        WHERE a.grantee <> 0
                          AND pg_get_userbyid(a.grantee) = 'classsphere_app'
                    ) g
                ) AS app_grants
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relname IN ('administrative_audit_ledger', 'institution_audit_ledger', 'attendance_verification_audits')
            ORDER BY c.relname;
            """
        )
        rows = {r["table_name"]: r for r in cur.fetchall()}
        assert set(rows.keys()) == {
            "administrative_audit_ledger",
            "institution_audit_ledger",
            "attendance_verification_audits",
        }
        for tname, info in rows.items():
            assert info["rls_enabled"] is True, tname
            assert info["rls_forced"] is True, tname
            assert info["owner"] == "classsphere_migrator", tname
            assert info["public_grants"] == [], tname
            assert sorted(info["app_grants"]) == ["INSERT", "SELECT"], tname

        # 2. Verify runtime DML denials (UPDATE / DELETE / TRUNCATE -> InsufficientPrivilege 42501)
        cur.execute("SELECT set_config('app.current_tenant_id', %s, true);", (str(dev["inst_id"]),))
        cur.execute("SELECT set_config('app.current_department_id', %s, true);", (str(dev["dept_cse"]),))
        cur.execute("SELECT set_config('app.current_user_id', %s, true);", (str(dev["admin_uid"]),))
        cur.execute("SELECT set_config('app.current_user_role', 'ADMIN', true);")

        dml_checks = [
            "UPDATE institution_audit_ledger SET event_type = 'TAMPERED';",
            "DELETE FROM institution_audit_ledger;",
            "TRUNCATE institution_audit_ledger;",
            "UPDATE administrative_audit_ledger SET ledger_hash = '0';",
            "DELETE FROM administrative_audit_ledger;",
            "TRUNCATE administrative_audit_ledger;",
            "UPDATE attendance_verification_audits SET reason = 'TAMPERED';",
            "DELETE FROM attendance_verification_audits;",
            "TRUNCATE attendance_verification_audits;",
        ]
        for idx, stmt in enumerate(dml_checks):
            sp = f"sp_dml_{idx}"
            cur.execute(f"SAVEPOINT {sp};")
            with pytest.raises(pg_errors.InsufficientPrivilege):
                cur.execute(stmt)
            cur.execute(f"ROLLBACK TO SAVEPOINT {sp};")

    # 3. GET /admin/audit/ledgers reports identical verified privilege_posture
    led_res = await async_client.get("/api/v1/admin/audit/ledgers", headers=h)
    assert led_res.status_code == 200
    posture = {p["table_name"]: p for p in led_res.json()["privilege_posture"]}
    assert len(posture) == 3
    assert all(p["append_only_verified"] is True for p in posture.values())


@pytest.mark.asyncio
async def test_mode_b_strict_unscoped_actor_audit_matrix_and_seven_transitions(async_client, migrator_conn, stage7_audit_fixture):
    dev = stage7_audit_fixture["dev"]
    pwd = stage7_audit_fixture["password"]
    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)).json()["access_token"]
    h = {"Authorization": f"Bearer {admin_tok}"}

    def _counts():
        with migrator_conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM institution_audit_ledger WHERE institution_id = %s;", (dev["inst_id"],))
            inst_c = cur.fetchone()["c"]
            cur.execute("SELECT COUNT(*) AS c FROM administrative_audit_ledger WHERE department_id IN (%s, %s);", (dev["dept_cse"], dev["dept_ece"]))
            dept_c = cur.fetchone()["c"]
            return inst_c, dept_c

    c0_i, c0_d = _counts()

    # A. PATCH /admin/institution -> INST +1, DEPT +0; no-op -> +0, +0
    r_inst = await async_client.patch("/api/v1/admin/institution", headers=h, json={"name": "Mode B Campus"})
    assert r_inst.status_code == 200
    assert r_inst.json()["institution_audit_recorded"] is True
    assert r_inst.json()["audit_scope"] == "INSTITUTION"
    assert _counts() == (c0_i + 1, c0_d)

    r_inst_noop = await async_client.patch("/api/v1/admin/institution", headers=h, json={"name": "Mode B Campus"})
    assert r_inst_noop.status_code == 200
    assert r_inst_noop.json()["institution_audit_recorded"] is False
    assert r_inst_noop.json()["audit_scope"] == "NONE"
    assert _counts() == (c0_i + 1, c0_d)

    # B. POST /admin/users (dept-scoped STUDENT + unscoped ADMIN) -> BOTH exclusively INST ledger
    r_u_stu = await async_client.post(
        "/api/v1/admin/users",
        headers=h,
        json={
            "email": f"modeb.stu.{stage7_audit_fixture['suffix'].lower()}@dev.edu",
            "full_name": "Mode B Student",
            "password": "UserPass!2026",
            "roles": ["STUDENT"],
            "department_id": str(dev["dept_ece"]),
        },
    )
    assert r_u_stu.status_code == 201
    b_stu = r_u_stu.json()
    assert b_stu["audit_recorded"] is False
    assert b_stu["audit_block_index"] is None
    assert b_stu["institution_audit_recorded"] is True
    assert b_stu["audit_scope"] == "INSTITUTION"
    assert _counts() == (c0_i + 2, c0_d)

    r_u_adm = await async_client.post(
        "/api/v1/admin/users",
        headers=h,
        json={
            "email": f"modeb.adm.{stage7_audit_fixture['suffix'].lower()}@dev.edu",
            "full_name": "Mode B Second Admin",
            "password": "AdminPass!2026",
            "roles": ["ADMIN"],
        },
    )
    assert r_u_adm.status_code == 201
    sec_admin_id = r_u_adm.json()["id"]
    assert r_u_adm.json()["institution_audit_recorded"] is True
    assert _counts() == (c0_i + 3, c0_d)

    # C. All 7 Department & Role transitions on unprofiled faculty (`fac_uid` starts FACULTY in CSE) and `sec_admin_id`
    # 1. Dept A -> Dept B (CSE -> ECE)
    t1 = await async_client.patch(f"/api/v1/admin/users/{dev['fac_uid']}", headers=h, json={"department_id": str(dev["dept_ece"])})
    assert t1.status_code == 200
    assert t1.json()["audit_recorded"] is False and t1.json()["institution_audit_recorded"] is True
    assert _counts() == (c0_i + 4, c0_d)

    # 2a. Invalid Dept -> NULL while remaining FACULTY -> 409 + 0 writes
    t2_bad = await async_client.patch(f"/api/v1/admin/users/{dev['fac_uid']}", headers=h, json={"department_id": None})
    assert t2_bad.status_code == 409
    assert _counts() == (c0_i + 4, c0_d)

    # 2b. Dept -> NULL via Dept role -> ADMIN (Case 4 + Case 2)
    t4 = await async_client.put(
        f"/api/v1/admin/users/{dev['fac_uid']}/roles",
        headers=h,
        json={"roles": ["ADMIN"], "department_id": None},
    )
    assert t4.status_code == 200
    assert t4.json()["department_id"] is None
    assert t4.json()["audit_recorded"] is False and t4.json()["institution_audit_recorded"] is True
    assert _counts() == (c0_i + 5, c0_d)

    # 3. Attempting ADMIN + HOD combined is rejected 422 -> 0 writes; valid NULL -> Dept transitions sec_admin_id to [HOD] in CSE
    t3_invalid = await async_client.put(
        f"/api/v1/admin/users/{sec_admin_id}/roles",
        headers=h,
        json={"roles": ["ADMIN", "HOD"], "department_id": str(dev["dept_cse"])},
    )
    assert t3_invalid.status_code == 422
    assert _counts() == (c0_i + 5, c0_d)

    t3 = await async_client.put(
        f"/api/v1/admin/users/{sec_admin_id}/roles",
        headers=h,
        json={"roles": ["HOD"], "department_id": str(dev["dept_cse"])},
    )
    assert t3.status_code == 200
    assert t3.json()["department_id"] == str(dev["dept_cse"])
    assert t3.json()["institution_audit_recorded"] is True
    assert _counts() == (c0_i + 6, c0_d)

    # Valid Dept -> NULL while transitioning HOD CSE -> ADMIN NULL
    t2_ok = await async_client.put(
        f"/api/v1/admin/users/{sec_admin_id}/roles",
        headers=h,
        json={"roles": ["ADMIN"], "department_id": None},
    )
    assert t2_ok.status_code == 200
    assert t2_ok.json()["department_id"] is None
    assert _counts() == (c0_i + 7, c0_d)

    # 5. ADMIN -> Dept role ([ADMIN] NULL -> [FACULTY] ECE)
    t5 = await async_client.put(
        f"/api/v1/admin/users/{dev['fac_uid']}/roles",
        headers=h,
        json={"roles": ["FACULTY"], "department_id": str(dev["dept_ece"])},
    )
    assert t5.status_code == 200
    assert t5.json()["roles"] == ["FACULTY"] and t5.json()["department_id"] == str(dev["dept_ece"])
    assert _counts() == (c0_i + 8, c0_d)

    # 6. Same dept with role changes ([FACULTY] ECE -> [HOD, FACULTY] ECE)
    t6 = await async_client.put(
        f"/api/v1/admin/users/{dev['fac_uid']}/roles",
        headers=h,
        json={"roles": ["HOD", "FACULTY"]},
    )
    assert t6.status_code == 200
    assert t6.json()["institution_audit_recorded"] is True
    assert _counts() == (c0_i + 9, c0_d)

    # 7. Same dept metadata/status change + no-op
    t7 = await async_client.patch(f"/api/v1/admin/users/{dev['fac_uid']}", headers=h, json={"full_name": "Updated Fac Mode B"})
    assert t7.status_code == 200 and t7.json()["institution_audit_recorded"] is True
    assert _counts() == (c0_i + 10, c0_d)

    t7_noop = await async_client.patch(f"/api/v1/admin/users/{dev['fac_uid']}", headers=h, json={"full_name": "Updated Fac Mode B"})
    assert t7_noop.status_code == 200 and t7_noop.json()["audit_scope"] == "NONE"
    assert _counts() == (c0_i + 10, c0_d)

    # D. POST /admin/users/{id}/reset-password -> INST +1, DEPT +0
    r_pwd = await async_client.post(
        f"/api/v1/admin/users/{dev['fac_uid']}/reset-password",
        headers=h,
        json={"new_password": "ResetModeBPass!2026"},
    )
    assert r_pwd.status_code == 200
    assert r_pwd.json()["audit_recorded"] is False
    assert r_pwd.json()["institution_audit_recorded"] is True
    assert _counts() == (c0_i + 11, c0_d)

    # E. Department-scoped producers STILL write to administrative_audit_ledger (+0 inst)
    r_dept = await async_client.post(
        "/api/v1/admin/departments",
        headers=h,
        json={"code": "MECH", "name": "Mechanical Engineering", "is_active": True},
    )
    assert r_dept.status_code == 201 and r_dept.json()["audit_block_index"] == 1

    r_batch = await async_client.post(
        "/api/v1/admin/academics/batches",
        headers=h,
        json={
            "department_id": str(dev["dept_cse"]),
            "name": "Batch Mode B",
            "start_year": 2026,
            "end_year": 2030,
        },
    )
    assert r_batch.status_code == 201 and r_batch.json()["audit_block_index"] == 1
    assert _counts() == (c0_i + 11, c0_d + 1)

    # HOD timetable publish also writes to CSE department ledger (+1 dept)
    hod_tok = (await _login(async_client, dev["inst_id"], dev["hod_email"], pwd, selected_role="HOD")).json()["access_token"]
    r_pub = await async_client.post(
        f"/api/v1/hod/timetable/versions/{dev['tt_cse']}/publish",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={"notes": "Stage 7 HOD regression check"},
    )
    assert r_pub.status_code == 200
    assert _counts() == (c0_i + 11, c0_d + 2)


@pytest.mark.asyncio
async def test_atomic_rollback_and_concurrent_institution_ledger_appends(async_client, migrator_conn, stage7_audit_fixture):
    dev = stage7_audit_fixture["dev"]
    pwd = stage7_audit_fixture["password"]

    # 1. Forced rollback after append_institution_ledger_block leaves zero partial rows
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, dev["inst_id"], user_id=dev["admin_uid"], user_role="ADMIN")
            await audit_ledger_service.append_institution_ledger_block(
                session=session,
                institution_id=dev["inst_id"],
                actor_user_id=dev["admin_uid"],
                actor_email=dev["admin_email"],
                actor_full_name="Original Admin Actor",
                actor_role="ADMIN",
                event_type="ROLLBACK_TEST",
                report_metadata={"should": "rollback"},
            )
            await session.rollback()

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS c FROM institution_audit_ledger WHERE institution_id = %s;", (dev["inst_id"],))
        assert cur.fetchone()["c"] == 0

    # 2. 5 concurrent user creates serialize cleanly under advisory xact lock
    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)).json()["access_token"]
    h = {"Authorization": f"Bearer {admin_tok}"}

    async def _create(idx: int):
        return await async_client.post(
            "/api/v1/admin/users",
            headers=h,
            json={
                "email": f"conc.{idx}.{stage7_audit_fixture['suffix'].lower()}@dev.edu",
                "full_name": f"Concurrent User {idx}",
                "password": "ConcPass!2026",
                "roles": ["STUDENT"],
                "department_id": str(dev["dept_cse"]),
            },
        )

    responses = await asyncio.gather(*[_create(i) for i in range(5)])
    assert all(r.status_code == 201 for r in responses)
    block_indices = sorted(r.json()["institution_audit_block_index"] for r in responses)
    assert block_indices == [1, 2, 3, 4, 5]

    verify_res = await async_client.post("/api/v1/admin/audit/verify", headers=h, json={"target_scope": "INSTITUTION"})
    assert verify_res.status_code == 200
    assert verify_res.json()["overall_integrity_ok"] is True
    assert verify_res.json()["results"][0]["modern_verified_blocks"] == 5


@pytest.mark.asyncio
async def test_legacy_compatibility_tamper_detection_and_hod_verification(async_client, migrator_conn, stage7_audit_fixture):
    dev = stage7_audit_fixture["dev"]
    pwd = stage7_audit_fixture["password"]
    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)).json()["access_token"]
    hod_tok = (await _login(async_client, dev["inst_id"], dev["hod_email"], pwd, selected_role="HOD")).json()["access_token"]
    h = {"Authorization": f"Bearer {admin_tok}"}
    hod_h = {"Authorization": f"Bearer {hod_tok}"}

    # Seed unique legacy ':' block #1 into CSE via migrator, then append modern block #2 via service
    leg_payload = hashlib.sha256(f"legacy_dev_block_1_{stage7_audit_fixture['suffix']}".encode("utf-8")).hexdigest()
    leg_hash = audit_ledger_service.legacy_seed_block_hash("0" * 64, leg_payload)
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO administrative_audit_ledger (
                department_id, endorsed_by_user_id, block_index, previous_hash, payload_hash, ledger_hash, report_metadata
            )
            VALUES (%s, %s, 1, %s, %s, %s, %s::jsonb);
            """,
            (
                dev["dept_cse"],
                dev["hod_uid"],
                "0" * 64,
                leg_payload,
                leg_hash,
                json.dumps({"term": "Fall 2026", "block": 1, "endorsed_by": "Dr. Dev HOD"}),
            ),
        )

    async with AsyncSessionLocal() as s:
        async with s.begin():
            await set_tenant_context(s, dev["inst_id"], department_id=dev["dept_cse"], user_id=dev["hod_uid"], user_role="HOD")
            await audit_ledger_service.append_ledger_block(
                session=s,
                department_id=dev["dept_cse"],
                actor_user_id=dev["hod_uid"],
                actor_email=dev["hod_email"],
                actor_full_name="Dr. Dev HOD",
                actor_role="HOD",
                report_metadata={"event": "TIMETABLE_PUBLISHED", "notes": "Modern after legacy"},
            )
            await s.commit()

    # Admin department detail no longer shows false warning on legacy seed blocks
    det = (await async_client.get(f"/api/v1/admin/departments/{dev['dept_cse']}", headers=h)).json()
    assert det["audit_chain_valid"] is True
    assert det["audit_modern_status"] == "VERIFIED"
    assert det["audit_legacy_seed_blocks"] == 1
    assert det["audit_modern_blocks"] == 1

    # HOD audit logs evaluates live chain instead of hardcoding True
    hod_logs = (await async_client.get("/api/v1/hod/audit-logs", headers=hod_h)).json()
    assert hod_logs["chain_valid"] is True
    assert hod_logs["audit_status"] == "VERIFIED"
    assert hod_logs["legacy_seed_blocks"] == 1

    # Strict verify_ledger_chain STILL rejects legacy ':' blocks
    with migrator_conn.cursor() as cur:
        cur.execute("SELECT block_index, previous_hash, payload_hash, ledger_hash FROM administrative_audit_ledger WHERE department_id = %s ORDER BY block_index ASC;", (dev["dept_cse"],))
        raw_blocks = cur.fetchall()
    assert audit_ledger_service.verify_ledger_chain(raw_blocks) is False

    # Now tamper ONLY report_metadata on block #2 in CSE -> BOTH HOD & Admin verify detect PAYLOAD_METADATA_MISMATCH!
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            UPDATE administrative_audit_ledger
            SET report_metadata = '{"event":"TIMETABLE_PUBLISHED","notes":"TAMPERED SILENTLY"}'::jsonb
            WHERE department_id = %s AND block_index = 2;
            """,
            (dev["dept_cse"],),
        )

    hod_tampered = (await async_client.get("/api/v1/hod/audit-logs", headers=hod_h)).json()
    assert hod_tampered["chain_valid"] is False
    assert hod_tampered["audit_status"] == "ANOMALY_DETECTED"

    adm_verify = (await async_client.post("/api/v1/admin/audit/verify", headers=h, json={"target_scope": "DEPARTMENT", "department_id": str(dev["dept_cse"])})).json()
    assert adm_verify["overall_integrity_ok"] is False
    assert any(a["anomaly_code"] == "PAYLOAD_METADATA_MISMATCH" for a in adm_verify["results"][0]["anomalies"])

    ev_feed = (await async_client.get(f"/api/v1/admin/audit/events?scope=DEPARTMENT&department_id={dev['dept_cse']}", headers=h)).json()
    formats_by_idx = {e["block_index"]: e["block_format"] for e in ev_feed["events"]}
    assert formats_by_idx[1] == "LEGACY_SEED"
    assert formats_by_idx[2] == "ANOMALY"

    # Also test institution_audit_ledger tampering + disallowed legacy format detection
    await async_client.patch("/api/v1/admin/institution", headers=h, json={"name": "Before Inst Tamper"})
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            UPDATE institution_audit_ledger
            SET report_metadata = '{"tampered": true}'::jsonb
            WHERE institution_id = %s AND block_index = 1;
            """,
            (dev["inst_id"],),
        )
        # Insert legacy ':' block as block #2 into institution_audit_ledger (prohibited!)
        cur.execute("SELECT ledger_hash FROM institution_audit_ledger WHERE institution_id = %s AND block_index = 1;", (dev["inst_id"],))
        b1_hash = cur.fetchone()["ledger_hash"]
        fake_leg_pay = hashlib.sha256(b"fake").hexdigest()
        fake_leg_hash = audit_ledger_service.legacy_seed_block_hash(b1_hash, fake_leg_pay)
        cur.execute(
            """
            INSERT INTO institution_audit_ledger (
                institution_id, actor_user_id, actor_email, actor_full_name, actor_role,
                block_index, previous_hash, payload_hash, ledger_hash, event_type, report_metadata
            )
            VALUES (%s, %s, %s, 'Legacy Inject', 'ADMIN', 2, %s, %s, %s, 'LEGACY_INJECT', '{}'::jsonb);
            """,
            (dev["inst_id"], dev["admin_uid"], dev["admin_email"], b1_hash, fake_leg_pay, fake_leg_hash),
        )

    inst_ver = (await async_client.post("/api/v1/admin/audit/verify", headers=h, json={"target_scope": "INSTITUTION"})).json()
    assert inst_ver["overall_integrity_ok"] is False
    codes = {a["anomaly_code"] for a in inst_ver["results"][0]["anomalies"]}
    assert "PAYLOAD_METADATA_MISMATCH" in codes
    assert "NON_LEGACY_SEED_BLOCK" in codes


@pytest.mark.asyncio
async def test_historical_actor_snapshot_immutability_and_biometric_exclusion(async_client, migrator_conn, stage7_audit_fixture):
    dev = stage7_audit_fixture["dev"]
    pwd = stage7_audit_fixture["password"]
    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)).json()["access_token"]
    h = {"Authorization": f"Bearer {admin_tok}"}

    # 1. Capture modern institution event AND Stage 5 batch event with current admin snapshot
    await async_client.patch("/api/v1/admin/institution", headers=h, json={"name": "Snapshot Name Capture"})
    await async_client.post(
        "/api/v1/admin/academics/batches",
        headers=h,
        json={"department_id": str(dev["dept_ece"]), "name": "Snap Batch", "start_year": 2026, "end_year": 2030},
    )

    # Insert one legacy pre-snapshot department block without actor_snapshot metadata
    with migrator_conn.cursor() as cur:
        meta_no_snap = {"event": "PRE_STAGE7_NO_SNAP"}
        meta_no_snap_json = json.dumps(meta_no_snap, sort_keys=True)
        meta_hash = hashlib.sha256(meta_no_snap_json.encode("utf-8")).hexdigest()
        b_hash = audit_ledger_service.compute_ledger_block_hash("0" * 64, meta_hash, 1)
        cur.execute(
            """
            INSERT INTO administrative_audit_ledger (
                department_id, endorsed_by_user_id, block_index, previous_hash, payload_hash, ledger_hash, report_metadata
            )
            VALUES (%s, %s, 1, %s, %s, %s, %s::jsonb);
            """,
            (dev["dept_cse"], dev["admin_uid"], "0" * 64, meta_hash, b_hash, meta_no_snap_json),
        )
        # Mutate acting admin user's name and email AFTER events occurred
        cur.execute(
            """
            UPDATE users
            SET full_name = 'MUTATED CURRENT NAME', email = %s
            WHERE id = %s;
            """,
            (f"mutated.{stage7_audit_fixture['suffix'].lower()}@dev.edu", dev["admin_uid"]),
        )

    ev_res = await async_client.get("/api/v1/admin/audit/events?scope=ALL", headers=h)
    assert ev_res.status_code == 200
    body = ev_res.json()
    assert body["biometric_consent_excluded"] is True

    by_event = {e["event_type"]: e for e in body["events"]}
    assert "CONSENT_AND_REGISTER" not in by_event

    # Both institution and ECE batch events preserve historical name & email cleanly!
    inst_ev = by_event["INSTITUTION_PROFILE_UPDATED"]
    assert inst_ev["actor_snapshot_status"] == "IMMUTABLE_SNAPSHOT"
    assert inst_ev["historical_actor_name"] == "Original Admin Actor"
    assert inst_ev["historical_actor_email"] == dev["admin_email"]

    ece_ev = by_event["ACADEMIC_BATCH_CREATED"]
    assert ece_ev["actor_snapshot_status"] == "IMMUTABLE_SNAPSHOT"
    assert ece_ev["historical_actor_name"] == "Original Admin Actor"
    assert ece_ev["historical_actor_email"] == dev["admin_email"]

    # Row with NO historical snapshot NEVER silently backfills mutated user name/email!
    nosnap_ev = by_event["PRE_STAGE7_NO_SNAP"]
    assert nosnap_ev["actor_snapshot_status"] == "NO_HISTORICAL_SNAPSHOT"
    assert nosnap_ev["historical_actor_name"] is None
    assert nosnap_ev["historical_actor_email"] is None


@pytest.mark.asyncio
async def test_bounded_cursor_pagination_next_prev_microsecond_ties_and_live_inserts(async_client, migrator_conn, stage7_audit_fixture):
    dev = stage7_audit_fixture["dev"]
    pwd = stage7_audit_fixture["password"]
    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)).json()["access_token"]
    h = {"Authorization": f"Bearer {admin_tok}"}

    # Seed 5 institution blocks + 3 ECE blocks with controlled timestamps (including microsecond tie across tables!)
    tie_ts = datetime(2026, 12, 10, 12, 0, 0, 123456, tzinfo=timezone.utc)
    with migrator_conn.cursor() as cur:
        prev_i = "0" * 64
        for idx in range(1, 6):
            meta = {"event": f"INST_EV_{idx}"}
            mj = json.dumps(meta, sort_keys=True)
            ph = hashlib.sha256(mj.encode("utf-8")).hexdigest()
            lh = audit_ledger_service.compute_ledger_block_hash(prev_i, ph, idx)
            ts = tie_ts if idx == 3 else (tie_ts - timedelta(seconds=(6 - idx) * 10))
            cur.execute(
                """
                INSERT INTO institution_audit_ledger (
                    institution_id, actor_user_id, actor_email, actor_full_name, actor_role,
                    block_index, previous_hash, payload_hash, ledger_hash, event_type, report_metadata, created_at
                )
                VALUES (%s, %s, %s, 'Actor Tie', 'ADMIN', %s, %s, %s, %s, %s, %s::jsonb, %s);
                """,
                (dev["inst_id"], dev["admin_uid"], dev["admin_email"], idx, prev_i, ph, lh, f"INST_EV_{idx}", mj, ts),
            )
            prev_i = lh

        prev_d = "0" * 64
        for idx in range(1, 4):
            meta = {"event": f"DEPT_EV_{idx}", "actor_role": "ADMIN"}
            mj = json.dumps(meta, sort_keys=True)
            ph = hashlib.sha256(mj.encode("utf-8")).hexdigest()
            lh = audit_ledger_service.compute_ledger_block_hash(prev_d, ph, idx)
            ts = tie_ts if idx == 2 else (tie_ts - timedelta(seconds=(5 - idx) * 10))
            cur.execute(
                """
                INSERT INTO administrative_audit_ledger (
                    department_id, endorsed_by_user_id, block_index, previous_hash, payload_hash, ledger_hash, report_metadata, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s);
                """,
                (dev["dept_ece"], dev["admin_uid"], idx, prev_d, ph, lh, mj, ts),
            )
            prev_d = lh

    # 1. Page forward across all 8 items with limit=3 -> zero skips or duplicates
    p1 = (await async_client.get("/api/v1/admin/audit/events?scope=ALL&limit=3", headers=h)).json()
    assert p1["total_count"] == 8 and p1["has_more"] is True and p1["has_prev"] is False
    p2 = (await async_client.get(f"/api/v1/admin/audit/events?scope=ALL&limit=3&cursor={p1['next_cursor']}&direction=next", headers=h)).json()
    assert p2["has_more"] is True and p2["has_prev"] is True
    p3 = (await async_client.get(f"/api/v1/admin/audit/events?scope=ALL&limit=3&cursor={p2['next_cursor']}&direction=next", headers=h)).json()
    assert p3["has_more"] is False and p3["has_prev"] is True and len(p3["events"]) == 2

    all_ids = [e["row_id"] for e in p1["events"] + p2["events"] + p3["events"]]
    assert len(all_ids) == 8 and len(set(all_ids)) == 8

    # 2. Walk Prev back from p2 -> matches p1 cleanly
    back_to_1 = (await async_client.get(f"/api/v1/admin/audit/events?scope=ALL&limit=3&cursor={p2['prev_cursor']}&direction=prev", headers=h)).json()
    assert [e["row_id"] for e in back_to_1["events"]] == [e["row_id"] for e in p1["events"]]
    assert back_to_1["has_prev"] is False

    # 3. Live insert of 2 newer events while holding p2.prev_cursor -> Prev steps up and surfaces newer top items cleanly!
    with migrator_conn.cursor() as cur:
        for idx, prev_hash_in in [(6, prev_i), (7, None)]:
            if prev_hash_in is None:
                cur.execute("SELECT ledger_hash FROM institution_audit_ledger WHERE institution_id = %s AND block_index = 6;", (dev["inst_id"],))
                prev_hash_in = cur.fetchone()["ledger_hash"]
            meta = {"event": f"LIVE_NEW_{idx}"}
            mj = json.dumps(meta, sort_keys=True)
            ph = hashlib.sha256(mj.encode("utf-8")).hexdigest()
            lh = audit_ledger_service.compute_ledger_block_hash(prev_hash_in, ph, idx)
            ts = tie_ts + timedelta(seconds=idx * 10)
            cur.execute(
                """
                INSERT INTO institution_audit_ledger (
                    institution_id, actor_user_id, actor_email, actor_full_name, actor_role,
                    block_index, previous_hash, payload_hash, ledger_hash, event_type, report_metadata, created_at
                )
                VALUES (%s, %s, %s, 'Actor Live', 'ADMIN', %s, %s, %s, %s, %s, %s::jsonb, %s);
                """,
                (dev["inst_id"], dev["admin_uid"], dev["admin_email"], idx, prev_hash_in, ph, lh, f"LIVE_NEW_{idx}", mj, ts),
            )

    prev_after_live = (await async_client.get(f"/api/v1/admin/audit/events?scope=ALL&limit=3&cursor={p2['prev_cursor']}&direction=prev", headers=h)).json()
    assert [e["row_id"] for e in prev_after_live["events"]] == [e["row_id"] for e in p1["events"]]
    assert prev_after_live["has_prev"] is True  # Now the 2 new live items exist above p1!

    top_live = (await async_client.get(f"/api/v1/admin/audit/events?scope=ALL&limit=3&cursor={prev_after_live['prev_cursor']}&direction=prev", headers=h)).json()
    assert [e["event_type"] for e in top_live["events"]] == ["LIVE_NEW_7", "LIVE_NEW_6"]
    assert top_live["has_prev"] is False

    # 4. Guardrails on invalid cursor, large offset > 500, and bad date range
    bad_cur = await async_client.get("/api/v1/admin/audit/events?cursor=not-valid-base64", headers=h)
    assert bad_cur.status_code == 400 and bad_cur.json()["error"]["code"] == "INVALID_PAGINATION_CURSOR"

    big_off = await async_client.get("/api/v1/admin/audit/events?offset=501", headers=h)
    assert big_off.status_code == 400 and big_off.json()["error"]["code"] == "CURSOR_REQUIRED_FOR_LARGE_OFFSET"

    mix_cur = await async_client.get(f"/api/v1/admin/audit/events?offset=5&cursor={p1['next_cursor']}", headers=h)
    assert mix_cur.status_code == 400 and mix_cur.json()["error"]["code"] == "INVALID_PAGINATION_PARAMS"

    bad_rng = await async_client.get("/api/v1/admin/audit/events?date_from=2026-12-10&date_to=2026-12-01", headers=h)
    assert bad_rng.status_code == 400 and bad_rng.json()["error"]["code"] == "INVALID_DATE_RANGE"

    # 5. Attendance overrides bounded feed & filtering
    ov_res = await async_client.get(f"/api/v1/admin/audit/attendance-overrides?department_id={dev['dept_cse']}&actor_search=AUD-01", headers=h)
    assert ov_res.status_code == 200
    assert ov_res.json()["total_count"] == 1
    assert ov_res.json()["overrides"][0]["id"] == str(dev["override_id"])


@pytest.mark.asyncio
async def test_migration_0014_downgrade_aborts_on_non_empty_audit_ledger(async_client, migrator_conn, stage7_audit_fixture):
    dev = stage7_audit_fixture["dev"]
    pwd = stage7_audit_fixture["password"]
    admin_tok = (await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)).json()["access_token"]
    await async_client.patch("/api/v1/admin/institution", headers={"Authorization": f"Bearer {admin_tok}"}, json={"name": "Populate For Downgrade Guard"})

    backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    alembic_exe = os.path.join(os.path.dirname(sys.executable), "alembic.exe")
    if not os.path.exists(alembic_exe):
        alembic_exe = "alembic"

    # 1. Offline SQL check: DO $$ guard appears strictly before DROP TABLE
    off_res = subprocess.run(
        [alembic_exe, "downgrade", "0014:0013", "--sql"],
        cwd=backend_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "RAISE EXCEPTION" in off_res.stdout
    assert off_res.stdout.index("RAISE EXCEPTION") < off_res.stdout.index("DROP TABLE institution_audit_ledger")

    # 2. Online downgrade MUST abort cleanly because institution_audit_ledger is non-empty!
    on_res = subprocess.run(
        [alembic_exe, "downgrade", "0013"],
        cwd=backend_dir,
        capture_output=True,
        text=True,
    )
    assert on_res.returncode != 0
    combined_out = (on_res.stdout + "\n" + on_res.stderr)
    assert "Aborted destructive downgrade 0014 -> 0013" in combined_out

    # Confirm revision stays at 0014 (head) and row survives untouched
    with migrator_conn.cursor() as cur:
        cur.execute("SELECT version_num FROM alembic_version;")
        assert cur.fetchone()["version_num"] == "0014"
        cur.execute("SELECT COUNT(*) AS c FROM institution_audit_ledger WHERE institution_id = %s;", (dev["inst_id"],))
        assert cur.fetchone()["c"] == 1


@pytest.mark.asyncio
async def test_inst_demo_audit_and_baseline_preservation(async_client, migrator_conn, demo_institution_id, demo_department_id):
    with migrator_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS c FROM institutions WHERE code = 'INST-DEMO';")
        assert cur.fetchone()["c"] == 1
        cur.execute("SELECT COUNT(*) AS c FROM departments WHERE institution_id = %s;", (demo_institution_id,))
        assert cur.fetchone()["c"] == 2
        cur.execute("SELECT COUNT(*) AS c FROM users WHERE institution_id = %s;", (demo_institution_id,))
        assert cur.fetchone()["c"] == 99
        cur.execute("SELECT COUNT(*) AS c FROM academic_batches ab JOIN departments d ON d.id = ab.department_id WHERE d.institution_id = %s;", (demo_institution_id,))
        assert cur.fetchone()["c"] == 1
        cur.execute("SELECT COUNT(*) AS c FROM sections s JOIN departments d ON d.id = s.department_id WHERE d.institution_id = %s;", (demo_institution_id,))
        assert cur.fetchone()["c"] == 2
        cur.execute("SELECT COUNT(*) AS c FROM subjects sub JOIN departments d ON d.id = sub.department_id WHERE d.institution_id = %s;", (demo_institution_id,))
        assert cur.fetchone()["c"] == 5
        cur.execute("SELECT COUNT(*) AS c FROM faculty_profiles fp JOIN departments d ON d.id = fp.department_id WHERE d.institution_id = %s;", (demo_institution_id,))
        assert cur.fetchone()["c"] == 5
        cur.execute("SELECT COUNT(*) AS c FROM student_profiles sp JOIN departments d ON d.id = sp.department_id WHERE d.institution_id = %s;", (demo_institution_id,))
        assert cur.fetchone()["c"] == 93
        cur.execute("SELECT COUNT(*) AS c FROM institution_audit_ledger WHERE institution_id = %s;", (demo_institution_id,))
        assert cur.fetchone()["c"] == 0
        cur.execute("SELECT COUNT(*) AS c FROM administrative_audit_ledger WHERE department_id = %s;", (demo_department_id,))
        assert cur.fetchone()["c"] == 3

        # Look up existing seeded HOD user in INST-DEMO for read-only verification
        cur.execute(
            """
            SELECT u.id, u.email, u.full_name, u.department_id
            FROM users u
            JOIN user_roles ur ON ur.user_id = u.id
            WHERE u.institution_id = %s AND ur.role = 'HOD'
            LIMIT 1;
            """,
            (demo_institution_id,),
        )
        demo_hod = cur.fetchone()
        assert demo_hod is not None

    # Read-only service & cryptographic chain checks against INST-DEMO inside rolled-back sessions
    async with AsyncSessionLocal() as session:
        async with session.begin():
            synthetic_demo_admin = AuthenticatedUser(
                id=uuid.uuid4(),
                email="readonly.check@demo.edu",
                full_name="Read-Only Verifier",
                role="ADMIN",
                institution_id=demo_institution_id,
                department_id=None,
                is_active=True,
            )
            await set_tenant_context(
                session,
                demo_institution_id,
                department_id=None,
                user_id=synthetic_demo_admin.id,
                user_role="ADMIN",
            )
            det = await admin_service.get_department_detail(session, synthetic_demo_admin, demo_department_id)
            assert det.audit_blocks_count == 3
            assert det.audit_chain_valid is True
            assert det.audit_modern_status == "LEGACY_ONLY"
            assert det.audit_legacy_seed_blocks == 3
            assert det.audit_modern_blocks == 0

            ver = await admin_audit_service.verify_audit_ledgers(
                session,
                synthetic_demo_admin,
                AdminAuditVerifyRequest(target_scope="ALL"),
            )
            assert ver.overall_integrity_ok is True
            cse_ver = next(r for r in ver.results if r.department_id == demo_department_id)
            assert cse_ver.overall_status == "LEGACY_ONLY"
            assert cse_ver.legacy_seed_blocks == 3
            assert cse_ver.anomaly_blocks == 0

            demo_hod_user = AuthenticatedUser(
                id=demo_hod["id"],
                email=demo_hod["email"],
                full_name=demo_hod["full_name"],
                role="HOD",
                institution_id=demo_institution_id,
                department_id=demo_hod["department_id"],
                is_active=True,
            )
            await set_tenant_context(
                session,
                demo_institution_id,
                department_id=demo_hod["department_id"],
                user_id=demo_hod_user.id,
                user_role="HOD",
            )
            hod_logs = await portal_service.hod_audit_logs(session, demo_hod_user)
            assert hod_logs["chain_valid"] is True
            assert hod_logs["audit_status"] == "LEGACY_ONLY"
            assert hod_logs["legacy_seed_blocks"] == 3
            await session.rollback()
