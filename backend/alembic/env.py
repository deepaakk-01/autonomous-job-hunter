from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.engine import Connection

from app.core.config import settings
from app.db.base import Base
import app.models  # noqa: F401 -- register mapped tables in Base.metadata

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _migration_url() -> str:
    configured_url = settings.migration_database_url
    if configured_url is None or not configured_url.get_secret_value().strip():
        raise RuntimeError(
            "MIGRATION_DATABASE_URL must be configured to run Alembic; "
            "the runtime DATABASE_URL is never used as a fallback"
        )
    return configured_url.get_secret_value()


def run_migrations_offline() -> None:
    context.configure(
        url=_migration_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _run_migrations_with_connection(connection)
    else:
        migration_engine = create_engine(_migration_url(), pool_pre_ping=True)
        try:
            with migration_engine.connect() as engine_connection:
                _run_migrations_with_connection(engine_connection)
        finally:
            migration_engine.dispose()


def _run_migrations_with_connection(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
