"""add_faculty_face_reg_session_read_rls

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-06

"""
from typing import Sequence, Union
from alembic import op

revision: str = "0011"
down_revision: Union[str, None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Additive, session-pinned, read-only RLS policy for FACULTY on student_face_registrations.
    # Preserves 0010 policy_face_registrations_scope (FOR ALL) untouched for STUDENT, HOD, and ADMIN.
    # Uses existing PK and UNIQUE indexes across joined tables; no extra indexes added.
    op.execute("""
        CREATE POLICY policy_face_registrations_faculty_select
        ON student_face_registrations
        FOR SELECT TO classsphere_app
        USING (
            current_setting('app.current_user_role', true) = 'FACULTY'
            AND institution_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID
            AND department_id = NULLIF(current_setting('app.current_department_id', true), '')::UUID
            AND status = 'REGISTERED'
            AND consent_granted IS TRUE
            AND EXISTS (
                SELECT 1
                FROM departments d
                JOIN class_sessions cs
                  ON cs.department_id = d.id
                 AND cs.id = NULLIF(current_setting('app.current_class_session_id', true), '')::UUID
                JOIN faculty_profiles fp
                  ON fp.department_id = cs.department_id
                 AND fp.id = cs.actual_faculty_id
                JOIN timetable_slots ts
                  ON ts.department_id = cs.department_id
                 AND ts.id = cs.timetable_slot_id
                JOIN student_profiles sp
                  ON sp.department_id = ts.department_id
                 AND sp.section_id = ts.section_id
                 AND sp.id = student_face_registrations.student_id
                WHERE d.id = student_face_registrations.department_id
                  AND d.institution_id = student_face_registrations.institution_id
                  AND fp.user_id = NULLIF(current_setting('app.current_user_id', true), '')::UUID
                  AND cs.status = 'IN_PROGRESS'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM attendance_sessions att
                      WHERE att.department_id = cs.department_id
                        AND att.class_session_id = cs.id
                        AND att.is_finalized IS TRUE
                  )
            )
        );
    """)


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS policy_face_registrations_faculty_select ON student_face_registrations;"
    )
