"""add_student_face_registrations

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-05
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0010"
down_revision: Union[str, None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "student_face_registrations",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("institution_id", UUID(as_uuid=True), sa.ForeignKey("institutions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("department_id", UUID(as_uuid=True), sa.ForeignKey("departments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("student_id", UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("consent_granted", sa.Boolean(), nullable=False),
        sa.Column("consent_version", sa.String(32), nullable=False),
        sa.Column("consented_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("model_name", sa.String(64), nullable=False),
        sa.Column("embedding_dim", sa.Integer(), nullable=False, server_default="512"),
        sa.Column("embedding_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("encryption_nonce", sa.LargeBinary(), nullable=False),
        sa.Column("encryption_key_id", sa.String(32), nullable=False),
        sa.Column("face_quality_score", sa.Numeric(5, 4), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="REGISTERED"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.ForeignKeyConstraint(
            ["department_id", "student_id"],
            ["student_profiles.department_id", "student_profiles.id"],
            name="fk_face_reg_student_dept",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("embedding_dim = 512", name="chk_face_reg_embedding_dim"),
        sa.CheckConstraint("octet_length(encryption_nonce) = 12", name="chk_face_reg_nonce_len"),
        sa.CheckConstraint("status IN ('REGISTERED', 'REVOKED')", name="chk_face_reg_status"),
        sa.CheckConstraint("consent_granted IS TRUE", name="chk_face_reg_consent_required"),
    )
    op.create_index("idx_face_reg_tenant_dept", "student_face_registrations", ["institution_id", "department_id"])
    op.create_index("idx_face_reg_student", "student_face_registrations", ["student_id"])

    op.create_table(
        "biometric_consent_audit_logs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("institution_id", UUID(as_uuid=True), sa.ForeignKey("institutions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("department_id", UUID(as_uuid=True), sa.ForeignKey("departments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("student_id", UUID(as_uuid=True), sa.ForeignKey("student_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", sa.String(48), nullable=False),
        sa.Column("consent_version", sa.String(32), nullable=False),
        sa.Column("model_name", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.CheckConstraint(
            "action IN ('CONSENT_AND_REGISTER', 'RE_REGISTER', 'DELETE_BIOMETRIC_DATA')",
            name="chk_biometric_audit_action",
        ),
    )
    op.create_index("idx_biometric_audit_student", "biometric_consent_audit_logs", ["student_id", "created_at"])

    # Enable & force PostgreSQL Row-Level Security
    for tbl in ("student_face_registrations", "biometric_consent_audit_logs"):
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;")

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE student_face_registrations TO classsphere_app;")
    op.execute("GRANT SELECT, INSERT ON TABLE biometric_consent_audit_logs TO classsphere_app;")
    op.execute("REVOKE UPDATE, DELETE ON TABLE biometric_consent_audit_logs FROM classsphere_app;")

    op.execute("""
        CREATE POLICY policy_face_registrations_scope ON student_face_registrations
            FOR ALL TO classsphere_app
            USING (
                institution_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID
                AND department_id = NULLIF(current_setting('app.current_department_id', true), '')::UUID
                AND (
                    student_id = NULLIF(current_setting('app.current_student_profile_id', true), '')::UUID
                    OR current_setting('app.current_user_role', true) IN ('HOD', 'ADMIN')
                )
            )
            WITH CHECK (
                institution_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID
                AND department_id = NULLIF(current_setting('app.current_department_id', true), '')::UUID
                AND (
                    student_id = NULLIF(current_setting('app.current_student_profile_id', true), '')::UUID
                    OR current_setting('app.current_user_role', true) IN ('HOD', 'ADMIN')
                )
            );
    """)

    op.execute("""
        CREATE POLICY policy_biometric_audit_scope ON biometric_consent_audit_logs
            FOR ALL TO classsphere_app
            USING (
                institution_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID
                AND department_id = NULLIF(current_setting('app.current_department_id', true), '')::UUID
                AND (
                    student_id = NULLIF(current_setting('app.current_student_profile_id', true), '')::UUID
                    OR actor_user_id = NULLIF(current_setting('app.current_user_id', true), '')::UUID
                    OR current_setting('app.current_user_role', true) IN ('HOD', 'ADMIN')
                )
            )
            WITH CHECK (
                institution_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID
                AND department_id = NULLIF(current_setting('app.current_department_id', true), '')::UUID
                AND actor_user_id = NULLIF(current_setting('app.current_user_id', true), '')::UUID
            );
    """)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS policy_biometric_audit_scope ON biometric_consent_audit_logs;")
    op.execute("DROP POLICY IF EXISTS policy_face_registrations_scope ON student_face_registrations;")
    op.drop_table("biometric_consent_audit_logs")
    op.drop_table("student_face_registrations")
