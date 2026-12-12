"""strengthen_alpha_2_4_approval_constraints

Revision ID: 6feb34d0f185
Revises: 2753f57e2894
Create Date: 2026-12-12 22:25:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "6feb34d0f185"
down_revision: Union[str, Sequence[str], None] = "2753f57e2894"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Strengthen Alpha 2.4 action-specific and cross-run/effect supersession constraints."""
    op.create_check_constraint(
        "ck_operator_approvals_skip_reject_no_retry_fields",
        "operator_approvals",
        "(action IN ('approve_skip', 'reject') AND expected_request_hash IS NULL "
        "AND target_logical_operation_id IS NULL) OR (action = 'approve_retry')",
    )
    op.create_check_constraint(
        "ck_operator_approvals_hash_hex",
        "operator_approvals",
        "expected_request_hash IS NULL OR expected_request_hash ~ '^[0-9a-f]{64}$'",
    )
    op.create_unique_constraint(
        "uq_operator_approvals_id_run_effect",
        "operator_approvals",
        ["id", "run_id", "effect_id"],
    )

    op.add_column(
        "approval_supersessions",
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "approval_supersessions",
        sa.Column("effect_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.execute(
        """
        UPDATE approval_supersessions AS s
        SET run_id = a.run_id,
            effect_id = a.effect_id
        FROM operator_approvals AS a
        WHERE s.approval_id = a.id
        """
    )
    op.alter_column("approval_supersessions", "run_id", nullable=False)
    op.alter_column("approval_supersessions", "effect_id", nullable=False)

    op.create_foreign_key(
        "fk_approval_supersessions_approval_run_effect",
        "approval_supersessions",
        "operator_approvals",
        ["approval_id", "run_id", "effect_id"],
        ["id", "run_id", "effect_id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_approval_supersessions_superseder_run_effect",
        "approval_supersessions",
        "operator_approvals",
        ["superseded_by_approval_id", "run_id", "effect_id"],
        ["id", "run_id", "effect_id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    """Revert strengthened Alpha 2.4 constraints."""
    op.drop_constraint(
        "fk_approval_supersessions_superseder_run_effect",
        "approval_supersessions",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_approval_supersessions_approval_run_effect",
        "approval_supersessions",
        type_="foreignkey",
    )
    op.drop_column("approval_supersessions", "effect_id")
    op.drop_column("approval_supersessions", "run_id")
    op.drop_constraint(
        "uq_operator_approvals_id_run_effect",
        "operator_approvals",
        type_="unique",
    )
    op.drop_constraint(
        "ck_operator_approvals_hash_hex",
        "operator_approvals",
        type_="check",
    )
    op.drop_constraint(
        "ck_operator_approvals_skip_reject_no_retry_fields",
        "operator_approvals",
        type_="check",
    )
