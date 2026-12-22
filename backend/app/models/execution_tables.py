"""Metadata for the approved AI execution tables. Mutations use database functions."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from app.db.base import Base

m = Base.metadata
uuid = sa.Uuid
timestamp = lambda: sa.DateTime(timezone=True)
now = sa.text("now()")
generated = sa.text("gen_random_uuid()")


def pk(name):
    return sa.Column(name, uuid(), primary_key=True, server_default=generated)


def ref(name, target, *, nullable=False):
    return sa.Column(name, uuid(), sa.ForeignKey(target, ondelete="RESTRICT"), nullable=nullable)


def created(name="created_at"):
    return sa.Column(name, timestamp(), nullable=False, server_default=now)


workflow_run = sa.Table(
    "workflow_run", m, pk("workflow_run_id"), ref("candidate_id", "candidate_profile.candidate_id"),
    sa.Column("workflow_type", sa.String(64), nullable=False), sa.Column("status", sa.String(24), nullable=False),
    created("started_at"), sa.Column("completed_at", timestamp()), sa.Column("error_code", sa.String(128)),
    sa.Column("error_message", sa.Text()),
    sa.Column("discovery_context", sa.JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")),
    sa.CheckConstraint(
        "(workflow_type <> 'job_discovery' AND discovery_context IS NULL) OR "
        "(workflow_type = 'job_discovery' AND discovery_context IS NOT NULL "
        "AND jsonb_typeof(discovery_context) = 'object' "
        "AND discovery_context ?& ARRAY['profile_version','role_plan_digest'] "
        "AND jsonb_typeof(discovery_context->'profile_version') = 'number' "
        "AND discovery_context->>'profile_version' ~ '^-?[0-9]+$' "
        "AND jsonb_typeof(discovery_context->'role_plan_digest') = 'string' "
        "AND discovery_context->>'role_plan_digest' ~ '^[0-9a-f]{64}$' "
        "AND status IN ('started','completed','partial','failed','interrupted'))",
        name="ck_workflow_discovery_context",
    ).ddl_if(dialect="postgresql"),
    sa.UniqueConstraint("candidate_id", "workflow_run_id", name="uq_ai_workflow_candidate_id"),
    sa.CheckConstraint("completed_at >= started_at", name="ck_ai_workflow_time"),
    sa.Index("ix_ai_workflow_candidate_time", "candidate_id", sa.text("started_at DESC")),
    sa.Index("ix_ai_workflow_status_time", "status", "started_at"),
    sa.Index("ix_ai_workflow_type_status", "workflow_type", "status"),
)
agent_run = sa.Table(
    "agent_run", m, pk("agent_run_id"), ref("workflow_run_id", "workflow_run.workflow_run_id"),
    sa.Column("agent_name", sa.String(128), nullable=False), sa.Column("status", sa.String(24), nullable=False),
    sa.Column("retry_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
    created("started_at"), sa.Column("completed_at", timestamp()), sa.Column("error_code", sa.String(128)),
    sa.UniqueConstraint("workflow_run_id", "agent_run_id", name="uq_ai_agent_workflow_id"),
    sa.CheckConstraint("completed_at >= started_at AND retry_count >= 0 OR completed_at IS NULL AND retry_count >= 0",
                       name="ck_ai_agent_time_retry"),
    sa.Index("ix_ai_agent_workflow_time", "workflow_run_id", "started_at"),
    sa.Index("ix_ai_agent_name_status_time", "agent_name", "status", sa.text("started_at DESC")),
)
budget_setting = sa.Table(
    "budget_setting", m, pk("budget_id"), ref("candidate_id", "candidate_profile.candidate_id"),
    sa.Column("budget_cap", sa.Numeric(18, 6), nullable=False), sa.Column("currency", sa.CHAR(3), nullable=False),
    sa.Column("reset_period", sa.String(24), nullable=False),
    sa.Column("period_start", sa.Date(), nullable=False), sa.Column("period_end", sa.Date(), nullable=False),
    created("updated_at"), sa.UniqueConstraint("candidate_id", name="uq_ai_budget_candidate"),
    sa.CheckConstraint("period_end >= period_start", name="ck_ai_budget_period"),
    sa.Index("ix_ai_budget_period", "period_start", "period_end"),
)
budget_reservation = sa.Table(
    "budget_reservation", m, pk("reservation_id"), ref("candidate_id", "candidate_profile.candidate_id"),
    ref("workflow_run_id", "workflow_run.workflow_run_id"),
    sa.Column("reserved_amount", sa.Numeric(18, 6), nullable=False), sa.Column("actual_amount", sa.Numeric(18, 6)),
    sa.Column("currency", sa.CHAR(3), nullable=False), sa.Column("reservation_status", sa.String(24), nullable=False),
    created(), sa.Column("settled_at", timestamp()),
    sa.ForeignKeyConstraint(["candidate_id", "workflow_run_id"],
                            ["workflow_run.candidate_id", "workflow_run.workflow_run_id"], ondelete="RESTRICT"),
    sa.CheckConstraint("settled_at >= created_at", name="ck_ai_reservation_time"),
    sa.Index("ix_ai_reservation_candidate_status_time", "candidate_id", "reservation_status", "created_at"),
    sa.Index("ix_ai_reservation_workflow", "workflow_run_id"),
)
model_usage_record = sa.Table(
    "model_usage_record", m, pk("usage_id"), ref("candidate_id", "candidate_profile.candidate_id"),
    ref("workflow_run_id", "workflow_run.workflow_run_id"), ref("agent_run_id", "agent_run.agent_run_id", nullable=True),
    sa.Column("provider", sa.String(128), nullable=False), sa.Column("model", sa.String(128), nullable=False),
    sa.Column("input_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
    sa.Column("output_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
    sa.Column("cost", sa.Numeric(18, 8), nullable=False), sa.Column("currency", sa.CHAR(3), nullable=False), created(),
    sa.ForeignKeyConstraint(["candidate_id", "workflow_run_id"],
                            ["workflow_run.candidate_id", "workflow_run.workflow_run_id"], ondelete="RESTRICT"),
    sa.ForeignKeyConstraint(["workflow_run_id", "agent_run_id"],
                            ["agent_run.workflow_run_id", "agent_run.agent_run_id"], ondelete="RESTRICT"),
    sa.CheckConstraint("input_tokens >= 0 AND output_tokens >= 0", name="ck_ai_usage_tokens"),
    sa.Index("ix_ai_usage_candidate_time", "candidate_id", sa.text("created_at DESC")),
    sa.Index("ix_ai_usage_workflow_time", "workflow_run_id", "created_at"),
    sa.Index("ix_ai_usage_agent", "agent_run_id"),
    sa.Index("ix_ai_usage_provider_model_time", "provider", "model", "created_at"),
)
candidate_privacy_setting = sa.Table(
    "candidate_privacy_setting", m, pk("privacy_setting_id"), ref("candidate_id", "candidate_profile.candidate_id"),
    sa.Column("retention_days", sa.Integer(), nullable=False),
    sa.Column("allow_profile_processing", sa.Boolean(), nullable=False),
    sa.Column("allow_document_storage", sa.Boolean(), nullable=False),
    created("updated_at"), sa.UniqueConstraint("candidate_id", name="uq_ai_privacy_candidate"),
    sa.CheckConstraint("retention_days >= 0", name="ck_ai_privacy_retention"),
)
user_consent = sa.Table(
    "user_consent", m, pk("consent_id"), ref("user_id", "user_account.user_id"),
    sa.Column("consent_type", sa.String(64), nullable=False), sa.Column("policy_version", sa.String(64), nullable=False),
    created("accepted_at"), sa.Column("revoked_at", timestamp()),
    sa.CheckConstraint("revoked_at >= accepted_at", name="ck_ai_consent_time"),
    sa.Index("ix_ai_consent_user_type_time", "user_id", "consent_type", sa.text("accepted_at DESC")),
    sa.Index("ix_ai_consent_type_version", "consent_type", "policy_version"),
)
audit_log = sa.Table(
    "audit_log", m, pk("audit_id"), ref("user_id", "user_account.user_id"),
    ref("candidate_id", "candidate_profile.candidate_id", nullable=True),
    sa.Column("action_type", sa.String(64), nullable=False), sa.Column("entity_type", sa.String(64), nullable=False),
    sa.Column("entity_id", uuid()), sa.Column("action_details", sa.JSON().with_variant(JSONB(), "postgresql"),
                                            nullable=False, server_default=sa.text("'{}'")),
    created(),
    sa.ForeignKeyConstraint(["candidate_id", "user_id"],
                            ["candidate_profile.candidate_id", "candidate_profile.user_id"], ondelete="RESTRICT"),
    sa.Index("ix_ai_audit_user_time", "user_id", sa.text("created_at DESC")),
    sa.Index("ix_ai_audit_candidate_time", "candidate_id", sa.text("created_at DESC")),
    sa.Index("ix_ai_audit_entity_time", "entity_type", "entity_id", sa.text("created_at DESC")),
    sa.Index("ix_ai_audit_action_time", "action_type", sa.text("created_at DESC")),
)

EXECUTION_TABLES = (
    workflow_run, agent_run, budget_setting, budget_reservation, model_usage_record,
    candidate_privacy_setting, user_consent, audit_log,
)
