"""add logical_operation_id and attempt to effects

Revision ID: f752784a9074
Revises: beec531dbee6
Create Date: 2026-12-09 18:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f752784a9074'
down_revision: Union[str, Sequence[str], None] = 'beec531dbee6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema safely by backfilling existing Effect rows."""
    op.add_column('effects', sa.Column('logical_operation_id', sa.UUID(), nullable=True))
    op.add_column(
        'effects',
        sa.Column('attempt', sa.Integer(), server_default=sa.text('1'), nullable=True),
    )

    op.execute(
        "UPDATE effects SET logical_operation_id = gen_random_uuid(), attempt = 1 "
        "WHERE logical_operation_id IS NULL"
    )

    op.alter_column('effects', 'logical_operation_id', nullable=False)
    op.alter_column('effects', 'attempt', nullable=False)
    op.create_index(
        'ix_effects_run_id_logical_op',
        'effects',
        ['run_id', 'logical_operation_id'],
        unique=False,
    )
    op.create_unique_constraint(
        'uq_effects_run_op_attempt',
        'effects',
        ['run_id', 'logical_operation_id', 'attempt'],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('uq_effects_run_op_attempt', 'effects', type_='unique')
    op.drop_index('ix_effects_run_id_logical_op', table_name='effects')
    op.drop_column('effects', 'attempt')
    op.drop_column('effects', 'logical_operation_id')
