-- Database roles for the SOC application database (run by a database administrator).
--
--   soc_migrator  owns the schema objects and runs migrations (alembic). Not used by the running application.
--   soc_api       used by the backend at run time: data access only, no schema changes.
--
-- The audit trail is append-only at two levels: a trigger rejects UPDATE/DELETE/TRUNCATE for
-- everyone, and soc_api has no UPDATE/DELETE/TRUNCATE privilege on audit_events and, not being
-- the owner, cannot disable the trigger.
--
-- The script is idempotent. Run it BEFORE the first migration (creates the roles) and AGAIN
-- after every migration (applies grants to new tables):
--     psql -v ON_ERROR_STOP=1 -v db=soc -f roles.sql
-- No passwords are set here. On RDS with IAM database authentication also run:
--     GRANT rds_iam TO soc_api, soc_migrator;
-- STATUS: tested on PostgreSQL 16 locally; NOT TESTED on Amazon RDS.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_migrator') THEN
        CREATE ROLE soc_migrator LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'soc_api') THEN
        CREATE ROLE soc_api LOGIN;
    END IF;
END $$;

GRANT CONNECT ON DATABASE :"db" TO soc_api, soc_migrator;
GRANT USAGE ON SCHEMA public TO soc_api;
GRANT USAGE, CREATE ON SCHEMA public TO soc_migrator;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO soc_api;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO soc_api;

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
END $$;
