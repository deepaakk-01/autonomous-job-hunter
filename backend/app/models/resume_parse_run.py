from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class ResumeParseRun(Base):
    __tablename__ = "resume_parse_run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('started', 'completed', 'failed', 'interrupted')",
            name="ck_resume_parse_run_status",
        ),
        CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at",
            name="ck_resume_parse_run_completed_after_started",
        ),
        Index("ix_resume_parse_run_document_started_at", "document_id", text("started_at DESC")),
        Index("ix_resume_parse_run_status_started_at", "status", "started_at"),
    )

    parse_run_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    document_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("candidate_document.document_id", ondelete="RESTRICT", name="fk_resume_parse_run_document"),
        nullable=False,
    )
    parser_version: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(128))
    error_message: Mapped[str | None] = mapped_column(Text)

    document = relationship("CandidateDocument", passive_deletes="all")
    facts = relationship("CandidateFact", back_populates="parse_run", passive_deletes="all")
