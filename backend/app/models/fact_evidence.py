from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class FactEvidence(Base):
    __tablename__ = "fact_evidence"
    __table_args__ = (
        Index("ix_fact_evidence_fact_created_at", "fact_id", "created_at"),
        Index("ix_fact_evidence_document_fact", "document_id", "fact_id"),
    )

    evidence_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))
    fact_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("candidate_fact.fact_id", ondelete="RESTRICT", name="fk_fact_evidence_fact"), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("candidate_document.document_id", ondelete="RESTRICT", name="fk_fact_evidence_document"), nullable=False)
    evidence_type: Mapped[str] = mapped_column(String(32), nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer)
    excerpt: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))

    fact = relationship("CandidateFact", back_populates="evidence", passive_deletes="all")
    document = relationship("CandidateDocument", passive_deletes="all")
