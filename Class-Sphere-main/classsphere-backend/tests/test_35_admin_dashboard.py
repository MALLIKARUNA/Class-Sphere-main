"""
Test Suite 35: Stage 6 — Institution Admin Dashboard.

Verifies:
1. RBAC & Authentication (`401` unauthenticated, `403` STUDENT/FACULTY/HOD).
2. Strict PostgreSQL tenant & department RLS boundaries (`verified_department_rls_scope`
   invoked for every department query; foreign/INST-DEMO department IDs return `404`;
   foreign tenant entities never leak into INST-DEV dashboard).
3. Distinct user counting (`COUNT(DISTINCT user.id)` across multi-role accounts),
   account `is_active` vs academic profile status separation, and Stage 5-aligned
   unprovisioned-account accuracy.
4. Clear distinction between `attendance_capture_rate` and `student_attendance_percentage`,
   `PRESENT`/`LATE`/`UNVERIFIED`/`ABSENT` distributions, live + historical trends,
   safety/dispute watch items, and biometric aggregate-only privacy (no ciphertext/IDs).
5. Audit ledger preservation & bounded window inspection: legacy `:` seed blocks
   handled cleanly (`LEGACY_ONLY`, never reported as outage), modern `|` blocks verified,
   and tampered modern blocks flagged as `ANOMALY_DETECTED`.
6. Full preservation of `INST-DEMO` invariants and clean `INST-DEV` teardown.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import uuid
from zoneinfo import ZoneInfo

import pytest

from app.core.security import get_password_hash
from app.services import admin_dashboard_service, audit_ledger_service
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
def admin_dashboard_fixture(migrator_conn, demo_institution_id, demo_department_id):
    suffix = uuid.uuid4().hex[:8].upper()
    pwd = "AdminDashPass!2026"
    pwd_hash = get_password_hash(pwd)

    dev_code = "INST-DEV"
    dev_inst_id = DEV_INSTITUTION_ID
    dev_domain = f"dev-dash.{suffix.lower()}.classsphere.edu"

    dept_cse_id = uuid.uuid4()
    dept_ece_id = uuid.uuid4()
    dept_arch_id = uuid.uuid4()

    # Users in INST-DEV (7 distinct users across roles/statuses):
    # - 1 unscoped active ADMIN (multi_role=False, dept=None)
    # - 1 active dual-role HOD + FACULTY in CSE (multi_role=True, faculty_profile active=True)
    # - 1 INACTIVE FACULTY account in CSE whose faculty_profile is_active=False
    # - 3 STUDENT accounts in CSE with provisioned profiles (ACTIVE, SUSPENDED, ALUMNI)
    # - 1 unprovisioned active STUDENT account in ECE
    admin_uid = uuid.uuid4()
    dual_hod_fac_uid = uuid.uuid4()
    fac_inactive_acct_uid = uuid.uuid4()
    stu_active_uid = uuid.uuid4()
    stu_suspended_uid = uuid.uuid4()
    stu_alumni_uid = uuid.uuid4()
    stu_unprov_uid = uuid.uuid4()

    fac_dual_pid = uuid.uuid4()
    fac_inactive_pid = uuid.uuid4()
    stu_active_pid = uuid.uuid4()
    stu_suspended_pid = uuid.uuid4()
    stu_alumni_pid = uuid.uuid4()

    batch_cse_id = uuid.uuid4()
    sec_cse_id = uuid.uuid4()
    subj_cse_id = uuid.uuid4()
    room_cam_id = uuid.uuid4()
    room_nocam_id = uuid.uuid4()
    tt_pub_id = uuid.uuid4()

    today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    hist_date_1 = today_ist - timedelta(days=3)
    hist_date_2 = today_ist - timedelta(days=2)
    uncaptured_date = today_ist - timedelta(days=1)

    # Foreign isolated tenant
    foreign_code = f"INST-DSH-F-{suffix[:6]}"
    foreign_inst_id = uuid.uuid4()
    foreign_domain = f"foreign-dash.{suffix.lower()}.classsphere.edu"
    foreign_dept_id = uuid.uuid4()
    foreign_user_uid = uuid.uuid4()
    foreign_batch_id = uuid.uuid4()
    foreign_sec_id = uuid.uuid4()
    foreign_stu_pid = uuid.uuid4()

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT id FROM institutions WHERE code = %s;", (dev_code,))
        assert cur.fetchone() is None, "INST-DEV unexpectedly exists before Stage 6 test."

        cur.execute(
            "SELECT COUNT(*) AS cnt FROM users WHERE institution_id = %s;",
            (demo_institution_id,),
        )
        demo_users_baseline = cur.fetchone()["cnt"]
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM attendance_records ar "
            "JOIN attendance_sessions s ON s.id = ar.attendance_session_id "
            "WHERE s.department_id = %s;",
            (demo_department_id,),
        )
        demo_att_baseline = cur.fetchone()["cnt"]
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM administrative_audit_ledger WHERE department_id = %s;",
            (demo_department_id,),
        )
        demo_ledger_baseline = cur.fetchone()["cnt"]

        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, %s, %s, %s, 'Asia/Kolkata', true);
            """,
            (dev_inst_id, dev_code, "ClassSphere Stage 6 Dev Campus", dev_domain),
        )
        cur.execute(
            """
            INSERT INTO departments (id, institution_id, code, name, is_active)
            VALUES
                (%s, %s, 'CSE', 'Computer Science & Engineering', true),
                (%s, %s, 'ECE', 'Electronics & Communication', true),
                (%s, %s, 'ARCH', 'Architecture (Archived)', false);
            """,
            (dept_cse_id, dev_inst_id, dept_ece_id, dev_inst_id, dept_arch_id, dev_inst_id),
        )

        admin_email = f"admin.{suffix.lower()}@dev.edu"
        hodfac_email = f"hodfac.{suffix.lower()}@dev.edu"
        stu_email = f"stu.act.{suffix.lower()}@dev.edu"

        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES
                (%s, %s, NULL, %s, 'Dev Inst Admin', %s, true, false),
                (%s, %s, %s, %s, 'Dr. Dual HodFaculty', %s, true, false),
                (%s, %s, %s, %s, 'Disabled Faculty Account', %s, false, false),
                (%s, %s, %s, %s, 'Active Student One', %s, true, false),
                (%s, %s, %s, %s, 'Suspended Student Two', %s, true, false),
                (%s, %s, %s, %s, 'Alumni Student Three', %s, false, false),
                (%s, %s, %s, %s, 'Unprovisioned Student Four', %s, true, false);
            """,
            (
                admin_uid, dev_inst_id, admin_email, pwd_hash,
                dual_hod_fac_uid, dev_inst_id, dept_cse_id, hodfac_email, pwd_hash,
                fac_inactive_acct_uid, dev_inst_id, dept_cse_id, f"fac.off.{suffix.lower()}@dev.edu", pwd_hash,
                stu_active_uid, dev_inst_id, dept_cse_id, stu_email, pwd_hash,
                stu_suspended_uid, dev_inst_id, dept_cse_id, f"stu.sus.{suffix.lower()}@dev.edu", pwd_hash,
                stu_alumni_uid, dev_inst_id, dept_cse_id, f"stu.alm.{suffix.lower()}@dev.edu", pwd_hash,
                stu_unprov_uid, dev_inst_id, dept_ece_id, f"stu.unprov.{suffix.lower()}@dev.edu", pwd_hash,
            ),
        )
        cur.execute(
            """
            INSERT INTO user_roles (user_id, role)
            VALUES
                (%s, 'ADMIN'),
                (%s, 'HOD'),
                (%s, 'FACULTY'),
                (%s, 'FACULTY'),
                (%s, 'STUDENT'),
                (%s, 'STUDENT'),
                (%s, 'STUDENT'),
                (%s, 'STUDENT');
            """,
            (
                admin_uid,
                dual_hod_fac_uid,
                dual_hod_fac_uid,
                fac_inactive_acct_uid,
                stu_active_uid,
                stu_suspended_uid,
                stu_alumni_uid,
                stu_unprov_uid,
            ),
        )

        cur.execute(
            """
            INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours, is_active)
            VALUES
                (%s, %s, %s, 'FAC-D01', 'HOD & Professor', 14, true),
                (%s, %s, %s, 'FAC-D02', 'Visiting Lecturer', 8, false);
            """,
            (fac_dual_pid, dual_hod_fac_uid, dept_cse_id, fac_inactive_pid, fac_inactive_acct_uid, dept_cse_id),
        )
        cur.execute(
            """
            INSERT INTO academic_batches (id, department_id, name, start_year, end_year, is_active)
            VALUES (%s, %s, 'Batch 2025-2029', 2025, 2029, true);
            """,
            (batch_cse_id, dept_cse_id),
        )
        cur.execute(
            """
            INSERT INTO sections (id, department_id, batch_id, name, is_active)
            VALUES (%s, %s, %s, 'CSE-A', true);
            """,
            (sec_cse_id, dept_cse_id, batch_cse_id),
        )
        cur.execute(
            """
            INSERT INTO subjects (id, department_id, code, name, credits, is_active)
            VALUES (%s, %s, 'CS601', 'Distributed Systems', 4, true);
            """,
            (subj_cse_id, dept_cse_id),
        )
        cur.execute(
            """
            INSERT INTO classrooms (id, department_id, room_number, building, floor, desk_capacity, has_camera, is_active)
            VALUES
                (%s, %s, 'C-101', 'Block C', 1, 60, true, true),
                (%s, %s, 'C-102', 'Block C', 1, 40, false, true);
            """,
            (room_cam_id, dept_cse_id, room_nocam_id, dept_cse_id),
        )
        cur.execute(
            """
            INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status)
            VALUES
                (%s, %s, %s, %s, '25CS-01', %s, 'ACTIVE'),
                (%s, %s, %s, %s, '25CS-02', %s, 'SUSPENDED'),
                (%s, %s, %s, %s, '25CS-03', %s, 'ALUMNI');
            """,
            (
                stu_active_pid, stu_active_uid, dept_cse_id, sec_cse_id, f"ENR-DSH-1-{suffix}",
                stu_suspended_pid, stu_suspended_uid, dept_cse_id, sec_cse_id, f"ENR-DSH-2-{suffix}",
                stu_alumni_pid, stu_alumni_uid, dept_cse_id, sec_cse_id, f"ENR-DSH-3-{suffix}",
            ),
        )
        cur.execute(
            """
            INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status, published_at, created_by_user_id)
            VALUES (%s, %s, 1, 'Spring 2027', 'PUBLISHED', CURRENT_TIMESTAMP, %s);
            """,
            (tt_pub_id, dept_cse_id, dual_hod_fac_uid),
        )

        # Biometric aggregate-only fixture: 1 REGISTERED active student + 1 REVOKED suspended student
        secret_bytes = b"\x01" * 64
        cur.execute(
            """
            INSERT INTO student_face_registrations (
                institution_id, department_id, student_id, consent_granted, consent_version,
                consented_at, model_name, embedding_dim, embedding_ciphertext,
                encryption_nonce, encryption_key_id, face_quality_score, status
            )
            VALUES
                (%s, %s, %s, true, 'v1.0', CURRENT_TIMESTAMP, 'arcface_r50', 512, %s, %s, 'k-dev-secret-tag', 0.9800, 'REGISTERED'),
                (%s, %s, %s, true, 'v1.0', CURRENT_TIMESTAMP, 'arcface_r50', 512, %s, %s, 'k-dev-secret-tag', 0.9400, 'REVOKED');
            """,
            (
                dev_inst_id, dept_cse_id, stu_active_pid, secret_bytes, b"\x02" * 12,
                dev_inst_id, dept_cse_id, stu_suspended_pid, secret_bytes, b"\x03" * 12,
            ),
        )

        # Conducted sessions = 4; Captured = 3 => attendance_capture_rate = 75.0%
        # Records across 3 captured sessions = 9 (6 PRESENT, 1 LATE, 1 UNVERIFIED, 1 ABSENT) => student_attendance_percentage = 77.8%
        sess_live_id = uuid.uuid4()
        sess_hist1_id = uuid.uuid4()
        sess_hist2_id = uuid.uuid4()
        sess_uncap_id = uuid.uuid4()
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture, started_at)
            VALUES
                (%s, %s, NULL, %s, %s, %s, 'IN_PROGRESS', false, CURRENT_TIMESTAMP),
                (%s, %s, NULL, %s, %s, %s, 'COMPLETED', false, CURRENT_TIMESTAMP - interval '3 days'),
                (%s, %s, NULL, %s, %s, %s, 'COMPLETED', false, CURRENT_TIMESTAMP - interval '2 days'),
                (%s, %s, NULL, %s, %s, %s, 'COMPLETED', false, CURRENT_TIMESTAMP - interval '1 day');
            """,
            (
                sess_live_id, dept_cse_id, fac_dual_pid, room_cam_id, today_ist,
                sess_hist1_id, dept_cse_id, fac_dual_pid, room_cam_id, hist_date_1,
                sess_hist2_id, dept_cse_id, fac_dual_pid, room_cam_id, hist_date_2,
                sess_uncap_id, dept_cse_id, fac_dual_pid, room_nocam_id, uncaptured_date,
            ),
        )
        att_live_id = uuid.uuid4()
        att_hist1_id = uuid.uuid4()
        att_hist2_id = uuid.uuid4()
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES
                (%s, %s, %s, 2, 1, 0, 3, false),
                (%s, %s, %s, 2, 0, 1, 3, true),
                (%s, %s, %s, 2, 0, 0, 3, true);
            """,
            (
                att_live_id, dept_cse_id, sess_live_id,
                att_hist1_id, dept_cse_id, sess_hist1_id,
                att_hist2_id, dept_cse_id, sess_hist2_id,
            ),
        )
        ar_unverified_id = uuid.uuid4()
        cur.execute(
            """
            INSERT INTO attendance_records (id, attendance_session_id, student_id, status, confidence_score, manual_override)
            VALUES
                (%s, %s, %s, 'PRESENT', 0.9700, false),
                (%s, %s, %s, 'LATE', 0.9100, false),
                (%s, %s, %s, 'PRESENT', 0.9600, false),
                (%s, %s, %s, 'PRESENT', 0.9500, false),
                (%s, %s, %s, 'UNVERIFIED', 0.5800, false),
                (%s, %s, %s, 'PRESENT', 0.9550, false),
                (%s, %s, %s, 'PRESENT', 0.9450, false),
                (%s, %s, %s, 'ABSENT', NULL, false),
                (%s, %s, %s, 'PRESENT', 0.9500, false);
            """,
            (
                uuid.uuid4(), att_live_id, stu_active_pid,
                uuid.uuid4(), att_live_id, stu_suspended_pid,
                uuid.uuid4(), att_live_id, stu_alumni_pid,
                uuid.uuid4(), att_hist1_id, stu_active_pid,
                ar_unverified_id, att_hist1_id, stu_suspended_pid,
                uuid.uuid4(), att_hist1_id, stu_alumni_pid,
                uuid.uuid4(), att_hist2_id, stu_active_pid,
                uuid.uuid4(), att_hist2_id, stu_suspended_pid,
                uuid.uuid4(), att_hist2_id, stu_alumni_pid,
            ),
        )

        # Open Alert, Open SOS (in ECE), Pending Dispute
        cur.execute(
            """
            INSERT INTO alerts (id, department_id, class_session_id, alert_code, severity, status, title, description)
            VALUES
                (%s, %s, %s, %s, 'HIGH', 'ACTIVE', 'Camera obstruction detected', 'Partial occlusion near front desk.'),
                (%s, %s, %s, %s, 'LOW', 'RESOLVED', 'Resolved check', 'Cleared.');
            """,
            (
                uuid.uuid4(), dept_cse_id, sess_live_id, f"ALT-DEV-1-{suffix}",
                uuid.uuid4(), dept_cse_id, sess_hist1_id, f"ALT-DEV-2-{suffix}",
            ),
        )
        cur.execute(
            """
            INSERT INTO sos_incidents (id, institution_id, department_id, room_id, reported_by_user_id, incident_code, severity, status, location_description, notes)
            VALUES
                (%s, %s, %s, NULL, %s, %s, 'CRITICAL', 'REPORTED', 'ECE Lab Wing', 'Medical help needed'),
                (%s, %s, %s, %s, %s, %s, 'HIGH', 'CAMPUS_RESOLVED', 'C-101', 'Resolved drill');
            """,
            (
                uuid.uuid4(), dev_inst_id, dept_ece_id, stu_unprov_uid, f"SOS-DEV-1-{suffix}",
                uuid.uuid4(), dev_inst_id, dept_cse_id, room_cam_id, stu_active_uid, f"SOS-DEV-2-{suffix}",
            ),
        )
        cur.execute(
            """
            INSERT INTO attendance_disputes (id, department_id, attendance_record_id, student_id, status, student_reason)
            VALUES (%s, %s, %s, %s, 'SUBMITTED', 'Marked unverified due to camera glare.');
            """,
            (uuid.uuid4(), dept_cse_id, ar_unverified_id, stu_suspended_pid),
        )

        # Audit Ledger:
        # CSE gets 2 MODERN blocks (`|` format with block_index).
        # ECE gets 2 LEGACY_SEED blocks (`:` format matching scripts/seed_portal_demo.py).
        m1_payload = json.dumps({"event": "DEPARTMENT_CREATED", "code": "CSE"}, sort_keys=True)
        m1_phash = hashlib.sha256(m1_payload.encode("utf-8")).hexdigest()
        m1_lhash = audit_ledger_service.compute_ledger_block_hash(
            audit_ledger_service.GENESIS_PREVIOUS_HASH, m1_phash, 1
        )
        m2_payload = json.dumps({"event": "TIMETABLE_PUBLISHED", "term": "Spring 2027"}, sort_keys=True)
        m2_phash = hashlib.sha256(m2_payload.encode("utf-8")).hexdigest()
        m2_lhash = audit_ledger_service.compute_ledger_block_hash(m1_lhash, m2_phash, 2)

        cur.execute(
            """
            INSERT INTO administrative_audit_ledger (id, department_id, endorsed_by_user_id, block_index, previous_hash, payload_hash, ledger_hash, report_metadata, created_at)
            VALUES
                (%s, %s, %s, 1, %s, %s, %s, CAST(%s AS jsonb), CURRENT_TIMESTAMP - interval '2 hours'),
                (%s, %s, %s, 2, %s, %s, %s, CAST(%s AS jsonb), CURRENT_TIMESTAMP - interval '1 hour');
            """,
            (
                uuid.uuid4(), dept_cse_id, admin_uid, audit_ledger_service.GENESIS_PREVIOUS_HASH, m1_phash, m1_lhash, m1_payload,
                uuid.uuid4(), dept_cse_id, dual_hod_fac_uid, m1_lhash, m2_phash, m2_lhash, m2_payload,
            ),
        )

        l_prev = audit_ledger_service.GENESIS_PREVIOUS_HASH
        for blk in (1, 2):
            l_phash = hashlib.sha256(f"legacy_seed_block_{blk}".encode("utf-8")).hexdigest()
            l_lhash = hashlib.sha256(f"{l_prev}:{l_phash}".encode("utf-8")).hexdigest()
            l_meta = json.dumps({"term": "Fall 2026", "block": blk, "endorsed_by": "Legacy Seeder"})
            cur.execute(
                """
                INSERT INTO administrative_audit_ledger (id, department_id, endorsed_by_user_id, block_index, previous_hash, payload_hash, ledger_hash, report_metadata, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, CAST(%s AS jsonb), CURRENT_TIMESTAMP - interval '10 minutes');
                """,
                (uuid.uuid4(), dept_ece_id, admin_uid, blk, l_prev, l_phash, l_lhash, l_meta),
            )
            l_prev = l_lhash

        # Foreign tenant to assert zero leakage
        cur.execute(
            """
            INSERT INTO institutions (id, code, name, domain, timezone, is_active)
            VALUES (%s, %s, 'Foreign Unrelated University', %s, 'UTC', true);
            """,
            (foreign_inst_id, foreign_code, foreign_domain),
        )
        cur.execute(
            """
            INSERT INTO departments (id, institution_id, code, name, is_active)
            VALUES (%s, %s, 'FOR-CS', 'Foreign Computer Science', true);
            """,
            (foreign_dept_id, foreign_inst_id),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, %s, %s, 'Foreign Student User', %s, true, false);
            """,
            (foreign_user_uid, foreign_inst_id, foreign_dept_id, f"foreign.{suffix.lower()}@other.edu", pwd_hash),
        )
        cur.execute(
            "INSERT INTO user_roles (user_id, role) VALUES (%s, 'STUDENT');",
            (foreign_user_uid,),
        )
        cur.execute(
            "INSERT INTO academic_batches (id, department_id, name, start_year, end_year, is_active) VALUES (%s, %s, 'Foreign Batch', 2024, 2028, true);",
            (foreign_batch_id, foreign_dept_id),
        )
        cur.execute(
            "INSERT INTO sections (id, department_id, batch_id, name, is_active) VALUES (%s, %s, %s, 'FOR-A', true);",
            (foreign_sec_id, foreign_dept_id, foreign_batch_id),
        )
        cur.execute(
            """
            INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status)
            VALUES (%s, %s, %s, %s, 'FOR-01', %s, 'ACTIVE');
            """,
            (foreign_stu_pid, foreign_user_uid, foreign_dept_id, foreign_sec_id, f"ENR-FOR-{suffix}"),
        )
        cur.execute(
            """
            INSERT INTO sos_incidents (id, institution_id, department_id, room_id, reported_by_user_id, incident_code, severity, status, location_description, notes)
            VALUES (%s, %s, %s, NULL, %s, %s, 'CRITICAL', 'REPORTED', 'Foreign Campus', 'Foreign secret SOS');
            """,
            (uuid.uuid4(), foreign_inst_id, foreign_dept_id, foreign_user_uid, f"SOS-FOR-{suffix}"),
        )

    migrator_conn.commit()

    fixture = {
        "password": pwd,
        "dev_inst_id": dev_inst_id,
        "dept_cse_id": dept_cse_id,
        "dept_ece_id": dept_ece_id,
        "dept_arch_id": dept_arch_id,
        "admin_email": admin_email,
        "hodfac_email": hodfac_email,
        "stu_email": stu_email,
        "stu_active_pid": stu_active_pid,
        "foreign_inst_id": foreign_inst_id,
        "foreign_dept_id": foreign_dept_id,
        "foreign_code": foreign_code,
        "demo_dept_id": demo_department_id,
        "suffix": suffix,
    }

    try:
        yield fixture
    finally:
        with migrator_conn.cursor() as cur:
            purge_institution_records(cur, dev_code)
            purge_institution_records(cur, foreign_code)
            cur.execute("SELECT id FROM institutions WHERE code = %s;", (dev_code,))
            assert cur.fetchone() is None
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE institution_id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone()["cnt"] == demo_users_baseline
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM attendance_records ar "
                "JOIN attendance_sessions s ON s.id = ar.attendance_session_id "
                "WHERE s.department_id = %s;",
                (demo_department_id,),
            )
            assert cur.fetchone()["cnt"] == demo_att_baseline
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM administrative_audit_ledger WHERE department_id = %s;",
                (demo_department_id,),
            )
            assert cur.fetchone()["cnt"] == demo_ledger_baseline
        migrator_conn.commit()


@pytest.mark.asyncio
async def test_admin_dashboard_rbac_and_cross_tenant_rls_isolation(async_client, admin_dashboard_fixture):
    fx = admin_dashboard_fixture
    pwd = fx["password"]

    # 1. Unauthenticated rejected
    unauth = await async_client.get("/api/v1/admin/dashboard")
    assert unauth.status_code == 401

    # 2. STUDENT, FACULTY, HOD rejected with 403
    for email, role in (
        (fx["stu_email"], "STUDENT"),
        (fx["hodfac_email"], "FACULTY"),
        (fx["hodfac_email"], "HOD"),
    ):
        r = await _login(async_client, fx["dev_inst_id"], email, pwd, selected_role=role)
        assert r.status_code == 200, r.text
        tok = r.json()["access_token"]
        res = await async_client.get(
            "/api/v1/admin/dashboard",
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "INSUFFICIENT_ROLE_PERMISSIONS"

    # 3. Active ADMIN succeeds and foreign/INST-DEMO department_ids return 404
    admin_login = await _login(async_client, fx["dev_inst_id"], fx["admin_email"], pwd)
    assert admin_login.status_code == 200, admin_login.text
    admin_tok = admin_login.json()["access_token"]
    headers = {"Authorization": f"Bearer {admin_tok}"}

    for forbidden_dept in (fx["foreign_dept_id"], fx["demo_dept_id"], uuid.uuid4()):
        r_bad = await async_client.get(
            f"/api/v1/admin/dashboard?department_id={forbidden_dept}",
            headers=headers,
        )
        assert r_bad.status_code == 404
        assert r_bad.json()["error"]["code"] == "DEPARTMENT_NOT_FOUND"

    # 4. Assert zero foreign or INST-DEMO leaks anywhere in JSON response
    ok = await async_client.get("/api/v1/admin/dashboard", headers=headers)
    assert ok.status_code == 200, ok.text
    raw_text = ok.text
    assert "Foreign Unrelated University" not in raw_text
    assert f"SOS-FOR-{fx['suffix']}" not in raw_text
    assert "ClassSphere Demonstration Institute" not in raw_text


@pytest.mark.asyncio
async def test_admin_dashboard_counts_trends_legacy_audit_and_biometric_privacy(
    async_client, admin_dashboard_fixture
):
    fx = admin_dashboard_fixture
    login_res = await _login(async_client, fx["dev_inst_id"], fx["admin_email"], fx["password"])
    assert login_res.status_code == 200
    headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

    # Spy on verified_department_rls_scope to ensure ZERO RLS bypass
    orig_scope = admin_dashboard_service.verified_department_rls_scope
    scoped_depts: list[str] = []

    def tracking_scope(session, institution_id, department_id):
        scoped_depts.append(str(department_id))
        return orig_scope(session, institution_id, department_id)

    admin_dashboard_service.verified_department_rls_scope = tracking_scope
    try:
        resp = await async_client.get("/api/v1/admin/dashboard", headers=headers)
    finally:
        admin_dashboard_service.verified_department_rls_scope = orig_scope

    assert resp.status_code == 200, resp.text
    data = resp.json()

    # All 3 departments in INST-DEV were entered exclusively via verified_department_rls_scope
    assert set(scoped_depts) == {
        str(fx["dept_cse_id"]),
        str(fx["dept_ece_id"]),
        str(fx["dept_arch_id"]),
    }

    assert data["scope_mode"] == "INSTITUTION"
    assert len(data["departments"]) == 3

    kpis = data["kpis"]
    # Departments: 2 active (CSE, ECE), 1 inactive (ARCH); 1 with PUBLISHED timetable (CSE); ECE missing HOD -> 1
    assert kpis["total_departments"] == 3
    assert kpis["active_departments"] == 2
    assert kpis["inactive_departments"] == 1
    assert kpis["departments_with_published_timetable"] == 1
    assert kpis["departments_without_hod"] == 1

    # Distinct users vs roles: 7 distinct users, 5 active, 2 inactive, 1 multi-role (HOD+FACULTY), 1 dept=NULL (ADMIN)
    assert kpis["total_users"] == 7
    assert kpis["active_users"] == 5
    assert kpis["inactive_users"] == 2
    assert kpis["multi_role_users"] == 1
    assert kpis["unassigned_department_users"] == 1
    assert kpis["non_admin_unassigned_users"] == 0
    assert kpis["admin_role_users"] == 1
    assert kpis["hod_role_users"] == 1
    assert kpis["faculty_role_users"] == 2
    assert kpis["student_role_users"] == 4
    assert kpis["active_faculty_role_users"] == 1
    assert kpis["active_student_role_users"] == 3

    # Academic profiles separated cleanly from account status
    assert kpis["total_faculty_profiles"] == 2
    assert kpis["active_faculty_profiles"] == 1
    assert kpis["inactive_faculty_profiles"] == 1
    assert kpis["total_student_profiles"] == 3
    assert kpis["active_student_profiles"] == 1
    assert kpis["suspended_student_profiles"] == 1
    assert kpis["alumni_student_profiles"] == 1

    # Unprovisioned matches Stage 5 (Unprovisioned Student Four in ECE)
    assert kpis["unprovisioned_students"] == 1
    assert kpis["unprovisioned_faculty"] == 0
    assert kpis["unprovisioned_total"] == 1

    # Structure
    assert kpis["active_batches"] == 1
    assert kpis["active_sections"] == 1
    assert kpis["active_subjects"] == 1
    assert kpis["active_classrooms"] == 2
    assert kpis["camera_classrooms"] == 1

    # Attendance Capture Rate (3/4 = 75.0%) vs Student Attendance Percentage (7/9 = 77.8%)
    assert kpis["conducted_sessions"] == 4
    assert kpis["live_sessions_now"] == 1
    assert kpis["sessions_with_attendance"] == 3
    assert kpis["finalized_sessions"] == 2
    assert kpis["attendance_capture_rate"] == 75.0
    assert kpis["sessions_today"] == 1
    assert kpis["sessions_today_captured"] == 1
    assert kpis["today_attendance_capture_rate"] == 100.0
    assert kpis["today_attendance_records"] == 3
    assert kpis["today_student_attendance_percentage"] == 100.0
    assert kpis["total_attendance_records"] == 9
    assert kpis["present_records"] == 6
    assert kpis["late_records"] == 1
    assert kpis["unverified_records"] == 1
    assert kpis["absent_records"] == 1
    assert kpis["student_attendance_percentage"] == 77.8
    assert len(data["attendance_trend"]) == 4
    assert [p["session_date"] for p in data["attendance_trend"]] == sorted(
        p["session_date"] for p in data["attendance_trend"]
    )

    # Safety & Disputes
    assert kpis["open_sos_incidents"] == 1
    assert kpis["total_sos_incidents"] == 2
    assert kpis["open_department_alerts"] == 1
    assert kpis["total_department_alerts"] == 2
    assert kpis["pending_attendance_disputes"] == 1
    assert kpis["total_attendance_disputes"] == 1

    # Biometrics: strictly aggregate coverage, never ciphertext/key IDs/student IDs
    assert kpis["biometric_registered_students"] == 1
    assert kpis["biometric_revoked_students"] == 1
    assert kpis["biometric_coverage_percentage"] == 100.0
    raw_json = resp.text
    assert "k-dev-secret-tag" not in raw_json
    assert "embedding_ciphertext" not in raw_json
    assert "encryption_nonce" not in raw_json

    # Audit Ledger: 2 modern (CSE) + 2 legacy seed (ECE) => VERIFIED overall, zero anomalies
    assert kpis["total_audit_blocks"] == 4
    assert kpis["legacy_seed_blocks_in_sample"] == 2
    assert kpis["modern_blocks_in_sample"] == 2
    assert kpis["modern_verified_blocks_in_sample"] == 2
    assert kpis["modern_anomaly_blocks_in_sample"] == 0
    assert kpis["modern_ledger_status"] == "VERIFIED"

    by_code = {d["code"]: d for d in data["department_breakdown"]}
    assert by_code["CSE"]["audit_modern_status"] == "VERIFIED"
    assert by_code["CSE"]["audit_modern_blocks_in_sample"] == 2
    assert by_code["ECE"]["audit_modern_status"] == "LEGACY_ONLY"
    assert by_code["ECE"]["audit_legacy_seed_blocks_in_sample"] == 2
    assert by_code["ARCH"]["audit_modern_status"] == "EMPTY"

    # Filtered department view (?department_id=ECE) checks single-dept RLS scope + LEGACY_ONLY neutral status
    scoped_depts.clear()
    admin_dashboard_service.verified_department_rls_scope = tracking_scope
    try:
        ece_resp = await async_client.get(
            f"/api/v1/admin/dashboard?department_id={fx['dept_ece_id']}",
            headers=headers,
        )
    finally:
        admin_dashboard_service.verified_department_rls_scope = orig_scope

    assert ece_resp.status_code == 200, ece_resp.text
    assert scoped_depts == [str(fx["dept_ece_id"])]
    ece_data = ece_resp.json()
    assert ece_data["scope_mode"] == "DEPARTMENT"
    assert ece_data["selected_department_code"] == "ECE"
    assert ece_data["kpis"]["total_users"] == 1
    assert ece_data["kpis"]["unprovisioned_students"] == 1
    assert ece_data["kpis"]["open_sos_incidents"] == 1
    assert ece_data["kpis"]["modern_ledger_status"] == "LEGACY_ONLY"
    assert ece_data["kpis"]["legacy_seed_blocks_in_sample"] == 2
    assert ece_data["kpis"]["modern_anomaly_blocks_in_sample"] == 0


@pytest.mark.asyncio
async def test_admin_dashboard_tampered_modern_ledger_flags_anomaly_and_window_bounds():
    """Verify `_inspect_ledger_sample` isolates legacy seeds while catching modern anomalies."""
    p_hash = hashlib.sha256(b"payload").hexdigest()
    g_prev = audit_ledger_service.GENESIS_PREVIOUS_HASH

    # Legacy seeded chain alone -> LEGACY_ONLY, 0 anomalies
    l1_hash = hashlib.sha256(f"{g_prev}:{p_hash}".encode("utf-8")).hexdigest()
    l2_hash = hashlib.sha256(f"{l1_hash}:{p_hash}".encode("utf-8")).hexdigest()
    legacy_desc = [
        {
            "block_index": 2,
            "previous_hash": l1_hash,
            "payload_hash": p_hash,
            "ledger_hash": l2_hash,
        },
        {
            "block_index": 1,
            "previous_hash": g_prev,
            "payload_hash": p_hash,
            "ledger_hash": l1_hash,
        },
    ]
    leg, mod, ver_mod, anom, status, _ = admin_dashboard_service._inspect_ledger_sample(
        legacy_desc, 2
    )
    assert (leg, mod, ver_mod, anom, status) == (2, 0, 0, 0, "LEGACY_ONLY")

    # Tampered modern digest -> ANOMALY_DETECTED
    bad_desc = [
        {
            "block_index": 1,
            "previous_hash": g_prev,
            "payload_hash": p_hash,
            "ledger_hash": "f" * 64,
        }
    ]
    leg2, mod2, ver2, anom2, status2, _ = admin_dashboard_service._inspect_ledger_sample(
        bad_desc, 1
    )
    assert (leg2, mod2, ver2, anom2, status2) == (0, 0, 0, 1, "ANOMALY_DETECTED")


@pytest.mark.asyncio
async def test_admin_dashboard_zero_today_historical_trend_and_bounded_ledger_sample(
    async_client, admin_dashboard_fixture, migrator_conn
):
    """
    Verify Safeguard B & E:
    - When today has 0 sessions, historical sessions still populate `attendance_trend` and rates.
    - When a department exceeds `_LEDGER_SAMPLE_LIMIT` (20), only the bounded sample is verified.
    """
    fx = admin_dashboard_fixture

    with migrator_conn.cursor() as cur:
        # Remove today's live session so sessions_today == 0 while historical sessions remain
        cur.execute(
            """
            UPDATE class_sessions
            SET session_date = session_date - interval '5 days', status = 'COMPLETED'
            WHERE department_id = %s AND status = 'IN_PROGRESS';
            """,
            (fx["dept_cse_id"],),
        )

        # Look up admin user ID to append 25 modern blocks on ARCH department (> sample limit 20)
        cur.execute(
            "SELECT id FROM users WHERE institution_id = %s AND email = %s LIMIT 1;",
            (fx["dev_inst_id"], fx["admin_email"]),
        )
        admin_uid = cur.fetchone()["id"]

        prev_hash = audit_ledger_service.GENESIS_PREVIOUS_HASH
        for blk in range(1, 26):
            payload = json.dumps({"event": "BULK_CHECK", "seq": blk}, sort_keys=True)
            p_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            l_hash = audit_ledger_service.compute_ledger_block_hash(prev_hash, p_hash, blk)
            cur.execute(
                """
                INSERT INTO administrative_audit_ledger (
                    id, department_id, endorsed_by_user_id, block_index,
                    previous_hash, payload_hash, ledger_hash, report_metadata
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, CAST(%s AS jsonb));
                """,
                (
                    uuid.uuid4(),
                    fx["dept_arch_id"],
                    admin_uid,
                    blk,
                    prev_hash,
                    p_hash,
                    l_hash,
                    payload,
                ),
            )
            prev_hash = l_hash
    migrator_conn.commit()

    login_res = await _login(async_client, fx["dev_inst_id"], fx["admin_email"], fx["password"])
    assert login_res.status_code == 200
    headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

    resp = await async_client.get("/api/v1/admin/dashboard", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    kpis = data["kpis"]

    # Zero sessions today yet full historical trends & capture rates still appear
    assert kpis["sessions_today"] == 0
    assert kpis["conducted_sessions"] == 4
    assert kpis["attendance_capture_rate"] == 75.0
    assert kpis["student_attendance_percentage"] == 77.8
    assert len(data["attendance_trend"]) == 4

    # Total audit blocks = 2 (CSE) + 2 (ECE) + 25 (ARCH) = 29, while bounded sample is 2 + 2 + 20 = 24
    assert kpis["total_audit_blocks"] == 29
    assert kpis["sampled_audit_blocks"] == 24
    assert kpis["modern_ledger_status"] == "VERIFIED"
    by_code = {d["code"]: d for d in data["department_breakdown"]}
    assert by_code["ARCH"]["audit_blocks_total"] == 25
    assert by_code["ARCH"]["audit_modern_blocks_in_sample"] == 20
    assert by_code["ARCH"]["audit_modern_status"] == "VERIFIED"
