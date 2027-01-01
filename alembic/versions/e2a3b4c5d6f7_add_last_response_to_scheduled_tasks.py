"""add last_response and include_last_response to scheduled_tasks

Revision ID: e2a3b4c5d6f7
Revises: c9d3456ef789
Create Date: 2026-10-18 18:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = 'e2a3b4c5d6f7'
down_revision: Union[str, None] = 'c9d3456ef789'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('scheduled_tasks', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('last_response', sa.Text(), nullable=True)
        )
        batch_op.add_column(
            sa.Column('include_last_response', sa.Boolean(), nullable=False, server_default='0')
        )


def downgrade() -> None:
    with op.batch_alter_table('scheduled_tasks', schema=None) as batch_op:
        batch_op.drop_column('include_last_response')
        batch_op.drop_column('last_response')
