from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.db import session as db_session
from app import models


def test_database_url_reads_environment_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    database_url = "postgresql+psycopg://test-user:test-password@localhost/test_db"
    monkeypatch.setenv("DATABASE_URL", database_url)

    settings = Settings(_env_file=None)

    assert settings.database_url == database_url


def test_central_session_factory_uses_central_engine() -> None:
    assert SessionLocal.kw["bind"] is engine


def test_database_dependency_closes_session(monkeypatch: pytest.MonkeyPatch) -> None:
    session = Mock(spec=Session)
    monkeypatch.setattr(db_session, "SessionLocal", lambda: session)

    dependency = db_session.get_db()
    assert next(dependency) is session

    dependency.close()

    session.close.assert_called_once_with()


def test_declarative_base_contains_only_the_initial_model_slice() -> None:
    assert set(Base.metadata.tables) == {"user_account", "candidate_profile"}
