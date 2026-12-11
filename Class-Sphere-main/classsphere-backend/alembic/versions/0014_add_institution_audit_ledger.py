"""add_institution_audit_ledger

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-10

Adds tenant-scoped append-only `institution_audit_ledger` (plus composite tenant
unique constraints on `users` and `departments`) while preserving existing
`administrative_audit_ledger` schema, constraints, indexes, and records intact.
Downgrade refuses unconditionally via a PostgreSQL DO block (both offline `--sql`
and online execution) whenever `institution_audit_ledger` contains any records.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID


revision: str = "0014"
down_revision: Union[str, None] = "0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Prerequisite composite unique keys for strict database-level tenant FKs
    op.create_unique_constraint("uq_users_institution_id", "users", ["institution_id", "id"])
    op.create_unique_constraint(
        "uq_departments_institution_id", "departments", ["institution_id", "id"]
    )

    # 2. Dedicated tenant-scoped append-only institution audit ledger (ON DELETE RESTRICT on all FKs)
    op.create_table(
        "institution_audit_ledger",
        sa.Column(
            "id",
            UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "institution_id",
            UUID(as_uuid=True),
            sa.ForeignKey("institutions.id", name="fk_inst_ledger_institution", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("actor_user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("actor_email", sa.String(255), nullable=False),
        sa.Column("actor_full_name", sa.String(255), nullable=False),
        sa.Column("actor_role", sa.String(32), nullable=False),
        sa.Column("block_index", sa.BigInteger(), nullable=False),
        sa.Column("previous_hash", sa.String(64), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("ledger_hash", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("target_user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("target_department_id", UUID(as_uuid=True), nullable=True),
        sa.Column("report_metadata", JSONB, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
        sa.ForeignKeyConstraint(
            ["institution_id", "actor_user_id"],
            ["users.institution_id", "users.id"],
            name="fk_inst_ledger_actor_tenant",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["institution_id", "target_user_id"],
            ["users.institution_id", "users.id"],
            name="fk_inst_ledger_target_user_tenant",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["institution_id", "target_department_id"],
            ["departments.institution_id", "departments.id"],
            name="fk_inst_ledger_target_dept_tenant",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("institution_id", "block_index", name="uq_inst_ledger_block"),
        sa.UniqueConstraint("ledger_hash", name="uq_inst_ledger_hash"),
        sa.CheckConstraint("block_index >= 1", name="chk_inst_ledger_block_positive"),
        sa.CheckConstraint("actor_role IN ('ADMIN')", name="chk_inst_ledger_actor_role"),
        sa.CheckConstraint(
            "char_length(previous_hash) = 64 AND char_length(payload_hash) = 64 AND char_length(ledger_hash) = 64",
            name="chk_inst_ledger_hash_lengths",
        ),
    )

    op.execute(
        """
        CREATE INDEX idx_inst_ledger_tenant_created
            ON institution_audit_ledger (institution_id, created_at DESC, block_index DESC, id DESC)
        """
    )
    op.create_index(
        "idx_inst_ledger_tenant_event",
        "institution_audit_ledger",
        ["institution_id", "event_type"],
    )
    op.create_index("idx_inst_ledger_actor", "institution_audit_ledger", ["actor_user_id"])

    # 3. Enforce RLS & strict append-only permissions (overriding migrator pg_default_acl)
    op.execute("ALTER TABLE institution_audit_ledger ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE institution_audit_ledger FORCE ROW LEVEL SECURITY")

    op.execute("REVOKE ALL ON TABLE institution_audit_ledger FROM PUBLIC")
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON TABLE institution_audit_ledger FROM classsphere_app")
    op.execute("GRANT SELECT, INSERT ON TABLE institution_audit_ledger TO classsphere_app")

    op.execute(
        """
        CREATE POLICY policy_institution_audit_ledger_admin_select
            ON institution_audit_ledger
            FOR SELECT TO classsphere_app
            USING (
                institution_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID
                AND current_setting('app.current_user_role', true) = 'ADMIN'
            )
        """
    )
    op.execute(
        """
        CREATE POLICY policy_institution_audit_ledger_admin_insert
            ON institution_audit_ledger
            FOR INSERT TO classsphere_app
            WITH CHECK (
                institution_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID
                AND current_setting('app.current_user_role', true) = 'ADMIN'
                AND actor_user_id = NULLIF(current_setting('app.current_user_id', true), '')::UUID
                AND EXISTS (
                    SELECT 1 FROM users u
                    WHERE u.id = institution_audit_ledger.actor_user_id
                      AND u.institution_id = institution_audit_ledger.institution_id
                )
                AND (
                    institution_audit_ledger.target_user_id IS NULL
                    OR EXISTS (
                        SELECT 1 FROM users tu
                        WHERE tu.id = institution_audit_ledger.target_user_id
                          AND tu.institution_id = institution_audit_ledger.institution_id
                    )
                )
                AND (
                    institution_audit_ledger.target_department_id IS NULL
                    OR EXISTS (
                        SELECT 1 FROM departments td
                        WHERE td.id = institution_audit_ledger.target_department_id
                          AND td.institution_id = institution_audit_ledger.institution_id
                    )
                )
            )
        """
    )


def downgrade() -> None:
    # Unconditional PostgreSQL guard enforced in BOTH offline --sql and online execution.
    # No environment-variable bypass is supported: non-empty audit data aborts rollback.
    op.execute(
        """
        DO $$
        DECLARE
            audit_count BIGINT;
        BEGIN
            IF to_regclass('public.institution_audit_ledger') IS NOT NULL THEN
                SELECT COUNT(*) INTO audit_count FROM public.institution_audit_ledger;
                IF audit_count > 0 THEN
                    RAISE EXCEPTION
                        'Aborted destructive downgrade 0014 -> 0013: institution_audit_ledger contains % immutable audit record(s).',
                        audit_count
                        USING ERRCODE = 'P0001';
                END IF;
            END IF;
        END
        $$
        """
    )

    op.execute(
        "DROP POLICY IF EXISTS policy_institution_audit_ledger_admin_insert ON institution_audit_ledger"
    )
    op.execute(
        "DROP POLICY IF EXISTS policy_institution_audit_ledger_admin_select ON institution_audit_ledger"
    )
    op.drop_index("idx_inst_ledger_actor", table_name="institution_audit_ledger")
    op.drop_index("idx_inst_ledger_tenant_event", table_name="institution_audit_ledger")
    op.execute("DROP INDEX IF EXISTS idx_inst_ledger_tenant_created")
    op.drop_table("institution_audit_ledger")
    op.drop_constraint("uq_departments_institution_id", "departments", type_="unique")
    op.drop_constraint("uq_users_institution_id", "users", type_="unique")
