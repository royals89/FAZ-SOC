"""Database engine and session handling (SQLAlchemy 2, psycopg 3, synchronous)."""

from __future__ import annotations

from sqlalchemy import URL, create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import DatabaseSettings, _read_secret_file


def _iam_token(s: DatabaseSettings) -> str:
    """Short-lived RDS IAM authentication token (signed locally, valid 15 minutes)."""
    from soc_backend.awsauth import session
    return session().client("rds", region_name=s.region).generate_db_auth_token(
        DBHostname=s.host, Port=s.port, DBUsername=s.user, Region=s.region)


def make_engine(s: DatabaseSettings) -> Engine:
    common = dict(pool_size=s.pool_size, max_overflow=s.max_overflow, pool_pre_ping=True, pool_recycle=600)
    if s.url:
        return create_engine(s.url, **common)

    query = {"sslmode": s.sslmode}
    if s.sslrootcert:
        query["sslrootcert"] = s.sslrootcert
    url = URL.create("postgresql+psycopg", username=s.user, host=s.host, port=s.port, database=s.name, query=query)
    engine = create_engine(url, **common)

    @event.listens_for(engine, "do_connect")
    def _provide_password(dialect, conn_rec, cargs, cparams):  # a fresh credential for every new connection
        cparams["password"] = _iam_token(s) if s.auth == "iam" else _read_secret_file(s.password_file)

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
