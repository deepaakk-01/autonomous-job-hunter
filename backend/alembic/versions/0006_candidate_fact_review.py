"""Add audited candidate fact review and narrow status transitions.

Revision ID: 0006_candidate_fact_review
Revises: 0005_resume_fact_evidence
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0006_candidate_fact_review"
down_revision: Union[str, Sequence[str], None] = "0005_resume_fact_evidence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _qualified(name: str) -> str:
    bind = op.get_bind()
    schema = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    if not schema:
        raise RuntimeError("No current PostgreSQL schema is selected")
    quote = bind.dialect.identifier_preparer.quote
    return f"{quote(schema)}.{quote(name)}"


def _schema() -> str:
    bind = op.get_bind()
    schema = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    if not schema:
        raise RuntimeError("No current PostgreSQL schema is selected")
    return bind.dialect.identifier_preparer.quote(schema)


def _fact_guard(*, review_enabled: bool) -> str:
    facts = _qualified("candidate_fact")
    runs = _qualified("resume_parse_run")
    documents = _qualified("candidate_document")
    reviews = _qualified("candidate_fact_review") if review_enabled else None
    if review_enabled:
        update_branch = f"""
            IF TG_OP = 'UPDATE' THEN
                IF current_user <> 'ajh_migrator' OR OLD.verification_status <> 'pending'
                   OR NEW.verification_status NOT IN ('confirmed', 'rejected')
                   OR NEW.fact_id IS DISTINCT FROM OLD.fact_id
                   OR NEW.candidate_id IS DISTINCT FROM OLD.candidate_id
                   OR NEW.parse_run_id IS DISTINCT FROM OLD.parse_run_id
                   OR NEW.supersedes_fact_id IS DISTINCT FROM OLD.supersedes_fact_id
                   OR NEW.fact_type IS DISTINCT FROM OLD.fact_type
                   OR NEW.fact_value IS DISTINCT FROM OLD.fact_value
                   OR NEW.created_at IS DISTINCT FROM OLD.created_at
                   OR NOT EXISTS (
                       SELECT 1 FROM {reviews} v WHERE v.fact_id = OLD.fact_id
                         AND v.action = CASE NEW.verification_status
                             WHEN 'confirmed' THEN 'confirm' ELSE 'reject' END
                   ) THEN
                    RAISE EXCEPTION 'candidate fact history is protected';
                END IF;
                RETURN NEW;
            END IF;
        """
        insert_condition = f"""
            IF NEW.supersedes_fact_id IS NULL THEN
                IF run_status <> 'started' THEN
                    RAISE EXCEPTION 'new extraction requires an active run';
                END IF;
            ELSIF current_user <> 'ajh_migrator' OR run_status <> 'completed'
                OR NOT EXISTS (
                    SELECT 1 FROM {facts} source_fact WHERE source_fact.fact_id = NEW.supersedes_fact_id
                      AND source_fact.candidate_id = NEW.candidate_id
                      AND source_fact.parse_run_id = NEW.parse_run_id
                      AND source_fact.fact_type = NEW.fact_type
                ) THEN
                RAISE EXCEPTION 'corrected fact provenance is invalid';
            END IF;
        """
    else:
        update_branch = ""
        insert_condition = "IF NEW.supersedes_fact_id IS NOT NULL OR run_status <> 'started' THEN RAISE EXCEPTION 'candidate fact owner, run, or status is invalid'; END IF;"
    return f"""
        CREATE OR REPLACE FUNCTION {_qualified('guard_candidate_fact')}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE owner_id uuid;
        DECLARE run_status text;
        BEGIN
            {update_branch}
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'candidate fact history is protected';
            END IF;
            SELECT d.candidate_id, r.status INTO owner_id, run_status
              FROM {runs} r JOIN {documents} d ON d.document_id = r.document_id
             WHERE r.parse_run_id = NEW.parse_run_id;
            IF owner_id IS NULL OR owner_id <> NEW.candidate_id
               OR NEW.verification_status <> 'pending' THEN
                RAISE EXCEPTION 'candidate fact owner or status is invalid';
            END IF;
            {insert_condition}
            RETURN NEW;
        END $$
    """


def upgrade() -> None:
    op.create_table(
        "candidate_fact_review",
        sa.Column("review_id", sa.Uuid(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("fact_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("reviewed_by_user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("resulting_fact_id", sa.Uuid(as_uuid=True)),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("previous_value", JSONB()),
        sa.Column("new_value", JSONB()),
        sa.Column("review_note", sa.Text()),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("action IN ('confirm', 'correct', 'reject')", name="ck_candidate_fact_review_action"),
        sa.CheckConstraint("(action = 'correct' AND resulting_fact_id IS NOT NULL) OR (action <> 'correct' AND resulting_fact_id IS NULL)", name="ck_candidate_fact_review_resulting_fact"),
        sa.ForeignKeyConstraint(["fact_id"], ["candidate_fact.fact_id"], name="fk_candidate_fact_review_fact", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["user_account.user_id"], name="fk_candidate_fact_review_user", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["resulting_fact_id"], ["candidate_fact.fact_id"], name="fk_candidate_fact_review_result", ondelete="RESTRICT"),
    )
    op.create_index("ix_candidate_fact_review_fact_reviewed_at", "candidate_fact_review", ["fact_id", sa.text("reviewed_at DESC")])
    op.create_index("ix_candidate_fact_review_user_reviewed_at", "candidate_fact_review", ["reviewed_by_user_id", sa.text("reviewed_at DESC")])
    op.create_index("ix_candidate_fact_review_resulting_fact", "candidate_fact_review", ["resulting_fact_id"])
    op.execute(_fact_guard(review_enabled=True))

    reviews = _qualified("candidate_fact_review")
    facts = _qualified("candidate_fact")
    runs = _qualified("resume_parse_run")
    documents = _qualified("candidate_document")
    profiles = _qualified("candidate_profile")
    op.execute(f"""
        CREATE FUNCTION {_qualified('guard_candidate_fact_review')}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE owner_id uuid;
        DECLARE source_id uuid;
        DECLARE old_run uuid;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'candidate fact review history is protected';
            END IF;
            SELECT p.user_id, f.parse_run_id INTO owner_id, old_run
              FROM {facts} f JOIN {profiles} p ON p.candidate_id = f.candidate_id
             WHERE f.fact_id = NEW.fact_id;
            IF owner_id IS NULL OR owner_id <> NEW.reviewed_by_user_id THEN
                RAISE EXCEPTION 'review actor does not own fact';
            END IF;
            IF NEW.action = 'correct' THEN
                SELECT f.supersedes_fact_id, f.parse_run_id INTO source_id, old_run
                  FROM {facts} f WHERE f.fact_id = NEW.resulting_fact_id;
                IF source_id IS DISTINCT FROM NEW.fact_id OR old_run IS NULL OR
                   old_run <> (SELECT parse_run_id FROM {facts} WHERE fact_id = NEW.fact_id) THEN
                    RAISE EXCEPTION 'correction result provenance is invalid';
                END IF;
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute(f"CREATE TRIGGER trg_candidate_fact_review_guard BEFORE INSERT OR UPDATE OR DELETE ON {reviews} FOR EACH ROW EXECUTE FUNCTION {_qualified('guard_candidate_fact_review')}()")
    # Only this owner-run function may write review history or change status.
    op.execute(f"""
        CREATE FUNCTION {_qualified('review_candidate_fact')}(
            p_fact_id uuid, p_user_id uuid, p_action text, p_new_value jsonb, p_note text
        ) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, {_schema()} AS $$
        DECLARE v_candidate_id uuid;
        DECLARE v_actor uuid;
        DECLARE v_fact {facts}%ROWTYPE;
        DECLARE v_review_id uuid;
        DECLARE v_result_id uuid;
        BEGIN
            IF p_action NOT IN ('confirm', 'correct', 'reject') THEN
                RAISE EXCEPTION 'unsupported review action';
            END IF;
            SELECT candidate_id INTO v_candidate_id FROM {facts} WHERE fact_id = p_fact_id;
            IF v_candidate_id IS NULL THEN RAISE EXCEPTION 'fact is unavailable'; END IF;
            SELECT user_id INTO v_actor FROM {profiles}
             WHERE candidate_id = v_candidate_id FOR UPDATE;
            IF v_actor IS NULL OR v_actor <> p_user_id THEN
                RAISE EXCEPTION 'fact is unavailable';
            END IF;
            SELECT f.* INTO v_fact FROM {facts} f WHERE f.fact_id = p_fact_id FOR UPDATE;
            IF v_fact.verification_status <> 'pending'
               OR EXISTS (SELECT 1 FROM {reviews} WHERE fact_id = p_fact_id)
               OR EXISTS (SELECT 1 FROM {facts} WHERE supersedes_fact_id = p_fact_id)
               OR NOT EXISTS (
                   SELECT 1 FROM {runs} r JOIN {documents} d ON d.document_id = r.document_id
                    WHERE r.parse_run_id = v_fact.parse_run_id AND r.status = 'completed'
                      AND d.candidate_id = v_candidate_id AND d.is_current_master
               ) THEN
                RAISE EXCEPTION 'fact is not eligible for review';
            END IF;
            IF p_action = 'correct' THEN
                IF p_new_value IS NULL THEN
                    RAISE EXCEPTION 'corrected value is invalid';
                END IF;
                IF v_fact.fact_type IN ('technical_skill','language','professional_link') THEN
                    IF jsonb_typeof(p_new_value) <> 'string' OR btrim(p_new_value #>> '{{}}') = '' THEN
                        RAISE EXCEPTION 'corrected scalar value is invalid';
                    END IF;
                ELSIF v_fact.fact_type IN ('education','employment_experience','project','certification') THEN
                    IF jsonb_typeof(p_new_value) <> 'object' THEN
                        RAISE EXCEPTION 'corrected record value is invalid';
                    END IF;
                    IF NOT p_new_value ? 'summary' OR NOT p_new_value ? 'details'
                       OR jsonb_typeof(p_new_value->'summary') <> 'string'
                       OR jsonb_typeof(p_new_value->'details') <> 'array'
                       OR (SELECT count(*) FROM jsonb_object_keys(p_new_value)) <> 2 THEN
                        RAISE EXCEPTION 'corrected record value is invalid';
                    END IF;
                    IF btrim(p_new_value->>'summary') = '' OR EXISTS (
                        SELECT 1 FROM jsonb_array_elements(p_new_value->'details') AS detail(value)
                         WHERE jsonb_typeof(detail.value) <> 'string'
                    ) THEN
                        RAISE EXCEPTION 'corrected record value is invalid';
                    END IF;
                ELSE
                    RAISE EXCEPTION 'fact category is unsupported';
                END IF;
                INSERT INTO {facts} (candidate_id, parse_run_id, supersedes_fact_id, fact_type, fact_value, verification_status)
                VALUES (v_candidate_id, v_fact.parse_run_id, p_fact_id, v_fact.fact_type, p_new_value, 'pending')
                RETURNING fact_id INTO v_result_id;
            ELSIF p_new_value IS NOT NULL THEN
                RAISE EXCEPTION 'new value is allowed only for corrections';
            END IF;
            INSERT INTO {reviews} (fact_id, reviewed_by_user_id, resulting_fact_id, action, previous_value, new_value, review_note)
            VALUES (p_fact_id, p_user_id, v_result_id, p_action, v_fact.fact_value, p_new_value, p_note)
            RETURNING review_id INTO v_review_id;
            IF p_action <> 'correct' THEN
                UPDATE {facts} SET verification_status = CASE p_action
                    WHEN 'confirm' THEN 'confirmed' ELSE 'rejected' END
                 WHERE fact_id = p_fact_id;
            END IF;
            RETURN v_review_id;
        END $$
    """)
    op.execute(f"REVOKE ALL PRIVILEGES ON TABLE {reviews} FROM PUBLIC, ajh_runtime")
    op.execute(f"GRANT SELECT ON TABLE {reviews} TO ajh_runtime")
    for function in ("guard_candidate_fact_review", "review_candidate_fact"):
        signature = "(uuid, uuid, text, jsonb, text)" if function == "review_candidate_fact" else "()"
        op.execute(f"REVOKE ALL ON FUNCTION {_qualified(function)}{signature} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_qualified('review_candidate_fact')}(uuid, uuid, text, jsonb, text) TO ajh_runtime")


def downgrade() -> None:
    reviews = _qualified("candidate_fact_review")
    op.execute(f"REVOKE ALL ON FUNCTION {_qualified('review_candidate_fact')}(uuid, uuid, text, jsonb, text) FROM ajh_runtime")
    op.execute(f"DROP FUNCTION {_qualified('review_candidate_fact')}(uuid, uuid, text, jsonb, text)")
    op.execute(f"DROP TRIGGER trg_candidate_fact_review_guard ON {reviews}")
    op.execute(f"DROP FUNCTION {_qualified('guard_candidate_fact_review')}()")
    op.execute(_fact_guard(review_enabled=False))
    op.drop_table("candidate_fact_review")
