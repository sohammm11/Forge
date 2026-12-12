"""add_alpha_2_4_operator_decisions

Revision ID: 2753f57e2894
Revises: 9769de84bdaf
Create Date: 2026-12-12 20:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "2753f57e2894"
down_revision: Union[str, Sequence[str], None] = "9769de84bdaf"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add Alpha 2.4 durable operator decisions tables and append-only triggers."""
    op.create_unique_constraint(
        "uq_effects_id_run_op",
        "effects",
        ["id", "run_id", "logical_operation_id"],
    )

    op.create_table(
        "operator_approvals",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("effect_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("logical_operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("expected_request_hash", sa.String(length=64), nullable=True),
        sa.Column("target_logical_operation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column(
            "actor_type",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'human_operator'"),
        ),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "action IN ('approve_retry', 'approve_skip', 'reject')",
            name="ck_operator_approvals_action",
        ),
        sa.CheckConstraint(
            "(action = 'approve_retry' AND expected_request_hash IS NOT NULL) "
            "OR (action IN ('approve_skip', 'reject'))",
            name="ck_operator_approvals_retry_hash",
        ),
        sa.CheckConstraint(
            "actor_type = 'human_operator'",
            name="ck_operator_approvals_human_actor",
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name="ck_operator_approvals_expires_after_created",
        ),
        sa.ForeignKeyConstraint(
            ["effect_id", "run_id", "logical_operation_id"],
            ["effects.id", "effects.run_id", "effects.logical_operation_id"],
            ondelete="RESTRICT",
            name="fk_operator_approvals_effect_run_op",
        ),
    )
    op.create_index(
        "ix_operator_approvals_effect_created",
        "operator_approvals",
        ["effect_id", "created_at"],
    )

    op.create_table(
        "approval_supersessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("superseded_by_approval_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("approval_id", name="uq_approval_supersessions_approval_id"),
        sa.CheckConstraint(
            "approval_id <> superseded_by_approval_id",
            name="ck_approval_supersessions_not_self",
        ),
        sa.ForeignKeyConstraint(
            ["approval_id"],
            ["operator_approvals.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by_approval_id"],
            ["operator_approvals.id"],
            ondelete="RESTRICT",
        ),
    )

    op.create_table(
        "approval_revocations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("approval_id", name="uq_approval_revocations_approval_id"),
        sa.ForeignKeyConstraint(
            ["approval_id"],
            ["operator_approvals.id"],
            ondelete="RESTRICT",
        ),
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_append_only_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'Table % is append-only; % is not allowed', TG_TABLE_NAME, TG_OP;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    for table_name in ("operator_approvals", "approval_supersessions", "approval_revocations"):
        op.execute(
            f"""
            CREATE TRIGGER trg_{table_name}_immutable
            BEFORE UPDATE OR DELETE ON {table_name}
            FOR EACH ROW
            EXECUTE FUNCTION prevent_append_only_mutation();
            """
        )


def downgrade() -> None:
    """Drop Alpha 2.4 durable operator decisions tables and triggers."""
    for table_name in ("approval_revocations", "approval_supersessions", "operator_approvals"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table_name}_immutable ON {table_name};")
    op.drop_table("approval_revocations")
    op.drop_table("approval_supersessions")
    op.drop_index("ix_operator_approvals_effect_created", table_name="operator_approvals")
    op.drop_table("operator_approvals")
    op.drop_constraint("uq_effects_id_run_op", "effects", type_="unique")
