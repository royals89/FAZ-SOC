"""Report worker: report bookkeeping (attempts, period, checksum, one report per schedule occurrence),
daily event statistics for reports beyond the 7-day search window, worker heartbeats.

Revision ID: 0005
Revises: 0004
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('event_daily_stats',
    sa.Column('day', sa.Date(), nullable=False),
    sa.Column('dimension', sa.String(length=32), nullable=False),
    sa.Column('key', sa.String(length=160), nullable=False),
    sa.Column('events', sa.BigInteger(), nullable=False),
    sa.Column('computed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('day', 'dimension', 'key', name=op.f('pk_event_daily_stats'))
    )
    op.create_table('worker_heartbeats',
    sa.Column('worker', sa.String(length=64), nullable=False),
    sa.Column('beat_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('detail', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.PrimaryKeyConstraint('worker', name=op.f('pk_worker_heartbeats'))
    )
    op.add_column('report_schedules', sa.Column('last_run_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('reports', sa.Column('scheduled_for', sa.DateTime(timezone=True), nullable=True))
    op.add_column('reports', sa.Column('period_start', sa.DateTime(timezone=True), nullable=True))
    op.add_column('reports', sa.Column('period_end', sa.DateTime(timezone=True), nullable=True))
    op.add_column('reports', sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False))
    op.add_column('reports', sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('reports', sa.Column('started_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('reports', sa.Column('size_bytes', sa.BigInteger(), nullable=True))
    op.add_column('reports', sa.Column('sha256', sa.String(length=64), nullable=True))
    op.create_index('uq_reports_schedule_occurrence', 'reports', ['schedule_id', 'scheduled_for'], unique=True, postgresql_where=sa.text('schedule_id IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('uq_reports_schedule_occurrence', table_name='reports', postgresql_where=sa.text('schedule_id IS NOT NULL'))
    op.drop_column('reports', 'sha256')
    op.drop_column('reports', 'size_bytes')
    op.drop_column('reports', 'started_at')
    op.drop_column('reports', 'next_attempt_at')
    op.drop_column('reports', 'attempts')
    op.drop_column('reports', 'period_end')
    op.drop_column('reports', 'period_start')
    op.drop_column('reports', 'scheduled_for')
    op.drop_column('report_schedules', 'last_run_at')
    op.drop_table('worker_heartbeats')
    op.drop_table('event_daily_stats')
