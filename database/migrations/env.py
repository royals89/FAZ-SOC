"""Alembic environment. Uses the backend's own database settings and models."""

from logging.config import fileConfig

from alembic import context

from soc_backend.config import DatabaseSettings
from soc_backend.db import make_engine
from soc_backend.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def compare_server_default(ctx, inspected_column, metadata_column, inspected_default, metadata_default, rendered):
    # Sequence-based defaults are volatile, so Alembic's value comparison always reports a
    # difference for them. Compare those by the sequence name instead.
    if rendered and "nextval(" in rendered:
        return not (inspected_default and "incident_reference_seq" in inspected_default)
    return None  # default comparison


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")       # tests pass an open connection
    if connection is not None:
        context.configure(connection=connection, target_metadata=target_metadata, compare_server_default=compare_server_default)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = make_engine(DatabaseSettings.from_env())
    with engine.connect() as conn:
        # One transaction for the whole upgrade: a failed migration leaves no partial schema.
        context.configure(connection=conn, target_metadata=target_metadata, compare_server_default=compare_server_default)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline (SQL script) mode is not supported; run against a database.")
run_migrations_online()
