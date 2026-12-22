from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, JSON, String, Text, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class CandidateFactReview(Base):
    __tablename__ = "candidate_fact_review"
    __table_args__ = (
        CheckConstraint("action IN ('confirm', 'correct', 'reject')", name="ck_candidate_fact_review_action"),
        CheckConstraint(
            "(action = 'correct' AND resulting_fact_id IS NOT NULL) OR "
            "(action <> 'correct' AND resulting_fact_id IS NULL)",
            name="ck_candidate_fact_review_resulting_fact",
        ),
        Index("ix_candidate_fact_review_fact_reviewed_at", "fact_id", text("reviewed_at DESC")),
        Index("ix_candidate_fact_review_user_reviewed_at", "reviewed_by_user_id", text("reviewed_at DESC")),
        Index("ix_candidate_fact_review_resulting_fact", "resulting_fact_id"),
    )

    review_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    fact_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("candidate_fact.fact_id", ondelete="RESTRICT", name="fk_candidate_fact_review_fact"), nullable=False)
    reviewed_by_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("user_account.user_id", ondelete="RESTRICT", name="fk_candidate_fact_review_user"), nullable=False)
    resulting_fact_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("candidate_fact.fact_id", ondelete="RESTRICT", name="fk_candidate_fact_review_result"))
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    previous_value: Mapped[object | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    new_value: Mapped[object | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    review_note: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))

    fact = relationship("CandidateFact", foreign_keys=[fact_id], passive_deletes="all")
    resulting_fact = relationship("CandidateFact", foreign_keys=[resulting_fact_id], passive_deletes="all")
    reviewed_by_user = relationship("UserAccount", passive_deletes="all")
