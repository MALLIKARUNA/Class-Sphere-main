"""repair_demo_fixture_guard

Fixes Migration 0009 defects in fn_lock_demo_fixtures() by checking OLD/NEW
transitions via to_jsonb(), blocking TRUE->FALSE promotion, FALSE->TRUE
reclassification, tenant/department reassignment, and all demo-row updates
with SQLSTATE 23514 (CheckViolation) across users, class_sessions, and
activity_events, and repairs the affected INST-DEMO HOD record using a
migration-only trigger disable/re-enable inside the migration transaction.
Downgrade intentionally fails closed to prevent reintroducing Migration 0009
trigger defects.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-06

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0012"
down_revision: Union[str, None] = "0011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INST_DEMO_ID = "c0a80123-0000-0000-0000-000000000001"
INST_DEMO_CODE = "INST-DEMO"
INST_DEMO_DEPT_ID = "d0a80123-0000-0000-0000-000000000001"
EXPECTED_HOD_ID = "1935ea6f-dbf7-4c6e-9853-fdba2c5c2249"
EXPECTED_HOD_EMAIL = "hod@classsphere.edu"


def upgrade() -> None:
    # 1. Replace fn_lock_demo_fixtures() with SQLSTATE 23514 protection and zero runtime bypass.
    op.execute("""
        CREATE OR REPLACE FUNCTION public.fn_lock_demo_fixtures()
        RETURNS TRIGGER AS $$
        DECLARE
            old_demo BOOLEAN;
            new_demo BOOLEAN;
            old_inst TEXT;
            new_inst TEXT;
            old_dept TEXT;
            new_dept TEXT;
        BEGIN
            old_demo := COALESCE((to_jsonb(OLD) ->> 'is_demo_fixture')::BOOLEAN, FALSE);
            new_demo := COALESCE((to_jsonb(NEW) ->> 'is_demo_fixture')::BOOLEAN, FALSE);

            -- Block demo promotion (TRUE -> FALSE)
            IF old_demo AND NOT new_demo THEN
                RAISE EXCEPTION
                    'Security Policy Violation: Demo seed fixtures cannot be promoted into official institutional records (SQLSTATE 23514).'
                    USING ERRCODE = '23514';
            END IF;

            -- Block reclassification of official rows into demo fixtures (FALSE -> TRUE)
            IF NOT old_demo AND new_demo THEN
                RAISE EXCEPTION
                    'Security Policy Violation: Official records cannot be reclassified into demo fixtures via update (SQLSTATE 23514).'
                    USING ERRCODE = '23514';
            END IF;

            -- Protect all demo rows against tenant/department shifts or any other mutation
            IF old_demo THEN
                old_inst := to_jsonb(OLD) ->> 'institution_id';
                new_inst := to_jsonb(NEW) ->> 'institution_id';
                old_dept := to_jsonb(OLD) ->> 'department_id';
                new_dept := to_jsonb(NEW) ->> 'department_id';

                IF (old_dept IS DISTINCT FROM new_dept) OR (old_inst IS DISTINCT FROM new_inst) THEN
                    RAISE EXCEPTION
                        'Security Policy Violation: Demo fixture tenant and department boundaries cannot be altered (SQLSTATE 23514).'
                        USING ERRCODE = '23514';
                END IF;

                RAISE EXCEPTION
                    'Security Policy Violation: Demo fixture rows are immutable (table %, id %, SQLSTATE 23514).',
                    TG_TABLE_NAME,
                    COALESCE(to_jsonb(OLD) ->> 'id', '<unknown>')
                    USING ERRCODE = '23514';
            END IF;

            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
    """)

    # 2. Controlled HOD identity validation and migration-only restoration.
    conn = op.get_bind()

    # Distinguish a genuinely fresh database before demo seeding from an existing INST-DEMO database.
    inst_rows = conn.execute(
        sa.text("""
            SELECT id::text AS id, code
            FROM institutions
            WHERE id = CAST(:inst_id AS uuid) OR code = :inst_code
        """),
        {"inst_id": INST_DEMO_ID, "inst_code": INST_DEMO_CODE},
    ).mappings().all()

    if len(inst_rows) == 0:
        # Fresh unseeded database before demo fixtures exist: perform no data repair.
        return
    if len(inst_rows) > 1:
        raise RuntimeError(
            f"Unexpected duplicate/conflicting INST-DEMO institutions found: {len(inst_rows)} rows."
        )
    if inst_rows[0]["id"] != INST_DEMO_ID or inst_rows[0]["code"] != INST_DEMO_CODE:
        raise RuntimeError(
            f"INST-DEMO identity mismatch: got id={inst_rows[0]['id']} code={inst_rows[0]['code']}."
        )

    # Require exact expected HOD identity on an existing INST-DEMO database.
    hod_rows = conn.execute(
        sa.text("""
            SELECT u.id::text AS id,
                   u.email,
                   u.institution_id::text AS institution_id,
                   u.department_id::text AS department_id,
                   u.is_demo_fixture,
                   COALESCE(array_agg(ur.role ORDER BY ur.role) FILTER (WHERE ur.role IS NOT NULL), ARRAY[]::varchar[]) AS roles
            FROM users u
            LEFT JOIN user_roles ur ON ur.user_id = u.id
            WHERE u.id = CAST(:uid AS uuid)
               OR LOWER(u.email) = LOWER(:email)
               OR (u.institution_id = CAST(:inst_id AS uuid) AND ur.role = 'HOD')
            GROUP BY u.id
        """),
        {"uid": EXPECTED_HOD_ID, "email": EXPECTED_HOD_EMAIL, "inst_id": INST_DEMO_ID},
    ).mappings().all()

    if len(hod_rows) == 0:
        raise RuntimeError(
            "INST-DEMO exists, but the expected HOD user record is missing; refusing silent skip."
        )
    if len(hod_rows) > 1:
        raise RuntimeError(
            f"Expected exactly 1 INST-DEMO HOD user matching identity, found {len(hod_rows)}."
        )

    hod = hod_rows[0]
    if (
        hod["id"] != EXPECTED_HOD_ID
        or hod["email"].lower() != EXPECTED_HOD_EMAIL
        or hod["institution_id"] != INST_DEMO_ID
        or hod["department_id"] != INST_DEMO_DEPT_ID
        or list(hod["roles"]) != ["HOD"]
    ):
        raise RuntimeError(f"Unexpected INST-DEMO HOD identity mismatch: {dict(hod)}")

    if hod["is_demo_fixture"] is True:
        return

    if hod["is_demo_fixture"] is not False:
        raise RuntimeError(f"Unexpected is_demo_fixture value on target HOD: {hod['is_demo_fixture']!r}")

    # 3. Migration-only trigger disable/update/re-enable inside Alembic's single transaction.
    #    Do not issue SQL inside a Python finally block so SQL failures are never masked by 25P02;
    #    Alembic's outer transaction rolls back DISABLE TRIGGER automatically on any exception.
    op.execute("ALTER TABLE users DISABLE TRIGGER lock_user_demo_fixtures;")
    res = conn.execute(
        sa.text("""
            UPDATE users
            SET is_demo_fixture = TRUE
            WHERE id = CAST(:uid AS uuid)
              AND LOWER(email) = LOWER(:email)
              AND institution_id = CAST(:inst_id AS uuid)
              AND department_id = CAST(:dept_id AS uuid)
              AND is_demo_fixture = FALSE
        """),
        {
            "uid": EXPECTED_HOD_ID,
            "email": EXPECTED_HOD_EMAIL,
            "inst_id": INST_DEMO_ID,
            "dept_id": INST_DEMO_DEPT_ID,
        },
    )
    if res.rowcount != 1:
        raise RuntimeError(
            f"HOD demo-fixture restoration must affect exactly 1 row, updated {res.rowcount}."
        )
    op.execute("ALTER TABLE users ENABLE TRIGGER lock_user_demo_fixtures;")


def downgrade() -> None:
    """
    Fail-closed downgrade guard: explicitly refuses to revert Migration 0012.
    Reverting to Migration 0009's fn_lock_demo_fixtures() would reintroduce the
    TRUE->FALSE demo promotion vulnerability and incorrect SQLSTATE.
    """
    raise RuntimeError(
        "Refusing to downgrade Migration 0012 (repair_demo_fixture_guard): "
        "reverting to Migration 0009's fn_lock_demo_fixtures() would reintroduce the "
        "TRUE-to-FALSE demo-fixture promotion vulnerability and incorrect SQLSTATE "
        "(integrity_constraint_violation instead of 23514). "
        "Keep the repaired HOD record (is_demo_fixture = TRUE) intact and use a "
        "forward-fix migration or pre-migration snapshot restore if recovery is required."
    )
