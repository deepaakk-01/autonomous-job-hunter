from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class AuthRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value


class CandidateProfileResponse(BaseModel):
    candidate_id: UUID
    profile_version: int
    country_code: str | None
    linkedin_url: str | None
    github_url: str | None


class AuthenticatedUserResponse(BaseModel):
    user_id: UUID
    email: EmailStr
    account_status: str
    candidate_profile: CandidateProfileResponse


class RegistrationResponse(AuthenticatedUserResponse):
    created_at: datetime


class AccessTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 1800
