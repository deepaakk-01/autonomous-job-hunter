from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, JSON, Numeric, String, Text, UniqueConstraint, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class RoleSuggestion(Base):
    __tablename__ = "role_suggestion"
    __table_args__ = (
        UniqueConstraint("candidate_id", "role_id", name="uq_discovery_role_owner"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="ck_role_suggestion_confidence"),
        CheckConstraint(
            "valid_role_search_terms(suggested_search_terms)", name="ck_role_suggestion_search_terms",
        ).ddl_if(dialect="postgresql"),
        Index("ix_role_suggestion_candidate_version_status", "candidate_id", "based_on_profile_version", "status"),
        Index("ix_role_suggestion_candidate_created_at", "candidate_id", text("created_at DESC")),
    )

    role_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    candidate_id: Mapped[UUID] = mapped_column(
        ForeignKey("candidate_profile.candidate_id", ondelete="RESTRICT", name="fk_role_suggestion_candidate"),
    )
    based_on_profile_version: Mapped[int] = mapped_column(Integer)
    role_title: Mapped[str] = mapped_column(String(255))
    suggested_search_terms: Mapped[list[str]] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    reasoning: Mapped[str] = mapped_column(Text)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    status: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))

    candidate = relationship("CandidateProfile", passive_deletes="all")
    evidence: Mapped[list[RoleSuggestionEvidence]] = relationship(back_populates="role", passive_deletes="all")


class RoleSuggestionEvidence(Base):
    __tablename__ = "role_suggestion_evidence"
    __table_args__ = (Index("ix_role_suggestion_evidence_fact_role", "fact_id", "role_id"),)

    role_id: Mapped[UUID] = mapped_column(
        ForeignKey("role_suggestion.role_id", ondelete="RESTRICT", name="fk_role_evidence_role"), primary_key=True,
    )
    fact_id: Mapped[UUID] = mapped_column(
        ForeignKey("candidate_fact.fact_id", ondelete="RESTRICT", name="fk_role_evidence_fact"), primary_key=True,
    )
    evidence_reason: Mapped[str] = mapped_column(Text)

    role: Mapped[RoleSuggestion] = relationship(back_populates="evidence")
    fact = relationship("CandidateFact", passive_deletes="all")
