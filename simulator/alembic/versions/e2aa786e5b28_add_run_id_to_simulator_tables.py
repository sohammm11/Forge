"""add_run_id_to_simulator_tables

Revision ID: e2aa786e5b28
Revises: 2d13cd8cc93f
Create Date: 2026-12-11 12:30:32.803767

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

SENTINEL_RUN_ID = "00000000-0000-0000-0000-000000000000"


revision: str = 'e2aa786e5b28'
down_revision: Union[str, Sequence[str], None] = '2d13cd8cc93f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add run_id to simulator tables, backfill with sentinel UUID, and scope idempotency."""
    op.add_column(
        "sim_resources",
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "sim_idempotency_records",
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
    )

    op.execute(
        f"UPDATE sim_resources SET run_id = '{SENTINEL_RUN_ID}' WHERE run_id IS NULL"
    )
    op.execute(
        f"UPDATE sim_idempotency_records SET run_id = '{SENTINEL_RUN_ID}' WHERE run_id IS NULL"
    )

    op.alter_column("sim_resources", "run_id", nullable=False)
    op.alter_column("sim_idempotency_records", "run_id", nullable=False)

    op.create_index("ix_sim_resources_run_id", "sim_resources", ["run_id"])
    op.create_index(
        "ix_sim_idempotency_records_run_id", "sim_idempotency_records", ["run_id"]
    )

    op.drop_constraint(
        "uq_sim_idempotency_key", "sim_idempotency_records", type_="unique"
    )
    op.create_unique_constraint(
        "uq_sim_run_idempotency_key",
        "sim_idempotency_records",
        ["run_id", "idempotency_key"],
    )


def downgrade() -> None:
    """Revert run_id isolation on simulator tables."""
    op.drop_constraint(
        "uq_sim_run_idempotency_key", "sim_idempotency_records", type_="unique"
    )
    op.create_unique_constraint(
        "uq_sim_idempotency_key", "sim_idempotency_records", ["idempotency_key"]
    )
    op.drop_index(
        "ix_sim_idempotency_records_run_id", table_name="sim_idempotency_records"
    )
    op.drop_index("ix_sim_resources_run_id", table_name="sim_resources")
    op.drop_column("sim_idempotency_records", "run_id")
    op.drop_column("sim_resources", "run_id")
