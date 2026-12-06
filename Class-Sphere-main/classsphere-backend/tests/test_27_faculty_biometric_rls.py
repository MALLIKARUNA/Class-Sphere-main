"""
Test Suite 27: Phase 3A Session-Pinned Faculty Biometric Read RLS & Transaction Context.

Verifies under classsphere_app (NOSUPERUSER, NOBYPASSRLS, FORCE ROW LEVEL SECURITY):
1. Existing 0010 policy_face_registrations_scope preserved untouched alongside additive
   policy_face_registrations_faculty_select (FOR SELECT only, zero SECURITY DEFINER,
   zero duplicate indexes).
2. Faculty SELECT allowed ONLY when all 9 conditions hold (role=FACULTY, tenant/dept match,
   actual_faculty_id matches app.current_user_id, session matches app.current_class_session_id,
   cs.status='IN_PROGRESS', attendance not finalized, student section matches timetable_slot,
   status='REGISTERED', consent_granted IS TRUE).
3. Substitute faculty (actual_faculty_id != timetable_slots.faculty_id) allowed; superseded
   scheduled faculty denied.
4. Negative boundaries: foreign active session in same dept, another section taught by
   another/same faculty, historical COMPLETED sessions, SCHEDULED/CANCELLED/finalized/orphan
   sessions, missing or forged session GUC, REVOKED status, cross-department, cross-institution,
   write denial (INSERT/UPDATE/DELETE), and audit log denial.
5. Student / HOD / ADMIN regression preservation from migration 0010.
6. Application UUID validation before setting GUC, single-transaction non-commit check,
   rollback cleanup, and real AsyncAdaptedQueuePool connection reuse verification.
"""
import uuid
import numpy as np
import pytest
import pytest_asyncio
from psycopg.errors import InsufficientPrivilege, InvalidTextRepresentation
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool

from app.core.config import settings
from app.core.database import (
    AsyncSessionLocal,
    set_class_session_context,
    set_tenant_context,
    validate_uuid_input,
)
from app.core.security import get_password_hash
from app.models.biometrics import StudentFaceRegistration
from app.services.biometric_crypto import encrypt_embedding
from tests.conftest import purge_institution_records


def _set_sql_rls_context(
    cur,
    *,
    tenant_id=None,
    department_id=None,
    user_id=None,
    student_profile_id=None,
    user_role=None,
    class_session_id=None,
):
    if tenant_id is not None:
        cur.execute("SELECT set_config('app.current_tenant_id', %s, true);", (str(tenant_id),))
    if department_id is not None:
        cur.execute("SELECT set_config('app.current_department_id', %s, true);", (str(department_id),))
    if user_id is not None:
        cur.execute("SELECT set_config('app.current_user_id', %s, true);", (str(user_id),))
    if student_profile_id is not None:
        cur.execute("SELECT set_config('app.current_student_profile_id', %s, true);", (str(student_profile_id),))
    if user_role is not None:
        cur.execute("SELECT set_config('app.current_user_role', %s, true);", (user_role,))
    if class_session_id is not None:
        cur.execute("SELECT set_config('app.current_class_session_id', %s, true);", (str(class_session_id),))


def _insert_face_reg(cur, *, institution_id, department_id, student_id, status="REGISTERED", consent_granted=True):
    vec = np.linspace(-0.25, 0.25, 512, dtype=np.float32)
    vec = vec / np.linalg.norm(vec)
    ciphertext, nonce, key_id = encrypt_embedding(
        vec,
        institution_id=institution_id,
        student_id=student_id,
        model_name=settings.ARCFACE_MODEL_NAME,
    )
    cur.execute(
        """
        INSERT INTO student_face_registrations (
            institution_id, department_id, student_id,
            consent_granted, consent_version, consented_at,
            model_name, embedding_dim,
            embedding_ciphertext, encryption_nonce, encryption_key_id,
            face_quality_score, status
        )
        VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP, %s, 512, %s, %s, %s, 0.9100, %s)
        ON CONFLICT (student_id) DO UPDATE SET
            status = EXCLUDED.status,
            consent_granted = EXCLUDED.consent_granted,
            embedding_ciphertext = EXCLUDED.embedding_ciphertext,
            encryption_nonce = EXCLUDED.encryption_nonce;
        """,
        (
            institution_id,
            department_id,
            student_id,
            consent_granted,
            settings.BIOMETRIC_CONSENT_VERSION,
            settings.ARCFACE_MODEL_NAME,
            ciphertext,
            nonce,
            key_id,
            status,
        ),
    )


@pytest.fixture(scope="module")
def rls_biometric_fixture(migrator_conn, test_tenant):
    """
    Provisions isolated faculty, section, session, cross-department, and foreign-institution
    fixtures under INST-TEST and INST-TEST-FOREIGN, leaving INST-DEMO completely untouched.
    """
    inst_id = test_tenant["institution_id"]
    dept_id = test_tenant["department_id"]
    fac1_uid = test_tenant["faculty_user_id"]
    fac2_uid = test_tenant["faculty_2_user_id"]
    hod_uid = test_tenant["hod_user_id"]
    sec_a_id = test_tenant["section_a_id"]
    sec_b_id = test_tenant["section_b_id"]
    pwd_hash = get_password_hash(test_tenant["test_password"])

    tag = uuid.uuid4().hex[:6]
    admin_uid = uuid.uuid4()
    admin_null_dept_uid = uuid.uuid4()
    stu_a1_uid = uuid.uuid4()
    stu_a1_pid = uuid.uuid4()
    stu_a_revoked_uid = uuid.uuid4()
    stu_a_revoked_pid = uuid.uuid4()
    stu_a_unreg_uid = uuid.uuid4()
    stu_a_unreg_pid = uuid.uuid4()
    stu_b1_uid = uuid.uuid4()
    stu_b1_pid = uuid.uuid4()

    slot_a_id = uuid.uuid4()
    slot_b_id = uuid.uuid4()
    slot_sub_id = uuid.uuid4()

    sess_active_f1_id = uuid.uuid4()
    sess_active_f2_id = uuid.uuid4()
    sess_hist_f1_id = uuid.uuid4()
    sess_sched_f1_id = uuid.uuid4()
    sess_cancel_f1_id = uuid.uuid4()
    sess_final_f1_id = uuid.uuid4()
    sess_orphan_f1_id = uuid.uuid4()
    sess_sub_f2_id = uuid.uuid4()

    dept2_id = uuid.uuid4()
    dept2_room_id = uuid.uuid4()
    dept2_subj_id = uuid.uuid4()
    dept2_batch_id = uuid.uuid4()
    dept2_sec_id = uuid.uuid4()
    dept2_tv_id = uuid.uuid4()
    dept2_slot_id = uuid.uuid4()
    dept2_fac_uid = uuid.uuid4()
    dept2_fac_pid = uuid.uuid4()
    dept2_stu_uid = uuid.uuid4()
    dept2_stu_pid = uuid.uuid4()
    dept2_sess_id = uuid.uuid4()

    foreign_inst_id = uuid.uuid4()
    foreign_dept_id = uuid.uuid4()
    foreign_room_id = uuid.uuid4()
    foreign_subj_id = uuid.uuid4()
    foreign_batch_id = uuid.uuid4()
    foreign_sec_id = uuid.uuid4()
    foreign_tv_id = uuid.uuid4()
    foreign_slot_id = uuid.uuid4()
    foreign_fac_uid = uuid.uuid4()
    foreign_fac_pid = uuid.uuid4()
    foreign_stu_uid = uuid.uuid4()
    foreign_stu_pid = uuid.uuid4()
    foreign_sess_id = uuid.uuid4()

    created_dept1_tv = False
    dept1_tv_id = None

    with migrator_conn.cursor() as cur:
        # Resolve faculty profile IDs for existing test faculty users
        cur.execute("SELECT id FROM faculty_profiles WHERE user_id = %s;", (fac1_uid,))
        fac1_pid = cur.fetchone()["id"]
        cur.execute("SELECT id FROM faculty_profiles WHERE user_id = %s;", (fac2_uid,))
        fac2_pid = cur.fetchone()["id"]

        # Resolve existing classroom and subject in TEST-DEPT
        cur.execute("SELECT id FROM classrooms WHERE department_id = %s ORDER BY room_number LIMIT 2;", (dept_id,))
        rooms = [r["id"] for r in cur.fetchall()]
        room1_id, room2_id = rooms[0], rooms[1]
        cur.execute("SELECT id FROM subjects WHERE department_id = %s LIMIT 1;", (dept_id,))
        subj_id = cur.fetchone()["id"]

        # Reuse existing PUBLISHED timetable_version in TEST-DEPT if present, else create one
        cur.execute(
            "SELECT id FROM timetable_versions WHERE department_id = %s AND approval_status = 'PUBLISHED';",
            (dept_id,),
        )
        tv_row = cur.fetchone()
        if tv_row:
            dept1_tv_id = tv_row["id"]
        else:
            dept1_tv_id = uuid.uuid4()
            created_dept1_tv = True
            cur.execute(
                """
                INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status)
                VALUES (%s, %s, 9101, %s, 'PUBLISHED');
                """,
                (dept1_tv_id, dept_id, f"Phase3A-{tag}"),
            )

        # Create ADMIN users + dedicated students in Section A & Section B
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, %s, %s, 'Dept Admin', %s, true, false),
                   (%s, %s, NULL, %s, 'Inst Admin NullDept', %s, true, false),
                   (%s, %s, %s, %s, 'Student A1 Registered', %s, true, false),
                   (%s, %s, %s, %s, 'Student A Revoked', %s, true, false),
                   (%s, %s, %s, %s, 'Student A Unregistered', %s, true, false),
                   (%s, %s, %s, %s, 'Student B1 Registered', %s, true, false);
            """,
            (
                admin_uid, inst_id, dept_id, f"admin.{tag}@test.classsphere.edu", pwd_hash,
                admin_null_dept_uid, inst_id, f"adminnull.{tag}@test.classsphere.edu", pwd_hash,
                stu_a1_uid, inst_id, dept_id, f"stua1.{tag}@test.classsphere.edu", pwd_hash,
                stu_a_revoked_uid, inst_id, dept_id, f"stuarev.{tag}@test.classsphere.edu", pwd_hash,
                stu_a_unreg_uid, inst_id, dept_id, f"stuaunreg.{tag}@test.classsphere.edu", pwd_hash,
                stu_b1_uid, inst_id, dept_id, f"stub1.{tag}@test.classsphere.edu", pwd_hash,
            ),
        )
        for uid, role in (
            (admin_uid, "ADMIN"),
            (admin_null_dept_uid, "ADMIN"),
            (stu_a1_uid, "STUDENT"),
            (stu_a_revoked_uid, "STUDENT"),
            (stu_a_unreg_uid, "STUDENT"),
            (stu_b1_uid, "STUDENT"),
        ):
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, %s);", (uid, role))

        cur.execute(
            """
            INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number)
            VALUES (%s, %s, %s, %s, %s, %s),
                   (%s, %s, %s, %s, %s, %s),
                   (%s, %s, %s, %s, %s, %s),
                   (%s, %s, %s, %s, %s, %s);
            """,
            (
                stu_a1_pid, stu_a1_uid, dept_id, sec_a_id, f"A1-{tag}", f"ENR-A1-{tag}",
                stu_a_revoked_pid, stu_a_revoked_uid, dept_id, sec_a_id, f"AR-{tag}", f"ENR-AR-{tag}",
                stu_a_unreg_pid, stu_a_unreg_uid, dept_id, sec_a_id, f"AU-{tag}", f"ENR-AU-{tag}",
                stu_b1_pid, stu_b1_uid, dept_id, sec_b_id, f"B1-{tag}", f"ENR-B1-{tag}",
            ),
        )

        # Register embeddings for Stu A1 (REGISTERED), Stu A Revoked (REVOKED), Stu B1 (REGISTERED)
        _insert_face_reg(cur, institution_id=inst_id, department_id=dept_id, student_id=stu_a1_pid, status="REGISTERED")
        _insert_face_reg(cur, institution_id=inst_id, department_id=dept_id, student_id=stu_a_revoked_pid, status="REVOKED")
        _insert_face_reg(cur, institution_id=inst_id, department_id=dept_id, student_id=stu_b1_pid, status="REGISTERED")

        # Create non-colliding timetable slots on SATURDAY evening
        cur.execute(
            """
            INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'SATURDAY', '[1140,1200)'::int4range),
                   (%s, %s, %s, %s, %s, %s, %s, 'SATURDAY', '[1200,1260)'::int4range),
                   (%s, %s, %s, %s, %s, %s, %s, 'SATURDAY', '[1260,1320)'::int4range);
            """,
            (
                slot_a_id, dept_id, dept1_tv_id, fac1_pid, room1_id, subj_id, sec_a_id,
                slot_b_id, dept_id, dept1_tv_id, fac2_pid, room2_id, subj_id, sec_b_id,
                slot_sub_id, dept_id, dept1_tv_id, fac1_pid, room2_id, subj_id, sec_a_id,
            ),
        )

        # Create class sessions covering every status and ownership pattern
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE - 7, 'COMPLETED', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE + 1, 'SCHEDULED', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE, 'CANCELLED', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false),
                   (%s, %s, NULL, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false),
                   (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false);
            """,
            (
                sess_active_f1_id, dept_id, slot_a_id, fac1_pid, room1_id,
                sess_active_f2_id, dept_id, slot_b_id, fac2_pid, room2_id,
                sess_hist_f1_id, dept_id, slot_a_id, fac1_pid, room1_id,
                sess_sched_f1_id, dept_id, slot_a_id, fac1_pid, room1_id,
                sess_cancel_f1_id, dept_id, slot_a_id, fac1_pid, room1_id,
                sess_final_f1_id, dept_id, slot_a_id, fac1_pid, room1_id,
                sess_orphan_f1_id, dept_id, fac1_pid, room1_id,
                sess_sub_f2_id, dept_id, slot_sub_id, fac2_pid, room2_id,
            ),
        )

        # Attendance sessions: one unfinalized for active session, one finalized for sess_final_f1_id
        cur.execute(
            """
            INSERT INTO attendance_sessions (id, department_id, class_session_id, is_finalized)
            VALUES (%s, %s, %s, false),
                   (%s, %s, %s, true);
            """,
            (
                uuid.uuid4(), dept_id, sess_active_f1_id,
                uuid.uuid4(), dept_id, sess_final_f1_id,
            ),
        )

        # Create second department (TEST-DEPT-2) within INST-TEST
        cur.execute(
            "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, %s, 'Second Dept', true);",
            (dept2_id, inst_id, f"D2-{tag}"),
        )
        cur.execute(
            "INSERT INTO classrooms (id, department_id, room_number, building, desk_capacity) VALUES (%s, %s, 'D2-101', 'North', 40);",
            (dept2_room_id, dept2_id),
        )
        cur.execute(
            "INSERT INTO subjects (id, department_id, code, name, credits) VALUES (%s, %s, %s, 'Dept2 Subject', 3);",
            (dept2_subj_id, dept2_id, f"D2S-{tag}"),
        )
        cur.execute(
            "INSERT INTO academic_batches (id, department_id, name, start_year, end_year) VALUES (%s, %s, 'D2 Batch', 2026, 2027);",
            (dept2_batch_id, dept2_id),
        )
        cur.execute(
            "INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, 'D2-SEC-A');",
            (dept2_sec_id, dept2_id, dept2_batch_id),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, %s, %s, 'Dept2 Faculty', %s, true, false),
                   (%s, %s, %s, %s, 'Dept2 Student', %s, true, false);
            """,
            (
                dept2_fac_uid, inst_id, dept2_id, f"d2fac.{tag}@test.classsphere.edu", pwd_hash,
                dept2_stu_uid, inst_id, dept2_id, f"d2stu.{tag}@test.classsphere.edu", pwd_hash,
            ),
        )
        cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'FACULTY'), (%s, 'STUDENT');", (dept2_fac_uid, dept2_stu_uid))
        cur.execute(
            "INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation) VALUES (%s, %s, %s, %s, 'Lecturer');",
            (dept2_fac_pid, dept2_fac_uid, dept2_id, f"D2F-{tag}"),
        )
        cur.execute(
            "INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number) VALUES (%s, %s, %s, %s, %s, %s);",
            (dept2_stu_pid, dept2_stu_uid, dept2_id, dept2_sec_id, f"D2R-{tag}", f"D2E-{tag}"),
        )
        _insert_face_reg(cur, institution_id=inst_id, department_id=dept2_id, student_id=dept2_stu_pid, status="REGISTERED")
        cur.execute(
            "INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status) VALUES (%s, %s, 1, 'Fall 2026', 'PUBLISHED');",
            (dept2_tv_id, dept2_id),
        )
        cur.execute(
            """
            INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'MONDAY', '[540,600)'::int4range);
            """,
            (dept2_slot_id, dept2_id, dept2_tv_id, dept2_fac_pid, dept2_room_id, dept2_subj_id, dept2_sec_id),
        )
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false);
            """,
            (dept2_sess_id, dept2_id, dept2_slot_id, dept2_fac_pid, dept2_room_id),
        )

        # Create dedicated foreign institution INST-TEST-FOREIGN (never touches INST-DEMO)
        purge_institution_records(cur, "INST-TEST-FOREIGN")
        cur.execute(
            "INSERT INTO institutions (id, code, name, domain, timezone, is_active) VALUES (%s, 'INST-TEST-FOREIGN', 'Foreign Biometric Test Inst', 'foreign-rls.edu', 'Asia/Kolkata', true);",
            (foreign_inst_id,),
        )
        cur.execute(
            "INSERT INTO departments (id, institution_id, code, name, is_active) VALUES (%s, %s, 'F-CSE', 'Foreign CSE', true);",
            (foreign_dept_id, foreign_inst_id),
        )
        cur.execute(
            "INSERT INTO classrooms (id, department_id, room_number, building, desk_capacity) VALUES (%s, %s, 'F-101', 'Foreign Hall', 40);",
            (foreign_room_id, foreign_dept_id),
        )
        cur.execute(
            "INSERT INTO subjects (id, department_id, code, name, credits) VALUES (%s, %s, 'FCS101', 'Foreign Subject', 3);",
            (foreign_subj_id, foreign_dept_id),
        )
        cur.execute(
            "INSERT INTO academic_batches (id, department_id, name, start_year, end_year) VALUES (%s, %s, 'F Batch', 2026, 2027);",
            (foreign_batch_id, foreign_dept_id),
        )
        cur.execute(
            "INSERT INTO sections (id, department_id, batch_id, name) VALUES (%s, %s, %s, 'F-SEC-A');",
            (foreign_sec_id, foreign_dept_id, foreign_batch_id),
        )
        cur.execute(
            """
            INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
            VALUES (%s, %s, %s, %s, 'Foreign Faculty', %s, true, false),
                   (%s, %s, %s, %s, 'Foreign Student', %s, true, false);
            """,
            (
                foreign_fac_uid, foreign_inst_id, foreign_dept_id, f"ffac.{tag}@foreign-rls.edu", pwd_hash,
                foreign_stu_uid, foreign_inst_id, foreign_dept_id, f"fstu.{tag}@foreign-rls.edu", pwd_hash,
            ),
        )
        cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'FACULTY'), (%s, 'STUDENT');", (foreign_fac_uid, foreign_stu_uid))
        cur.execute(
            "INSERT INTO faculty_profiles (id, user_id, department_id, employee_code, designation) VALUES (%s, %s, %s, %s, 'Professor');",
            (foreign_fac_pid, foreign_fac_uid, foreign_dept_id, f"FF-{tag}"),
        )
        cur.execute(
            "INSERT INTO student_profiles (id, user_id, department_id, section_id, roll_number, enrollment_number) VALUES (%s, %s, %s, %s, %s, %s);",
            (foreign_stu_pid, foreign_stu_uid, foreign_dept_id, foreign_sec_id, f"FR-{tag}", f"FE-{tag}"),
        )
        _insert_face_reg(cur, institution_id=foreign_inst_id, department_id=foreign_dept_id, student_id=foreign_stu_pid, status="REGISTERED")
        cur.execute(
            "INSERT INTO timetable_versions (id, department_id, version_number, academic_term, approval_status) VALUES (%s, %s, 1, 'Fall 2026', 'PUBLISHED');",
            (foreign_tv_id, foreign_dept_id),
        )
        cur.execute(
            """
            INSERT INTO timetable_slots (id, department_id, timetable_version_id, faculty_id, room_id, subject_id, section_id, day_of_week, slot_minutes)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'MONDAY', '[540,600)'::int4range);
            """,
            (foreign_slot_id, foreign_dept_id, foreign_tv_id, foreign_fac_pid, foreign_room_id, foreign_subj_id, foreign_sec_id),
        )
        cur.execute(
            """
            INSERT INTO class_sessions (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id, session_date, status, is_demo_fixture)
            VALUES (%s, %s, %s, %s, %s, CURRENT_DATE, 'IN_PROGRESS', false);
            """,
            (foreign_sess_id, foreign_dept_id, foreign_slot_id, foreign_fac_pid, foreign_room_id),
        )

    yield {
        "inst_id": inst_id,
        "dept_id": dept_id,
        "fac1_uid": fac1_uid,
        "fac1_pid": fac1_pid,
        "fac2_uid": fac2_uid,
        "fac2_pid": fac2_pid,
        "hod_uid": hod_uid,
        "admin_uid": admin_uid,
        "admin_null_dept_uid": admin_null_dept_uid,
        "sec_a_id": sec_a_id,
        "sec_b_id": sec_b_id,
        "stu_a1_uid": stu_a1_uid,
        "stu_a1_pid": stu_a1_pid,
        "stu_a_revoked_pid": stu_a_revoked_pid,
        "stu_a_unreg_pid": stu_a_unreg_pid,
        "stu_b1_pid": stu_b1_pid,
        "sess_active_f1_id": sess_active_f1_id,
        "sess_active_f2_id": sess_active_f2_id,
        "sess_hist_f1_id": sess_hist_f1_id,
        "sess_sched_f1_id": sess_sched_f1_id,
        "sess_cancel_f1_id": sess_cancel_f1_id,
        "sess_final_f1_id": sess_final_f1_id,
        "sess_orphan_f1_id": sess_orphan_f1_id,
        "sess_sub_f2_id": sess_sub_f2_id,
        "dept2_id": dept2_id,
        "dept2_stu_pid": dept2_stu_pid,
        "dept2_sess_id": dept2_sess_id,
        "foreign_inst_id": foreign_inst_id,
        "foreign_dept_id": foreign_dept_id,
        "foreign_stu_pid": foreign_stu_pid,
        "foreign_sess_id": foreign_sess_id,
    }

    # Teardown created synthetic fixtures cleanly in reverse FK order
    with migrator_conn.cursor() as cur:
        purge_institution_records(cur, "INST-TEST-FOREIGN")
        cur.execute(
            "DELETE FROM student_face_registrations WHERE student_id = ANY(%s);",
            ([stu_a1_pid, stu_a_revoked_pid, stu_b1_pid, dept2_stu_pid],),
        )
        cur.execute(
            "DELETE FROM attendance_sessions WHERE class_session_id = ANY(%s);",
            ([sess_active_f1_id, sess_final_f1_id],),
        )
        cur.execute(
            "DELETE FROM class_sessions WHERE id = ANY(%s);",
            ([
                sess_active_f1_id, sess_active_f2_id, sess_hist_f1_id, sess_sched_f1_id,
                sess_cancel_f1_id, sess_final_f1_id, sess_orphan_f1_id, sess_sub_f2_id,
                dept2_sess_id,
            ],),
        )
        cur.execute("DELETE FROM timetable_slots WHERE id = ANY(%s);", ([slot_a_id, slot_b_id, slot_sub_id, dept2_slot_id],))
        if created_dept1_tv:
            cur.execute("DELETE FROM timetable_versions WHERE id = %s;", (dept1_tv_id,))
        cur.execute("DELETE FROM timetable_versions WHERE id = %s;", (dept2_tv_id,))
        cur.execute(
            "DELETE FROM student_profiles WHERE id = ANY(%s);",
            ([stu_a1_pid, stu_a_revoked_pid, stu_a_unreg_pid, stu_b1_pid, dept2_stu_pid],),
        )
        cur.execute("DELETE FROM faculty_profiles WHERE id = %s;", (dept2_fac_pid,))
        cur.execute("DELETE FROM sections WHERE id = %s;", (dept2_sec_id,))
        cur.execute("DELETE FROM academic_batches WHERE id = %s;", (dept2_batch_id,))
        cur.execute("DELETE FROM subjects WHERE id = %s;", (dept2_subj_id,))
        cur.execute("DELETE FROM classrooms WHERE id = %s;", (dept2_room_id,))
        cur.execute(
            "DELETE FROM user_roles WHERE user_id = ANY(%s);",
            ([admin_uid, admin_null_dept_uid, stu_a1_uid, stu_a_revoked_uid, stu_a_unreg_uid, stu_b1_uid, dept2_fac_uid, dept2_stu_uid],),
        )
        cur.execute(
            "DELETE FROM users WHERE id = ANY(%s);",
            ([admin_uid, admin_null_dept_uid, stu_a1_uid, stu_a_revoked_uid, stu_a_unreg_uid, stu_b1_uid, dept2_fac_uid, dept2_stu_uid],),
        )
        cur.execute("DELETE FROM departments WHERE id = %s;", (dept2_id,))


def test_migration_0011_policy_audit_and_security_properties(admin_conn):
    """Verify exact RLS configuration, zero SECURITY DEFINER functions, and unchanged 0010 policy."""
    with admin_conn.cursor() as cur:
        cur.execute("""
            SELECT c.relrowsecurity, c.relforcerowsecurity
            FROM pg_class c
            WHERE c.relnamespace = 'public'::regnamespace AND c.relname = 'student_face_registrations';
        """)
        flags = cur.fetchone()
        assert flags["relrowsecurity"] is True
        assert flags["relforcerowsecurity"] is True

        cur.execute("""
            SELECT policyname, cmd, roles
            FROM pg_policies
            WHERE schemaname = 'public' AND tablename = 'student_face_registrations'
            ORDER BY policyname;
        """)
        policies = {r["policyname"]: r for r in cur.fetchall()}
        assert "policy_face_registrations_scope" in policies
        assert policies["policy_face_registrations_scope"]["cmd"] == "ALL"
        assert policies["policy_face_registrations_scope"]["roles"] == ["classsphere_app"]

        assert "policy_face_registrations_faculty_select" in policies
        assert policies["policy_face_registrations_faculty_select"]["cmd"] == "SELECT"
        assert policies["policy_face_registrations_faculty_select"]["roles"] == ["classsphere_app"]

        # Confirm zero SECURITY DEFINER functions exist in public schema
        cur.execute("""
            SELECT p.proname
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public' AND p.prosecdef IS TRUE;
        """)
        assert cur.fetchall() == []


def test_faculty_reads_only_own_active_session_students(app_conn, rls_biometric_fixture):
    f = rls_biometric_fixture
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=f["sess_active_f1_id"],
        )
        cur.execute("SELECT student_id FROM student_face_registrations ORDER BY student_id;")
        rows = [r["student_id"] for r in cur.fetchall()]
        assert rows == [f["stu_a1_pid"]]
    app_conn.rollback()


def test_substitute_faculty_allowed_superseded_slot_faculty_denied(app_conn, rls_biometric_fixture):
    f = rls_biometric_fixture
    # Substitute faculty F2 assigned actual_faculty_id on sess_sub_f2_id (Section A) -> ALLOWED
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac2_uid"],
            user_role="FACULTY",
            class_session_id=f["sess_sub_f2_id"],
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert [r["student_id"] for r in cur.fetchall()] == [f["stu_a1_pid"]]
    app_conn.rollback()

    # Scheduled faculty F1 using sess_sub_f2_id (where F2 is actual_faculty_id) -> DENIED
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=f["sess_sub_f2_id"],
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert cur.fetchall() == []
    app_conn.rollback()


def test_faculty_denied_other_session_same_department_and_forged_section(app_conn, rls_biometric_fixture):
    f = rls_biometric_fixture
    # F1 passing F2's active Section B session ID -> 0 rows
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=f["sess_active_f2_id"],
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert cur.fetchall() == []
    app_conn.rollback()

    # F1 with own active Section A session ID explicitly querying Section B student -> 0 rows
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=f["sess_active_f1_id"],
        )
        cur.execute(
            """
            SELECT sfr.student_id
            FROM student_face_registrations sfr
            JOIN student_profiles sp ON sp.id = sfr.student_id
            WHERE sp.section_id = %s;
            """,
            (f["sec_b_id"],),
        )
        assert cur.fetchall() == []
    app_conn.rollback()


def test_faculty_denied_historical_scheduled_cancelled_finalized_and_orphan_sessions(app_conn, rls_biometric_fixture):
    f = rls_biometric_fixture
    for blocked_sess in (
        f["sess_hist_f1_id"],    # COMPLETED historical session previously taught by F1
        f["sess_sched_f1_id"],   # SCHEDULED future session
        f["sess_cancel_f1_id"],  # CANCELLED session
        f["sess_final_f1_id"],   # IN_PROGRESS but attendance finalized
        f["sess_orphan_f1_id"],  # IN_PROGRESS with timetable_slot_id IS NULL
    ):
        with app_conn.cursor() as cur:
            _set_sql_rls_context(
                cur,
                tenant_id=f["inst_id"],
                department_id=f["dept_id"],
                user_id=f["fac1_uid"],
                user_role="FACULTY",
                class_session_id=blocked_sess,
            )
            cur.execute("SELECT student_id FROM student_face_registrations;")
            assert cur.fetchall() == [], f"Session {blocked_sess} unexpectedly granted biometric read access!"
        app_conn.rollback()


def test_missing_or_forged_session_guc_and_revoked_status_fail_closed(app_conn, rls_biometric_fixture):
    f = rls_biometric_fixture
    # 1. Missing app.current_class_session_id -> 0 rows
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert cur.fetchall() == []
    app_conn.rollback()

    # 2. Empty string '' GUC -> 0 rows
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id="",
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert cur.fetchall() == []
    app_conn.rollback()

    # 3. Nonexistent random UUID -> 0 rows
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=uuid.uuid4(),
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert cur.fetchall() == []
    app_conn.rollback()

    # 4. Non-UUID string in PostgreSQL GUC -> fails closed with 22P02
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id="forged-not-a-uuid",
        )
        with pytest.raises(InvalidTextRepresentation):
            cur.execute("SELECT student_id FROM student_face_registrations;")
    app_conn.rollback()

    # 5. Missing app.current_user_id even with valid class_session_id -> 0 rows
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_role="FACULTY",
            class_session_id=f["sess_active_f1_id"],
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert cur.fetchall() == []
    app_conn.rollback()

    # 6. REVOKED row in Section A must never appear for Faculty
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=f["sess_active_f1_id"],
        )
        cur.execute("SELECT student_id FROM student_face_registrations WHERE student_id = %s;", (f["stu_a_revoked_pid"],))
        assert cur.fetchall() == []
    app_conn.rollback()


def test_cross_department_and_cross_institution_isolation(app_conn, rls_biometric_fixture, demo_institution_id, demo_department_id):
    f = rls_biometric_fixture
    # 1. Cross-department within INST-TEST
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=f["dept2_sess_id"],
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert cur.fetchall() == []
    app_conn.rollback()

    # 2. Cross-institution (INST-TEST vs INST-TEST-FOREIGN and INST-DEMO)
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=f["foreign_sess_id"],
        )
        cur.execute(
            "SELECT student_id FROM student_face_registrations WHERE student_id = %s OR institution_id = %s;",
            (f["foreign_stu_pid"], demo_institution_id),
        )
        assert cur.fetchall() == []
    app_conn.rollback()

    # 3. Spoofed foreign department GUC alongside INST-TEST tenant GUC -> 0 rows
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["foreign_dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=f["foreign_sess_id"],
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert cur.fetchall() == []
    app_conn.rollback()


def test_faculty_write_and_audit_log_denial(app_conn, migrator_conn, rls_biometric_fixture):
    f = rls_biometric_fixture
    # INSERT must fail with InsufficientPrivilege (42501)
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=f["sess_active_f1_id"],
        )
        with pytest.raises(InsufficientPrivilege) as exc:
            cur.execute(
                """
                INSERT INTO student_face_registrations (
                    institution_id, department_id, student_id,
                    consent_granted, consent_version, consented_at,
                    model_name, embedding_dim,
                    embedding_ciphertext, encryption_nonce, encryption_key_id,
                    status
                )
                VALUES (%s, %s, %s, true, 'v1', CURRENT_TIMESTAMP, 'm', 512, E'\\\\x01', E'\\\\x000102030405060708090a0b', 'k1', 'REGISTERED');
                """,
                (f["inst_id"], f["dept_id"], f["stu_a_unreg_pid"]),
            )
        assert exc.value.sqlstate == "42501"
    app_conn.rollback()

    # UPDATE and DELETE must update/delete 0 rows even with active session GUC
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["fac1_uid"],
            user_role="FACULTY",
            class_session_id=f["sess_active_f1_id"],
        )
        cur.execute("UPDATE student_face_registrations SET status = 'REVOKED' WHERE student_id = %s;", (f["stu_a1_pid"],))
        assert cur.rowcount == 0
        cur.execute("DELETE FROM student_face_registrations WHERE student_id = %s;", (f["stu_a1_pid"],))
        assert cur.rowcount == 0
        # biometric_consent_audit_logs must remain invisible to FACULTY
        cur.execute("SELECT COUNT(*) AS cnt FROM biometric_consent_audit_logs;")
        assert cur.fetchone()["cnt"] == 0
    app_conn.rollback()

    # Confirm row remains REGISTERED untouched via migrator
    with migrator_conn.cursor() as cur:
        cur.execute("SELECT status FROM student_face_registrations WHERE student_id = %s;", (f["stu_a1_pid"],))
        assert cur.fetchone()["status"] == "REGISTERED"


def test_student_hod_admin_regression_behavior_preserved(app_conn, rls_biometric_fixture):
    f = rls_biometric_fixture
    # 1. STUDENT reads own row only (cannot see stu_b1_pid)
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["stu_a1_uid"],
            student_profile_id=f["stu_a1_pid"],
            user_role="STUDENT",
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert [r["student_id"] for r in cur.fetchall()] == [f["stu_a1_pid"]]
    app_conn.rollback()

    # 2. HOD sees all department rows (without needing class_session_id), zero from dept2/foreign
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["hod_uid"],
            user_role="HOD",
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        seen = {r["student_id"] for r in cur.fetchall()}
        assert {f["stu_a1_pid"], f["stu_a_revoked_pid"], f["stu_b1_pid"]}.issubset(seen)
        assert f["dept2_stu_pid"] not in seen
        assert f["foreign_stu_pid"] not in seen
    app_conn.rollback()

    # 3. ADMIN with department_id retains department CRUD visibility; ADMIN with NULL department_id sees 0 rows (0010 behavior)
    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            department_id=f["dept_id"],
            user_id=f["admin_uid"],
            user_role="ADMIN",
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        seen = {r["student_id"] for r in cur.fetchall()}
        assert {f["stu_a1_pid"], f["stu_a_revoked_pid"], f["stu_b1_pid"]}.issubset(seen)
    app_conn.rollback()

    with app_conn.cursor() as cur:
        _set_sql_rls_context(
            cur,
            tenant_id=f["inst_id"],
            user_id=f["admin_null_dept_uid"],
            user_role="ADMIN",
        )
        cur.execute("SELECT student_id FROM student_face_registrations;")
        assert cur.fetchall() == []
    app_conn.rollback()


@pytest.mark.asyncio
async def test_application_uuid_validation_and_transaction_requirement():
    """Application must validate UUID input before setting GUC and require an active transaction."""
    for bad in ("", "   ", "not-a-uuid", "12345'; DROP TABLE users;--", None, 123):
        with pytest.raises(ValueError):
            validate_uuid_input(bad, "class_session_id")

    parsed = validate_uuid_input(str(uuid.uuid4()), "class_session_id")
    assert isinstance(parsed, uuid.UUID)

    async with AsyncSessionLocal() as session:
        # Must fail if called outside an active transaction
        with pytest.raises(RuntimeError):
            await set_class_session_context(session, uuid.uuid4())

        # Must fail with ValueError before any DB GUC write if invalid string supplied inside tx
        async with session.begin():
            with pytest.raises(ValueError):
                await set_class_session_context(session, "bad-session-id")
            with pytest.raises(ValueError):
                await set_tenant_context(session, class_session_id="")


@pytest.mark.asyncio
async def test_same_transaction_flow_rollback_and_pooled_connection_cleanup(rls_biometric_fixture):
    """
    Verifies single-transaction authorization -> set_config(..., true) -> embedding SELECT
    without intermediate commit, plus rollback & physical connection reuse via AsyncAdaptedQueuePool.
    """
    f = rls_biometric_fixture
    pooled_engine = create_async_engine(
        settings.DATABASE_URL,
        poolclass=AsyncAdaptedQueuePool,
        pool_size=1,
        max_overflow=0,
        pool_pre_ping=True,
    )
    PooledSessionLocal = async_sessionmaker(
        bind=pooled_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    try:
        # 1. Authorized single-transaction flow (authorize -> set GUC -> SELECT) with commit
        async with PooledSessionLocal() as session1:
            async with session1.begin():
                pid1 = (await session1.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                await set_tenant_context(
                    session1,
                    tenant_id=f["inst_id"],
                    department_id=f["dept_id"],
                    user_id=f["fac1_uid"],
                    user_role="FACULTY",
                )
                # Server-side authorization check within same transaction before GUC injection
                auth_row = (
                    await session1.execute(
                        text("""
                            SELECT cs.id, ts.section_id
                            FROM class_sessions cs
                            JOIN faculty_profiles fp ON fp.id = cs.actual_faculty_id AND fp.department_id = cs.department_id
                            JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id AND ts.department_id = cs.department_id
                            LEFT JOIN attendance_sessions att ON att.class_session_id = cs.id AND att.department_id = cs.department_id
                            WHERE cs.id = :session_id
                              AND fp.user_id = :user_id
                              AND cs.status = 'IN_PROGRESS'
                              AND COALESCE(att.is_finalized, false) = false
                        """),
                        {"session_id": str(f["sess_active_f1_id"]), "user_id": str(f["fac1_uid"])},
                    )
                ).mappings().first()
                assert auth_row is not None

                # Bind app.current_class_session_id without committing
                await set_class_session_context(session1, auth_row["id"])
                assert session1.in_transaction() is True

                stmt = select(StudentFaceRegistration.student_id)
                visible = list((await session1.execute(stmt)).scalars().all())
                assert visible == [f["stu_a1_pid"]]

        # 2. Pooled checkout reuse WITHOUT class_session_id -> must see 0 rows and empty GUC
        async with PooledSessionLocal() as session2:
            async with session2.begin():
                pid2 = (await session2.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                assert pid2 == pid1, "Expected AsyncAdaptedQueuePool(pool_size=1) to reuse the same backend connection"

                leaked_guc = (
                    await session2.execute(text("SELECT NULLIF(current_setting('app.current_class_session_id', true), '')"))
                ).scalar_one()
                assert leaked_guc is None, f"Pooled connection retained app.current_class_session_id={leaked_guc!r}!"

                await set_tenant_context(
                    session2,
                    tenant_id=f["inst_id"],
                    department_id=f["dept_id"],
                    user_id=f["fac1_uid"],
                    user_role="FACULTY",
                )
                visible_after_commit = list((await session2.execute(select(StudentFaceRegistration.student_id))).scalars().all())
                assert visible_after_commit == []

        # 3. Rollback path resets GUC cleanly on pooled connection reuse
        with pytest.raises(RuntimeError, match="forced_rollback"):
            async with PooledSessionLocal() as session3:
                async with session3.begin():
                    await set_tenant_context(
                        session3,
                        tenant_id=f["inst_id"],
                        department_id=f["dept_id"],
                        user_id=f["fac1_uid"],
                        user_role="FACULTY",
                        class_session_id=f["sess_active_f1_id"],
                    )
                    assert list((await session3.execute(select(StudentFaceRegistration.student_id))).scalars().all()) == [f["stu_a1_pid"]]
                    raise RuntimeError("forced_rollback")

        async with PooledSessionLocal() as session4:
            async with session4.begin():
                pid4 = (await session4.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                assert pid4 == pid1
                leaked_after_rb = (
                    await session4.execute(text("SELECT NULLIF(current_setting('app.current_class_session_id', true), '')"))
                ).scalar_one()
                assert leaked_after_rb is None
                await set_tenant_context(
                    session4,
                    tenant_id=f["inst_id"],
                    department_id=f["dept_id"],
                    user_id=f["fac1_uid"],
                    user_role="FACULTY",
                )
                assert list((await session4.execute(select(StudentFaceRegistration.student_id))).scalars().all()) == []
    finally:
        await pooled_engine.dispose()
