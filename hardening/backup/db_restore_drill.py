"""Backup and restore drill for the application database, on a LOCAL throwaway PostgreSQL.

    SOC_TEST_DATABASE_URL=postgresql+psycopg://user@127.0.0.1:PORT/anydb python hardening/backup/db_restore_drill.py [--json out.json]

Steps, all on the local server named in SOC_TEST_DATABASE_URL (never a shared or production one):
  1. create database soc_drill_src: migrations to head, database/roles.sql, DEMO DATA seed
  2. pg_dump (custom format) to a file
  3. create database soc_drill_dst and pg_restore into it
  4. compare source and restored copy: every table's row count and content checksum, sequences,
     schema revision, triggers, constraints, indexes and role grants
  5. prove the restored copy behaves: `alembic check` reports no drift, the audit trail is still
     append-only, a least-privilege role still cannot read what it must not, the API role can write
  6. drop both databases

This exercises the LOGICAL path (pg_dump / pg_restore), which is what an operator uses for a
pre-migration copy or a move between instances. The production recovery path is an RDS snapshot
or point-in-time restore; that cannot be exercised without an AWS account and is NOT TESTED here.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in ("backend", "scripts/dev"):
    sys.path.insert(0, str(ROOT / p))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.util.exc import CommandError  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError  # noqa: E402

SRC, DST = "soc_drill_src", "soc_drill_dst"
AUDIT_STATE = "42501"      # the append-only trigger raises insufficient_privilege, even for the database owner


def run(cmd, env):
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise SystemExit(f"{cmd[0]} failed: {r.stderr.strip()[-1500:]}")
    return r


def snapshot(engine) -> dict:
    """Everything that must be identical after a restore."""
    out = {}
    with engine.connect() as c:
        tables = [r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"))]
        out["tables"] = {}
        for t in tables:
            n, digest = c.execute(text(f'SELECT count(*), coalesce(md5(string_agg(md5(x::text), \'\' ORDER BY md5(x::text))), \'\') FROM "{t}" x')).one()
            out["tables"][t] = [n, digest]
        out["sequences"] = {r[0]: r[1] for r in c.execute(text("SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'public' ORDER BY 1"))}
        out["revision"] = c.execute(text("SELECT version_num FROM alembic_version")).scalar()
        out["triggers"] = sorted(f"{r[0]}.{r[1]}" for r in c.execute(text(
            "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid WHERE NOT t.tgisinternal")))
        # Identity, type and columns. The expression TEXT of a CHECK constraint or a partial index is not
        # compared: PostgreSQL rewrites `x IN (...)` into an equivalent form when a dump is loaded, so the
        # text differs although the rule is the same. Step 5 proves a CHECK still refuses a bad value.
        out["constraints"] = sorted(f"{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}" for r in c.execute(text(
            "SELECT conrelid::regclass::text, conname, contype, conkey::text, coalesce(confrelid::regclass::text, '') "
            "FROM pg_constraint WHERE connamespace = 'public'::regnamespace")))
        out["indexes"] = sorted(f"{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}" for r in c.execute(text(
            "SELECT i.indrelid::regclass::text, c.relname, i.indisunique, i.indkey::text, i.indpred IS NOT NULL "
            "FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'")))
        out["grants"] = sorted(f"{r[0]}:{r[1]}:{r[2]}" for r in c.execute(text(
            "SELECT grantee, table_name, privilege_type FROM information_schema.role_table_grants "
            "WHERE table_schema = 'public' AND grantee LIKE 'soc\\_%' ESCAPE '\\'")))
        out["column_grants"] = sorted(f"{r[0]}:{r[1]}.{r[2]}:{r[3]}" for r in c.execute(text(
            "SELECT grantee, table_name, column_name, privilege_type FROM information_schema.column_privileges "
            "WHERE table_schema = 'public' AND grantee LIKE 'soc\\_%' ESCAPE '\\'")))
    return out


def sqlstate(engine, role, sql) -> str | None:
    """Run one statement (rolled back) and return the PostgreSQL error class it was refused with, or None if it ran."""
    with engine.connect() as c:
        tx = c.begin()
        try:
            if role:
                c.execute(text(f"SET LOCAL ROLE {role}"))
            c.execute(text(sql))
            return None
        except DBAPIError as e:
            return getattr(e.orig, "sqlstate", None) or "unknown"
        finally:
            tx.rollback()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    a = ap.parse_args()
    base = make_url(os.environ["SOC_TEST_DATABASE_URL"])
    assert base.host in ("127.0.0.1", "localhost"), "local throwaway PostgreSQL only"
    env = dict(os.environ, PGHOST=base.host, PGPORT=str(base.port or 5432), PGUSER=base.username or "")
    if base.password:
        env["PGPASSWORD"] = base.password
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    result = {"data": "DEMO DATA", "scope": "local PostgreSQL, logical backup (pg_dump custom format)"}

    def recreate(name):
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            c.execute(text(f"CREATE DATABASE {name}"))

    try:
        # 1. source
        recreate(SRC)
        src = create_engine(base.set(database=SRC))
        cfg = Config(str(ROOT / "database" / "alembic.ini"))
        with src.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
        run(["psql", "-v", "ON_ERROR_STOP=1", "-v", f"db={SRC}", "-q", "-d", SRC, "-f", str(ROOT / "database" / "roles.sql")], env)
        import ui_stack  # noqa: E402  DEMO DATA seed used by the interface tests
        ui_stack.seed_database(src)
        with src.begin() as c:           # activity after the seed, so sequences and audit rows are not at their defaults
            c.execute(text("INSERT INTO audit_events (action, outcome, actor_label) VALUES ('drill.marker', 'success', 'restore-drill')"))
        before = snapshot(src)
        result["source"] = {"tables": len(before["tables"]), "rows": sum(v[0] for v in before["tables"].values()),
                            "schema_revision": before["revision"]}

        with tempfile.TemporaryDirectory() as d:
            # 2. backup
            dump = Path(d) / "soc.dump"
            t = time.perf_counter()
            run(["pg_dump", "-Fc", "-d", SRC, "-f", str(dump)], env)
            result["backup"] = {"seconds": round(time.perf_counter() - t, 2), "bytes": dump.stat().st_size}
            # 3. restore
            recreate(DST)
            t = time.perf_counter()
            run(["pg_restore", "--exit-on-error", "-d", DST, str(dump)], env)
            result["restore"] = {"seconds": round(time.perf_counter() - t, 2)}

        # 4. compare
        dst = create_engine(base.set(database=DST))
        after = snapshot(dst)
        diff = {k: {"only_in_source": sorted(set(before[k]) - set(after[k]))[:10], "only_in_restored": sorted(set(after[k]) - set(before[k]))[:10]}
                if k != "tables" and not isinstance(before[k], str) else "DIFFERENT" for k in before if before[k] != after[k]}
        mism = [t for t in before["tables"] if before["tables"][t] != after["tables"].get(t)]
        result["comparison"] = {"identical": not diff, "sections_checked": sorted(before), "differences": diff, "tables_different": mism,
                                "grants_compared": len(before["grants"]) + len(before["column_grants"]),
                                "triggers_compared": len(before["triggers"]), "constraints_compared": len(before["constraints"]),
                                "indexes_compared": len(before["indexes"])}

        # 5. behaviour of the restored copy
        checks = {}
        try:
            with dst.begin() as conn:
                cfg.attributes["connection"] = conn
                command.check(cfg)
            checks["schema_matches_models (alembic check)"] = True
        except CommandError as e:
            checks["schema_matches_models (alembic check)"] = False
            result["alembic_check_error"] = str(e)[:500]
        # (name, role, statement, expected SQLSTATE; None = must succeed). A check passes only with exactly that outcome.
        probes = [
            ("audit_trail_update_refused_by_trigger", None, "UPDATE audit_events SET action = 'x'", AUDIT_STATE),
            ("audit_trail_delete_refused_by_trigger", None, "DELETE FROM audit_events", AUDIT_STATE),
            ("check_constraint_refuses_invalid_severity", None,
             "INSERT INTO incidents (title, severity, source) VALUES ('x', 'not-a-severity', 'manual')", "23514"),
            ("unique_constraint_refuses_duplicate_site", None, "INSERT INTO sites (code, name) SELECT code, name FROM sites LIMIT 1", "23505"),
            ("foreign_key_refuses_note_without_incident", None,
             "INSERT INTO incident_notes (incident_id, author_id, body) SELECT gen_random_uuid(), id, 'x' FROM users LIMIT 1", "23503"),
            ("indexer_role_cannot_read_users", "soc_indexer", "SELECT 1 FROM users LIMIT 1", "42501"),
            ("report_role_cannot_write_incidents", "soc_report", "UPDATE incidents SET title = 'x'", "42501"),
            ("api_role_can_write_incident", "soc_api", "INSERT INTO incidents (title, severity, source) VALUES ('restore drill', 'low', 'manual')", None),
        ]
        outcomes = {}
        for name, role, sql, expected in probes:
            for label, eng in (("source", src), ("restored", dst)):
                got = sqlstate(eng, role, sql)
                outcomes.setdefault(name, {})[label] = got
            checks[name] = outcomes[name]["restored"] == expected and outcomes[name]["source"] == expected
        result["probe_sqlstates"] = outcomes
        with dst.begin() as c:           # references keep counting from where the source stopped
            ref = c.execute(text("INSERT INTO incidents (title, severity, source) VALUES ('restore drill', 'low', 'manual') RETURNING reference")).scalar()
            checks["new_incident_reference_is_unique_after_restore"] = c.execute(
                text("SELECT count(*) FROM incidents WHERE reference = :r"), {"r": ref}).scalar() == 1
        result["restored_copy_checks"] = checks
        result["passed"] = (not diff) and all(checks.values())
        src.dispose()
        dst.dispose()
    finally:
        with admin.connect() as c:
            for name in (SRC, DST):
                c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
    print(json.dumps(result, indent=2))
    if a.json:
        Path(a.json).write_text(json.dumps(result, indent=2))
    return 0 if result.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
