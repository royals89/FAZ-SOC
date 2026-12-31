-- Database roles for the SOC application database (run by a database administrator).
--
--   soc_migrator  owns the schema objects and runs migrations (alembic). Not used by the running application.
--   soc_api       used by the backend at run time: data access only, no schema changes.
--   soc_worker    used by the stream workers (indexer, detection): reads reference data, writes only
--                 detections, incidents, notifications, checkpoints and audit entries.
--   soc_ai        used by the AI queue worker: reads incidents, writes only AI investigation records
--                 and audit entries.
--   soc_ai_reader used by the investigation agent (Bedrock AgentCore Runtime): SELECT on the tables
--                 its evidence tools read, nothing else. It cannot write anywhere.
--
-- The audit trail is append-only at two levels: a trigger rejects UPDATE/DELETE/TRUNCATE for
-- everyone, and soc_api has no UPDATE/DELETE/TRUNCATE privilege on audit_events and, not being
-- the owner, cannot disable the trigger.
--
-- The script is idempotent. Run it BEFORE the first migration (creates the roles) and AGAIN
-- after every migration (applies grants to new tables):
--     psql -v ON_ERROR_STOP=1 -v db=soc -f roles.sql
-- No passwords are set here. On RDS with IAM database authentication also run:
--     GRANT rds_iam TO soc_api, soc_worker, soc_migrator, soc_ai, soc_ai_reader;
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
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_ai') THEN
        CREATE ROLE soc_ai LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_ai_reader') THEN
        CREATE ROLE soc_ai_reader LOGIN;
    END IF;
END $$;

GRANT CONNECT ON DATABASE :"db" TO soc_api, soc_worker, soc_migrator, soc_ai, soc_ai_reader;
GRANT USAGE ON SCHEMA public TO soc_api, soc_worker, soc_ai, soc_ai_reader;
GRANT USAGE, CREATE ON SCHEMA public TO soc_migrator;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO soc_api;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO soc_api, soc_worker;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO soc_worker;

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
        GRANT UPDATE (first_seen_at, last_seen_at) ON firewalls TO soc_worker;
        GRANT INSERT ON audit_events TO soc_worker;
        REVOKE ALL ON user_sessions, oidc_login_states FROM soc_worker;
    END IF;

    -- AI. Grants are listed table by table; neither role gets a blanket grant.
    IF to_regclass('public.ai_investigations') IS NOT NULL THEN
        -- The detection worker queues an investigation in the transaction that creates the incident.
        GRANT INSERT ON ai_investigations TO soc_worker;
        GRANT SELECT ON incidents, ai_investigations, ai_tool_calls, ai_evidence_references TO soc_ai;
        GRANT UPDATE ON ai_investigations TO soc_ai;
        GRANT INSERT, DELETE ON ai_tool_calls, ai_evidence_references TO soc_ai;
        -- INSERT ... RETURNING needs SELECT on the returned columns; the audit content stays unreadable.
        GRANT INSERT ON audit_events TO soc_ai;
        GRANT SELECT (id, occurred_at) ON audit_events TO soc_ai;
        GRANT SELECT ON incidents, incident_events, detection_results, detection_rules, detection_rule_versions,
            firewalls, firewall_metadata, sites, fortianalyzer_instances TO soc_ai_reader;
    END IF;
END $$;
