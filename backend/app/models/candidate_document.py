from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    and_,
    text,
)
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship, remote

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.candidate_profile import CandidateProfile


class CandidateDocument(Base):
    __tablename__ = "candidate_document"
    __table_args__ = (
        CheckConstraint(
            "NOT is_current_master OR "
            "(is_immutable AND document_type = 'master_resume')",
            name="ck_candidate_document_current_master_immutable_type",
        ),
        UniqueConstraint("storage_key", name="uq_candidate_document_storage_key"),
        UniqueConstraint(
            "candidate_id",
            "document_id",
            name="uq_candidate_document_candidate_document",
        ),
        ForeignKeyConstraint(
            ["candidate_id", "parent_document_id"],
            ["candidate_document.candidate_id", "candidate_document.document_id"],
            name="fk_candidate_document_parent_same_candidate",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_candidate_document_candidate_created_at",
            "candidate_id",
            text("created_at DESC"),
        ),
        Index(
            "ix_candidate_document_candidate_parent_document",
            "candidate_id",
            "parent_document_id",
        ),
        Index(
            "uq_candidate_document_current_master",
            "candidate_id",
            unique=True,
            postgresql_where=text("is_current_master"),
        ),
    )

    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    candidate_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "candidate_profile.candidate_id",
            ondelete="RESTRICT",
            name="fk_candidate_document_candidate_id_candidate_profile",
        ),
        nullable=False,
    )
    parent_document_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    document_type: Mapped[str] = mapped_column(String(32), nullable=False)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    file_hash: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String(127), nullable=True)
    document_status: Mapped[str] = mapped_column(String(32), nullable=False)
    is_current_master: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    is_immutable: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    candidate_profile: Mapped["CandidateProfile"] = relationship(
        back_populates="documents",
        passive_deletes="all",
    )
    parent_document: Mapped["CandidateDocument | None"] = relationship(
        back_populates="derived_documents",
        primaryjoin=lambda: (
            (CandidateDocument.candidate_id == remote(CandidateDocument.candidate_id))
            & (
                foreign(CandidateDocument.parent_document_id)
                == remote(CandidateDocument.document_id)
            )
        ),
    )
    derived_documents: Mapped[list["CandidateDocument"]] = relationship(
        back_populates="parent_document",
        primaryjoin=lambda: and_(
            CandidateDocument.candidate_id == remote(CandidateDocument.candidate_id),
            CandidateDocument.document_id
            == remote(foreign(CandidateDocument.parent_document_id)),
        ),
        passive_deletes="all",
    )
