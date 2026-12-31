import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from conftest import URL, alembic_cfg, migrate
from soc_backend import rbac
from soc_backend.models import Base

REQUIRED_ENTITIES = [
    "users", "roles", "permissions", "user_role_assignments", "sites", "fortianalyzer_instances", "firewalls",
    "firewall_metadata", "incidents", "incident_events", "incident_assignments", "incident_notes",
    "incident_decisions", "detection_rules", "detection_rule_versions", "detection_results", "ai_investigations",
    "ai_evidence_references", "ai_tool_calls", "reports", "report_schedules", "notification_records",
    "audit_events", "system_configurations", "event_daily_stats", "worker_heartbeats",
]


def test_all_required_entities_exist(engine):
    with engine.connect() as c:
        have = {r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'"))}
    assert not set(REQUIRED_ENTITIES) - have


def test_models_and_migrated_schema_do_not_drift(engine):
    import importlib.util
    spec = importlib.util.spec_from_file_location("mig_env_cmp", "../database/migrations/env.py")
    with engine.connect() as c:
        ctx = MigrationContext.configure(c, opts={"compare_type": True})
        diff = compare_metadata(ctx, Base.metadata)
    assert diff == [], diff


def test_every_foreign_key_column_is_indexed_or_leading_in_an_index(engine):
    """Unindexed foreign keys make deletes and joins slow; only audit-style 'who did it' columns are exempt."""
    exempt = {"assigned_by", "created_by", "requested_by", "updated_by", "proposed_by", "reviewed_by", "author_id"}
    with engine.connect() as c:
        rows = c.execute(text("""
            SELECT c.conrelid::regclass::text, a.attname,
                   EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid = c.conrelid AND i.indkey[0] = a.attnum)
            FROM pg_constraint c JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
            WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace""")).all()
    missing = [(t, col) for t, col, indexed in rows if not indexed and col not in exempt]
    assert len(rows) > 30 and missing == []


def test_role_and_permission_seed_matches_code(engine):
    with engine.connect() as c:
        roles = dict(c.execute(text("SELECT name, description FROM roles")).all())
        perms = dict(c.execute(text("SELECT code, description FROM permissions")).all())
        pairs = c.execute(text("""SELECT r.name, p.code FROM role_permissions rp
                                  JOIN roles r ON r.id = rp.role_id JOIN permissions p ON p.id = rp.permission_id""")).all()
    assert roles == rbac.ROLES and perms == rbac.PERMISSIONS
    got = {}
    for r, p in pairs:
        got.setdefault(r, set()).add(p)
    assert got == {k: set(v) for k, v in rbac.ROLE_PERMISSIONS.items()}


def test_auditor_and_analyst_have_no_management_permissions():
    for perm in rbac.ROLE_PERMISSIONS[rbac.ROLE_AUDITOR]:
        assert perm.endswith(".read")
    assert not {"incident.assign", "decision.approve", "incident.update_any", "admin.users", "admin.config",
                "inventory.manage", "detection.manage", "audit.read"} & rbac.ROLE_PERMISSIONS[rbac.ROLE_ANALYST]


def test_audit_trail_is_append_only_in_the_database(engine):
    with engine.begin() as c:
        c.execute(text("INSERT INTO audit_events (actor_label, action, outcome) VALUES ('system', 'test.insert', 'success')"))
    for stmt in ("UPDATE audit_events SET action = 'tampered'", "DELETE FROM audit_events", "TRUNCATE audit_events"):
        with pytest.raises(DBAPIError, match="append-only"):
            with engine.begin() as c:
                c.execute(text(stmt))
    with engine.connect() as c:
        assert c.execute(text("SELECT action FROM audit_events")).scalars().all() == ["test.insert"]


def test_updated_at_is_maintained_by_the_database(engine):
    with engine.begin() as c:
        c.execute(text("INSERT INTO sites (code, name, created_at, updated_at) "
                       "VALUES ('S1', 'one', now() - interval '1 day', now() - interval '1 day')"))
        c.execute(text("UPDATE sites SET name = 'two' WHERE code = 'S1'"))
        fresh = c.execute(text("SELECT updated_at > now() - interval '1 minute', created_at < now() - interval '23 hours' "
                               "FROM sites WHERE code = 'S1'")).one()
    assert tuple(fresh) == (True, True)


def test_constraints_reject_invalid_rows(engine):
    bad = [
        "INSERT INTO incidents (title, severity, source) VALUES ('x', 'catastrophic', 'manual')",
        "INSERT INTO incidents (title, severity, source, status) VALUES ('x', 'low', 'manual', 'deleted')",
        "INSERT INTO sites (code, name) VALUES ('DUP', 'a'), ('DUP', 'b')",
        "INSERT INTO audit_events (actor_label, action, outcome) VALUES ('x', 'y', 'maybe')",
        "INSERT INTO incident_notes (incident_id, author_id, body) VALUES (gen_random_uuid(), gen_random_uuid(), 'orphan')",
    ]
    for stmt in bad:
        with pytest.raises(DBAPIError):
            with engine.begin() as c:
                c.execute(text(stmt))


def test_incident_references_are_sequential(engine):
    with engine.begin() as c:
        refs = c.execute(text("INSERT INTO incidents (title, severity, source) VALUES ('a', 'low', 'manual'), "
                              "('b', 'low', 'manual') RETURNING reference")).scalars().all()
    assert refs == ["INC-000001", "INC-000002"]


def test_only_one_active_assignment_per_incident(engine):
    with engine.begin() as c:
        u = c.execute(text("INSERT INTO users (oidc_issuer, oidc_subject) VALUES ('i', 's') RETURNING id")).scalar()
        i = c.execute(text("INSERT INTO incidents (title, severity, source) VALUES ('a', 'low', 'manual') RETURNING id")).scalar()
        c.execute(text("INSERT INTO incident_assignments (incident_id, assignee_id, assigned_by) VALUES (:i, :u, :u)"),
                  {"i": i, "u": u})
    with pytest.raises(DBAPIError):
        with engine.begin() as c:
            c.execute(text("INSERT INTO incident_assignments (incident_id, assignee_id, assigned_by) VALUES (:i, :u, :u)"),
                      {"i": i, "u": u})


def test_migration_downgrade_and_upgrade_round_trip():
    """Runs in its own database so the shared test schema is untouched."""
    admin = create_engine(URL, isolation_level="AUTOCOMMIT")
    name = "soc_test_migration_roundtrip"
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {name}"))
        c.execute(text(f"CREATE DATABASE {name}"))
    eng = create_engine(URL.rsplit("/", 1)[0] + "/" + name)
    try:
        count = "SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'"
        leftovers = ("SELECT (SELECT count(*) FROM pg_proc WHERE proname LIKE 'soc\\_%') + "
                     "(SELECT count(*) FROM pg_sequences WHERE schemaname='public')")
        migrate(eng)
        with eng.connect() as c:
            assert c.execute(text(count)).scalar() == 32
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0005"
        migrate(eng, "base", down=True)
        with eng.connect() as c:
            assert c.execute(text(count)).scalar() == 0 and c.execute(text(leftovers)).scalar() == 0
        migrate(eng)
        with eng.connect() as c:
            assert c.execute(text(count)).scalar() == 32
            assert c.execute(text("SELECT count(*) FROM roles")).scalar() == 4
    finally:
        eng.dispose()
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE {name}"))
        admin.dispose()


def test_runtime_role_cannot_tamper_with_audit_or_roles(engine):
    """database/roles.sql: the application role has data access only."""
    from pathlib import Path
    from sqlalchemy.engine import make_url
    import shutil
    import subprocess
    if not shutil.which("psql"):
        pytest.fail("psql is required to apply database/roles.sql in this test")
    u = make_url(URL)
    script = Path(__file__).resolve().parents[2] / "database" / "roles.sql"
    r = subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-v", f"db={u.database}", "-h", u.host,
                        "-p", str(u.port), "-U", u.username, "-d", u.database, "-f", str(script)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    api = create_engine(make_url(URL).set(username="soc_api"))
    try:
        with api.begin() as c:
            c.execute(text("INSERT INTO audit_events (actor_label, action, outcome) VALUES ('api', 'ok.insert', 'success')"))
            c.execute(text("INSERT INTO sites (code, name) VALUES ('R1', 'allowed')"))
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0005"
        forbidden = [
            "UPDATE audit_events SET action = 'x'", "DELETE FROM audit_events", "TRUNCATE audit_events",
            "ALTER TABLE audit_events DISABLE TRIGGER USER", "DROP TRIGGER trg_audit_events_immutable ON audit_events",
            "INSERT INTO roles (name, description) VALUES ('root', 'x')",
            "INSERT INTO role_permissions SELECT r.id, p.id FROM roles r, permissions p WHERE r.name = 'auditor' AND p.code = 'admin.users'",
            "CREATE TABLE evil (x int)", "DROP TABLE incidents", "UPDATE alembic_version SET version_num = 'x'",
        ]
        for stmt in forbidden:
            with pytest.raises(DBAPIError, match="permission denied|must be owner"):
                with api.begin() as c:
                    c.execute(text(stmt))
    finally:
        api.dispose()


def test_roles_script_runs_before_the_first_migration_and_migrator_can_then_migrate():
    """Deployment order: roles.sql on an empty database, migrate as soc_migrator, roles.sql again."""
    import subprocess
    from pathlib import Path
    from sqlalchemy.engine import make_url
    u = make_url(URL)
    name = "soc_test_roles_order"
    script = str(Path(__file__).resolve().parents[2] / "database" / "roles.sql")
    admin = create_engine(URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {name}"))
        c.execute(text(f"CREATE DATABASE {name}"))

    def roles():
        r = subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-v", f"db={name}", "-h", u.host, "-p",
                            str(u.port), "-U", u.username, "-d", name, "-f", script], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    migrator = create_engine(u.set(username="soc_migrator", database=name))
    api = create_engine(u.set(username="soc_api", database=name))
    try:
        roles()
        migrate(migrator)
        roles()
        with api.begin() as c:
            assert c.execute(text("SELECT count(*) FROM roles")).scalar() == 4
            c.execute(text("INSERT INTO audit_events (actor_label, action, outcome) VALUES ('api', 'x.y', 'success')"))
        with pytest.raises(DBAPIError, match="permission denied"):
            with api.begin() as c:
                c.execute(text("DELETE FROM audit_events"))
        with migrator.connect() as c:
            owner = c.execute(text("SELECT tableowner FROM pg_tables WHERE tablename = 'incidents'")).scalar()
        assert owner == "soc_migrator"
    finally:
        migrator.dispose()
        api.dispose()
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE {name}"))
        admin.dispose()
