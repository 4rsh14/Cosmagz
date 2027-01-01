"""add scheduled_tasks table

Revision ID: c9d3456ef789
Revises: a7f2d91c3e84
Create Date: 2026-10-18 14:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.database.types import UTCDateTime


revision: str = 'c9d3456ef789'
down_revision: Union[str, None] = 'a7f2d91c3e84'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'scheduled_tasks',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('telegram_user_id', sa.BigInteger(), nullable=False),
        sa.Column('chat_id', sa.BigInteger(), nullable=False),
        sa.Column('message_thread_id', sa.BigInteger(), nullable=True),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('prompt', sa.Text(), nullable=False),
        sa.Column('interval_minutes', sa.Integer(), nullable=False, server_default='360'),
        sa.Column('cron_expression', sa.String(length=64), nullable=True),
        sa.Column('status', sa.String(length=32), nullable=False, server_default='active'),
        sa.Column('next_run_at', UTCDateTime(), nullable=False),
        sa.Column('last_run_at', UTCDateTime(), nullable=True),
        sa.Column('last_status', sa.String(length=32), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('consecutive_failures', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('run_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('max_runs', sa.Integer(), nullable=True),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('updated_at', UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_scheduled_tasks'))
    )
    with op.batch_alter_table('scheduled_tasks', schema=None) as batch_op:
        batch_op.create_index(
            'ix_scheduled_tasks_status_next_run', ['status', 'next_run_at'], unique=False
        )
        batch_op.create_index(
            'ix_scheduled_tasks_user_chat', ['telegram_user_id', 'chat_id'], unique=False
        )
        batch_op.create_index(
            'ix_scheduled_tasks_telegram_user_id', ['telegram_user_id'], unique=False
        )
        batch_op.create_index(
            'ix_scheduled_tasks_chat_id', ['chat_id'], unique=False
        )
        batch_op.create_index(
            'ix_scheduled_tasks_next_run_at', ['next_run_at'], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table('scheduled_tasks', schema=None) as batch_op:
        batch_op.drop_index('ix_scheduled_tasks_next_run_at')
        batch_op.drop_index('ix_scheduled_tasks_chat_id')
        batch_op.drop_index('ix_scheduled_tasks_telegram_user_id')
        batch_op.drop_index('ix_scheduled_tasks_user_chat')
        batch_op.drop_index('ix_scheduled_tasks_status_next_run')
    op.drop_table('scheduled_tasks')
