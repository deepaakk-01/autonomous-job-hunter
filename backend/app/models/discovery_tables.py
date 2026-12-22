"""Metadata for discovery tables. Runtime access goes through owner functions."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from app.models.execution_tables import created, m, pk, ref, timestamp, uuid


def string(name, length, *, nullable=False):
    return sa.Column(name, sa.String(length), nullable=nullable)


def text(name, *, nullable=False):
    return sa.Column(name, sa.Text(), nullable=nullable)


def fk(columns, targets):
    return sa.ForeignKeyConstraint(columns, targets, ondelete="RESTRICT")


job_source = sa.Table(
    "job_source", m, pk("source_id"), string("source_key", 128), string("source_name", 255),
    string("source_type", 32), string("access_method", 32), text("terms_url", nullable=True),
    sa.Column("is_enabled", sa.Boolean(), nullable=False), created(), created("updated_at"),
    sa.UniqueConstraint("source_key"),
    sa.Index("ix_discovery_source_enabled", "is_enabled", "source_type"),
)
discovery_query = sa.Table(
    "discovery_query", m, pk("query_id"), sa.Column("workflow_run_id", uuid()),
    ref("candidate_id", "candidate_profile.candidate_id"), ref("source_id", "job_source.source_id"),
    sa.Column("role_id", uuid()), text("search_query"), string("status", 32),
    sa.Column("result_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
    sa.Column("executed_at", timestamp()), string("error_code", 128, nullable=True),
    text("error_message", nullable=True),
    fk(["candidate_id", "workflow_run_id"], ["workflow_run.candidate_id", "workflow_run.workflow_run_id"]),
    fk(["candidate_id", "role_id"], ["role_suggestion.candidate_id", "role_suggestion.role_id"]),
    sa.UniqueConstraint("query_id", "source_id"),
    sa.UniqueConstraint("workflow_run_id", "source_id"),
    sa.CheckConstraint("result_count >= 0", name="ck_discovery_result_count"),
    sa.CheckConstraint("status IN ('pending','completed','partial','failed','interrupted')", name="ck_discovery_query_status"),
    sa.Index("ix_discovery_query_candidate_time", "candidate_id", sa.text("executed_at DESC")),
    sa.Index("ix_discovery_query_source_status", "source_id", "status", sa.text("executed_at DESC")),
    sa.Index("ix_discovery_query_role", "role_id"),
)
job = sa.Table(
    "job", m, pk("job_id"), string("canonical_key", 255), string("company_name", 255),
    string("job_title", 255), text("description"), text("location_text", nullable=True),
    sa.Column("country_code", sa.CHAR(2)), string("work_mode", 16, nullable=True),
    string("employment_type", 32, nullable=True), string("seniority", 32, nullable=True),
    string("listing_status", 32), sa.Column("posted_at", timestamp()), sa.Column("deadline_at", timestamp()),
    created(), created("updated_at"), sa.UniqueConstraint("canonical_key"),
    sa.CheckConstraint("listing_status IN ('uncertain','verified_open','unavailable')", name="ck_discovery_job_status"),
    sa.Index("ix_discovery_job_status_deadline", "listing_status", "deadline_at"),
    sa.Index("ix_discovery_job_country_mode", "country_code", "work_mode", "listing_status"),
    sa.Index("ix_discovery_job_company_title", "company_name", "job_title"),
)
job_source_listing = sa.Table(
    "job_source_listing", m, pk("listing_id"), ref("job_id", "job.job_id"),
    ref("source_id", "job_source.source_id"), sa.Column("query_id", uuid()),
    string("external_job_id", 255, nullable=True), text("source_url"),
    text("source_description", nullable=True), string("source_status", 32),
    text("listing_hash", nullable=True), created("first_seen_at"), created("last_seen_at"),
    fk(["query_id", "source_id"], ["discovery_query.query_id", "discovery_query.source_id"]),
    sa.UniqueConstraint("listing_id", "source_id"),
    sa.CheckConstraint("last_seen_at >= first_seen_at", name="ck_discovery_listing_seen"),
    sa.Index("uq_discovery_external_id", "source_id", "external_job_id", unique=True,
             postgresql_where=sa.text("external_job_id IS NOT NULL")),
    sa.Index("ix_discovery_listing_job_source", "job_id", "source_id"),
    sa.Index("ix_discovery_listing_source_seen", "source_id", "source_status", sa.text("last_seen_at DESC")),
    sa.Index("ix_discovery_listing_query", "query_id"),
)
job_listing_snapshot = sa.Table(
    "job_listing_snapshot", m, pk("listing_snapshot_id"), ref("listing_id", "job_source_listing.listing_id"),
    text("content_hash"), text("source_description", nullable=True),
    sa.Column("observed_metadata", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False, server_default=sa.text("'{}'")),
    created("observed_at"), sa.UniqueConstraint("listing_id", "listing_snapshot_id"),
    sa.Index("ix_discovery_snapshot_listing_time", "listing_id", sa.text("observed_at DESC")),
    sa.Index("ix_discovery_snapshot_hash", "content_hash"),
)
discovery_query_listing = sa.Table(
    "discovery_query_listing", m,
    sa.Column("query_id", uuid(), primary_key=True), sa.Column("listing_id", uuid(), primary_key=True),
    sa.Column("source_id", uuid(), nullable=False), sa.Column("listing_snapshot_id", uuid(), nullable=False),
    fk(["query_id", "source_id"], ["discovery_query.query_id", "discovery_query.source_id"]),
    fk(["listing_id", "source_id"], ["job_source_listing.listing_id", "job_source_listing.source_id"]),
    fk(["listing_id", "listing_snapshot_id"], ["job_listing_snapshot.listing_id", "job_listing_snapshot.listing_snapshot_id"]),
    sa.Index("ix_discovery_observation_listing", "listing_id"),
)

job_listing_verification = sa.Table(
    "job_listing_verification", m, pk("verification_id"),
    sa.Column("listing_id", uuid(), nullable=False), sa.Column("listing_snapshot_id", uuid(), nullable=False),
    sa.Column("checked_at", timestamp(), nullable=False), string("outcome", 32),
    sa.Column("evidence", JSONB(), nullable=False),
    fk(["listing_id", "listing_snapshot_id"], ["job_listing_snapshot.listing_id", "job_listing_snapshot.listing_snapshot_id"]),
    sa.CheckConstraint("outcome IN ('verified_open','unavailable','uncertain')"),
    sa.CheckConstraint("jsonb_typeof(evidence) = 'object' AND octet_length(evidence::text) <= 8192"),
    sa.Index("ix_validation_listing_time", "listing_id", sa.text("checked_at DESC"), sa.text("verification_id DESC")),
)

job_analysis = sa.Table(
    "job_analysis", m, pk("analysis_id"), ref("job_id", "job.job_id"),
    ref("listing_snapshot_id", "job_listing_snapshot.listing_snapshot_id"),
    sa.Column("analysis_version", sa.Integer(), nullable=False),
    sa.Column("analysis_configuration", JSONB(), nullable=False), text("configuration_hash"),
    sa.Column("requirements", JSONB(), nullable=False), sa.Column("eligibility", JSONB(), nullable=False),
    string("analysis_status", 32), string("model_provider", 128, nullable=True), string("model_name", 128, nullable=True),
    created("analyzed_at"), sa.CheckConstraint("analysis_version > 0"), sa.CheckConstraint("analysis_status = 'completed'"),
    sa.UniqueConstraint("job_id", "analysis_version"), sa.UniqueConstraint("listing_snapshot_id", "configuration_hash"),
    sa.Index("ix_validation_analysis_job_time", "job_id", sa.text("analyzed_at DESC")),
    sa.Index("ix_validation_analysis_status_time", "analysis_status", "analyzed_at"),
)


def _hunt_memory_table(name, primary_key, *columns):
    return sa.Table(
        name, m,
        sa.Column("candidate_id", uuid(), sa.ForeignKey("candidate_profile.candidate_id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column(primary_key, sa.Text(), primary_key=True),
        *columns,
        sa.Column("updated_at", timestamp(), nullable=False, server_default=sa.text("statement_timestamp()")),
        sa.Index(f"ix_{name}_candidate_time", "candidate_id", "updated_at"),
    )


hunt_search_scope = _hunt_memory_table(
    "hunt_search_scope", "scope_key", sa.Column("profile_version", sa.Integer(), nullable=False), text("track"),
    sa.Column("state", JSONB(), nullable=False), sa.CheckConstraint("track IN ('local','remote')"),
)
hunt_search_posting = _hunt_memory_table(
    "hunt_search_posting", "posting_key", sa.Column("data", JSONB(), nullable=False),
    sa.Column("first_seen", timestamp(), nullable=False), sa.Column("last_seen", timestamp(), nullable=False),
    sa.Column("content_changed", timestamp()), sa.CheckConstraint("last_seen >= first_seen"),
)
hunt_search_session = _hunt_memory_table(
    "hunt_search_session", "session_key", sa.Column("scopes", JSONB(), nullable=False),
    sa.Column("summary", JSONB(), nullable=False),
)
