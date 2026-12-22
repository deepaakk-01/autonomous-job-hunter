"""Create candidate_document.

Revision ID: 0002_candidate_document
Revises: 0001_identity_profile
Create Date: 2026-11-30
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_candidate_document"
down_revision: Union[str, Sequence[str], None] = "0001_identity_profile"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "candidate_document",
        sa.Column("document_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("candidate_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("parent_document_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("document_type", sa.String(length=32), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("file_hash", sa.Text(), nullable=False),
        sa.Column("mime_type", sa.String(length=127), nullable=True),
        sa.Column("document_status", sa.String(length=32), nullable=False),
        sa.Column(
            "is_current_master",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "is_immutable",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "NOT is_current_master OR "
            "(is_immutable AND document_type = 'master_resume')",
            name="ck_candidate_document_current_master_immutable_type",
        ),
        sa.ForeignKeyConstraint(
            ["candidate_id"],
            ["candidate_profile.candidate_id"],
            name="fk_candidate_document_candidate_id_candidate_profile",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["candidate_id", "parent_document_id"],
            ["candidate_document.candidate_id", "candidate_document.document_id"],
            name="fk_candidate_document_parent_same_candidate",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("document_id"),
        sa.UniqueConstraint(
            "candidate_id",
            "document_id",
            name="uq_candidate_document_candidate_document",
        ),
        sa.UniqueConstraint("storage_key", name="uq_candidate_document_storage_key"),
    )
    op.create_index(
        "ix_candidate_document_candidate_created_at",
        "candidate_document",
        ["candidate_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_candidate_document_candidate_parent_document",
        "candidate_document",
        ["candidate_id", "parent_document_id"],
        unique=False,
    )
    op.create_index(
        "uq_candidate_document_current_master",
        "candidate_document",
        ["candidate_id"],
        unique=True,
        postgresql_where=sa.text("is_current_master"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_candidate_document_current_master",
        table_name="candidate_document",
    )
    op.drop_index(
        "ix_candidate_document_candidate_parent_document",
        table_name="candidate_document",
    )
    op.drop_index(
        "ix_candidate_document_candidate_created_at",
        table_name="candidate_document",
    )
    op.drop_table("candidate_document")
