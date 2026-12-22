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


def test_declarative_base_contains_implemented_models() -> None:
    assert set(Base.metadata.tables) == {
        "user_account",
        "candidate_profile",
        "candidate_document",
        "resume_parse_run",
        "candidate_fact",
        "fact_evidence",
        "candidate_fact_review",
        "role_suggestion",
        "role_suggestion_evidence",
        "workflow_run", "agent_run", "budget_setting", "budget_reservation",
        "model_usage_record", "candidate_privacy_setting", "user_consent", "audit_log",
        "job_source", "job", "job_source_listing", "job_listing_snapshot",
        "discovery_query", "discovery_query_listing",
        "job_listing_verification", "job_analysis", "job_match", "job_match_fact", "job_requirement_review",
        "application", "application_snapshot", "application_approval",
        "hunt_search_scope", "hunt_search_posting", "hunt_search_session",
    }
