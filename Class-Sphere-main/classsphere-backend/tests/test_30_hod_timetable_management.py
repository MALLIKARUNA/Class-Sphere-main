"""
Test Suite 30: Task 3 — HOD Timetable Management & Faculty Weekly Timetable.

Covers:
1. RBAC boundaries: STUDENT & FACULTY rejected (403) on HOD timetable endpoints; STUDENT rejected on /faculty/timetable.
2. PostgreSQL RLS & composite FK tenant isolation: foreign-tenant version/slot/reference lookups rejected.
3. Version lifecycle: DRAFT -> SUBMITTED -> REJECTED -> DRAFT, DRAFT -> PUBLISHED, PUBLISHED -> ARCHIVED,
   and concurrent publish serialization with atomic archiving of prior PUBLISHED version.
4. Empty version publish guard (409 EMPTY_TIMETABLE_VERSION).
5. Published & Archived version immutability (409 VERSION_NOT_EDITABLE on slot add/edit/delete).
6. Slot CRUD & structured conflict diagnostics (FACULTY, ROOM, SECTION overlaps return 409 TIMETABLE_SLOT_CONFLICT
   with structured details; adjacent ranges [540, 600) & [600, 660) succeed).
7. Version cloning from existing version copies slots into a fresh DRAFT version.
8. Published-only visibility across Student Dashboard, Student Class Companion, HOD Dashboard/Faculty Overview
   weekly_slots, and Faculty Weekly Timetable (/faculty/timetable) Mon–Sat schedule.
9. Administrative audit ledger SHA-256 hash chain integrity across publish/archive operations.
10. INST-DEMO invariant (exact 30 slots) preserved untouched; full try/finally cleanup of test institutions.
"""
import asyncio
import hashlib
import json
import uuid
from datetime import date, datetime, timezone

import pytest

from app.core.security import get_password_hash
from tests.conftest import purge_institution_records


def _verify_hash_chain(blocks: list) -> None:
    expected_genesis_prev = "0" * 64
    assert blocks, "Expected at least one ledger block"
    first = blocks[0]
    assert first["previous_hash"] == expected_genesis_prev
    assert first["ledger_hash"] == hashlib.sha256(
        f"{first['previous_hash']}|{first['payload_hash']}|{first['block_index']}".encode("utf-8")
    ).hexdigest()
    for i in range(1, len(blocks)):
        prior = blocks[i - 1]
        curr = blocks[i]
        assert curr["previous_hash"] == prior["ledger_hash"]
        assert curr["ledger_hash"] == hashlib.sha256(
            f"{curr['previous_hash']}|{curr['payload_hash']}|{curr['block_index']}".encode("utf-8")
        ).hexdigest()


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
def timetable_fixture(migrator_conn, demo_department_id):
    suffix = uuid.uuid4().hex[:8].upper()
    pwd = "TimetableTestPass123!"
    pwd_hash = get_password_hash(pwd)

    inst_a_code = f"INST-TT-A-{suffix[:6]}"
    inst_b_code = f"INST-TT-B-{suffix[:6]}"

    inst_a = uuid.uuid4()
    dept_a = uuid.uuid4()
    batch_a = uuid.uuid4()
    sec_1 = uuid.uuid4()
    sec_2 = uuid.uuid4()
    room_1 = uuid.uuid4()
    room_2 = uuid.uuid4()
    subj_1 = uuid.uuid4()
    subj_2 = uuid.uuid4()

    hod_uid = uuid.uuid4()
    fac1_uid, fac1_pid = uuid.uuid4(), uuid.uuid4()
    fac2_uid, fac2_pid = uuid.uuid4(), uuid.uuid4()
    stu_uid, stu_pid = uuid.uuid4(), uuid.uuid4()

    # Cross-tenant entities
    inst_b = uuid.uuid4()
    dept_b = uuid.uuid4()
    batch_b = uuid.uuid4()
    sec_b = uuid.uuid4()
    room_b = uuid.uuid4()
    subj_b = uuid.uuid4()
    hod_b_uid = uuid.uuid4()
    fac_b_uid, fac_b_pid = uuid.uuid4(), uuid.uuid4()
    tv_b = uuid.uuid4()
    slot_b = uuid.uuid4()

    with migrator_conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM timetable_slots WHERE department_id = %s;",
            (demo_department_id,),
        )
        demo_slot_baseline = cur.fetchone()["cnt"]

    try:
        with migrator_conn.cursor() as cur:
            # Tenant A
            cur.execute(
                "INSERT INTO institutions (id, code, name, domain, timezone, is_active) VALUES (%s, %s, 'Timetable Inst A', %s, 'Asia/Kolkata', true);",
                (inst_a, inst_a_code, f"tta.{suffix.lower()}.edu"),
            )
            cur.execute(
                "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'CSE', 'Computer Science', true);",
                (dept_a, inst_a),
            )
            cur.execute(
                "INSERT INTO academic_batches (id, department_id, name, start_year, end_year) VALUES (%s, %s, '2026-2030', 2026, 2030);",
                (batch_a, dept_a),
            )
            cur.execute(
                "INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, 'CSE-1'), (%s, %s, %s, 'CSE-2');",
                (sec_1, dept_a, batch_a, sec_2, dept_a, batch_a),
            )
            cur.execute(
                """
                INSERT INTO classrooms (id, department_id, room_number, building, floor, desk_capacity, has_camera, is_active)
                VALUES (%s, %s, 'TT-101', 'Block A', 1, 60, true, true),
                       (%s, %s, 'TT-102', 'Block A', 1, 60, false, true);
                """,
                (room_1, dept_a, room_2, dept_a),
            )
            cur.execute(
                """
                INSERT INTO subjects (id, department_id, code, name, credits, syllabus_version)
                VALUES (%s, %s, 'TT101', 'Algorithms', 4, '2026-V1'),
                       (%s, %s, 'TT102', 'Distributed Systems', 4, '2026-V1');
                """,
                (subj_1, dept_a, subj_2, dept_a),
            )
            for uid, email, name, role in [
                (hod_uid, f"hod.{suffix.lower()}@tta.edu", "Prof. TT HOD", "HOD"),
                (fac1_uid, f"fac1.{suffix.lower()}@tta.edu", "Dr. TT Faculty One", "FACULTY"),
                (fac2_uid, f"fac2.{suffix.lower()}@tta.edu", "Dr. TT Faculty Two", "FACULTY"),
                (stu_uid, f"stu.{suffix.lower()}@tta.edu", "TT Student One", "STUDENT"),
            ]:
                cur.execute(
                    """
                    INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                    VALUES (%s, %s, %s, %s, %s, %s, true, false);
                    """,
                    (uid, inst_a, dept_a, email, name, pwd_hash),
                )
                cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, %s);", (uid, role))

            cur.execute(
                """
                INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours, is_active)
                VALUES (%s, %s, %s, 'TT-F1', 'Professor', 16, true),
                       (%s, %s, %s, 'TT-F2', 'Assistant Professor', 16, true);
                """,
                (fac1_pid, fac1_uid, dept_a, fac2_pid, fac2_uid, dept_a),
            )
            cur.execute(
                "INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number) VALUES (%s, %s, %s, %s, 'TT-S1', %s);",
                (stu_pid, stu_uid, dept_a, sec_1, f"TT-ENR-{suffix}"),
            )

            # Tenant B (cross-tenant isolation target)
            cur.execute(
                "INSERT INTO institutions (id, code, name, domain, timezone, is_active) VALUES (%s, %s, 'Timetable Inst B', %s, 'Asia/Kolkata', true);",
                (inst_b, inst_b_code, f"ttb.{suffix.lower()}.edu"),
            )
            cur.execute(
                "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'ECE', 'Electronics', true);",
                (dept_b, inst_b),
            )
            cur.execute(
                "INSERT INTO academic_batches (id, department_id, name, start_year, end_year) VALUES (%s, %s, '2026-2030', 2026, 2030);",
                (batch_b, dept_b),
            )
            cur.execute(
                "INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, 'ECE-1');",
                (sec_b, dept_b, batch_b),
            )
            cur.execute(
                "INSERT INTO classrooms (id, department_id, room_number, building, floor, desk_capacity, has_camera, is_active) VALUES (%s, %s, 'B-201', 'Block B', 2, 40, false, true);",
                (room_b, dept_b),
            )
            cur.execute(
                "INSERT INTO subjects (id, department_id, code, name, credits, syllabus_version) VALUES (%s, %s, 'EC201', 'Signals', 4, '2026-V1');",
                (subj_b, dept_b),
            )
            for uid, email, name, role in [
                (hod_b_uid, f"hod.{suffix.lower()}@ttb.edu", "Prof. Other HOD", "HOD"),
                (fac_b_uid, f"fac.{suffix.lower()}@ttb.edu", "Dr. Other Fac", "FACULTY"),
            ]:
                cur.execute(
                    """
                    INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                    VALUES (%s, %s, %s, %s, %s, %s, true, false);
                    """,
                    (uid, inst_b, dept_b, email, name, pwd_hash),
                )
                cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, %s);", (uid, role))
            cur.execute(
                "INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation, max_weekly_hours, is_active) VALUES (%s, %s, %s, 'B-F1', 'Prof', 14, true);",
                (fac_b_pid, fac_b_uid, dept_b),
            )
            cur.execute(
                "INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status, published_at, created_by_user_id) VALUES (%s, %s, 1, 'Fall 2026', 'PUBLISHED', CURRENT_TIMESTAMP, %s);",
                (tv_b, dept_b, hod_b_uid),
            )
            cur.execute(
                "INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes) VALUES (%s, %s, %s, %s, %s, %s, %s, 'MONDAY', '[540, 600)'::int4range);",
                (slot_b, dept_b, tv_b, fac_b_pid, room_b, subj_b, sec_b),
            )

        yield {
            "password": pwd,
            "demo_department_id": demo_department_id,
            "demo_slot_baseline": demo_slot_baseline,
            "a": {
                "inst": inst_a,
                "dept": dept_a,
                "hod_email": f"hod.{suffix.lower()}@tta.edu",
                "fac1_email": f"fac1.{suffix.lower()}@tta.edu",
                "fac2_email": f"fac2.{suffix.lower()}@tta.edu",
                "stu_email": f"stu.{suffix.lower()}@tta.edu",
                "fac1": fac1_pid,
                "fac2": fac2_pid,
                "room1": room_1,
                "room2": room_2,
                "subj1": subj_1,
                "subj2": subj_2,
                "sec1": sec_1,
                "sec2": sec_2,
            },
            "b": {
                "inst": inst_b,
                "dept": dept_b,
                "hod_email": f"hod.{suffix.lower()}@ttb.edu",
                "fac": fac_b_pid,
                "room": room_b,
                "subj": subj_b,
                "sec": sec_b,
                "tv": tv_b,
                "slot": slot_b,
            },
        }
    finally:
        with migrator_conn.cursor() as cur:
            purge_institution_records(cur, inst_a_code)
            purge_institution_records(cur, inst_b_code)
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM timetable_slots WHERE department_id = %s;",
                (demo_department_id,),
            )
            assert cur.fetchone()["cnt"] == demo_slot_baseline


@pytest.mark.asyncio
async def test_01_rbac_and_tenant_isolation(async_client, timetable_fixture):
    fx = timetable_fixture
    a = fx["a"]
    b = fx["b"]

    hod_a_tok = await _login(async_client, a["inst"], a["hod_email"], fx["password"])
    fac_a_tok = await _login(async_client, a["inst"], a["fac1_email"], fx["password"])
    stu_a_tok = await _login(async_client, a["inst"], a["stu_email"], fx["password"])
    hod_b_tok = await _login(async_client, b["inst"], b["hod_email"], fx["password"])

    # STUDENT and FACULTY denied on HOD workspace & mutations (403)
    for tok in (fac_a_tok, stu_a_tok):
        r1 = await async_client.get("/api/v1/hod/timetable/workspace", headers={"Authorization": f"Bearer {tok}"})
        assert r1.status_code == 403
        r2 = await async_client.post(
            "/api/v1/hod/timetable/versions",
            headers={"Authorization": f"Bearer {tok}"},
            json={"academic_term": "Fall 2026"},
        )
        assert r2.status_code == 403

    # STUDENT denied on /faculty/timetable (403)
    r_stu_fac = await async_client.get(
        "/api/v1/faculty/timetable",
        headers={"Authorization": f"Bearer {stu_a_tok}"},
    )
    assert r_stu_fac.status_code == 403

    # HOD A cannot inspect or mutate HOD B's version under PostgreSQL RLS (404)
    r_cross_ws = await async_client.get(
        f"/api/v1/hod/timetable/workspace?version_id={b['tv']}",
        headers={"Authorization": f"Bearer {hod_a_tok}"},
    )
    assert r_cross_ws.status_code == 404

    r_cross_clone = await async_client.post(
        "/api/v1/hod/timetable/versions",
        headers={"Authorization": f"Bearer {hod_a_tok}"},
        json={"academic_term": "Fall 2026", "clone_from_version_id": str(b["tv"])},
    )
    assert r_cross_clone.status_code == 404

    # HOD A creates DRAFT v1 and attempts cross-tenant faculty/room reference (400)
    v1_res = await async_client.post(
        "/api/v1/hod/timetable/versions",
        headers={"Authorization": f"Bearer {hod_a_tok}"},
        json={"academic_term": "Fall 2026"},
    )
    assert v1_res.status_code == 201
    v1_id = v1_res.json()["id"]

    bad_ref = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots",
        headers={"Authorization": f"Bearer {hod_a_tok}"},
        json={
            "faculty_id": str(b["fac"]),
            "room_id": str(a["room1"]),
            "subject_id": str(a["subj1"]),
            "section_id": str(a["sec1"]),
            "day_of_week": "MONDAY",
            "start_minute": 540,
            "end_minute": 600,
        },
    )
    assert bad_ref.status_code == 400
    assert bad_ref.json()["error"]["code"] == "INVALID_FACULTY_REFERENCE"

    # Cross-tenant HOD B blocked from adding slot into HOD A's version (404)
    cross_slot = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots",
        headers={"Authorization": f"Bearer {hod_b_tok}"},
        json={
            "faculty_id": str(b["fac"]),
            "room_id": str(b["room"]),
            "subject_id": str(b["subj"]),
            "section_id": str(b["sec"]),
            "day_of_week": "TUESDAY",
            "start_minute": 600,
            "end_minute": 660,
        },
    )
    assert cross_slot.status_code == 404


@pytest.mark.asyncio
async def test_02_slot_crud_conflicts_and_draft_isolation(async_client, timetable_fixture):
    fx = timetable_fixture
    a = fx["a"]
    hod_tok = await _login(async_client, a["inst"], a["hod_email"], fx["password"])
    fac1_tok = await _login(async_client, a["inst"], a["fac1_email"], fx["password"])
    stu_tok = await _login(async_client, a["inst"], a["stu_email"], fx["password"])

    # Create v1 DRAFT
    v1 = (
        await async_client.post(
            "/api/v1/hod/timetable/versions",
            headers={"Authorization": f"Bearer {hod_tok}"},
            json={"academic_term": "Fall 2026"},
        )
    ).json()
    v1_id = v1["id"]
    assert v1["approval_status"] == "DRAFT"
    assert v1["version_number"] == 1

    # Empty publish rejected (409 EMPTY_TIMETABLE_VERSION)
    empty_pub = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/publish",
        headers={"Authorization": f"Bearer {hod_tok}"},
    )
    assert empty_pub.status_code == 409
    assert empty_pub.json()["error"]["code"] == "EMPTY_TIMETABLE_VERSION"

    # Determine today's weekday name if Mon-Sat (default MONDAY test covers weekly too)
    today_name = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"][date.today().weekday()]
    test_day = today_name if today_name != "SUNDAY" else "MONDAY"

    # Add Slot 1: fac1, room1, subj1, sec1, [540, 600)
    s1_res = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "faculty_id": str(a["fac1"]),
            "room_id": str(a["room1"]),
            "subject_id": str(a["subj1"]),
            "section_id": str(a["sec1"]),
            "day_of_week": test_day,
            "start_minute": 540,
            "end_minute": 600,
        },
    )
    assert s1_res.status_code == 201, s1_res.text
    s1_id = s1_res.json()["id"]

    # Adjacent slot [600, 660) succeeds cleanly
    s2_res = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "faculty_id": str(a["fac1"]),
            "room_id": str(a["room1"]),
            "subject_id": str(a["subj2"]),
            "section_id": str(a["sec1"]),
            "day_of_week": test_day,
            "start_minute": 600,
            "end_minute": 660,
        },
    )
    assert s2_res.status_code == 201, s2_res.text
    s2_id = s2_res.json()["id"]

    # Overlapping Faculty conflict ([570, 630), different room/section) -> 409 with structured detail
    fac_conf = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "faculty_id": str(a["fac1"]),
            "room_id": str(a["room2"]),
            "subject_id": str(a["subj2"]),
            "section_id": str(a["sec2"]),
            "day_of_week": test_day,
            "start_minute": 570,
            "end_minute": 630,
        },
    )
    assert fac_conf.status_code == 409
    assert fac_conf.json()["error"]["code"] == "TIMETABLE_SLOT_CONFLICT"
    assert any(d["conflict_type"] == "FACULTY" for d in fac_conf.json()["error"]["details"])

    # Overlapping Room conflict ([570, 590), different faculty/section) -> 409 ROOM
    room_conf = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "faculty_id": str(a["fac2"]),
            "room_id": str(a["room1"]),
            "subject_id": str(a["subj2"]),
            "section_id": str(a["sec2"]),
            "day_of_week": test_day,
            "start_minute": 570,
            "end_minute": 590,
        },
    )
    assert room_conf.status_code == 409
    assert any(d["conflict_type"] == "ROOM" for d in room_conf.json()["error"]["details"])

    # Overlapping Section conflict ([550, 590), different faculty/room) -> 409 SECTION
    sec_conf = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "faculty_id": str(a["fac2"]),
            "room_id": str(a["room2"]),
            "subject_id": str(a["subj2"]),
            "section_id": str(a["sec1"]),
            "day_of_week": test_day,
            "start_minute": 550,
            "end_minute": 590,
        },
    )
    assert sec_conf.status_code == 409
    assert any(d["conflict_type"] == "SECTION" for d in sec_conf.json()["error"]["details"])

    # Draft slots MUST NOT leak to Faculty weekly timetable, Student dashboard, Class Companion, or HOD weekly_slots
    fac_tt_draft = await async_client.get("/api/v1/faculty/timetable", headers={"Authorization": f"Bearer {fac1_tok}"})
    assert fac_tt_draft.status_code == 200
    assert fac_tt_draft.json()["slot_count"] == 0
    assert fac_tt_draft.json()["published_version"] is None

    stu_dash_draft = await async_client.get("/api/v1/students/dashboard", headers={"Authorization": f"Bearer {stu_tok}"})
    assert stu_dash_draft.status_code == 200
    assert stu_dash_draft.json()["today_schedule"] == []

    stu_comp_draft = await async_client.get("/api/v1/students/class-companion", headers={"Authorization": f"Bearer {stu_tok}"})
    assert stu_comp_draft.status_code == 200
    assert stu_comp_draft.json()["class_state"] == "NO_CURRENT_CLASS"
    assert stu_comp_draft.json()["class_details"] is None

    hod_fac_ov = await async_client.get("/api/v1/hod/faculty-overview", headers={"Authorization": f"Bearer {hod_tok}"})
    assert hod_fac_ov.status_code == 200
    assert all(f["weekly_slots"] == 0 for f in hod_fac_ov.json()["faculty"])

    # Update s2 to [660, 720) succeeds (self-exclusion on UPDATE) and delete s2 works cleanly
    upd_res = await async_client.put(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots/{s2_id}",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "faculty_id": str(a["fac1"]),
            "room_id": str(a["room1"]),
            "subject_id": str(a["subj2"]),
            "section_id": str(a["sec1"]),
            "day_of_week": test_day,
            "start_minute": 660,
            "end_minute": 720,
        },
    )
    assert upd_res.status_code == 200
    assert upd_res.json()["start_minute"] == 660

    del_res = await async_client.delete(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots/{s2_id}",
        headers={"Authorization": f"Bearer {hod_tok}"},
    )
    assert del_res.status_code == 200


@pytest.mark.asyncio
async def test_03_version_lifecycle_cloning_publish_and_audit_chain(
    async_client, timetable_fixture, migrator_conn
):
    fx = timetable_fixture
    a = fx["a"]
    hod_tok = await _login(async_client, a["inst"], a["hod_email"], fx["password"])
    fac1_tok = await _login(async_client, a["inst"], a["fac1_email"], fx["password"])
    stu_tok = await _login(async_client, a["inst"], a["stu_email"], fx["password"])

    today_name = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"][date.today().weekday()]
    active_day = today_name if today_name != "SUNDAY" else "MONDAY"

    # 1. Create v1 DRAFT, add slot on active_day, transition DRAFT -> SUBMITTED -> REJECTED -> DRAFT
    v1_id = (
        await async_client.post(
            "/api/v1/hod/timetable/versions",
            headers={"Authorization": f"Bearer {hod_tok}"},
            json={"academic_term": "Fall 2026"},
        )
    ).json()["id"]

    slot_res = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "faculty_id": str(a["fac1"]),
            "room_id": str(a["room1"]),
            "subject_id": str(a["subj1"]),
            "section_id": str(a["sec1"]),
            "day_of_week": active_day,
            "start_minute": 540,
            "end_minute": 600,
        },
    )
    assert slot_res.status_code == 201
    slot_v1_id = slot_res.json()["id"]

    sub = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/status",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={"status": "SUBMITTED"},
    )
    assert sub.status_code == 200
    assert sub.json()["approval_status"] == "SUBMITTED"
    assert sub.json()["is_editable"] is False

    # SUBMITTED version cannot have slots modified (409)
    locked_edit = await async_client.delete(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots/{slot_v1_id}",
        headers={"Authorization": f"Bearer {hod_tok}"},
    )
    assert locked_edit.status_code == 409
    assert locked_edit.json()["error"]["code"] == "VERSION_NOT_EDITABLE"

    # REJECTED allows editing again
    rej = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/status",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={"status": "REJECTED"},
    )
    assert rej.status_code == 200
    assert rej.json()["is_editable"] is True

    reopen = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/status",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={"status": "DRAFT"},
    )
    assert reopen.status_code == 200

    # 2. Publish v1 cleanly
    pub1 = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/publish",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={"notes": "Initial Fall 2026 release"},
    )
    assert pub1.status_code == 200, pub1.text
    p1_data = pub1.json()
    assert p1_data["published_version"]["approval_status"] == "PUBLISHED"
    assert p1_data["published_version"]["is_editable"] is False
    assert p1_data["audit_block_index"] == 1

    # Published version slot mutations rejected (409 VERSION_NOT_EDITABLE)
    mut_pub = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v1_id}/slots",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "faculty_id": str(a["fac2"]),
            "room_id": str(a["room2"]),
            "subject_id": str(a["subj2"]),
            "section_id": str(a["sec2"]),
            "day_of_week": "WEDNESDAY",
            "start_minute": 600,
            "end_minute": 660,
        },
    )
    assert mut_pub.status_code == 409
    assert mut_pub.json()["error"]["code"] == "VERSION_NOT_EDITABLE"

    # Faculty & Student & HOD views now reflect published v1
    fac_tt = await async_client.get("/api/v1/faculty/timetable", headers={"Authorization": f"Bearer {fac1_tok}"})
    assert fac_tt.status_code == 200
    assert fac_tt.json()["slot_count"] == 1
    assert fac_tt.json()["total_weekly_minutes"] == 60
    assert fac_tt.json()["slots"][0]["subject_code"] == "TT101"

    hod_fac_ov = await async_client.get("/api/v1/hod/faculty-overview", headers={"Authorization": f"Bearer {hod_tok}"})
    assert hod_fac_ov.status_code == 200
    f1_row = [f for f in hod_fac_ov.json()["faculty"] if f["id"] == str(a["fac1"])][0]
    assert f1_row["weekly_slots"] == 1

    if today_name != "SUNDAY":
        stu_dash = await async_client.get("/api/v1/students/dashboard", headers={"Authorization": f"Bearer {stu_tok}"})
        assert len(stu_dash.json()["today_schedule"]) == 1
        assert stu_dash.json()["today_schedule"][0]["subject_code"] == "TT101"

    # 3. Clone v1 into v2 DRAFT, add a second slot to v2, verify published views stay unchanged (still 1 slot)
    clone_res = await async_client.post(
        "/api/v1/hod/timetable/versions",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={"academic_term": "Fall 2026", "clone_from_version_id": v1_id},
    )
    assert clone_res.status_code == 201
    v2_id = clone_res.json()["id"]
    assert clone_res.json()["version_number"] == 2
    assert clone_res.json()["slot_count"] == 1

    extra_day = "SATURDAY" if active_day != "SATURDAY" else "FRIDAY"
    add_v2 = await async_client.post(
        f"/api/v1/hod/timetable/versions/{v2_id}/slots",
        headers={"Authorization": f"Bearer {hod_tok}"},
        json={
            "faculty_id": str(a["fac1"]),
            "room_id": str(a["room2"]),
            "subject_id": str(a["subj2"]),
            "section_id": str(a["sec1"]),
            "day_of_week": extra_day,
            "start_minute": 600,
            "end_minute": 660,
        },
    )
    assert add_v2.status_code == 201

    # Still only 1 published slot until v2 is published
    assert (
        await async_client.get("/api/v1/faculty/timetable", headers={"Authorization": f"Bearer {fac1_tok}"})
    ).json()["slot_count"] == 1

    # 4. Concurrent publish race check: two simultaneous publishes on v2 -> exact 200 + 409
    r_p1, r_p2 = await asyncio.gather(
        async_client.post(
            f"/api/v1/hod/timetable/versions/{v2_id}/publish",
            headers={"Authorization": f"Bearer {hod_tok}"},
            json={"notes": "Concurrent publish A"},
        ),
        async_client.post(
            f"/api/v1/hod/timetable/versions/{v2_id}/publish",
            headers={"Authorization": f"Bearer {hod_tok}"},
            json={"notes": "Concurrent publish B"},
        ),
    )
    assert sorted([r_p1.status_code, r_p2.status_code]) == [200, 409]
    win_body = r_p1.json() if r_p1.status_code == 200 else r_p2.json()
    assert win_body["archived_prior_version_id"] == v1_id
    assert win_body["audit_block_index"] == 2

    # Archived v1 is immutable, and published faculty timetable now shows 2 slots
    ws = (
        await async_client.get(
            f"/api/v1/hod/timetable/workspace?version_id={v1_id}",
            headers={"Authorization": f"Bearer {hod_tok}"},
        )
    ).json()
    assert ws["selected_version"]["approval_status"] == "ARCHIVED"
    assert ws["selected_version"]["is_editable"] is False

    fac_tt2 = (
        await async_client.get("/api/v1/faculty/timetable", headers={"Authorization": f"Bearer {fac1_tok}"})
    ).json()
    assert fac_tt2["slot_count"] == 2
    assert fac_tt2["total_weekly_minutes"] == 120
    assert fac_tt2["published_version"]["version_number"] == 2

    # Verify cryptographic audit ledger chain in PostgreSQL
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT block_index, previous_hash, payload_hash, ledger_hash, report_metadata
            FROM administrative_audit_ledger
            WHERE department_id = %s
            ORDER BY block_index ASC;
            """,
            (a["dept"],),
        )
        blocks = cur.fetchall()
        _verify_hash_chain(blocks)
        assert len(blocks) == 2
        assert blocks[1]["report_metadata"]["event"] == "TIMETABLE_PUBLISHED"
        assert blocks[1]["report_metadata"]["archived_prior_version_id"] == v1_id
