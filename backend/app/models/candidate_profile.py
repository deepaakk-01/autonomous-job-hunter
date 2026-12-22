from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import CHAR, DateTime, ForeignKey, Integer, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.candidate_document import CandidateDocument
    from app.models.user_account import UserAccount


class CandidateProfile(Base):
    __tablename__ = "candidate_profile"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_candidate_profile_user_id"),
        UniqueConstraint("candidate_id", "user_id", name="uq_ai_profile_owner"),
    )

    candidate_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("user_account.user_id", ondelete="RESTRICT", name="fk_candidate_profile_user_id_user_account"),
        nullable=False,
    )
    country_code: Mapped[str | None] = mapped_column(CHAR(2), nullable=True)
    linkedin_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    profile_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    user_account: Mapped["UserAccount"] = relationship(back_populates="candidate_profile")
    documents: Mapped[list["CandidateDocument"]] = relationship(
        back_populates="candidate_profile",
        passive_deletes="all",
    )
