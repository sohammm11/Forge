"""add request_hash to sim_idempotency_records

Revision ID: 2d13cd8cc93f
Revises: db8f9cd5a785
Create Date: 2026-12-07 13:54:50.868750

"""
import hashlib
import json
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '2d13cd8cc93f'
down_revision: Union[str, Sequence[str], None] = 'db8f9cd5a785'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema safely by backfilling request_hash for existing rows."""
    op.add_column(
        'sim_idempotency_records',
        sa.Column('request_hash', sa.String(length=64), nullable=True),
    )

    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT r.id AS rec_id, res.resource_type, res.data "
            "FROM sim_idempotency_records r "
            "JOIN sim_resources res ON res.id = r.resource_id"
        )
    ).mappings().all()

    for row in rows:
        canonical = json.dumps(
            {"resource_type": row["resource_type"], "data": row["data"]},
            sort_keys=True,
            separators=(",", ":"),
        )
        req_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        conn.execute(
            sa.text(
                "UPDATE sim_idempotency_records SET request_hash = :h WHERE id = :id"
            ),
            {"h": req_hash, "id": row["rec_id"]},
        )

    op.alter_column('sim_idempotency_records', 'request_hash', nullable=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('sim_idempotency_records', 'request_hash')
