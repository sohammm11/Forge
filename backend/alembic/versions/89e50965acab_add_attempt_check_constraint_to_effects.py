"""add attempt check constraint to effects

Revision ID: 89e50965acab
Revises: f752784a9074
Create Date: 2026-12-09 19:52:14.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = '89e50965acab'
down_revision: Union[str, Sequence[str], None] = 'f752784a9074'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_check_constraint(
        'ck_effects_attempt_positive',
        'effects',
        'attempt >= 1',
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(
        'ck_effects_attempt_positive',
        'effects',
        type_='check',
    )
