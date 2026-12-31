"""Worker test fixtures. Real PostgreSQL (SOC_TEST_DATABASE_URL), emulated Kinesis/SNS (moto),
SYNTHETIC log lines only."""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in ("workers", "backend", "collector", "backend/tests"):
    sys.path.insert(0, str(ROOT / p))
RULES_DIR = ROOT / "detection-rules"
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

URL = os.environ.get("SOC_TEST_DATABASE_URL")
KEEP = {"roles", "permissions", "role_permissions", "alembic_version"}


@pytest.fixture(scope="session")
def db_engine():
    if not URL:
        pytest.fail("SOC_TEST_DATABASE_URL is not set (scripts/dev/start-test-postgres.sh). Tests are not skipped.")
    if "test" not in URL.rsplit("/", 1)[-1]:
        pytest.fail("Refusing to run: the test database name must contain 'test'.")
    from alembic import command
    from alembic.config import Config
    eng = create_engine(URL)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(ROOT / "database" / "alembic.ini"))
    with eng.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture
def factory(db_engine):
    yield sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    with db_engine.begin() as c:
        tables = [r[0] for r in c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'")) if r[0] not in KEEP]
        c.execute(text("ALTER TABLE audit_events DISABLE TRIGGER USER"))
        c.execute(text("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE"))
        c.execute(text("ALTER TABLE audit_events ENABLE TRIGGER USER"))
        c.execute(text("ALTER SEQUENCE incident_reference_seq RESTART"))


@pytest.fixture
def sql(db_engine):
    def run(statement, **params):
        with db_engine.begin() as c:
            res = c.execute(text(statement), params)
            return res.fetchall() if res.returns_rows else None
    return run
