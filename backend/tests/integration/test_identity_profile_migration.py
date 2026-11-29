import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, insert, inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import CandidateProfile, UserAccount


@pytest.fixture
def migrated_postgres_schema() -> Iterator[tuple[Engine, Config]]:
    database_url = os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TEST_DATABASE_URL to run PostgreSQL integration tests")

    base_url = make_url(database_url)
    if base_url.get_backend_name() != "postgresql":
        pytest.fail("TEST_DATABASE_URL must use PostgreSQL")

    admin_engine = create_engine(base_url)
    schema_name = f"ajh_test_{uuid4().hex}"
    scoped_url = base_url.update_query_dict(
        {"options": f"-csearch_path={schema_name}"}
    )
    test_engine = create_engine(scoped_url)
    config = Config(str(Path(__file__).parents[2] / "alembic.ini"))

    try:
        with admin_engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))

        with test_engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")

        yield test_engine, config
    finally:
        try:
            with test_engine.connect() as connection:
                config.attributes["connection"] = connection
                command.downgrade(config, "base")
        finally:
            test_engine.dispose()
            with admin_engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            admin_engine.dispose()


def _new_user(email: str) -> UserAccount:
    now = datetime.now(UTC)
    return UserAccount(
        user_id=uuid4(),
        email=email,
        password_hash="test-only-password-hash",
        account_status="test-provided-value",
        created_at=now,
        updated_at=now,
    )


def test_upgrade_creates_only_the_two_requested_tables(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    inspector = inspect(engine)

    assert tables == {"user_account", "candidate_profile"}
    assert {item["name"] for item in inspector.get_unique_constraints("user_account")} == {
        "uq_user_account_email"
    }
    assert {
        item["name"] for item in inspector.get_unique_constraints("candidate_profile")
    } == {"uq_candidate_profile_user_id"}
    assert inspector.get_foreign_keys("candidate_profile")[0]["referred_table"] == "user_account"
    assert inspector.get_check_constraints("user_account") == []
    assert inspector.get_check_constraints("candidate_profile") == []


def test_required_and_nullable_columns_follow_the_model(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    inspector = inspect(engine)
    user_columns = {column["name"]: column for column in inspector.get_columns("user_account")}
    profile_columns = {
        column["name"]: column
        for column in inspector.get_columns("candidate_profile")
    }

    assert all(
        not user_columns[name]["nullable"]
        for name in (
            "user_id",
            "email",
            "password_hash",
            "account_status",
            "created_at",
            "updated_at",
        )
    )
    assert all(
        not profile_columns[name]["nullable"]
        for name in ("candidate_id", "user_id", "profile_version", "created_at", "updated_at")
    )
    assert all(
        profile_columns[name]["nullable"]
        for name in ("country_code", "linkedin_url", "github_url")
    )
    assert all(column["default"] is None for column in user_columns.values())
    assert all(column["default"] is None for column in profile_columns.values())

    with Session(engine) as session:
        session.add(
            CandidateProfile(
                candidate_id=uuid4(),
                user_account=_new_user(f"nullable-{uuid4()}@example.test"),
                country_code=None,
                linkedin_url=None,
                github_url=None,
                profile_version=1,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
        session.commit()


def test_database_rejects_missing_required_values(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    now = datetime.now(UTC)
    with engine.connect() as connection:
        with pytest.raises(IntegrityError):
            with connection.begin():
                connection.execute(
                    insert(UserAccount).values(
                        user_id=uuid4(),
                        password_hash="test-only-password-hash",
                        account_status="test-provided-value",
                        created_at=now,
                        updated_at=now,
                    )
                )

        with pytest.raises(IntegrityError):
            with connection.begin():
                connection.execute(
                    insert(UserAccount).values(
                        user_id=uuid4(),
                        email=f"required-{uuid4()}@example.test",
                        password_hash="test-only-password-hash",
                        account_status="test-provided-value",
                        created_at=now,
                        updated_at=now,
                    )
                )
                connection.execute(
                    insert(CandidateProfile).values(
                        candidate_id=uuid4(),
                        user_id=connection.execute(
                            text("SELECT user_id FROM user_account ORDER BY created_at DESC LIMIT 1")
                        ).scalar_one(),
                        created_at=now,
                        updated_at=now,
                    )
                )


def test_foreign_key_and_unique_constraints_are_enforced(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    now = datetime.now(UTC)
    user = _new_user(f"unique-{uuid4()}@example.test")
    profile = CandidateProfile(
        candidate_id=uuid4(),
        user_account=user,
        profile_version=1,
        created_at=now,
        updated_at=now,
    )

    with Session(engine) as session:
        session.add(profile)
        session.commit()
        user_id = user.user_id

        session.add(_new_user(user.email))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(
            CandidateProfile(
                candidate_id=uuid4(),
                user_id=user_id,
                profile_version=1,
                created_at=now,
                updated_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(
            CandidateProfile(
                candidate_id=uuid4(),
                user_id=uuid4(),
                profile_version=1,
                created_at=now,
                updated_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_user_account_delete_is_restricted_until_candidate_profile_is_deleted(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    user = _new_user(f"delete-restrict-{uuid4()}@example.test")
    profile = CandidateProfile(
        candidate_id=uuid4(),
        user_account=user,
        profile_version=1,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    with Session(engine) as session:
        session.add(profile)
        session.commit()
        user_id = user.user_id

        persisted_user = session.get(UserAccount, user_id)
        assert persisted_user is not None
        with pytest.raises(IntegrityError):
            session.delete(persisted_user)
            session.commit()
        session.rollback()

        persisted_profile = session.get(CandidateProfile, profile.candidate_id)
        assert persisted_profile is not None
        session.delete(persisted_profile)
        session.commit()

        persisted_user = session.get(UserAccount, user_id)
        assert persisted_user is not None
        session.delete(persisted_user)
        session.commit()
        assert session.get(UserAccount, user_id) is None


def test_migration_downgrades_cleanly(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, config = migrated_postgres_schema
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "base")

    tables = set(inspect(engine).get_table_names())
    assert "user_account" not in tables
    assert "candidate_profile" not in tables
