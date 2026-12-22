"""Persist resume processing attempts, facts, and source evidence.

Revision ID: 0005_resume_fact_evidence
Revises: 0004_runtime_permissions
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0005_resume_fact_evidence"
down_revision: Union[str, Sequence[str], None] = "0004_runtime_permissions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _qualified(name: str) -> str:
    bind = op.get_bind()
    schema = bind.execute(sa.text("SELECT current_schema() ")).scalar_one()
    if not schema:
        raise RuntimeError("No current PostgreSQL schema is selected")
    quote = bind.dialect.identifier_preparer.quote
    return f"{quote(schema)}.{quote(name)}"


def upgrade() -> None:
    op.create_table(
        "resume_parse_run",
        sa.Column("parse_run_id", sa.Uuid(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("document_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("parser_version", sa.String(128), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(128)),
        sa.Column("error_message", sa.Text()),
        sa.CheckConstraint("status IN ('started', 'completed', 'failed', 'interrupted')", name="ck_resume_parse_run_status"),
        sa.CheckConstraint("completed_at IS NULL OR completed_at >= started_at", name="ck_resume_parse_run_completed_after_started"),
        sa.ForeignKeyConstraint(["document_id"], ["candidate_document.document_id"], name="fk_resume_parse_run_document", ondelete="RESTRICT"),
    )
    op.create_index("ix_resume_parse_run_document_started_at", "resume_parse_run", ["document_id", sa.text("started_at DESC")])
    op.create_index("ix_resume_parse_run_status_started_at", "resume_parse_run", ["status", "started_at"])
    op.create_table(
        "candidate_fact",
        sa.Column("fact_id", sa.Uuid(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("candidate_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("parse_run_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("supersedes_fact_id", sa.Uuid(as_uuid=True)),
        sa.Column("fact_type", sa.String(64), nullable=False),
        sa.Column("fact_value", JSONB(), nullable=False),
        sa.Column("verification_status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("verification_status IN ('pending', 'confirmed', 'rejected')", name="ck_candidate_fact_verification_status"),
        sa.UniqueConstraint("candidate_id", "fact_id", name="uq_candidate_fact_candidate_fact"),
        sa.ForeignKeyConstraint(["candidate_id"], ["candidate_profile.candidate_id"], name="fk_candidate_fact_candidate", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["parse_run_id"], ["resume_parse_run.parse_run_id"], name="fk_candidate_fact_parse_run", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["candidate_id", "supersedes_fact_id"], ["candidate_fact.candidate_id", "candidate_fact.fact_id"], name="fk_candidate_fact_supersedes_same_candidate", ondelete="RESTRICT"),
    )
    op.create_index("ix_candidate_fact_candidate_status_created_at", "candidate_fact", ["candidate_id", "verification_status", sa.text("created_at DESC")])
    op.create_index("ix_candidate_fact_parse_run", "candidate_fact", ["parse_run_id"])
    op.create_index("ix_candidate_fact_candidate_supersedes", "candidate_fact", ["candidate_id", "supersedes_fact_id"])
    op.create_table(
        "fact_evidence",
        sa.Column("evidence_id", sa.Uuid(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("fact_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("document_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("evidence_type", sa.String(32), nullable=False),
        sa.Column("page_number", sa.Integer()),
        sa.Column("excerpt", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["fact_id"], ["candidate_fact.fact_id"], name="fk_fact_evidence_fact", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["document_id"], ["candidate_document.document_id"], name="fk_fact_evidence_document", ondelete="RESTRICT"),
    )
    op.create_index("ix_fact_evidence_fact_created_at", "fact_evidence", ["fact_id", "created_at"])
    op.create_index("ix_fact_evidence_document_fact", "fact_evidence", ["document_id", "fact_id"])

    runs = _qualified("resume_parse_run")
    facts = _qualified("candidate_fact")
    evidence = _qualified("fact_evidence")
    documents = _qualified("candidate_document")
    op.execute(f"""
        CREATE FUNCTION {_qualified('guard_resume_parse_run')}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'parse run history is protected';
            END IF;
            IF TG_OP = 'INSERT' THEN
                IF NEW.status <> 'started' OR NEW.completed_at IS NOT NULL
                   OR NEW.error_code IS NOT NULL OR NEW.error_message IS NOT NULL THEN
                    RAISE EXCEPTION 'parse runs must start without terminal fields';
                END IF;
                RETURN NEW;
            END IF;
            IF OLD.status <> 'started' OR NEW.status NOT IN ('completed','failed','interrupted')
               OR NEW.completed_at IS NULL OR NEW.completed_at < OLD.started_at
               OR NEW.parse_run_id IS DISTINCT FROM OLD.parse_run_id
               OR NEW.document_id IS DISTINCT FROM OLD.document_id
               OR NEW.parser_version IS DISTINCT FROM OLD.parser_version
               OR NEW.started_at IS DISTINCT FROM OLD.started_at THEN
                RAISE EXCEPTION 'invalid parse run transition';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(f"CREATE TRIGGER trg_resume_parse_run_guard BEFORE INSERT OR UPDATE OR DELETE ON {runs} FOR EACH ROW EXECUTE FUNCTION {_qualified('guard_resume_parse_run')}()")
    op.execute(f"""
        CREATE FUNCTION {_qualified('guard_candidate_fact')}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE owner_id uuid;
        DECLARE run_status text;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'candidate fact history is protected';
            END IF;
            SELECT d.candidate_id, r.status INTO owner_id, run_status
              FROM {runs} r JOIN {documents} d ON d.document_id = r.document_id
             WHERE r.parse_run_id = NEW.parse_run_id;
            IF owner_id IS NULL OR owner_id <> NEW.candidate_id OR run_status <> 'started'
               OR NEW.verification_status <> 'pending' OR NEW.supersedes_fact_id IS NOT NULL THEN
                RAISE EXCEPTION 'candidate fact owner, run, or status is invalid';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(f"CREATE TRIGGER trg_candidate_fact_guard BEFORE INSERT OR UPDATE OR DELETE ON {facts} FOR EACH ROW EXECUTE FUNCTION {_qualified('guard_candidate_fact')}()")
    op.execute(f"""
        CREATE FUNCTION {_qualified('guard_fact_evidence')}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE source_id uuid;
        DECLARE fact_owner uuid;
        DECLARE document_owner uuid;
        DECLARE run_status text;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'fact evidence history is protected';
            END IF;
            SELECT r.document_id, f.candidate_id, r.status INTO source_id, fact_owner, run_status
              FROM {facts} f JOIN {runs} r ON r.parse_run_id = f.parse_run_id
             WHERE f.fact_id = NEW.fact_id;
            SELECT d.candidate_id INTO document_owner FROM {documents} d
             WHERE d.document_id = NEW.document_id;
            IF source_id IS NULL OR source_id <> NEW.document_id OR fact_owner <> document_owner
               OR run_status <> 'started' THEN
                RAISE EXCEPTION 'fact evidence source provenance is invalid';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(f"CREATE TRIGGER trg_fact_evidence_guard BEFORE INSERT OR UPDATE OR DELETE ON {evidence} FOR EACH ROW EXECUTE FUNCTION {_qualified('guard_fact_evidence')}()")
    for table in (runs, facts, evidence):
        op.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table} FROM PUBLIC, ajh_runtime")
        op.execute(f"GRANT SELECT, INSERT ON TABLE {table} TO ajh_runtime")
    op.execute(f"GRANT UPDATE (status, completed_at, error_code) ON TABLE {runs} TO ajh_runtime")
    for function in ("guard_resume_parse_run", "guard_candidate_fact", "guard_fact_evidence"):
        op.execute(f"REVOKE EXECUTE ON FUNCTION {_qualified(function)}() FROM PUBLIC")


def downgrade() -> None:
    for table, function in (
        ("fact_evidence", "guard_fact_evidence"),
        ("candidate_fact", "guard_candidate_fact"),
        ("resume_parse_run", "guard_resume_parse_run"),
    ):
        op.execute(f"DROP TRIGGER trg_{table}_guard ON {_qualified(table)}")
        op.execute(f"DROP FUNCTION {_qualified(function)}()")
        op.drop_table(table)
