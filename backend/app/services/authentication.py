from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.candidate_profile import CandidateProfile
from app.models.user_account import UserAccount
from app.services.password_hashing import (
    InvalidPasswordHashError,
    PasswordHashVerificationError,
    hash_password,
    password_hash_needs_rehash,
    verify_password,
)


class DuplicateEmailError(ValueError):
    """Raised when an account already uses the normalized email address."""


class CredentialVerificationError(RuntimeError):
    """Raised when a stored hash cannot safely be verified."""


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _is_email_unique_violation(error: IntegrityError) -> bool:
    original = error.orig
    diagnostic = getattr(original, "diag", None)
    if getattr(diagnostic, "constraint_name", None) == "uq_user_account_email":
        return True
    detail = str(original).lower()
    return (
        "uq_user_account_email" in detail
        or "unique constraint failed: user_account.email" in detail
    )


def register_account(session: Session, *, email: str, password: str) -> UserAccount:
    now = datetime.now(UTC)
    user = UserAccount(
        user_id=uuid4(),
        email=normalize_email(email),
        password_hash=hash_password(password),
        account_status="active",
        created_at=now,
        updated_at=now,
    )
    profile = CandidateProfile(
        candidate_id=uuid4(),
        user_account=user,
        profile_version=1,
        created_at=now,
        updated_at=now,
    )

    try:
        with session.begin():
            session.add_all((user, profile))
            session.flush()
    except IntegrityError as error:
        if _is_email_unique_violation(error):
            raise DuplicateEmailError("An account with this email already exists") from None
        raise
    return user


@dataclass(frozen=True)
class AuthenticatedIdentity:
    user: UserAccount
    candidate_profile: CandidateProfile


def authenticate_credentials(
    session: Session,
    *,
    email: str,
    password: str,
) -> AuthenticatedIdentity | None:
    user = session.scalar(
        select(UserAccount).where(UserAccount.email == normalize_email(email))
    )
    if user is None:
        return None

    try:
        password_matches = verify_password(password, user.password_hash)
    except (InvalidPasswordHashError, PasswordHashVerificationError) as error:
        raise CredentialVerificationError("Stored credentials could not be verified") from error
    if not password_matches or user.account_status != "active":
        return None

    profile = session.scalar(
        select(CandidateProfile).where(CandidateProfile.user_id == user.user_id)
    )
    if profile is None:
        return None

    try:
        if password_hash_needs_rehash(user.password_hash):
            user.password_hash = hash_password(password)
            user.updated_at = datetime.now(UTC)
            session.commit()
    except InvalidPasswordHashError as error:
        raise CredentialVerificationError("Stored credentials could not be verified") from error
    return AuthenticatedIdentity(user=user, candidate_profile=profile)
