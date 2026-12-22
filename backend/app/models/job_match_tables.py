"""Metadata for the candidate-owned assessment and evidence tables."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from app.models.discovery_tables import fk, job_analysis, string, text
from app.models.execution_tables import created, m, pk, ref, uuid


sa.Index("uq_match_analysis_job", job_analysis.c.job_id, job_analysis.c.analysis_id, unique=True)
job_requirement_review = sa.Table(
    "job_requirement_review", m, pk("review_id"), ref("candidate_id", "candidate_profile.candidate_id"),
    ref("job_id", "job.job_id"), ref("listing_snapshot_id", "job_listing_snapshot.listing_snapshot_id"),
    text("configuration_hash"), sa.Column("review_version", sa.Integer(), nullable=False),
    ref("reviewed_by_user_id", "user_account.user_id"),
    sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("statement_timestamp()")),
    string("review_status", 16), sa.Column("review_evidence", JSONB(), nullable=False),
    sa.Column("edit_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
    sa.UniqueConstraint("candidate_id", "job_id", "review_version"), sa.UniqueConstraint("candidate_id", "job_id", "review_id"),
    sa.CheckConstraint("configuration_hash ~ '^[0-9a-f]{64}$'"), sa.CheckConstraint("review_version > 0"),
    sa.CheckConstraint("edit_version > 0"), sa.CheckConstraint("review_status IN ('draft','validated')"),
    sa.CheckConstraint("""(jsonb_typeof(review_evidence)='object'
        AND jsonb_typeof(review_evidence->'validation_configuration')='object'
        AND jsonb_typeof(review_evidence->'decisions')='array'
        AND jsonb_typeof(review_evidence->'baseline_groups')='array'
        AND jsonb_typeof(review_evidence->'validated_groups')='array'
        AND jsonb_typeof(review_evidence->'coverage')='object'
        AND jsonb_typeof(review_evidence->'unresolved_evidence_ids')='array'
        AND jsonb_typeof(review_evidence->'reviewed_full_listing')='boolean'
        AND (review_status='draft' OR (review_evidence->'coverage'->'checks_passed'='true'::jsonb
          AND review_evidence->'reviewed_full_listing'='true'::jsonb
          AND jsonb_array_length(review_evidence->'validated_groups')>0))) IS TRUE""", name="ck_job_review_evidence"),
    sa.Index("uq_job_review_open_draft", "candidate_id", "job_id", "listing_snapshot_id", "configuration_hash",
             unique=True, postgresql_where=sa.text("review_status='draft'")),
)
job_match = sa.Table(
    "job_match", m, pk("match_id"), ref("candidate_id", "candidate_profile.candidate_id"),
    ref("job_id", "job.job_id"), sa.Column("analysis_id", uuid()), sa.Column("review_id", uuid()),
    sa.Column("profile_version", sa.Integer(), nullable=False), text("candidate_fact_snapshot_hash"),
    sa.Column("match_score", sa.Numeric(5, 2), nullable=False),
    string("eligibility_status", 32), sa.Column("score_breakdown", JSONB(), nullable=False),
    sa.Column("matched_skills", JSONB(), nullable=False), sa.Column("missing_skills", JSONB(), nullable=False),
    sa.Column("match_reasons", JSONB(), nullable=False), created("evaluated_at"),
    fk(["job_id", "analysis_id"], ["job_analysis.job_id", "job_analysis.analysis_id"]),
    sa.ForeignKeyConstraint(["candidate_id", "job_id", "review_id"],
        ["job_requirement_review.candidate_id", "job_requirement_review.job_id", "job_requirement_review.review_id"],
        ondelete="RESTRICT", name="fk_job_match_review"),
    sa.CheckConstraint("num_nonnulls(analysis_id,review_id)=1", name="ck_job_match_one_analysis"),
    sa.CheckConstraint("candidate_fact_snapshot_hash ~ '^[0-9a-f]{64}$'"),
    sa.CheckConstraint("match_score BETWEEN 0 AND 100"),
    sa.CheckConstraint("eligibility_status IN ('eligible','ineligible','unknown')"),
    sa.CheckConstraint("""(jsonb_typeof(score_breakdown)='object'
        AND score_breakdown->>'policy_version' ~ '^v[0-9]+[.][0-9]+$'
        AND score_breakdown->>'evaluation_period'=to_char((evaluated_at AT TIME ZONE 'UTC')::date,'YYYY-MM-DD')
        AND score_breakdown->>'role_evidence_hash' ~ '^[0-9a-f]{64}$'
        AND score_breakdown->>'coverage_band' IN ('100','90_to_100','80_to_90')
        AND (score_breakdown->>'coverage')::numeric BETWEEN 80 AND 100
        AND jsonb_typeof(score_breakdown->'comparison')='object') IS TRUE"""),
    sa.Index("uq_job_match_inputs", "candidate_id", "job_id", "analysis_id", "profile_version",
             "candidate_fact_snapshot_hash", sa.text("(score_breakdown->>'policy_version')"),
             sa.text("(score_breakdown->>'evaluation_period')"), sa.text("(score_breakdown->>'role_evidence_hash')"),
             unique=True),
    sa.Index("uq_job_match_review_inputs", "candidate_id", "job_id", "review_id", "profile_version",
             "candidate_fact_snapshot_hash", sa.text("(score_breakdown->>'policy_version')"),
             sa.text("(score_breakdown->>'evaluation_period')"), sa.text("(score_breakdown->>'role_evidence_hash')"),
             unique=True, postgresql_where=sa.text("review_id IS NOT NULL")),
    sa.Index("ix_job_match_candidate_score", "candidate_id", sa.text("match_score DESC"), sa.text("evaluated_at DESC")),
    sa.Index("ix_job_match_candidate_job", "candidate_id", "job_id", sa.text("evaluated_at DESC")),
    sa.Index("ix_job_match_analysis", "analysis_id"),
    sa.Index("ix_job_match_review", "review_id", postgresql_where=sa.text("review_id IS NOT NULL")),
)
job_match_fact = sa.Table(
    "job_match_fact", m, ref("match_id", "job_match.match_id"), ref("fact_id", "candidate_fact.fact_id"),
    string("relation_type", 35),
    sa.Column("evidence_detail", JSONB(), nullable=False, server_default=sa.text("'{}'")),
    sa.PrimaryKeyConstraint("match_id", "fact_id"),
    sa.CheckConstraint("relation_type IN ('supports_requirement','documents_explicit_gap','supports_and_documents_explicit_gap')"),
    sa.Index("ix_job_match_fact_reverse", "fact_id", "match_id"),
)
