from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from jwt.exceptions import InvalidTokenError

from app.core.config import settings

JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_LIFETIME = timedelta(minutes=30)


class JwtConfigurationError(RuntimeError):
    """Raised when the required JWT signing secret is absent or too weak."""


class InvalidAccessTokenError(ValueError):
    """Raised when a bearer token is invalid or expired."""


def _signing_key() -> str:
    configured_secret = settings.jwt_secret_key
    if configured_secret is None:
        raise JwtConfigurationError("JWT signing is not configured")
    secret = configured_secret.get_secret_value()
    if len(secret.encode("utf-8")) < 32 or not secret.strip():
        raise JwtConfigurationError("JWT signing secret must contain at least 32 bytes")
    return secret


def validate_jwt_configuration() -> None:
    """Fail before credential lookup when access-token signing is unavailable."""
    _signing_key()


def create_access_token(user_id: UUID) -> str:
    issued_at = datetime.now(UTC)
    claims = {
        "sub": str(user_id),
        "iat": issued_at,
        "exp": issued_at + ACCESS_TOKEN_LIFETIME,
    }
    return jwt.encode(claims, _signing_key(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> UUID:
    try:
        claims = jwt.decode(
            token,
            _signing_key(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "iat", "exp"]},
        )
        return UUID(claims["sub"])
    except JwtConfigurationError:
        raise
    except (InvalidTokenError, KeyError, TypeError, ValueError) as exc:
        raise InvalidAccessTokenError("Access token is invalid or expired") from exc
