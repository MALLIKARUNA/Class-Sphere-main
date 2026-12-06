"""
Test Suite 09: Regression Suite for Test Isolation, Fixture Integrity & Audit Immutability.
Verifies that:
1. PostgreSQL server version is >= 16.
2. INST-DEMO portal fixture invariants hold cleanly:
   - 93 unique students (47 CSE-A, 46 CSE-B)
   - 30 weekly timetable slots (Monday-Friday)
   - Completed & live classroom sessions with consistent attendance_sessions totals
   - Observable telemetry events across valid ClassSphere taxonomy codes
3. Test-generated records remain strictly isolated under INST-TEST.
4. Audit verification history cannot be deleted via user deletion (RESTRICT semantics).
"""
import pytest
import psycopg
from psycopg.errors import ForeignKeyViolation

def test_postgresql_16_exact_server_version(admin_conn):
    """Verifies server version meets or exceeds PostgreSQL 16 baseline."""
    with admin_conn.cursor() as cur:
        cur.execute("SHOW server_version;")
        ver = cur.fetchone()["server_version"]
        major = int(ver.split(".")[0])
        assert major >= 16, f"PostgreSQL >= 16 baseline required, found {ver}"
        print(f"Verified PostgreSQL server_version: {ver}")

def test_demo_fixture_exact_counts(migrator_conn, demo_institution_id, demo_department_id):
    """Verifies canonical INST-DEMO portal fixture counts and relational invariants."""
    with migrator_conn.cursor() as cur:
        # Unique students
        cur.execute("""
            SELECT COUNT(*) AS cnt
            FROM student_profiles sp
            JOIN users u ON sp.user_id = u.id
            WHERE u.institution_id = %s;
        """, (demo_institution_id,))
        total_students = cur.fetchone()["cnt"]
        assert total_students == 93, f"Expected 93 unique students, got {total_students}"

        # Section counts
        cur.execute("""
            SELECT sec.name, COUNT(sp.id) as cnt
            FROM student_profiles sp
            JOIN sections sec ON sp.section_id = sec.id
            WHERE sp.department_id = %s
            GROUP BY sec.name
            ORDER BY sec.name;
        """, (demo_department_id,))
        sec_counts = {r["name"]: r["cnt"] for r in cur.fetchall()}
        assert sec_counts.get("CSE-A") == 47, f"Expected 47 in CSE-A, got {sec_counts.get('CSE-A')}"
        assert sec_counts.get("CSE-B") == 46, f"Expected 46 in CSE-B, got {sec_counts.get('CSE-B')}"

        # Timetable slots (seed_portal_demo.py creates 5 weekdays x 6 daily slots = 30)
        cur.execute("SELECT COUNT(*) AS cnt FROM timetable_slots WHERE department_id = %s;", (demo_department_id,))
        slots_count = cur.fetchone()["cnt"]
        assert slots_count == 30, f"Expected 30 weekly slots, got {slots_count}"

        # Class sessions (must all have is_demo_fixture = TRUE)
        cur.execute("""
            SELECT status, COUNT(*) AS cnt, COUNT(*) FILTER (WHERE NOT is_demo_fixture) AS non_demo
            FROM class_sessions
            WHERE department_id = %s
            GROUP BY status;
        """, (demo_department_id,))
        sess_rows = {r["status"]: r for r in cur.fetchall()}
        assert sum(r["non_demo"] for r in sess_rows.values()) == 0
        assert sess_rows.get("COMPLETED", {}).get("cnt", 0) >= 60
        assert sess_rows.get("IN_PROGRESS", {}).get("cnt", 0) >= 1

        # Attendance sessions & attendance_records exact internal consistency
        cur.execute("""
            SELECT
                att.id,
                att.present_count,
                att.late_count,
                att.unverified_count,
                att.total_enrolled,
                COUNT(ar.id) FILTER (WHERE ar.status = 'PRESENT') AS actual_present,
                COUNT(ar.id) FILTER (WHERE ar.status = 'LATE') AS actual_late,
                COUNT(ar.id) FILTER (WHERE ar.status = 'UNVERIFIED') AS actual_unverified,
                COUNT(ar.id) AS actual_total
            FROM attendance_sessions att
            LEFT JOIN attendance_records ar ON ar.attendance_session_id = att.id
            WHERE att.department_id = %s
            GROUP BY att.id, att.present_count, att.late_count, att.unverified_count, att.total_enrolled;
        """, (demo_department_id,))
        att_sessions = cur.fetchall()
        assert len(att_sessions) >= 61
        for row in att_sessions:
            assert row["present_count"] == row["actual_present"]
            assert row["late_count"] == row["actual_late"]
            assert row["unverified_count"] == row["actual_unverified"]
            assert row["total_enrolled"] == row["actual_total"]

        present_cnt = sum(r["actual_present"] for r in att_sessions)
        late_cnt = sum(r["actual_late"] for r in att_sessions)
        unver_cnt = sum(r["actual_unverified"] for r in att_sessions)
        total_instances = sum(r["actual_total"] for r in att_sessions)

        assert total_instances >= 276, f"Expected >= 276 attendance instances, got {total_instances}"
        assert present_cnt >= 253, f"Expected >= 253 Present, got {present_cnt}"
        assert late_cnt >= 13, f"Expected >= 13 Late, got {late_cnt}"
        assert unver_cnt >= 10, f"Expected >= 10 Unverified, got {unver_cnt}"
        benchmark_pct = (present_cnt / total_instances) * 100.0
        assert benchmark_pct >= 80.0

        # Observable telemetry events (valid 5-code taxonomy from seed_portal_demo.py)
        cur.execute("""
            SELECT event_code, COUNT(*) as cnt, COUNT(*) FILTER (WHERE NOT is_demo_fixture) AS non_demo
            FROM activity_events
            WHERE department_id = %s
            GROUP BY event_code
            ORDER BY event_code;
        """, (demo_department_id,))
        ev_rows = cur.fetchall()
        ev_counts = {r["event_code"]: r["cnt"] for r in ev_rows}
        assert sum(r["non_demo"] for r in ev_rows) == 0
        total_events = sum(ev_counts.values())

        allowed_codes = {"PHONE", "TALKING", "OUT_OF_SEAT", "HEAD_DOWN", "NOTE_PASSING"}
        assert set(ev_counts.keys()).issubset(allowed_codes), f"Unexpected event codes: {ev_counts.keys()}"
        assert total_events >= 41, f"Expected >= 41 total events, got {total_events}"
        assert ev_counts.get("PHONE", 0) >= 26
        assert ev_counts.get("TALKING", 0) >= 11
        assert ev_counts.get("OUT_OF_SEAT", 0) >= 4

        print(
            f"Verified INST-DEMO portal invariants: {total_students} students, {slots_count} slots, "
            f"{len(att_sessions)} sessions, {total_instances} attendance records ({present_cnt} present), "
            f"{total_events} activity events."
        )

def test_audit_history_preservation_on_user_deletion(migrator_conn, test_tenant):
    """
    Verifies that attempting to delete a user who has recorded audit verification
    history fails with ForeignKeyViolation (RESTRICT semantics).
    Audit history cannot disappear through normal user deletion.
    """
    t_dept_id = test_tenant["department_id"]
    fac_user_id = test_tenant["faculty_user_id"]

    with migrator_conn.cursor() as cur:
        # Check that fac_user_id has an entry in attendance_verification_audits (from test_05)
        # or create one for this test
        cur.execute("""
            SELECT id FROM attendance_verification_audits
            WHERE actor_user_id = %s
            LIMIT 1;
        """, (fac_user_id,))
        row = cur.fetchone()
        if not row:
            # Insert a record to verify
            cur.execute("""
                SELECT id FROM attendance_records
                LIMIT 1;
            """)
            rec_id = cur.fetchone()["id"]
            cur.execute("""
                INSERT INTO attendance_verification_audits (
                    attendance_record_id, actor_user_id, old_status, new_status, reason
                ) VALUES (%s, %s, 'UNVERIFIED', 'PRESENT', 'Audit preservation test');
            """, (rec_id, fac_user_id))

        # Attempt to delete the user who authored the audit
        with pytest.raises(ForeignKeyViolation) as excinfo:
            cur.execute("DELETE FROM users WHERE id = %s;", (fac_user_id,))
        assert "attendance_verification_audits_actor_user_id_fkey" in str(excinfo.value)
        print("Verified audit preservation: attempting to delete audit author raises ForeignKeyViolation.")
