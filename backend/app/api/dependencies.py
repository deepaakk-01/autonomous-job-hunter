from __future__ import annotations

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import (
    InvalidAccessTokenError,
    JwtConfigurationError,
    decode_access_token,
)
from app.db.session import get_db
from app.models.candidate_profile import CandidateProfile
from app.models.user_account import UserAccount
from app.services.authentication import AuthenticatedIdentity

_BEARER_SCHEME = HTTPBearer(auto_error=False, bearerFormat="JWT")


def require_authenticated_identity(
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER_SCHEME),
    session: Session = Depends(get_db),
) -> AuthenticatedIdentity:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing bearer token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized
    try:
        user_id = decode_access_token(credentials.credentials)
    except JwtConfigurationError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured",
        ) from None
    except InvalidAccessTokenError:
        raise unauthorized from None

    user = session.scalar(select(UserAccount).where(UserAccount.user_id == user_id))
    if user is None or user.account_status != "active":
        raise unauthorized
    profile = session.scalar(
        select(CandidateProfile).where(CandidateProfile.user_id == user.user_id)
    )
    if profile is None:
        raise unauthorized
    return AuthenticatedIdentity(user=user, candidate_profile=profile)
