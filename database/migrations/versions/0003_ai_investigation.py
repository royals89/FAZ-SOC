"""AI investigation: queue bookkeeping, trigger, analyst review, ai.review permission.

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None

REVIEW_ROLES = ('soc_analyst', 'soc_lead')


def upgrade() -> None:
    op.add_column('ai_investigations', sa.Column('trigger', sa.String(length=16), server_default=sa.text("'analyst'"), nullable=False))
    op.add_column('ai_investigations', sa.Column('enqueued_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('ai_investigations', sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False))
    op.add_column('ai_investigations', sa.Column('review_status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False))
    op.add_column('ai_investigations', sa.Column('reviewed_by', sa.UUID(), nullable=True))
    op.add_column('ai_investigations', sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('ai_investigations', sa.Column('review_note', sa.Text(), nullable=True))
    op.create_foreign_key(op.f('fk_ai_investigations_reviewed_by_users'), 'ai_investigations', 'users',
                          ['reviewed_by'], ['id'], ondelete='SET NULL')
    op.create_check_constraint(op.f('ck_ai_investigations_trigger'), 'ai_investigations', "trigger IN ('auto', 'analyst')")
    op.create_check_constraint(op.f('ck_ai_investigations_review_status'), 'ai_investigations',
                               "review_status IN ('pending', 'accepted', 'rejected')")
    op.create_check_constraint(op.f('ck_ai_investigations_reviewed_when_not_pending'), 'ai_investigations',
                               "(review_status = 'pending') = (reviewed_at IS NULL)")
    op.create_index('uq_ai_investigations_active', 'ai_investigations', ['incident_id'], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))

    conn = op.get_bind()
    conn.execute(sa.text("INSERT INTO permissions (code, description) VALUES "
                         "('ai.review', 'Accept or reject an AI investigation result')"))
    for role in REVIEW_ROLES:
        conn.execute(sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r, permissions p WHERE r.name = :r AND p.code = 'ai.review'"), {"r": role})


def downgrade() -> None:
    op.execute("DELETE FROM permissions WHERE code = 'ai.review'")        # role_permissions rows cascade
    op.drop_index('uq_ai_investigations_active', table_name='ai_investigations')
    for name in ('reviewed_when_not_pending', 'review_status', 'trigger'):
        op.drop_constraint(op.f(f'ck_ai_investigations_{name}'), 'ai_investigations', type_='check')
    op.drop_constraint(op.f('fk_ai_investigations_reviewed_by_users'), 'ai_investigations', type_='foreignkey')
    for col in ('review_note', 'reviewed_at', 'reviewed_by', 'review_status', 'attempts', 'enqueued_at', 'trigger'):
        op.drop_column('ai_investigations', col)
