"""add subscription_expires_at to users

Revision ID: a7f2d91c3e84
Revises: 48c615605f6c
Create Date: 2026-08-25 02:10:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.database.types import UTCDateTime


revision: str = 'a7f2d91c3e84'
down_revision: Union[str, None] = '48c615605f6c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('subscription_expires_at', UTCDateTime(), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('subscription_expires_at')
