"""Initial schema: identity and access, inventory, detection, incidents, AI
investigation records, reports, notifications, audit trail, configuration.

Generated from soc_backend.models and then completed by hand with: the incident
reference sequence, updated_at triggers, the append-only audit trigger and the
role/permission seed. The seed below is a frozen copy; later changes to roles
or permissions need their own migration.

Revision ID: 0001
Revises: 
Create Date: 2026-12-31 04:44:17.546436
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None

UPDATED_AT_TABLES = ['ai_investigations', 'detection_rules', 'firewall_metadata', 'firewalls', 'fortianalyzer_instances', 'incidents', 'notification_records', 'report_schedules', 'reports', 'sites', 'system_configurations', 'users']

ROLES = {'soc_analyst': 'SOC Analyst: investigates and updates incidents assigned to them', 'soc_lead': 'SOC Lead: assigns incidents, updates any incident, approves decisions', 'soc_admin': 'SOC Administrator: manages configuration, inventory, users and rules', 'auditor': 'Auditor: read-only access including the audit trail'}

PERMISSIONS = {'dashboard.read': 'View dashboard summaries', 'event.read': 'Search and view events', 'incident.read': 'View incidents, notes, decisions and linked events', 'incident.create': 'Create an incident manually', 'incident.update_assigned': 'Update status and add notes on incidents assigned to the user', 'incident.update_any': 'Update status and add notes on any incident', 'incident.assign': 'Assign or reassign incidents', 'decision.propose': 'Propose a decision on an incident the user may update', 'decision.approve': 'Approve or reject a proposed decision', 'detection.read': 'View detection rules and results', 'detection.manage': 'Enable or disable detection rules', 'ai.read': 'View AI investigations', 'ai.request': 'Request an AI investigation', 'inventory.read': 'View sites, FortiAnalyzers and firewalls', 'inventory.manage': 'Create and change sites, FortiAnalyzers and firewalls', 'report.read': 'View reports and schedules', 'report.manage': 'Create reports and manage schedules', 'audit.read': 'View the audit trail', 'admin.users': 'Manage users and role assignments', 'admin.config': 'Manage system configuration'}

ROLE_PERMISSIONS = {'soc_analyst': ['ai.read', 'ai.request', 'dashboard.read', 'decision.propose', 'detection.read', 'event.read', 'incident.create', 'incident.read', 'incident.update_assigned', 'inventory.read', 'report.read'], 'soc_lead': ['ai.read', 'ai.request', 'dashboard.read', 'decision.approve', 'decision.propose', 'detection.read', 'event.read', 'incident.assign', 'incident.create', 'incident.read', 'incident.update_any', 'incident.update_assigned', 'inventory.read', 'report.manage', 'report.read'], 'soc_admin': ['admin.config', 'admin.users', 'ai.read', 'audit.read', 'dashboard.read', 'detection.manage', 'detection.read', 'event.read', 'incident.read', 'inventory.manage', 'inventory.read', 'report.manage', 'report.read'], 'auditor': ['ai.read', 'audit.read', 'dashboard.read', 'detection.read', 'event.read', 'incident.read', 'inventory.read', 'report.read']}


def upgrade() -> None:
    op.execute("CREATE SEQUENCE incident_reference_seq")

    op.create_table('detection_rules',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('rule_key', sa.String(length=128), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('category', sa.String(length=64), nullable=False),
    sa.Column('severity', sa.String(length=16), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("severity IN ('informational', 'low', 'medium', 'high', 'critical')", name=op.f('ck_detection_rules_severity')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_detection_rules')),
    sa.UniqueConstraint('rule_key', name=op.f('uq_detection_rules_rule_key'))
    )
    op.create_index(op.f('ix_detection_rules_category'), 'detection_rules', ['category'], unique=False)
    op.create_table('oidc_login_states',
    sa.Column('state_hash', sa.String(length=64), nullable=False),
    sa.Column('nonce', sa.String(length=128), nullable=False),
    sa.Column('code_verifier', sa.String(length=128), nullable=False),
    sa.Column('return_to', sa.String(length=512), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('state_hash', name=op.f('pk_oidc_login_states'))
    )
    op.create_index(op.f('ix_oidc_login_states_expires_at'), 'oidc_login_states', ['expires_at'], unique=False)
    op.create_table('permissions',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('code', sa.String(length=64), nullable=False),
    sa.Column('description', sa.String(length=255), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_permissions')),
    sa.UniqueConstraint('code', name=op.f('uq_permissions_code'))
    )
    op.create_table('roles',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('name', sa.String(length=64), nullable=False),
    sa.Column('description', sa.String(length=255), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_roles')),
    sa.UniqueConstraint('name', name=op.f('uq_roles_name'))
    )
    op.create_table('sites',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('code', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('country', sa.String(length=64), nullable=True),
    sa.Column('timezone', sa.String(length=64), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sites')),
    sa.UniqueConstraint('code', name=op.f('uq_sites_code'))
    )
    op.create_table('users',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('oidc_issuer', sa.String(length=512), nullable=False),
    sa.Column('oidc_subject', sa.String(length=255), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=True),
    sa.Column('display_name', sa.String(length=255), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('last_login_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    sa.UniqueConstraint('oidc_issuer', 'oidc_subject', name=op.f('uq_users_oidc_issuer_oidc_subject'))
    )
    op.create_index(op.f('ix_users_email'), 'users', ['email'], unique=False)
    op.create_table('audit_events',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('actor_user_id', sa.UUID(), nullable=True),
    sa.Column('actor_label', sa.String(length=320), nullable=False),
    sa.Column('action', sa.String(length=64), nullable=False),
    sa.Column('resource_type', sa.String(length=64), nullable=True),
    sa.Column('resource_id', sa.String(length=64), nullable=True),
    sa.Column('outcome', sa.String(length=16), nullable=False),
    sa.Column('ip', postgresql.INET(), nullable=True),
    sa.Column('user_agent', sa.String(length=512), nullable=True),
    sa.Column('correlation_id', sa.String(length=64), nullable=True),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.CheckConstraint("outcome IN ('success', 'denied', 'failure')", name=op.f('ck_audit_events_outcome')),
    sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], name=op.f('fk_audit_events_actor_user_id_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_events'))
    )
    op.create_index(op.f('ix_audit_events_action'), 'audit_events', ['action'], unique=False)
    op.create_index(op.f('ix_audit_events_actor_user_id'), 'audit_events', ['actor_user_id'], unique=False)
    op.create_index(op.f('ix_audit_events_occurred_at'), 'audit_events', ['occurred_at'], unique=False)
    op.create_index('ix_audit_events_resource', 'audit_events', ['resource_type', 'resource_id'], unique=False)
    op.create_table('detection_rule_versions',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('rule_id', sa.UUID(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('definition', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('definition_sha256', sa.String(length=64), nullable=False),
    sa.Column('created_by', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_detection_rule_versions_created_by_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['rule_id'], ['detection_rules.id'], name=op.f('fk_detection_rule_versions_rule_id_detection_rules'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_detection_rule_versions')),
    sa.UniqueConstraint('rule_id', 'version', name=op.f('uq_detection_rule_versions_rule_id_version'))
    )
    op.create_index(op.f('ix_detection_rule_versions_rule_id'), 'detection_rule_versions', ['rule_id'], unique=False)
    op.create_table('fortianalyzer_instances',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('faz_id', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('site_id', sa.UUID(), nullable=True),
    sa.Column('source_cidr', sa.String(length=64), nullable=True),
    sa.Column('firmware_version', sa.String(length=32), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['site_id'], ['sites.id'], name=op.f('fk_fortianalyzer_instances_site_id_sites'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_fortianalyzer_instances')),
    sa.UniqueConstraint('faz_id', name=op.f('uq_fortianalyzer_instances_faz_id'))
    )
    op.create_index(op.f('ix_fortianalyzer_instances_site_id'), 'fortianalyzer_instances', ['site_id'], unique=False)
    op.create_table('report_schedules',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('report_type', sa.String(length=64), nullable=False),
    sa.Column('format', sa.String(length=8), nullable=False),
    sa.Column('cron_expression', sa.String(length=64), nullable=False),
    sa.Column('timezone', sa.String(length=64), server_default=sa.text("'UTC'"), nullable=False),
    sa.Column('parameters', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_by', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("format IN ('pdf', 'csv', 'xlsx')", name=op.f('ck_report_schedules_format')),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_report_schedules_created_by_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_report_schedules')),
    sa.UniqueConstraint('name', name=op.f('uq_report_schedules_name'))
    )
    op.create_table('role_permissions',
    sa.Column('role_id', sa.UUID(), nullable=False),
    sa.Column('permission_id', sa.UUID(), nullable=False),
    sa.ForeignKeyConstraint(['permission_id'], ['permissions.id'], name=op.f('fk_role_permissions_permission_id_permissions'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['role_id'], ['roles.id'], name=op.f('fk_role_permissions_role_id_roles'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('role_id', 'permission_id', name=op.f('pk_role_permissions'))
    )
    op.create_index(op.f('ix_role_permissions_permission_id'), 'role_permissions', ['permission_id'], unique=False)
    op.create_table('system_configurations',
    sa.Column('key', sa.String(length=128), nullable=False),
    sa.Column('value', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('description', sa.String(length=512), nullable=True),
    sa.Column('version', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('updated_by', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['updated_by'], ['users.id'], name=op.f('fk_system_configurations_updated_by_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('key', name=op.f('pk_system_configurations'))
    )
    op.create_table('user_role_assignments',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('user_id', sa.UUID(), nullable=False),
    sa.Column('role_id', sa.UUID(), nullable=False),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('assigned_by', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("source IN ('manual', 'idp_group', 'bootstrap')", name=op.f('ck_user_role_assignments_source')),
    sa.ForeignKeyConstraint(['assigned_by'], ['users.id'], name=op.f('fk_user_role_assignments_assigned_by_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['role_id'], ['roles.id'], name=op.f('fk_user_role_assignments_role_id_roles'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_role_assignments_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_user_role_assignments')),
    sa.UniqueConstraint('user_id', 'role_id', name=op.f('uq_user_role_assignments_user_id_role_id'))
    )
    op.create_index(op.f('ix_user_role_assignments_role_id'), 'user_role_assignments', ['role_id'], unique=False)
    op.create_index(op.f('ix_user_role_assignments_user_id'), 'user_role_assignments', ['user_id'], unique=False)
    op.create_table('user_sessions',
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('user_id', sa.UUID(), nullable=False),
    sa.Column('csrf_token', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('idle_expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('absolute_expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('ip', postgresql.INET(), nullable=True),
    sa.Column('user_agent', sa.String(length=512), nullable=True),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_sessions_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('token_hash', name=op.f('pk_user_sessions'))
    )
    op.create_index(op.f('ix_user_sessions_absolute_expires_at'), 'user_sessions', ['absolute_expires_at'], unique=False)
    op.create_index(op.f('ix_user_sessions_user_id'), 'user_sessions', ['user_id'], unique=False)
    op.create_table('firewalls',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('devid', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=True),
    sa.Column('site_id', sa.UUID(), nullable=True),
    sa.Column('fortianalyzer_id', sa.UUID(), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('first_seen_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['fortianalyzer_id'], ['fortianalyzer_instances.id'], name=op.f('fk_firewalls_fortianalyzer_id_fortianalyzer_instances'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['site_id'], ['sites.id'], name=op.f('fk_firewalls_site_id_sites'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_firewalls')),
    sa.UniqueConstraint('devid', name=op.f('uq_firewalls_devid'))
    )
    op.create_index(op.f('ix_firewalls_fortianalyzer_id'), 'firewalls', ['fortianalyzer_id'], unique=False)
    op.create_index(op.f('ix_firewalls_last_seen_at'), 'firewalls', ['last_seen_at'], unique=False)
    op.create_index(op.f('ix_firewalls_site_id'), 'firewalls', ['site_id'], unique=False)
    op.create_table('reports',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('report_type', sa.String(length=64), nullable=False),
    sa.Column('format', sa.String(length=8), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'queued'"), nullable=False),
    sa.Column('parameters', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('schedule_id', sa.UUID(), nullable=True),
    sa.Column('requested_by', sa.UUID(), nullable=True),
    sa.Column('storage_key', sa.String(length=1024), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("format IN ('pdf', 'csv', 'xlsx')", name=op.f('ck_reports_format')),
    sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name=op.f('ck_reports_status')),
    sa.ForeignKeyConstraint(['requested_by'], ['users.id'], name=op.f('fk_reports_requested_by_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['schedule_id'], ['report_schedules.id'], name=op.f('fk_reports_schedule_id_report_schedules'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_reports'))
    )
    op.create_index(op.f('ix_reports_created_at'), 'reports', ['created_at'], unique=False)
    op.create_index(op.f('ix_reports_schedule_id'), 'reports', ['schedule_id'], unique=False)
    op.create_table('firewall_metadata',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('firewall_id', sa.UUID(), nullable=False),
    sa.Column('key', sa.String(length=64), nullable=False),
    sa.Column('value', sa.String(length=1024), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['firewall_id'], ['firewalls.id'], name=op.f('fk_firewall_metadata_firewall_id_firewalls'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_firewall_metadata')),
    sa.UniqueConstraint('firewall_id', 'key', name=op.f('uq_firewall_metadata_firewall_id_key'))
    )
    op.create_index(op.f('ix_firewall_metadata_firewall_id'), 'firewall_metadata', ['firewall_id'], unique=False)
    op.create_table('incidents',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('reference', sa.String(length=16), server_default=sa.text("'INC-' || lpad(nextval('incident_reference_seq')::text, 6, '0')"), nullable=False),
    sa.Column('title', sa.String(length=255), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('severity', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'new'"), nullable=False),
    sa.Column('category', sa.String(length=64), nullable=True),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('dedup_key', sa.String(length=255), nullable=True),
    sa.Column('site_id', sa.UUID(), nullable=True),
    sa.Column('firewall_id', sa.UUID(), nullable=True),
    sa.Column('first_event_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_event_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_by', sa.UUID(), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('version', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("severity IN ('informational', 'low', 'medium', 'high', 'critical')", name=op.f('ck_incidents_severity')),
    sa.CheckConstraint("source IN ('detection', 'manual')", name=op.f('ck_incidents_source')),
    sa.CheckConstraint("status IN ('new', 'triaged', 'investigating', 'contained', 'resolved', 'closed')", name=op.f('ck_incidents_status')),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_incidents_created_by_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['firewall_id'], ['firewalls.id'], name=op.f('fk_incidents_firewall_id_firewalls'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['site_id'], ['sites.id'], name=op.f('fk_incidents_site_id_sites'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_incidents')),
    sa.UniqueConstraint('dedup_key', name=op.f('uq_incidents_dedup_key')),
    sa.UniqueConstraint('reference', name=op.f('uq_incidents_reference'))
    )
    op.create_index(op.f('ix_incidents_category'), 'incidents', ['category'], unique=False)
    op.create_index(op.f('ix_incidents_created_at'), 'incidents', ['created_at'], unique=False)
    op.create_index(op.f('ix_incidents_firewall_id'), 'incidents', ['firewall_id'], unique=False)
    op.create_index(op.f('ix_incidents_site_id'), 'incidents', ['site_id'], unique=False)
    op.create_index('ix_incidents_status_severity', 'incidents', ['status', 'severity'], unique=False)
    op.create_index(op.f('ix_incidents_updated_at'), 'incidents', ['updated_at'], unique=False)
    op.create_table('ai_investigations',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('incident_id', sa.UUID(), nullable=False),
    sa.Column('requested_by', sa.UUID(), nullable=True),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'queued'"), nullable=False),
    sa.Column('model_id', sa.String(length=128), nullable=True),
    sa.Column('prompt_version', sa.String(length=32), nullable=True),
    sa.Column('summary', sa.Text(), nullable=True),
    sa.Column('output', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('input_tokens', sa.Integer(), nullable=True),
    sa.Column('output_tokens', sa.Integer(), nullable=True),
    sa.Column('estimated_cost_usd', sa.Numeric(precision=10, scale=4), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'timed_out')", name=op.f('ck_ai_investigations_status')),
    sa.ForeignKeyConstraint(['incident_id'], ['incidents.id'], name=op.f('fk_ai_investigations_incident_id_incidents'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['requested_by'], ['users.id'], name=op.f('fk_ai_investigations_requested_by_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ai_investigations'))
    )
    op.create_index(op.f('ix_ai_investigations_created_at'), 'ai_investigations', ['created_at'], unique=False)
    op.create_index(op.f('ix_ai_investigations_incident_id'), 'ai_investigations', ['incident_id'], unique=False)
    op.create_table('detection_results',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('rule_version_id', sa.UUID(), nullable=False),
    sa.Column('incident_id', sa.UUID(), nullable=True),
    sa.Column('dedup_key', sa.String(length=255), nullable=False),
    sa.Column('devid', sa.String(length=64), nullable=True),
    sa.Column('matched_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('event_count', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['incident_id'], ['incidents.id'], name=op.f('fk_detection_results_incident_id_incidents'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['rule_version_id'], ['detection_rule_versions.id'], name=op.f('fk_detection_results_rule_version_id_detection_rule_versions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_detection_results'))
    )
    op.create_index(op.f('ix_detection_results_dedup_key'), 'detection_results', ['dedup_key'], unique=False)
    op.create_index(op.f('ix_detection_results_devid'), 'detection_results', ['devid'], unique=False)
    op.create_index(op.f('ix_detection_results_incident_id'), 'detection_results', ['incident_id'], unique=False)
    op.create_index(op.f('ix_detection_results_matched_at'), 'detection_results', ['matched_at'], unique=False)
    op.create_index(op.f('ix_detection_results_rule_version_id'), 'detection_results', ['rule_version_id'], unique=False)
    op.create_table('incident_assignments',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('incident_id', sa.UUID(), nullable=False),
    sa.Column('assignee_id', sa.UUID(), nullable=False),
    sa.Column('assigned_by', sa.UUID(), nullable=False),
    sa.Column('assigned_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('unassigned_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['assigned_by'], ['users.id'], name=op.f('fk_incident_assignments_assigned_by_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['assignee_id'], ['users.id'], name=op.f('fk_incident_assignments_assignee_id_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['incident_id'], ['incidents.id'], name=op.f('fk_incident_assignments_incident_id_incidents'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_incident_assignments'))
    )
    op.create_index(op.f('ix_incident_assignments_assignee_id'), 'incident_assignments', ['assignee_id'], unique=False)
    op.create_index(op.f('ix_incident_assignments_incident_id'), 'incident_assignments', ['incident_id'], unique=False)
    op.create_index('uq_incident_assignments_active', 'incident_assignments', ['incident_id'], unique=True, postgresql_where=sa.text('unassigned_at IS NULL'))
    op.create_table('incident_decisions',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('incident_id', sa.UUID(), nullable=False),
    sa.Column('decision', sa.String(length=24), nullable=False),
    sa.Column('rationale', sa.Text(), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
    sa.Column('proposed_by', sa.UUID(), nullable=False),
    sa.Column('reviewed_by', sa.UUID(), nullable=True),
    sa.Column('review_comment', sa.Text(), nullable=True),
    sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(status = 'pending') = (reviewed_by IS NULL)", name=op.f('ck_incident_decisions_reviewed_when_not_pending')),
    sa.CheckConstraint("decision IN ('true_positive', 'false_positive', 'benign_expected', 'escalated')", name=op.f('ck_incident_decisions_decision')),
    sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name=op.f('ck_incident_decisions_status')),
    sa.ForeignKeyConstraint(['incident_id'], ['incidents.id'], name=op.f('fk_incident_decisions_incident_id_incidents'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['proposed_by'], ['users.id'], name=op.f('fk_incident_decisions_proposed_by_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['reviewed_by'], ['users.id'], name=op.f('fk_incident_decisions_reviewed_by_users'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_incident_decisions'))
    )
    op.create_index(op.f('ix_incident_decisions_incident_id'), 'incident_decisions', ['incident_id'], unique=False)
    op.create_table('incident_events',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('incident_id', sa.UUID(), nullable=False),
    sa.Column('event_id', sa.String(length=26), nullable=False),
    sa.Column('event_ts', sa.DateTime(timezone=True), nullable=True),
    sa.Column('devid', sa.String(length=64), nullable=True),
    sa.Column('summary', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['incident_id'], ['incidents.id'], name=op.f('fk_incident_events_incident_id_incidents'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_incident_events')),
    sa.UniqueConstraint('incident_id', 'event_id', name=op.f('uq_incident_events_incident_id_event_id'))
    )
    op.create_index(op.f('ix_incident_events_event_id'), 'incident_events', ['event_id'], unique=False)
    op.create_index(op.f('ix_incident_events_incident_id'), 'incident_events', ['incident_id'], unique=False)
    op.create_table('incident_notes',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('incident_id', sa.UUID(), nullable=False),
    sa.Column('author_id', sa.UUID(), nullable=False),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['author_id'], ['users.id'], name=op.f('fk_incident_notes_author_id_users'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['incident_id'], ['incidents.id'], name=op.f('fk_incident_notes_incident_id_incidents'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_incident_notes'))
    )
    op.create_index(op.f('ix_incident_notes_incident_id'), 'incident_notes', ['incident_id'], unique=False)
    op.create_table('notification_records',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('incident_id', sa.UUID(), nullable=True),
    sa.Column('channel', sa.String(length=32), nullable=False),
    sa.Column('target', sa.String(length=512), nullable=False),
    sa.Column('dedup_key', sa.String(length=255), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
    sa.Column('provider_message_id', sa.String(length=255), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('pending', 'sent', 'failed', 'suppressed')", name=op.f('ck_notification_records_status')),
    sa.ForeignKeyConstraint(['incident_id'], ['incidents.id'], name=op.f('fk_notification_records_incident_id_incidents'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_notification_records')),
    sa.UniqueConstraint('channel', 'dedup_key', name=op.f('uq_notification_records_channel_dedup_key'))
    )
    op.create_index(op.f('ix_notification_records_incident_id'), 'notification_records', ['incident_id'], unique=False)
    op.create_table('ai_evidence_references',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('investigation_id', sa.UUID(), nullable=False),
    sa.Column('event_id', sa.String(length=26), nullable=False),
    sa.Column('claim', sa.Text(), nullable=False),
    sa.Column('validated', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['investigation_id'], ['ai_investigations.id'], name=op.f('fk_ai_evidence_references_investigation_id_ai_investigations'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ai_evidence_references'))
    )
    op.create_index(op.f('ix_ai_evidence_references_event_id'), 'ai_evidence_references', ['event_id'], unique=False)
    op.create_index(op.f('ix_ai_evidence_references_investigation_id'), 'ai_evidence_references', ['investigation_id'], unique=False)
    op.create_table('ai_tool_calls',
    sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('investigation_id', sa.UUID(), nullable=False),
    sa.Column('sequence', sa.Integer(), nullable=False),
    sa.Column('tool_name', sa.String(length=64), nullable=False),
    sa.Column('arguments', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('result_summary', sa.Text(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('duration_ms', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['investigation_id'], ['ai_investigations.id'], name=op.f('fk_ai_tool_calls_investigation_id_ai_investigations'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ai_tool_calls')),
    sa.UniqueConstraint('investigation_id', 'sequence', name=op.f('uq_ai_tool_calls_investigation_id_sequence'))
    )
    op.create_index(op.f('ix_ai_tool_calls_investigation_id'), 'ai_tool_calls', ['investigation_id'], unique=False)

    # updated_at is maintained by the database, not by application code.
    op.execute("""
        CREATE FUNCTION soc_set_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END $$
    """)
    for table in UPDATED_AT_TABLES:
        op.execute(f"CREATE TRIGGER trg_{table}_updated_at BEFORE UPDATE ON {table} "
                   f"FOR EACH ROW EXECUTE FUNCTION soc_set_updated_at()")

    # The audit trail is append-only for every database role, including the table owner.
    op.execute("""
        CREATE FUNCTION soc_audit_events_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_events is append-only' USING ERRCODE = 'insufficient_privilege';
        END $$
    """)
    op.execute("CREATE TRIGGER trg_audit_events_immutable BEFORE UPDATE OR DELETE ON audit_events "
               "FOR EACH ROW EXECUTE FUNCTION soc_audit_events_immutable()")
    op.execute("CREATE TRIGGER trg_audit_events_no_truncate BEFORE TRUNCATE ON audit_events "
               "FOR EACH STATEMENT EXECUTE FUNCTION soc_audit_events_immutable()")

    # Seed roles and permissions.
    conn = op.get_bind()
    for name, description in ROLES.items():
        conn.execute(sa.text("INSERT INTO roles (name, description) VALUES (:n, :d)"), {"n": name, "d": description})
    for code, description in PERMISSIONS.items():
        conn.execute(sa.text("INSERT INTO permissions (code, description) VALUES (:c, :d)"), {"c": code, "d": description})
    for role, codes in ROLE_PERMISSIONS.items():
        for code in codes:
            conn.execute(sa.text(
                "INSERT INTO role_permissions (role_id, permission_id) "
                "SELECT r.id, p.id FROM roles r, permissions p WHERE r.name = :r AND p.code = :c"), {"r": role, "c": code})


def downgrade() -> None:
    # Removes every table INCLUDING the audit trail. Take a backup first.
    op.drop_index(op.f('ix_ai_tool_calls_investigation_id'), table_name='ai_tool_calls')
    op.drop_table('ai_tool_calls')
    op.drop_index(op.f('ix_ai_evidence_references_investigation_id'), table_name='ai_evidence_references')
    op.drop_index(op.f('ix_ai_evidence_references_event_id'), table_name='ai_evidence_references')
    op.drop_table('ai_evidence_references')
    op.drop_index(op.f('ix_notification_records_incident_id'), table_name='notification_records')
    op.drop_table('notification_records')
    op.drop_index(op.f('ix_incident_notes_incident_id'), table_name='incident_notes')
    op.drop_table('incident_notes')
    op.drop_index(op.f('ix_incident_events_incident_id'), table_name='incident_events')
    op.drop_index(op.f('ix_incident_events_event_id'), table_name='incident_events')
    op.drop_table('incident_events')
    op.drop_index(op.f('ix_incident_decisions_incident_id'), table_name='incident_decisions')
    op.drop_table('incident_decisions')
    op.drop_index('uq_incident_assignments_active', table_name='incident_assignments', postgresql_where=sa.text('unassigned_at IS NULL'))
    op.drop_index(op.f('ix_incident_assignments_incident_id'), table_name='incident_assignments')
    op.drop_index(op.f('ix_incident_assignments_assignee_id'), table_name='incident_assignments')
    op.drop_table('incident_assignments')
    op.drop_index(op.f('ix_detection_results_rule_version_id'), table_name='detection_results')
    op.drop_index(op.f('ix_detection_results_matched_at'), table_name='detection_results')
    op.drop_index(op.f('ix_detection_results_incident_id'), table_name='detection_results')
    op.drop_index(op.f('ix_detection_results_devid'), table_name='detection_results')
    op.drop_index(op.f('ix_detection_results_dedup_key'), table_name='detection_results')
    op.drop_table('detection_results')
    op.drop_index(op.f('ix_ai_investigations_incident_id'), table_name='ai_investigations')
    op.drop_index(op.f('ix_ai_investigations_created_at'), table_name='ai_investigations')
    op.drop_table('ai_investigations')
    op.drop_index(op.f('ix_incidents_updated_at'), table_name='incidents')
    op.drop_index('ix_incidents_status_severity', table_name='incidents')
    op.drop_index(op.f('ix_incidents_site_id'), table_name='incidents')
    op.drop_index(op.f('ix_incidents_firewall_id'), table_name='incidents')
    op.drop_index(op.f('ix_incidents_created_at'), table_name='incidents')
    op.drop_index(op.f('ix_incidents_category'), table_name='incidents')
    op.drop_table('incidents')
    op.drop_index(op.f('ix_firewall_metadata_firewall_id'), table_name='firewall_metadata')
    op.drop_table('firewall_metadata')
    op.drop_index(op.f('ix_reports_schedule_id'), table_name='reports')
    op.drop_index(op.f('ix_reports_created_at'), table_name='reports')
    op.drop_table('reports')
    op.drop_index(op.f('ix_firewalls_site_id'), table_name='firewalls')
    op.drop_index(op.f('ix_firewalls_last_seen_at'), table_name='firewalls')
    op.drop_index(op.f('ix_firewalls_fortianalyzer_id'), table_name='firewalls')
    op.drop_table('firewalls')
    op.drop_index(op.f('ix_user_sessions_user_id'), table_name='user_sessions')
    op.drop_index(op.f('ix_user_sessions_absolute_expires_at'), table_name='user_sessions')
    op.drop_table('user_sessions')
    op.drop_index(op.f('ix_user_role_assignments_user_id'), table_name='user_role_assignments')
    op.drop_index(op.f('ix_user_role_assignments_role_id'), table_name='user_role_assignments')
    op.drop_table('user_role_assignments')
    op.drop_table('system_configurations')
    op.drop_index(op.f('ix_role_permissions_permission_id'), table_name='role_permissions')
    op.drop_table('role_permissions')
    op.drop_table('report_schedules')
    op.drop_index(op.f('ix_fortianalyzer_instances_site_id'), table_name='fortianalyzer_instances')
    op.drop_table('fortianalyzer_instances')
    op.drop_index(op.f('ix_detection_rule_versions_rule_id'), table_name='detection_rule_versions')
    op.drop_table('detection_rule_versions')
    op.drop_index('ix_audit_events_resource', table_name='audit_events')
    op.drop_index(op.f('ix_audit_events_occurred_at'), table_name='audit_events')
    op.drop_index(op.f('ix_audit_events_actor_user_id'), table_name='audit_events')
    op.drop_index(op.f('ix_audit_events_action'), table_name='audit_events')
    op.drop_table('audit_events')
    op.drop_index(op.f('ix_users_email'), table_name='users')
    op.drop_table('users')
    op.drop_table('sites')
    op.drop_table('roles')
    op.drop_table('permissions')
    op.drop_index(op.f('ix_oidc_login_states_expires_at'), table_name='oidc_login_states')
    op.drop_table('oidc_login_states')
    op.drop_index(op.f('ix_detection_rules_category'), table_name='detection_rules')
    op.drop_table('detection_rules')
    op.execute("DROP FUNCTION soc_audit_events_immutable()")
    op.execute("DROP FUNCTION soc_set_updated_at()")
    op.execute("DROP SEQUENCE incident_reference_seq")
