from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import require_authenticated_identity
from app.api.v1.endpoints.auth import get_me, login, register
from app.core import config
from app.core.config import Settings
from app.core.security import (
    ACCESS_TOKEN_LIFETIME,
    InvalidAccessTokenError,
    JwtConfigurationError,
    create_access_token,
    decode_access_token,
)
from app.db.base import Base
from app.main import app
from app.models import CandidateProfile, UserAccount
from app.schemas.auth import AuthRequest
from app.services.authentication import normalize_email
from app.services.password_hashing import verify_password

_TEST_SECRET = "test-only-signing-material-0123456789abcdef0123456789abcdef"


@pytest.fixture
def test_engine() -> Iterator[Engine]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture
def session(test_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(config.settings, "jwt_secret_key", SecretStr(_TEST_SECRET))
    with Session(test_engine, expire_on_commit=False) as db_session:
        yield db_session


def _request(email: str, password: str = "candidate password") -> AuthRequest:
    return AuthRequest.model_validate({"email": email, "password": password})


def _register(session: Session, email: str = "candidate@example.com"):
    return register(_request(email), session)


def _login(session: Session, email: str = "candidate@example.com"):
    return login(_request(email), session)


def test_auth_routes_are_registered() -> None:
    paths = app.openapi()["paths"]

    assert "post" in paths["/api/v1/auth/register"]
    assert "post" in paths["/api/v1/auth/login"]
    assert "get" in paths["/api/v1/auth/me"]


def test_registration_creates_hashed_user_and_initial_profile(session: Session) -> None:
    response = _register(session, "  Candidate@Example.Com ")

    assert response.email == "candidate@example.com"
    assert response.account_status == "active"
    assert response.candidate_profile.profile_version == 1
    assert response.user_id != UUID(int=0)
    assert response.candidate_profile.candidate_id != UUID(int=0)
    assert not hasattr(response, "password")
    assert not hasattr(response, "password_hash")

    user = session.get(UserAccount, response.user_id)
    profile = session.get(CandidateProfile, response.candidate_profile.candidate_id)
    assert user is not None
    assert user.password_hash.startswith("$argon2id$")
    assert user.password_hash != "candidate password"
    assert verify_password("candidate password", user.password_hash)
    assert profile is not None
    assert profile.user_id == user.user_id
    assert profile.profile_version == 1


def test_registration_normalizes_email_and_returns_safe_duplicate_error(
    session: Session,
) -> None:
    first = _register(session, " Candidate@Example.Com ")
    assert first.email == "candidate@example.com"

    with pytest.raises(HTTPException) as duplicate:
        register(_request("candidate@example.com", "other password"), session)

    assert duplicate.value.status_code == 409
    assert duplicate.value.detail == "An account with this email already exists"


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "not-an-email", "password": "anything"},
        {"email": "candidate@example.com", "password": ""},
        {"email": "candidate@example.com"},
        {
            "email": "candidate@example.com",
            "password": "anything",
            "candidate_id": str(UUID(int=1)),
        },
    ],
)
def test_registration_schema_rejects_invalid_input(payload: dict) -> None:
    with pytest.raises(ValidationError):
        AuthRequest.model_validate(payload)


def test_login_normalizes_email_and_returns_bearer_token(session: Session) -> None:
    _register(session, "Candidate@Example.Com")

    result = login(_request("  CANDIDATE@example.com "), session)

    assert result.token_type == "bearer"
    assert result.expires_in == 1800
    claims = jwt.decode(result.access_token, _TEST_SECRET, algorithms=["HS256"])
    assert claims["sub"]
    assert claims["iat"] <= claims["exp"]
    assert claims["exp"] - claims["iat"] == 1800


@pytest.mark.parametrize(
    "email,password",
    [
        ("candidate@example.com", "wrong password"),
        ("unknown@example.com", "candidate password"),
    ],
)
def test_login_uses_generic_invalid_credentials_response(
    session: Session,
    email: str,
    password: str,
) -> None:
    _register(session)

    with pytest.raises(HTTPException) as invalid_credentials:
        login(_request(email, password), session)

    assert invalid_credentials.value.status_code == 401
    assert invalid_credentials.value.detail == "Invalid email or password"


def test_authenticated_me_uses_identity_from_token_not_client_candidate_id(
    session: Session,
) -> None:
    first = _register(session)
    _register(session, "second@example.com")
    token = _login(session).access_token
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    identity = require_authenticated_identity(credentials=credentials, session=session)
    response = get_me(identity)

    assert response.user_id == first.user_id
    assert response.candidate_profile.candidate_id == first.candidate_profile.candidate_id
    assert not hasattr(response, "password_hash")


@pytest.mark.parametrize(
    "credentials",
    [
        None,
        HTTPAuthorizationCredentials(scheme="Basic", credentials="not-a-bearer"),
        HTTPAuthorizationCredentials(scheme="Bearer", credentials="not-a-token"),
    ],
)
def test_authentication_dependency_rejects_missing_or_malformed_bearer(
    session: Session,
    credentials: HTTPAuthorizationCredentials | None,
) -> None:
    with pytest.raises(HTTPException) as unauthorized:
        require_authenticated_identity(credentials=credentials, session=session)

    assert unauthorized.value.status_code == 401
    assert unauthorized.value.headers["WWW-Authenticate"] == "Bearer"


def test_authentication_dependency_rejects_expired_and_invalid_signature_tokens(
    session: Session,
) -> None:
    now = datetime.now(UTC)
    expired = jwt.encode(
        {
            "sub": str(UUID(int=1)),
            "iat": now - timedelta(hours=1),
            "exp": now - timedelta(minutes=1),
        },
        _TEST_SECRET,
        algorithm="HS256",
    )
    invalid_signature = jwt.encode(
        {
            "sub": str(UUID(int=1)),
            "iat": now,
            "exp": now + ACCESS_TOKEN_LIFETIME,
        },
        "different-secret-material-which-is-at-least-32-bytes",
        algorithm="HS256",
    )

    for token in (expired, invalid_signature):
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        with pytest.raises(HTTPException) as unauthorized:
            require_authenticated_identity(credentials=credentials, session=session)
        assert unauthorized.value.status_code == 401


def test_jwt_configuration_rejects_missing_or_short_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config.settings, "jwt_secret_key", None)
    with pytest.raises(JwtConfigurationError):
        create_access_token(UUID(int=1))

    monkeypatch.setattr(config.settings, "jwt_secret_key", SecretStr("too-short"))
    with pytest.raises(JwtConfigurationError):
        create_access_token(UUID(int=1))


def test_jwt_secret_is_environment_based_and_hidden_from_settings_repr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    assert Settings(_env_file=None).jwt_secret_key is None

    monkeypatch.setenv("JWT_SECRET_KEY", _TEST_SECRET)
    configured = Settings(_env_file=None)
    assert configured.jwt_secret_key is not None
    assert configured.jwt_secret_key.get_secret_value() == _TEST_SECRET
    assert _TEST_SECRET not in repr(configured)


def test_decode_rejects_invalid_signature_and_unapproved_algorithm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config.settings, "jwt_secret_key", SecretStr(_TEST_SECRET))
    now = datetime.now(UTC)
    claims = {
        "sub": str(UUID(int=1)),
        "iat": now,
        "exp": now + ACCESS_TOKEN_LIFETIME,
    }
    invalid_signature = jwt.encode(
        claims,
        "wrong-secret-material-which-is-at-least-32-bytes",
        algorithm="HS256",
    )
    invalid_algorithm = jwt.encode(claims, _TEST_SECRET, algorithm="HS384")

    for token in (invalid_signature, invalid_algorithm):
        with pytest.raises(InvalidAccessTokenError):
            decode_access_token(token)


def test_login_fails_safely_when_jwt_secret_is_not_configured(
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _register(session)
    monkeypatch.setattr(config.settings, "jwt_secret_key", None)

    with pytest.raises(HTTPException) as configuration_error:
        login(_request("candidate@example.com"), session)

    assert configuration_error.value.status_code == 503
    assert "JWT" not in configuration_error.value.detail


def test_registration_transaction_rolls_back_both_rows(test_engine: Engine) -> None:
    def reject_profile_insert(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO CANDIDATE_PROFILE"):
            raise RuntimeError("test-only profile insert failure")

    sessions = sessionmaker(bind=test_engine)
    event.listen(test_engine, "before_cursor_execute", reject_profile_insert)
    try:
        with sessions() as db_session:
            with pytest.raises(RuntimeError, match="test-only profile insert failure"):
                register(
                    _request("rollback@example.com"),
                    db_session,
                )
    finally:
        event.remove(test_engine, "before_cursor_execute", reject_profile_insert)

    with sessions() as db_session:
        assert db_session.scalar(select(func.count()).select_from(UserAccount)) == 0
        assert db_session.scalar(select(func.count()).select_from(CandidateProfile)) == 0


def test_email_normalizer_is_consistent() -> None:
    assert normalize_email("  Candidate@Example.Com ") == "candidate@example.com"
