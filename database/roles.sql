-- Database roles for the SOC application database (run by a database administrator).
--
--   soc_migrator  owns the schema objects and runs migrations (alembic). Not used by the running application.
--   soc_api       used by the backend at run time: data access only, no schema changes.
--   soc_indexer   used by the OpenSearch indexer: its own stream checkpoints and dead letters, nothing else
--   soc_worker    used by the detection worker: reads only the tables detection needs, writes only
--                 detections, incidents, notifications, checkpoints and audit entries.
--   soc_ai        used by the AI queue worker: reads incidents, writes only AI investigation records
--                 and audit entries.
--   soc_ai_reader used by the investigation agent (Bedrock AgentCore Runtime): SELECT on the tables
--                 its evidence tools read, nothing else. It cannot write anywhere.
--   soc_report    used by the report worker: reads the tables reports are built from (no sessions, no
--                 audit content, of users only id, name and email), writes report records, daily event
--                 statistics, its heartbeat and audit entries.
--   soc_health    used by the health worker: reads only the status and time columns it counts, writes
--                 only its heartbeat.
--
-- The audit trail is append-only at two levels: a trigger rejects UPDATE/DELETE/TRUNCATE for
-- everyone, and soc_api has no UPDATE/DELETE/TRUNCATE privilege on audit_events and, not being
-- the owner, cannot disable the trigger.
--
-- The script is idempotent. Run it BEFORE the first migration (creates the roles) and AGAIN
-- after every migration (applies grants to new tables):
--     psql -v ON_ERROR_STOP=1 -v db=soc -f roles.sql
-- No passwords are set here. On RDS with IAM database authentication also run:
--     GRANT rds_iam TO soc_api, soc_worker, soc_indexer, soc_migrator, soc_ai, soc_ai_reader, soc_report, soc_health;
-- STATUS: tested on PostgreSQL 16 locally; NOT TESTED on Amazon RDS.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_migrator') THEN
        CREATE ROLE soc_migrator LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_api') THEN
        CREATE ROLE soc_api LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_worker') THEN
        CREATE ROLE soc_worker LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_indexer') THEN
        CREATE ROLE soc_indexer LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_ai') THEN
        CREATE ROLE soc_ai LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_ai_reader') THEN
        CREATE ROLE soc_ai_reader LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_report') THEN
        CREATE ROLE soc_report LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_health') THEN
        CREATE ROLE soc_health LOGIN;
    END IF;
END $$;

GRANT CONNECT ON DATABASE :"db" TO soc_api, soc_worker, soc_indexer, soc_migrator, soc_ai, soc_ai_reader, soc_report, soc_health;
GRANT USAGE ON SCHEMA public TO soc_api, soc_worker, soc_indexer, soc_ai, soc_ai_reader, soc_report, soc_health;
GRANT USAGE, CREATE ON SCHEMA public TO soc_migrator;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO soc_api;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO soc_api, soc_worker;
-- soc_worker reads only what detection needs (listed below). Earlier versions of this script gave it SELECT on
-- every table; the REVOKE removes that when the script is run again on an existing database.
REVOKE SELECT ON ALL TABLES IN SCHEMA public FROM soc_worker;

DO $$
BEGIN
    -- Append-only audit trail for the application role.
    IF to_regclass('public.audit_events') IS NOT NULL THEN
        REVOKE UPDATE, DELETE, TRUNCATE ON audit_events FROM soc_api;
    END IF;
    -- Roles and permissions are changed only by migrations.
    IF to_regclass('public.roles') IS NOT NULL THEN
        REVOKE INSERT, UPDATE, DELETE ON roles, permissions, role_permissions FROM soc_api;
    END IF;
    -- Migration bookkeeping is read-only for the application (the health check reads the revision).
    IF to_regclass('public.alembic_version') IS NOT NULL THEN
        REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM soc_api;
    END IF;

    -- Stream workers: write access to exactly the tables they maintain. No access to sessions.
    IF to_regclass('public.stream_checkpoints') IS NOT NULL THEN
        GRANT INSERT, UPDATE ON incidents, incident_events, detection_rules, detection_rule_versions,
            detection_results, notification_records, stream_checkpoints, pipeline_dead_letters TO soc_worker;
        GRANT SELECT ON incidents, incident_events, detection_rules, detection_rule_versions, detection_results,
            notification_records, stream_checkpoints, pipeline_dead_letters, firewalls TO soc_worker;
        GRANT UPDATE (first_seen_at, last_seen_at) ON firewalls TO soc_worker;
        GRANT INSERT ON audit_events TO soc_worker;
        -- INSERT ... RETURNING needs SELECT on the returned columns; the audit content stays unreadable.
        GRANT SELECT (id, occurred_at) ON audit_events TO soc_worker;
        REVOKE ALL ON user_sessions, oidc_login_states FROM soc_worker;
        -- The indexer copies events to OpenSearch. In PostgreSQL it only records how far it has read
        -- and what it could not index. It reads no incident, user, audit or configuration data.
        GRANT SELECT, INSERT, UPDATE ON stream_checkpoints TO soc_indexer;
        GRANT INSERT ON pipeline_dead_letters TO soc_indexer;
        -- INSERT ... RETURNING needs SELECT on the returned columns; the stored error text stays unreadable.
        GRANT SELECT (id, created_at) ON pipeline_dead_letters TO soc_indexer;
    END IF;

    -- AI. Grants are listed table by table; neither role gets a blanket grant.
    IF to_regclass('public.ai_investigations') IS NOT NULL THEN
        -- The detection worker queues an investigation in the transaction that creates the incident.
        GRANT SELECT, INSERT ON ai_investigations TO soc_worker;
        GRANT SELECT ON incidents, ai_investigations, ai_tool_calls, ai_evidence_references TO soc_ai;
        GRANT UPDATE ON ai_investigations TO soc_ai;
        GRANT INSERT, DELETE ON ai_tool_calls, ai_evidence_references TO soc_ai;
        -- INSERT ... RETURNING needs SELECT on the returned columns; the audit content stays unreadable.
        GRANT INSERT ON audit_events TO soc_ai;
        GRANT SELECT (id, occurred_at) ON audit_events TO soc_ai;
        GRANT SELECT ON incidents, incident_events, detection_results, detection_rules, detection_rule_versions,
            firewalls, firewall_metadata, sites, fortianalyzer_instances TO soc_ai_reader;
    END IF;

    -- Reports and health. Listed table by table (and column by column where a table holds more than is needed).
    IF to_regclass('public.worker_heartbeats') IS NOT NULL THEN
        GRANT SELECT ON reports, report_schedules, event_daily_stats, worker_heartbeats, incidents, incident_assignments,
            incident_decisions, sites, firewalls, detection_rules, detection_rule_versions, detection_results,
            ai_investigations, stream_checkpoints, pipeline_dead_letters, notification_records TO soc_report;
        GRANT SELECT (id, display_name, email) ON users TO soc_report;
        GRANT INSERT, UPDATE ON reports, event_daily_stats, worker_heartbeats TO soc_report;
        GRANT UPDATE (last_run_at) ON report_schedules TO soc_report;
        GRANT INSERT ON audit_events TO soc_report;
        GRANT SELECT (id, occurred_at) ON audit_events TO soc_report;

        GRANT SELECT (occurred_at, action, outcome) ON audit_events TO soc_health;
        GRANT SELECT (status, created_at, completed_at) ON ai_investigations TO soc_health;
        GRANT SELECT (status, completed_at) ON reports TO soc_health;
        GRANT SELECT (status, updated_at) ON notification_records TO soc_health;
        GRANT SELECT (arrival_at, shard_ended) ON stream_checkpoints TO soc_health;
        GRANT SELECT, INSERT, UPDATE ON worker_heartbeats TO soc_health;
    END IF;
END $$;
