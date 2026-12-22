from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, JSON, String, UniqueConstraint, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class CandidateFact(Base):
    __tablename__ = "candidate_fact"
    __table_args__ = (
        UniqueConstraint("candidate_id", "fact_id", name="uq_candidate_fact_candidate_fact"),
        ForeignKeyConstraint(
            ["candidate_id", "supersedes_fact_id"],
            ["candidate_fact.candidate_id", "candidate_fact.fact_id"],
            name="fk_candidate_fact_supersedes_same_candidate",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "verification_status IN ('pending', 'confirmed', 'rejected')",
            name="ck_candidate_fact_verification_status",
        ),
        Index("ix_candidate_fact_candidate_status_created_at", "candidate_id", "verification_status", text("created_at DESC")),
        Index("ix_candidate_fact_parse_run", "parse_run_id"),
        Index("ix_candidate_fact_candidate_supersedes", "candidate_id", "supersedes_fact_id"),
    )

    fact_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    candidate_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("candidate_profile.candidate_id", ondelete="RESTRICT", name="fk_candidate_fact_candidate"), nullable=False)
    parse_run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("resume_parse_run.parse_run_id", ondelete="RESTRICT", name="fk_candidate_fact_parse_run"), nullable=False)
    supersedes_fact_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    fact_type: Mapped[str] = mapped_column(String(64), nullable=False)
    fact_value: Mapped[object] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))

    candidate_profile = relationship("CandidateProfile", foreign_keys=[candidate_id], passive_deletes="all")
    parse_run = relationship("ResumeParseRun", back_populates="facts", passive_deletes="all")
    superseded_fact = relationship("CandidateFact", remote_side=[candidate_id, fact_id], foreign_keys=[candidate_id, supersedes_fact_id], viewonly=True)
    evidence = relationship("FactEvidence", back_populates="fact", passive_deletes="all")
