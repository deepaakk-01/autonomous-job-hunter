from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import config
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models import CandidateProfile, UserAccount

_TEST_JWT_SECRET = "http-test-only-signing-key-0123456789abcdef0123456789abcdef"


@pytest.fixture
def auth_http_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, sessionmaker[Session]]]:
    """Each test gets a fresh in-memory DB and a test-only JWT secret."""
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(test_engine)
    test_sessions = sessionmaker(bind=test_engine, expire_on_commit=False)

    monkeypatch.setenv("JWT_SECRET_KEY", _TEST_JWT_SECRET)
    monkeypatch.setattr(config.settings, "jwt_secret_key", SecretStr(_TEST_JWT_SECRET))
    original_overrides = app.dependency_overrides.copy()

    def override_get_db() -> Iterator[Session]:
        with test_sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            yield client, test_sessions
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        Base.metadata.drop_all(test_engine)
        test_engine.dispose()


def _register(client: TestClient, email: str = "candidate@example.com"):
    return client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "integration test password"},
    )


def _login(client: TestClient, email: str = "candidate@example.com"):
    return client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "integration test password"},
    )


def test_registration_http_response_and_database_records(
    auth_http_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, sessions = auth_http_client

    response = _register(client, "  Candidate@Example.Com ")

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "candidate@example.com"
    assert body["account_status"] == "active"
    assert body["candidate_profile"]["profile_version"] == 1
    assert UUID(body["user_id"])
    assert UUID(body["candidate_profile"]["candidate_id"])
    assert "password" not in body
    assert "password_hash" not in body

    with sessions() as session:
        user = session.get(UserAccount, UUID(body["user_id"]))
        profile = session.get(
            CandidateProfile,
            UUID(body["candidate_profile"]["candidate_id"]),
        )
        assert user is not None
        assert user.password_hash.startswith("$argon2id$")
        assert user.password_hash != "integration test password"
        assert profile is not None
        assert profile.user_id == user.user_id
        assert profile.profile_version == 1


def test_registration_http_rejects_duplicate_normalized_email(
    auth_http_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = auth_http_client
    first = _register(client, " Candidate@Example.Com ")
    duplicate = _register(client, "candidate@example.com")

    assert first.status_code == 201
    assert duplicate.status_code == 409
    assert duplicate.json() == {
        "detail": "An account with this email already exists"
    }


def test_login_http_returns_bearer_token_and_me_resolves_token_identity(
    auth_http_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = auth_http_client
    first = _register(client, "first@example.com").json()
    second = _register(client, "second@example.com").json()

    login_response = _login(client, "  FIRST@example.com ")

    assert login_response.status_code == 200
    token_body = login_response.json()
    assert token_body["token_type"] == "bearer"
    assert token_body["expires_in"] == 1800
    claims = jwt.decode(
        token_body["access_token"],
        _TEST_JWT_SECRET,
        algorithms=["HS256"],
    )
    assert claims["sub"] == first["user_id"]
    assert claims["exp"] - claims["iat"] == 1800

    me_response = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token_body['access_token']}"},
        params={"candidate_id": second["candidate_profile"]["candidate_id"]},
    )

    assert me_response.status_code == 200
    body = me_response.json()
    assert body["user_id"] == first["user_id"]
    assert body["candidate_profile"]["candidate_id"] == first["candidate_profile"]["candidate_id"]
    assert "password_hash" not in body


@pytest.mark.parametrize(
    "email,password",
    [
        ("candidate@example.com", "incorrect password"),
        ("unknown@example.com", "integration test password"),
    ],
)
def test_login_http_uses_generic_invalid_credentials_response(
    auth_http_client: tuple[TestClient, sessionmaker[Session]],
    email: str,
    password: str,
) -> None:
    client, _ = auth_http_client
    _register(client)

    response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid email or password"}


def test_me_http_rejects_missing_token(
    auth_http_client: tuple[TestClient, sessionmaker[Session]],
) -> None:
    client, _ = auth_http_client

    response = client.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("token_kind", ["invalid", "invalid_signature", "expired"])
def test_me_http_rejects_invalid_or_expired_tokens(
    auth_http_client: tuple[TestClient, sessionmaker[Session]],
    token_kind: str,
) -> None:
    client, _ = auth_http_client
    now = datetime.now(UTC)
    claims = {
        "sub": str(uuid4()),
        "iat": now,
        "exp": now + timedelta(minutes=30),
    }
    if token_kind == "invalid":
        token = "not-a-jwt"
    elif token_kind == "invalid_signature":
        token = jwt.encode(
            claims,
            "different-test-only-signing-key-0123456789abcdef0123456789abcdef",
            algorithm="HS256",
        )
    else:
        claims["iat"] = now - timedelta(hours=1)
        claims["exp"] = now - timedelta(minutes=1)
        token = jwt.encode(claims, _TEST_JWT_SECRET, algorithm="HS256")

    response = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401
