"""Metadata for candidate application preparation and affirmative approvals."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from app.models.execution_tables import created, m, pk, ref, timestamp, uuid


application = sa.Table(
    "application", m, pk("application_id"),
    ref("candidate_id", "candidate_profile.candidate_id"), ref("job_id", "job.job_id"),
    sa.Column("preparation_status", sa.String(32), nullable=False), sa.Column("application_status", sa.String(32)),
    sa.Column("duplicate_check_status", sa.String(32), nullable=False),
    sa.Column("prepared_at", timestamp()), sa.Column("submitted_at", timestamp()), created("updated_at"),
    sa.UniqueConstraint("candidate_id", "job_id"),
    sa.Index("ix_application_package_candidate", "candidate_id", sa.text("updated_at DESC")),
)

application_snapshot = sa.Table(
    "application_snapshot", m, pk("snapshot_id"), ref("application_id", "application.application_id"),
    sa.Column("snapshot_version", sa.Integer(), nullable=False), sa.Column("snapshot_hash", sa.Text(), nullable=False),
    sa.Column("snapshot_data", JSONB(), nullable=False), created(),
    sa.CheckConstraint("snapshot_version>0"),
    sa.UniqueConstraint("application_id", "snapshot_version"), sa.UniqueConstraint("application_id", "snapshot_id"),
)

application_approval = sa.Table(
    "application_approval", m, pk("approval_id"), ref("application_id", "application.application_id"),
    sa.Column("snapshot_id", uuid(), nullable=False), ref("approved_by_user_id", "user_account.user_id"),
    created("decided_at"), sa.Column("invalidated_at", timestamp()), sa.Column("invalidation_reason", sa.Text()),
    sa.UniqueConstraint("application_id", "approval_id"), sa.UniqueConstraint("application_id", "snapshot_id"),
    sa.ForeignKeyConstraint(["application_id", "snapshot_id"],
                            ["application_snapshot.application_id", "application_snapshot.snapshot_id"],
                            ondelete="RESTRICT"),
)
