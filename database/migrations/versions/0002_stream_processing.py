"""Stream processing: consumer checkpoints, dead letters, incident correlation key,
unique detection results, notification outbox fields.

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'stream_checkpoints',
        sa.Column('consumer', sa.String(length=64), nullable=False),
        sa.Column('stream', sa.String(length=128), nullable=False),
        sa.Column('shard_id', sa.String(length=128), nullable=False),
        sa.Column('sequence_number', sa.String(length=128), nullable=False),
        sa.Column('arrival_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('shard_ended', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('consumer', 'stream', 'shard_id', name=op.f('pk_stream_checkpoints')),
    )
    op.execute("CREATE TRIGGER trg_stream_checkpoints_updated_at BEFORE UPDATE ON stream_checkpoints "
               "FOR EACH ROW EXECUTE FUNCTION soc_set_updated_at()")

    op.create_table(
        'pipeline_dead_letters',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('consumer', sa.String(length=64), nullable=False),
        sa.Column('shard_id', sa.String(length=128), nullable=True),
        sa.Column('sequence_number', sa.String(length=128), nullable=True),
        sa.Column('event_id', sa.String(length=26), nullable=True),
        sa.Column('reason', sa.String(length=64), nullable=False),
        sa.Column('error', sa.String(length=1024), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_pipeline_dead_letters')),
    )
    op.create_index(op.f('ix_pipeline_dead_letters_consumer'), 'pipeline_dead_letters', ['consumer'])
    op.create_index(op.f('ix_pipeline_dead_letters_event_id'), 'pipeline_dead_letters', ['event_id'])
    op.create_index(op.f('ix_pipeline_dead_letters_created_at'), 'pipeline_dead_letters', ['created_at'])

    op.add_column('incidents', sa.Column('correlation_key', sa.String(length=255), nullable=True))
    op.create_index(op.f('ix_incidents_correlation_key'), 'incidents', ['correlation_key'])

    op.drop_index(op.f('ix_detection_results_dedup_key'), table_name='detection_results')
    op.create_unique_constraint(op.f('uq_detection_results_dedup_key'), 'detection_results', ['dedup_key'])

    op.add_column('notification_records', sa.Column('event_type', sa.String(length=48),
                                                    server_default=sa.text("'incident_created'"), nullable=False))
    op.add_column('notification_records', sa.Column('subject', sa.String(length=255), nullable=True))
    op.add_column('notification_records', sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column('notification_records', sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False))
    op.add_column('notification_records', sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for col in ('next_attempt_at', 'attempts', 'payload', 'subject', 'event_type'):
        op.drop_column('notification_records', col)
    op.drop_constraint(op.f('uq_detection_results_dedup_key'), 'detection_results', type_='unique')
    op.create_index(op.f('ix_detection_results_dedup_key'), 'detection_results', ['dedup_key'])
    op.drop_index(op.f('ix_incidents_correlation_key'), table_name='incidents')
    op.drop_column('incidents', 'correlation_key')
    op.drop_table('pipeline_dead_letters')
    op.drop_table('stream_checkpoints')
