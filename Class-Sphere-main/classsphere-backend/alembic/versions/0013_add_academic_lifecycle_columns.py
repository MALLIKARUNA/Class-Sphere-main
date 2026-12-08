"""add_academic_lifecycle_columns

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-08

Adds soft-lifecycle columns (`is_active`, `updated_at`) to `sections` and `subjects`,
adds `updated_at` and year-order check (`end_year >= start_year`) to `academic_batches`.
Strictly additive; preserves all existing RLS policies, triggers, and data intact.
"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "0013"
down_revision: Union[str, None] = "0012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if not context.is_offline_mode():
        # Verify existing rows satisfy the academic batch year ordering constraint before applying it.
        conn = op.get_bind()
        invalid_batches = conn.execute(
            sa.text("SELECT COUNT(*) FROM academic_batches WHERE end_year < start_year")
        ).scalar_one()
        if int(invalid_batches or 0) > 0:
            raise RuntimeError(
                f"Cannot add chk_batches_valid_years: {invalid_batches} existing academic_batches row(s) have end_year < start_year."
            )

    # 1. sections: add is_active + updated_at
    op.add_column(
        "sections",
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        "sections",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
    )

    # 2. subjects: add is_active + updated_at
    op.add_column(
        "subjects",
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        "subjects",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
    )

    # 3. academic_batches: add updated_at + valid year range check constraint
    op.add_column(
        "academic_batches",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.current_timestamp(),
        ),
    )
    op.create_check_constraint(
        "chk_batches_valid_years",
        "academic_batches",
        "end_year >= start_year",
    )


def downgrade() -> None:
    op.drop_constraint("chk_batches_valid_years", "academic_batches", type_="check")
    op.drop_column("academic_batches", "updated_at")
    op.drop_column("subjects", "updated_at")
    op.drop_column("subjects", "is_active")
    op.drop_column("sections", "updated_at")
    op.drop_column("sections", "is_active")
