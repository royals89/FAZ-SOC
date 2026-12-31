"""Test fixtures. Tests run against a REAL PostgreSQL (SOC_TEST_DATABASE_URL) and a FAKE
identity provider (tests/fake_idp.py). All users and data are synthetic.

The schema in the test database is dropped and rebuilt. Never point this at a shared database.
"""
import os
import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fake_idp import CLIENT_ID, ISSUER, FakeIdp  # noqa: E402
from soc_backend.config import DatabaseSettings, OidcSettings, Settings  # noqa: E402
from soc_backend.main import create_app  # noqa: E402
from soc_backend.middleware import RateLimiter  # noqa: E402
from soc_backend.security.oidc import OidcClient  # noqa: E402

BASE = "https://soc.test"
URL = os.environ.get("SOC_TEST_DATABASE_URL")
KEEP = {"roles", "permissions", "role_permissions", "alembic_version"}


def alembic_cfg() -> Config:
    return Config(str(ROOT.parent / "database" / "alembic.ini"))


def migrate(engine, target="head", down=False):
    cfg = alembic_cfg()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        (command.downgrade if down else command.upgrade)(cfg, target)


@pytest.fixture(scope="session")
def engine():
    if not URL:
        pytest.fail("SOC_TEST_DATABASE_URL is not set. Start a throwaway PostgreSQL with "
                    "scripts/dev/start-test-postgres.sh (tests are not skipped silently).")
    if "test" not in URL.rsplit("/", 1)[-1]:
        pytest.fail("Refusing to run: the test database name must contain 'test' (the schema is dropped).")
    eng = create_engine(URL)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    migrate(eng)
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def clean(engine):
    yield
    with engine.begin() as c:
        tables = [r[0] for r in c.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")) if r[0] not in KEEP]
        # Test cleanup only: the schema owner switches the append-only trigger off to empty the audit table.
        c.execute(text("ALTER TABLE audit_events DISABLE TRIGGER USER"))
        c.execute(text("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE"))
        c.execute(text("ALTER TABLE audit_events ENABLE TRIGGER USER"))
        c.execute(text("ALTER SEQUENCE incident_reference_seq RESTART"))


@pytest.fixture
def idp():
    return FakeIdp()


def make_settings(**kw) -> Settings:
    oidc = kw.pop("oidc", "default")
    if oidc == "default":
        oidc = OidcSettings(issuer=ISSUER, client_id=CLIENT_ID, redirect_uri=f"{BASE}/api/v1/auth/callback",
                            group_role_map={"grp-analysts": "soc_analyst", "grp-leads": "soc_lead",
                                            "grp-auditors": "auditor"},
                            bootstrap_admin_subjects=frozenset({"admin-sub"}))
    defaults = dict(database=DatabaseSettings(url=URL), oidc=oidc, public_base_url=BASE, stream_poll_seconds=0.05,
                    docs_enabled=True, stream_recheck_seconds=0.5, rate_limit_per_minute=100_000, auth_rate_limit_per_minute=100_000, trusted_proxy_hops=0)
    defaults.update(kw)
    return Settings(**defaults)


class Env:
    """One application instance plus helpers to log synthetic users in."""

    def __init__(self, engine, idp, report_store=None, platform_metrics=None, **settings_kw):
        self.engine, self.idp = engine, idp
        self.settings = make_settings(**settings_kw)
        client = OidcClient(self.settings.oidc, transport=idp.transport) if self.settings.oidc else None
        self.limiter = RateLimiter()
        self.app = create_app(self.settings, engine=engine, oidc_client=client, limiter=self.limiter,
                              report_store=report_store, platform_metrics=platform_metrics)

    def client(self) -> TestClient:
        return TestClient(self.app, base_url=BASE, follow_redirects=False, raise_server_exceptions=False)

    def start_login(self, c, return_to=None):
        r = c.get("/api/v1/auth/login", params={"return_to": return_to} if return_to else None)
        assert r.status_code == 302, r.text
        return r.headers["location"]

    def login(self, sub, *, groups=(), email=None, name=None, return_to=None, **token_kw) -> "User":
        c = self.client()
        auth_url = self.start_login(c, return_to)
        code, state = self.idp.authorize(auth_url, sub=sub, email=email or f"{sub}@example.test", name=name or sub,
                                         groups=list(groups), **token_kw)
        r = c.get("/api/v1/auth/callback", params={"code": code, "state": state})
        return User(c, r)

    def sql(self, statement, **params):
        with self.engine.begin() as c:
            res = c.execute(text(statement), params)
            return res.fetchall() if res.returns_rows else None


class User:
    def __init__(self, client: TestClient, callback_response):
        self.c, self.callback = client, callback_response
        self.ok = callback_response.status_code == 302
        self._me = None

    @property
    def me(self) -> dict:
        if self._me is None:
            r = self.c.get("/api/v1/auth/me")
            assert r.status_code == 200, r.text
            self._me = r.json()
        return self._me

    @property
    def id(self) -> str:
        return self.me["id"]

    def get(self, path, **kw):
        return self.c.get("/api/v1" + path, **kw)

    def _unsafe(self, method, path, json=None, headers=None, csrf=True, **kw):
        h = {"Origin": BASE, **(headers or {})}
        if csrf:
            h["X-CSRF-Token"] = self.me["csrf_token"]
        return self.c.request(method, "/api/v1" + path, json=json, headers=h, **kw)

    def post(self, path, json=None, **kw):
        return self._unsafe("POST", path, json, **kw)

    def patch(self, path, json=None, **kw):
        return self._unsafe("PATCH", path, json, **kw)

    def put(self, path, json=None, **kw):
        return self._unsafe("PUT", path, json, **kw)

    def delete(self, path, **kw):
        return self._unsafe("DELETE", path, **kw)


@pytest.fixture
def env(engine, idp):
    return Env(engine, idp)


@pytest.fixture
def users(env):
    """One synthetic user per role, plus a second analyst, a second lead and a user with no role."""
    class U:
        admin = env.login("admin-sub")
        lead = env.login("lead-1", groups=["grp-leads"])
        lead2 = env.login("lead-2", groups=["grp-leads"])
        analyst = env.login("analyst-1", groups=["grp-analysts"])
        analyst2 = env.login("analyst-2", groups=["grp-analysts"])
        auditor = env.login("auditor-1", groups=["grp-auditors"])
        nobody = env.login("no-role-1")
    assert all(u.ok for u in (U.admin, U.lead, U.lead2, U.analyst, U.analyst2, U.auditor, U.nobody))
    return U
