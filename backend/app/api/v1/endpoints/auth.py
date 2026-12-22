from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.dependencies import AuthenticatedIdentity, require_authenticated_identity
from app.core.security import (
    JwtConfigurationError,
    create_access_token,
    validate_jwt_configuration,
)
from app.db.session import get_db
from app.schemas.auth import (
    AccessTokenResponse,
    AuthenticatedUserResponse,
    AuthRequest,
    CandidateProfileResponse,
    RegistrationResponse,
)
from app.services.authentication import (
    CredentialVerificationError,
    DuplicateEmailError,
    authenticate_credentials,
    register_account,
)

router = APIRouter(prefix="/auth", tags=["authentication"])


def _user_response(identity: AuthenticatedIdentity) -> AuthenticatedUserResponse:
    user = identity.user
    profile = identity.candidate_profile
    return AuthenticatedUserResponse(
        user_id=user.user_id,
        email=user.email,
        account_status=user.account_status,
        candidate_profile=CandidateProfileResponse(
            candidate_id=profile.candidate_id,
            profile_version=profile.profile_version,
            country_code=profile.country_code,
            linkedin_url=profile.linkedin_url,
            github_url=profile.github_url,
        ),
    )


@router.post(
    "/register",
    response_model=RegistrationResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    payload: AuthRequest,
    session: Session = Depends(get_db),
) -> RegistrationResponse:
    try:
        user = register_account(session, email=str(payload.email), password=payload.password)
    except DuplicateEmailError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        ) from None
    profile = user.candidate_profile
    assert profile is not None
    return RegistrationResponse(
        user_id=user.user_id,
        email=user.email,
        account_status=user.account_status,
        candidate_profile=CandidateProfileResponse(
            candidate_id=profile.candidate_id,
            profile_version=profile.profile_version,
            country_code=profile.country_code,
            linkedin_url=profile.linkedin_url,
            github_url=profile.github_url,
        ),
        created_at=user.created_at,
    )


@router.post("/login", response_model=AccessTokenResponse)
def login(payload: AuthRequest, session: Session = Depends(get_db)) -> AccessTokenResponse:
    try:
        validate_jwt_configuration()
    except JwtConfigurationError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured",
        ) from None
    try:
        identity = authenticate_credentials(
            session,
            email=str(payload.email),
            password=payload.password,
        )
    except CredentialVerificationError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is temporarily unavailable",
        ) from None
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        token = create_access_token(identity.user.user_id)
    except JwtConfigurationError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured",
        ) from None
    return AccessTokenResponse(access_token=token)


@router.get("/me", response_model=AuthenticatedUserResponse)
def get_me(
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
) -> AuthenticatedUserResponse:
    return _user_response(identity)
