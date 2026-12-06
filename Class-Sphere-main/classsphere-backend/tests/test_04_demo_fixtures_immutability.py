"""
Test Suite 04: Demo Fixture Immutability & Protection.

Verifies deterministically that:
1. All INST-DEMO fixture records (99/99 users including hod@classsphere.edu,
   91/91 class_sessions, 249/249 activity_events) have is_demo_fixture = True.
2. Trigger fn_lock_demo_fixtures() blocks TRUE -> FALSE demo promotion,
   FALSE -> TRUE official reclassification, tenant/department reassignment,
   and all other updates to demo rows across users, class_sessions, and
   activity_events with SQLSTATE 23514 (CheckViolation).
3. Failed or negative update assertions execute inside isolated rolled-back
   transactions so no database mutation can ever persist even on failure.
4. Legitimate non-demo updates (is_demo_fixture = false) succeed across all 3 tables.
5. Migration 0012 downgrade fails closed with RuntimeError.
"""
from contextlib import contextmanager
import importlib.util
from pathlib import Path
import uuid

import psycopg
from psycopg.errors import CheckViolation
from psycopg.rows import dict_row
import pytest

from app.core.config import settings
from app.core.security import get_password_hash


EXPECTED_HOD_ID = uuid.UUID("1935ea6f-dbf7-4c6e-9853-fdba2c5c2249")
EXPECTED_HOD_EMAIL = "hod@classsphere.edu"


@contextmanager
def _rollback_migrator_tx():
    """
    Isolated non-autocommit migrator connection that ALWAYS rolls back on exit.
    Guarantees prohibited negative-test UPDATEs cannot persist to the database.
    """
    conn_str = (
        f"host={settings.POSTGRES_SERVER} port={settings.POSTGRES_PORT} "
        f"dbname={settings.POSTGRES_DB} user={settings.MIGRATOR_USER} "
        f"password={settings.MIGRATOR_PASSWORD}"
    )
    with psycopg.connect(conn_str, autocommit=False, row_factory=dict_row) as conn:
        try:
            with conn.cursor() as cur:
                yield conn, cur
        finally:
            conn.rollback()


@pytest.fixture
def non_demo_test_rows(migrator_conn, test_tenant):
    """Provisions isolated synthetic is_demo_fixture=false rows under INST-TEST."""
    inst_id = test_tenant["institution_id"]
    dept_id = test_tenant["department_id"]
    fac_uid = test_tenant["faculty_user_id"]
    tag = uuid.uuid4().hex[:8]
    user_id = uuid.uuid4()
    sess_id = uuid.uuid4()
    event_id = uuid.uuid4()
    pwd_hash = get_password_hash(test_tenant["test_password"])

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT id FROM faculty_profiles WHERE user_id = %s;", (fac_uid,))
        fac_pid = cur.fetchone()["id"]
        cur.execute("SELECT id FROM classrooms WHERE department_id = %s ORDER BY room_number LIMIT 1;", (dept_id,))
        room_id = cur.fetchone()["id"]

        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, %s, %s, 'NonDemo Trigger Target', %s, true, false);
            """,
            (user_id, inst_id, dept_id, f"nondemo.{tag}@test.classsphere.edu", pwd_hash),
        )
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
            VALUES (%s, %s, %s, %s, CURRENT_DATE, 'SCHEDULED', false);
            """,
            (sess_id, dept_id, fac_pid, room_id),
        )
        cur.execute(
            """
            INSERT INTO activity_events (id, department_id, class_session_id, event_code, event_timestamp, location_marker, is_demo_fixture)
            VALUES (%s, %s, %s, 'PHONE', CURRENT_TIMESTAMP, 'Desk-R1-C1', false);
            """,
            (event_id, dept_id, sess_id),
        )

    yield {"user_id": user_id, "session_id": sess_id, "event_id": event_id, "dept_id": dept_id, "inst_id": inst_id}

    with migrator_conn.cursor() as cur:
        cur.execute("DELETE FROM activity_events WHERE id = %s;", (event_id,))
        cur.execute("DELETE FROM class_sessions WHERE id = %s;", (sess_id,))
        cur.execute("DELETE FROM users WHERE id = %s;", (user_id,))


def _fetch_deterministic_demo_targets(cur, demo_institution_id, demo_department_id):
    cur.execute(
        """
        SELECT id, institution_id, department_id, email, full_name, is_demo_fixture
        FROM users
        WHERE institution_id = %s AND email = %s;
        """,
        (demo_institution_id, EXPECTED_HOD_EMAIL),
    )
    hod_rows = cur.fetchall()
    assert len(hod_rows) == 1
    hod = hod_rows[0]
    assert hod["id"] == EXPECTED_HOD_ID
    assert hod["is_demo_fixture"] is True

    cur.execute(
        """
        SELECT id, department_id, status, is_demo_fixture
        FROM class_sessions
        WHERE department_id = %s AND is_demo_fixture = true
        ORDER BY id ASC
        LIMIT 1;
        """,
        (demo_department_id,),
    )
    sess = cur.fetchone()
    assert sess is not None and sess["is_demo_fixture"] is True

    cur.execute(
        """
        SELECT id, department_id, location_marker, is_demo_fixture
        FROM activity_events
        WHERE department_id = %s AND is_demo_fixture = true
        ORDER BY id ASC
        LIMIT 1;
        """,
        (demo_department_id,),
    )
    event = cur.fetchone()
    assert event is not None and event["is_demo_fixture"] is True

    return hod, sess, event


def test_demo_records_belong_to_inst_demo(migrator_conn, demo_institution_id, demo_department_id):
    """Verifies all demo users belong to INST-DEMO and 99/99 users, 91/91 sessions, 249/249 events are locked TRUE."""
    with migrator_conn.cursor() as cur:
        cur.execute("""
            SELECT COUNT(*) AS total_demo,
                   COUNT(CASE WHEN institution_id = %s THEN 1 END) AS inst_demo_count
            FROM users
            WHERE is_demo_fixture = true;
        """, (demo_institution_id,))
        row = cur.fetchone()
        assert row["total_demo"] == 99
        assert row["total_demo"] == row["inst_demo_count"], "Demo fixtures exist outside INST-DEMO!"

        cur.execute("""
            SELECT COUNT(*) AS cnt, COUNT(*) FILTER (WHERE is_demo_fixture = true) AS true_cnt
            FROM users WHERE institution_id = %s;
        """, (demo_institution_id,))
        u_counts = cur.fetchone()
        assert u_counts["cnt"] == 99 and u_counts["true_cnt"] == 99

        cur.execute("""
            SELECT COUNT(*) AS cnt, COUNT(*) FILTER (WHERE is_demo_fixture = true) AS true_cnt
            FROM class_sessions WHERE department_id = %s;
        """, (demo_department_id,))
        s_counts = cur.fetchone()
        assert s_counts["cnt"] == 91 and s_counts["true_cnt"] == 91

        cur.execute("""
            SELECT COUNT(*) AS cnt, COUNT(*) FILTER (WHERE is_demo_fixture = true) AS true_cnt
            FROM activity_events WHERE department_id = %s;
        """, (demo_department_id,))
        e_counts = cur.fetchone()
        assert e_counts["cnt"] == 249 and e_counts["true_cnt"] == 249


def test_trigger_prevents_demo_promotion_across_all_three_tables(migrator_conn, demo_institution_id, demo_department_id):
    """Attempting TRUE -> FALSE promotion on users, class_sessions, or activity_events raises SQLSTATE 23514 and rolls back cleanly."""
    with migrator_conn.cursor() as cur:
        hod, sess, event = _fetch_deterministic_demo_targets(cur, demo_institution_id, demo_department_id)

    for tbl, pk in (("users", hod["id"]), ("class_sessions", sess["id"]), ("activity_events", event["id"])):
        with _rollback_migrator_tx() as (_, cur):
            with pytest.raises(CheckViolation) as excinfo:
                cur.execute(f"UPDATE {tbl} SET is_demo_fixture = false WHERE id = %s;", (pk,))
            assert excinfo.value.sqlstate == "23514"
            assert "Demo seed fixtures cannot be promoted into official institutional records" in str(excinfo.value)

    # Confirm original values remain TRUE unchanged
    with migrator_conn.cursor() as cur:
        for tbl, pk in (("users", hod["id"]), ("class_sessions", sess["id"]), ("activity_events", event["id"])):
            cur.execute(f"SELECT is_demo_fixture FROM {tbl} WHERE id = %s;", (pk,))
            assert cur.fetchone()["is_demo_fixture"] is True


def test_trigger_prevents_official_to_demo_reclassification(migrator_conn, non_demo_test_rows):
    """Attempting FALSE -> TRUE reclassification on ordinary records raises SQLSTATE 23514 across all 3 protected tables."""
    targets = (
        ("users", non_demo_test_rows["user_id"]),
        ("class_sessions", non_demo_test_rows["session_id"]),
        ("activity_events", non_demo_test_rows["event_id"]),
    )
    with migrator_conn.cursor() as cur:
        for tbl, pk in targets:
            cur.execute(f"SELECT is_demo_fixture FROM {tbl} WHERE id = %s;", (pk,))
            assert cur.fetchone()["is_demo_fixture"] is False

    for tbl, pk in targets:
        with _rollback_migrator_tx() as (_, cur):
            with pytest.raises(CheckViolation) as excinfo:
                cur.execute(f"UPDATE {tbl} SET is_demo_fixture = true WHERE id = %s;", (pk,))
            assert excinfo.value.sqlstate == "23514"
            assert "Official records cannot be reclassified into demo fixtures" in str(excinfo.value)

    with migrator_conn.cursor() as cur:
        for tbl, pk in targets:
            cur.execute(f"SELECT is_demo_fixture FROM {tbl} WHERE id = %s;", (pk,))
            assert cur.fetchone()["is_demo_fixture"] is False


def test_trigger_prevents_demo_tenant_reassignment_and_mutations(migrator_conn, demo_institution_id, demo_department_id):
    """Demo fixture tenant/department reassignment and any other column updates raise SQLSTATE 23514 across all 3 tables."""
    with migrator_conn.cursor() as cur:
        hod, sess, event = _fetch_deterministic_demo_targets(cur, demo_institution_id, demo_department_id)

    fake_uuid = uuid.uuid4()
    prohibited_statements = [
        ("UPDATE users SET department_id = %s WHERE id = %s;", (fake_uuid, hod["id"]), "boundaries cannot be altered"),
        ("UPDATE users SET department_id = NULL WHERE id = %s;", (hod["id"],), "boundaries cannot be altered"),
        ("UPDATE users SET institution_id = %s WHERE id = %s;", (fake_uuid, hod["id"]), "boundaries cannot be altered"),
        ("UPDATE users SET full_name = 'Tampered Name' WHERE id = %s;", (hod["id"],), "Demo fixture rows are immutable"),
        ("UPDATE class_sessions SET department_id = %s WHERE id = %s;", (fake_uuid, sess["id"]), "boundaries cannot be altered"),
        ("UPDATE class_sessions SET status = 'CANCELLED' WHERE id = %s;", (sess["id"],), "Demo fixture rows are immutable"),
        ("UPDATE activity_events SET department_id = %s WHERE id = %s;", (fake_uuid, event["id"]), "boundaries cannot be altered"),
        ("UPDATE activity_events SET location_marker = 'Desk-X' WHERE id = %s;", (event["id"],), "Demo fixture rows are immutable"),
    ]

    for sql, params, expected_msg in prohibited_statements:
        with _rollback_migrator_tx() as (_, cur):
            with pytest.raises(CheckViolation) as excinfo:
                cur.execute(sql, params)
            assert excinfo.value.sqlstate == "23514"
            assert expected_msg in str(excinfo.value)

    # Confirm all original columns remain unchanged
    with migrator_conn.cursor() as cur:
        cur.execute("SELECT institution_id, department_id, full_name, is_demo_fixture FROM users WHERE id = %s;", (hod["id"],))
        u_after = cur.fetchone()
        assert u_after == {
            "institution_id": hod["institution_id"],
            "department_id": hod["department_id"],
            "full_name": hod["full_name"],
            "is_demo_fixture": True,
        }
        cur.execute("SELECT department_id, status, is_demo_fixture FROM class_sessions WHERE id = %s;", (sess["id"],))
        assert cur.fetchone() == {"department_id": sess["department_id"], "status": sess["status"], "is_demo_fixture": True}
        cur.execute("SELECT department_id, location_marker, is_demo_fixture FROM activity_events WHERE id = %s;", (event["id"],))
        assert cur.fetchone() == {
            "department_id": event["department_id"],
            "location_marker": event["location_marker"],
            "is_demo_fixture": True,
        }


def test_non_demo_legitimate_updates_succeed_across_all_three_tables(non_demo_test_rows):
    """Non-demo records (is_demo_fixture = false) update cleanly across users, class_sessions, and activity_events."""
    with _rollback_migrator_tx() as (_, cur):
        cur.execute("UPDATE users SET full_name = 'Updated NonDemo User' WHERE id = %s;", (non_demo_test_rows["user_id"],))
        assert cur.rowcount == 1
        cur.execute("UPDATE class_sessions SET status = 'IN_PROGRESS' WHERE id = %s;", (non_demo_test_rows["session_id"],))
        assert cur.rowcount == 1
        cur.execute("UPDATE activity_events SET location_marker = 'Desk-R2-C2' WHERE id = %s;", (non_demo_test_rows["event_id"],))
        assert cur.rowcount == 1


def test_official_reporting_excludes_demo_fixtures_by_default(migrator_conn, demo_institution_id, demo_department_id):
    """Official institutional queries filtering on is_demo_fixture = false see 0 rows in INST-DEMO."""
    with migrator_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS cnt FROM users WHERE institution_id = %s AND is_demo_fixture = false;", (demo_institution_id,))
        assert cur.fetchone()["cnt"] == 0
        cur.execute("SELECT COUNT(*) AS cnt FROM class_sessions WHERE department_id = %s AND is_demo_fixture = false;", (demo_department_id,))
        assert cur.fetchone()["cnt"] == 0
        cur.execute("SELECT COUNT(*) AS cnt FROM activity_events WHERE department_id = %s AND is_demo_fixture = false;", (demo_department_id,))
        assert cur.fetchone()["cnt"] == 0


def test_migration_0012_downgrade_fails_closed():
    """Migration 0012 downgrade must explicitly raise RuntimeError to prevent restoring vulnerable 0009 trigger."""
    mig_path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0012_repair_demo_fixture_guard.py"
    spec = importlib.util.spec_from_file_location("migration_0012", mig_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(RuntimeError, match="TRUE-to-FALSE"):
        module.downgrade()
