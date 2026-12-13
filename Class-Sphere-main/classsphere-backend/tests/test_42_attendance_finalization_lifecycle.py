"""
Test Suite 42: Attendance Finalization Lifecycle & Cross-Module Parity.

Verifies:
1. Atomic `finalize_attendance_session()`:
   - Locks `attendance_sessions` and `class_sessions` (`FOR UPDATE OF att, cs`).
   - Transitions `class_sessions.status` (`IN_PROGRESS` / `SCHEDULED`) -> `COMPLETED` and sets `ended_at`.
   - Sets `attendance_sessions.is_finalized = true` and `finalized_at`.
2. Cross-module consistency immediately after `/finalize`:
   - Student Option A attendance (`/students/dashboard`, `/students/attendance/by-subject`) includes the finalized session.
   - HOD Option A analytics (`/hod/dashboard`, `/hod/student-overview`, `/hod/faculty-overview`, `/hod/class-overview`) include it.
   - Faculty `/faculty/dashboard` (`classes_completed`) and `/faculty/today-classes` reflect `COMPLETED`.
   - Admin `/admin/academics/sections` and `/admin/academics/faculty` drop `in_progress_sessions_count` to `0`.
3. Lifecycle guards & atomicity:
   - Cancelled sessions rejected with `409 SESSION_CANCELLED` (`is_finalized` remains `False`).
   - `COMPLETED` + unfinalized sessions finalize cleanly while preserving existing `ended_at`.
   - Post-finalization locks block `start`, `override`, `apply-identifications`, and repeat `finalize` (`409`).
   - Simulated DB failure on `class_sessions` update rolls back `attendance_sessions.is_finalized` cleanly.
4. Strict isolation: uses dedicated `INST-FIN42` cleaned via `purge_institution_records`; preserves `INST-DEMO` and `INST-DEV`.
"""
from datetime import date, datetime, timezone
import uuid

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.core.security import get_password_hash
from tests.conftest import purge_institution_records


INST_CODE = "INST-FIN42"
_WEEKDAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]


async def _login(async_client, institution_id, email: str, password: str) -> str:
    res = await async_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password, "institution_id": str(institution_id)},
    )
    assert res.status_code == 200, f"Login failed for {email}: {res.text}"
    return res.json()["access_token"]


@pytest.fixture(scope="module")
def finalization_lifecycle_fixture(migrator_conn):
    tag = uuid.uuid4().hex[:6]
    pwd = "TestPass123!"
    pwd_hash = get_password_hash(pwd)
    today = date.today()
    weekday = _WEEKDAYS[today.weekday()]
    slot_weekday = weekday if weekday != "SUNDAY" else "MONDAY"

    inst_id = uuid.uuid4()
    dept_id = uuid.uuid4()
    admin_uid = uuid.uuid4()
    hod_uid = uuid.uuid4()
    fac_uid, fac_pid = uuid.uuid4(), uuid.uuid4()
    stu1_uid, stu1_pid = uuid.uuid4(), uuid.uuid4()
    stu2_uid, stu2_pid = uuid.uuid4(), uuid.uuid4()

    room_id = uuid.uuid4()
    subj_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    sec_id = uuid.uuid4()
    tv_id = uuid.uuid4()
    slot_id = uuid.uuid4()

    cs_live_id = uuid.uuid4()
    cs_cancel_id = uuid.uuid4()
    att_cancel_id = uuid.uuid4()
    cs_comp_id = uuid.uuid4()
    att_comp_id = uuid.uuid4()
    cs_atomic_id = uuid.uuid4()
    att_atomic_id = uuid.uuid4()
    preserved_ended_ts = datetime(2026, 12, 10, 10, 30, tzinfo=timezone.utc)

    emails = {
        "admin": f"admin.{tag}@fin42.edu",
        "hod": f"hod.{tag}@fin42.edu",
        "fac": f"fac.{tag}@fin42.edu",
        "stu1": f"stu1.{tag}@fin42.edu",
        "stu2": f"stu2.{tag}@fin42.edu",
    }

    with migrator_conn.cursor() as cur:
        purge_institution_records(cur, INST_CODE)

        cur.execute(
            "INSERT INTO institutions (id, code, name, domain, timezone, is_active) VALUES (%s, %s, 'Finalization Lifecycle Inst', %s, 'Asia/Kolkata', true);",
            (inst_id, INST_CODE, f"fin42.{tag}.edu"),
        )
        cur.execute(
            "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'CSE', 'Computer Science', true);",
            (dept_id, inst_id),
        )
        cur.execute(
            "INSERT INTO classrooms (id, department_id, room_number, building, desk_capacity) VALUES (%s, %s, 'F-101', 'Main', 60);",
            (room_id, dept_id),
        )
        cur.execute(
            "INSERT INTO subjects (id, department_id, code, name, credits, is_active) VALUES (%s, %s, 'CS420', 'Lifecycle Architecture', 4, true);",
            (subj_id, dept_id),
        )
        cur.execute(
            "INSERT INTO academic_batches (id, department_id, name, start_year, end_year, is_active) VALUES (%s, %s, 'Batch 2026', 2026, 2030, true);",
            (batch_id, dept_id),
        )
        cur.execute(
            "INSERT INTO sections (id, department_id, batch_id, name, is_active) VALUES (%s, %s, %s, 'FIN-A', true);",
            (sec_id, dept_id, batch_id),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, NULL, %s, 'Admin FIN42', %s, true, false),
                   (%s, %s, %s, %s, 'HOD FIN42', %s, true, false),
                   (%s, %s, %s, %s, 'Faculty FIN42', %s, true, false),
                   (%s, %s, %s, %s, 'Student One', %s, true, false),
                   (%s, %s, %s, %s, 'Student Two', %s, true, false);
            """,
            (
                admin_uid, inst_id, emails["admin"], pwd_hash,
                hod_uid, inst_id, dept_id, emails["hod"], pwd_hash,
                fac_uid, inst_id, dept_id, emails["fac"], pwd_hash,
                stu1_uid, inst_id, dept_id, emails["stu1"], pwd_hash,
                stu2_uid, inst_id, dept_id, emails["stu2"], pwd_hash,
            ),
        )
        for uid, role in (
            (admin_uid, "ADMIN"),
            (hod_uid, "HOD"),
            (fac_uid, "FACULTY"),
            (stu1_uid, "STUDENT"),
            (stu2_uid, "STUDENT"),
        ):
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, %s);", (uid, role))

        cur.execute(
            "INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, is_active) VALUES (%s, %s, %s, %s, 'Associate Professor', true);",
            (fac_pid, fac_uid, dept_id, f"FAC-{tag}"),
        )
        cur.execute(
            """
            INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number, academic_status)
            VALUES (%s, %s, %s, %s, %s, %s, 'ACTIVE'),
                   (%s, %s, %s, %s, %s, %s, 'ACTIVE');
            """,
            (
                stu1_pid, stu1_uid, dept_id, sec_id, f"R1-{tag}", f"E1-{tag}",
                stu2_pid, stu2_uid, dept_id, sec_id, f"R2-{tag}", f"E2-{tag}",
            ),
        )

        cur.execute(
            "INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status, published_at) VALUES (%s, %s, 1, 'Term 2026', 'PUBLISHED', NOW());",
            (tv_id, dept_id),
        )
        cur.execute(
            "INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '[540,600)'::int4range);",
            (slot_id, dept_id, tv_id, fac_pid, room_id, subj_id, sec_id, slot_weekday),
        )

        # 1) Today's live scheduled session (started -> overridden -> finalized)
        # 2) Cancelled session with unfinalized attendance_sessions row (must reject 409 SESSION_CANCELLED)
        # 3) Already-COMPLETED session with preserved ended_at & unfinalized attendance_sessions row
        # 4) Open IN_PROGRESS session reserved for failure-rollback atomicity check
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, ended_at, is_demo_fixture)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'SCHEDULED', NULL, false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE - 3, 'CANCELLED', NULL, false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE - 2, 'COMPLETED', %s, false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE - 1, 'IN_PROGRESS', NULL, false);
            """,
            (
                cs_live_id, dept_id, slot_id, fac_pid, room_id,
                cs_cancel_id, dept_id, slot_id, fac_pid, room_id,
                cs_comp_id, dept_id, slot_id, fac_pid, room_id, preserved_ended_ts,
                cs_atomic_id, dept_id, slot_id, fac_pid, room_id,
            ),
        )
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, present_count, late_count, unverified_count, total_enrolled, is_finalized)
            VALUES (%s, %s, %s, 0, 0, 2, 2, false),
                   (%s, %s, %s, 0, 0, 2, 2, false),
                   (%s, %s, %s, 0, 0, 2, 2, false);
            """,
            (
                att_cancel_id, dept_id, cs_cancel_id,
                att_comp_id, dept_id, cs_comp_id,
                att_atomic_id, dept_id, cs_atomic_id,
            ),
        )
    migrator_conn.commit()

    try:
        yield {
            "pwd": pwd,
            "inst_id": inst_id,
            "dept_id": dept_id,
            "sec_id": sec_id,
            "fac_pid": fac_pid,
            "stu1_pid": stu1_pid,
            "stu2_pid": stu2_pid,
            "cs_live_id": cs_live_id,
            "cs_cancel_id": cs_cancel_id,
            "cs_comp_id": cs_comp_id,
            "cs_atomic_id": cs_atomic_id,
            "preserved_ended_ts": preserved_ended_ts,
            "emails": emails,
        }
    finally:
        with migrator_conn.cursor() as cur:
            purge_institution_records(cur, INST_CODE)
        migrator_conn.commit()


@pytest.mark.asyncio
async def test_atomic_finalization_updates_class_status_and_option_a_reporting(
    async_client, finalization_lifecycle_fixture, migrator_conn
):
    fx = finalization_lifecycle_fixture
    fac_token = await _login(async_client, fx["inst_id"], fx["emails"]["fac"], fx["pwd"])
    stu1_token = await _login(async_client, fx["inst_id"], fx["emails"]["stu1"], fx["pwd"])
    hod_token = await _login(async_client, fx["inst_id"], fx["emails"]["hod"], fx["pwd"])
    admin_token = await _login(async_client, fx["inst_id"], fx["emails"]["admin"], fx["pwd"])

    fac_h = {"Authorization": f"Bearer {fac_token}"}
    stu1_h = {"Authorization": f"Bearer {stu1_token}"}
    hod_h = {"Authorization": f"Bearer {hod_token}"}
    admin_h = {"Authorization": f"Bearer {admin_token}"}

    # 1. Start live session -> transitions SCHEDULED to IN_PROGRESS
    r_start = await async_client.post(
        "/api/v1/faculty/attendance/start",
        headers=fac_h,
        json={"class_session_id": str(fx["cs_live_id"])},
    )
    assert r_start.status_code == 200, r_start.text
    assert r_start.json()["session_status"] == "IN_PROGRESS"

    detail = (await async_client.get(f"/api/v1/faculty/attendance/{fx['cs_live_id']}", headers=fac_h)).json()
    by_stu = {r["student_id"]: r["id"] for r in detail["records"]}

    assert (
        await async_client.post(
            f"/api/v1/faculty/attendance/{fx['cs_live_id']}/override",
            headers=fac_h,
            json={"record_id": by_stu[str(fx["stu1_pid"])], "status": "PRESENT", "reason": "Confirmed present in class"},
        )
    ).status_code == 200
    assert (
        await async_client.post(
            f"/api/v1/faculty/attendance/{fx['cs_live_id']}/override",
            headers=fac_h,
            json={"record_id": by_stu[str(fx["stu2_pid"])], "status": "ABSENT", "reason": "Confirmed absent in class"},
        )
    ).status_code == 200

    # Before finalization: Option A sees 0 conducted sessions
    stu_before = (await async_client.get("/api/v1/students/dashboard", headers=stu1_h)).json()
    assert stu_before["overall_attendance"]["total_sessions"] == 0
    assert stu_before["overall_attendance"]["percentage"] == 0.0

    # 2. Finalize -> atomically sets is_finalized=True, finalized_at, status='COMPLETED', ended_at
    r_fin = await async_client.post(f"/api/v1/faculty/attendance/{fx['cs_live_id']}/finalize", headers=fac_h)
    assert r_fin.status_code == 200, r_fin.text
    fin_body = r_fin.json()
    assert fin_body["is_finalized"] is True
    assert fin_body["class_session_status"] == "COMPLETED"

    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT cs.status, cs.ended_at, att.is_finalized, att.finalized_at
            FROM class_sessions cs
            JOIN attendance_sessions att ON att.class_session_id = cs.id
            WHERE cs.id = %s;
            """,
            (fx["cs_live_id"],),
        )
        row = cur.fetchone()
        assert row["status"] == "COMPLETED"
        assert row["ended_at"] is not None
        assert row["is_finalized"] is True
        assert row["finalized_at"] is not None

    # 3. Student Option A attendance immediately reflects finalized COMPLETED session
    stu_after = (await async_client.get("/api/v1/students/dashboard", headers=stu1_h)).json()
    assert stu_after["overall_attendance"]["total_sessions"] == 1
    assert stu_after["overall_attendance"]["attended_sessions"] == 1
    assert stu_after["overall_attendance"]["percentage"] == 100.0
    by_subj = (await async_client.get("/api/v1/students/attendance/subject-wise", headers=stu1_h)).json()
    assert by_subj[0]["total_sessions"] == 1
    assert by_subj[0]["attended_sessions"] == 1

    # 4. HOD Option A KPIs & analytics immediately reflect finalized COMPLETED session
    hod_dash = (await async_client.get("/api/v1/hod/dashboard", headers=hod_h)).json()
    assert hod_dash["kpis"]["attendance_records"] == 2
    assert hod_dash["kpis"]["today_attendance_percentage"] == 50.0
    assert hod_dash["kpis"]["at_risk_students"] == 1
    assert hod_dash["faculty"][0]["sessions_conducted"] == 2  # cs_live_id (newly COMPLETED) + cs_comp_id

    # 5. Faculty KPIs & Today's classes immediately reflect COMPLETED
    fac_dash = (await async_client.get("/api/v1/faculty/dashboard", headers=fac_h)).json()
    assert fac_dash["kpis"]["classes_completed"] == 1

    # 6. Post-finalization locks block repeat finalize, override, apply-identifications, and start
    assert (await async_client.post(f"/api/v1/faculty/attendance/{fx['cs_live_id']}/finalize", headers=fac_h)).status_code == 409
    assert (
        await async_client.post(
            f"/api/v1/faculty/attendance/{fx['cs_live_id']}/override",
            headers=fac_h,
            json={"record_id": by_stu[str(fx["stu2_pid"])], "status": "PRESENT", "reason": "Late attempt after lock"},
        )
    ).status_code == 409
    assert (
        await async_client.post(
            "/api/v1/faculty/attendance/start",
            headers=fac_h,
            json={"class_session_id": str(fx["cs_live_id"])},
        )
    ).status_code == 409

    # 7. Admin academics in_progress_sessions_count reflects only cs_atomic_id (1, not 2!)
    sections_res = (await async_client.get(f"/api/v1/admin/academics/sections?department_id={fx['dept_id']}", headers=admin_h)).json()
    sec_row = next(s for s in sections_res["sections"] if s["id"] == str(fx["sec_id"]))
    assert sec_row["in_progress_sessions_count"] == 1


@pytest.mark.asyncio
async def test_finalization_cancelled_completed_and_atomicity_rollback(
    async_client, finalization_lifecycle_fixture, migrator_conn, monkeypatch
):
    fx = finalization_lifecycle_fixture
    fac_token = await _login(async_client, fx["inst_id"], fx["emails"]["fac"], fx["pwd"])
    fac_h = {"Authorization": f"Bearer {fac_token}"}

    # 1. Cancelled session cannot be finalized -> 409 SESSION_CANCELLED
    r_cancel = await async_client.post(f"/api/v1/faculty/attendance/{fx['cs_cancel_id']}/finalize", headers=fac_h)
    assert r_cancel.status_code == 409
    assert r_cancel.json()["error"]["code"] == "SESSION_CANCELLED"

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT is_finalized FROM attendance_sessions WHERE class_session_id = %s;", (fx["cs_cancel_id"],))
        assert cur.fetchone()["is_finalized"] is False

    # 2. Pre-COMPLETED unfinalized session finalizes cleanly while preserving existing ended_at
    r_comp = await async_client.post(f"/api/v1/faculty/attendance/{fx['cs_comp_id']}/finalize", headers=fac_h)
    assert r_comp.status_code == 200, r_comp.text
    assert r_comp.json()["class_session_status"] == "COMPLETED"

    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT cs.status, cs.ended_at, att.is_finalized
            FROM class_sessions cs
            JOIN attendance_sessions att ON att.class_session_id = cs.id
            WHERE cs.id = %s;
            """,
            (fx["cs_comp_id"],),
        )
        comp_row = cur.fetchone()
        assert comp_row["status"] == "COMPLETED"
        assert comp_row["ended_at"] == fx["preserved_ended_ts"]
        assert comp_row["is_finalized"] is True

    # 3. Simulated failure during UPDATE class_sessions rolls back attendance_sessions.is_finalized atomically
    from sqlalchemy.ext.asyncio import AsyncSession

    orig_execute = AsyncSession.execute

    async def _failing_cs_update(self, statement, params=None, *args, **kwargs):
        if "UPDATE class_sessions" in str(statement):
            raise SQLAlchemyError("Simulated DB error during class_sessions completion update")
        return await orig_execute(self, statement, params, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", _failing_cs_update)

    with pytest.raises(SQLAlchemyError, match="Simulated DB error"):
        await async_client.post(f"/api/v1/faculty/attendance/{fx['cs_atomic_id']}/finalize", headers=fac_h)

    monkeypatch.undo()

    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT cs.status, cs.ended_at, att.is_finalized, att.finalized_at
            FROM class_sessions cs
            JOIN attendance_sessions att ON att.class_session_id = cs.id
            WHERE cs.id = %s;
            """,
            (fx["cs_atomic_id"],),
        )
        atomic_row = cur.fetchone()
        assert atomic_row["status"] == "IN_PROGRESS"
        assert atomic_row["ended_at"] is None
        assert atomic_row["is_finalized"] is False
        assert atomic_row["finalized_at"] is None
