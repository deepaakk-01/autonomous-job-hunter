"""Keep unit and integration imports away from repository .env credentials."""

import os
from collections.abc import Iterator
from secrets import token_urlsafe

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_APPLICATION_DATABASE_URL",
    "postgresql+psycopg://ajh_runtime@localhost:5433/ajh_test_runtime",
)


@pytest.fixture(scope="session")
def postgres_test_role_urls() -> Iterator[dict[str, URL | bool]]:
    database_url = os.environ.get("TEST_DATABASE_ADMIN_URL")
    if not database_url:
        pytest.skip("Set TEST_DATABASE_ADMIN_URL to a disposable ajh_test_* database")

    admin_url = make_url(database_url)
    if admin_url.get_backend_name() != "postgresql":
        pytest.fail("TEST_DATABASE_ADMIN_URL must use PostgreSQL")
    if not admin_url.database or not admin_url.database.startswith("ajh_test_"):
        pytest.fail("PostgreSQL role tests require a disposable database named ajh_test_*")

    admin_engine = create_engine(admin_url)
    created_roles = False
    role_names = {"ajh_runtime", "ajh_migrator"}
    runtime_url: URL
    migration_url: URL
    try:
        with admin_engine.connect() as connection:
            admin_is_superuser = connection.scalar(
                text(
                    "SELECT rolsuper FROM pg_catalog.pg_roles "
                    "WHERE rolname = current_user"
                )
            )
            if not admin_is_superuser:
                pytest.fail("TEST_DATABASE_ADMIN_URL must use a PostgreSQL superuser")
            existing_roles = set(
                connection.scalars(
                    text(
                        "SELECT rolname FROM pg_catalog.pg_roles "
                        "WHERE rolname IN ('ajh_runtime', 'ajh_migrator')"
                    )
                )
            )

        if not existing_roles:
            runtime_password = token_urlsafe(48)
            migration_password = token_urlsafe(48)
            with admin_engine.begin() as connection:
                for role_name, password in (
                    ("ajh_runtime", runtime_password),
                    ("ajh_migrator", migration_password),
                ):
                    password_literal = connection.scalar(
                        text("SELECT quote_literal(:password)"), {"password": password}
                    )
                    connection.exec_driver_sql(
                        f"CREATE ROLE {role_name} LOGIN PASSWORD {password_literal} "
                        "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
                        "NOREPLICATION NOBYPASSRLS"
                    )
                database_name = admin_engine.dialect.identifier_preparer.quote(
                    admin_url.database
                )
                connection.exec_driver_sql(
                    f"REVOKE CONNECT, TEMPORARY ON DATABASE {database_name} FROM PUBLIC"
                )
                connection.exec_driver_sql(
                    f"GRANT CONNECT ON DATABASE {database_name} "
                    "TO ajh_runtime, ajh_migrator"
                )
            created_roles = True
            runtime_url = admin_url.set(
                username="ajh_runtime", password=runtime_password
            )
            migration_url = admin_url.set(
                username="ajh_migrator", password=migration_password
            )
        else:
            if existing_roles != role_names:
                pytest.fail(
                    "Only one project role exists; do not alter it automatically. "
                    "Provide both TEST_DATABASE_RUNTIME_URL and "
                    "TEST_DATABASE_MIGRATION_URL."
                )
            runtime_value = os.environ.get("TEST_DATABASE_RUNTIME_URL")
            migration_value = os.environ.get("TEST_DATABASE_MIGRATION_URL")
            if not runtime_value or not migration_value:
                pytest.fail(
                    "Existing project roles require TEST_DATABASE_RUNTIME_URL and "
                    "TEST_DATABASE_MIGRATION_URL"
                )
            runtime_url = make_url(runtime_value)
            migration_url = make_url(migration_value)
            if runtime_url.username != "ajh_runtime" or migration_url.username != "ajh_migrator":
                pytest.fail("Test role URLs must use ajh_runtime and ajh_migrator respectively")
            if runtime_url.database != admin_url.database or migration_url.database != admin_url.database:
                pytest.fail("All PostgreSQL test URLs must target the same disposable database")
            with admin_engine.begin() as connection:
                database_name = admin_engine.dialect.identifier_preparer.quote(
                    admin_url.database
                )
                connection.exec_driver_sql(
                    f"REVOKE CONNECT, TEMPORARY ON DATABASE {database_name} FROM PUBLIC"
                )
                connection.exec_driver_sql(
                    f"GRANT CONNECT ON DATABASE {database_name} "
                    "TO ajh_runtime, ajh_migrator"
                )

        yield {
            "admin_url": admin_url,
            "migration_url": migration_url,
            "runtime_url": runtime_url,
            "created_roles": created_roles,
        }
    finally:
        if created_roles:
            with admin_engine.begin() as connection:
                connection.exec_driver_sql("DROP OWNED BY ajh_runtime")
                connection.exec_driver_sql("DROP OWNED BY ajh_migrator")
                connection.exec_driver_sql("DROP ROLE ajh_runtime, ajh_migrator")
        admin_engine.dispose()
