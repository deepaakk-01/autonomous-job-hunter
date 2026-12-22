"""Persist candidate-scoped advisory role suggestions and evidence."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008_role_suggestions"
down_revision = "0007_role_profile_version"
branch_labels = None
depends_on = None


def _schema():
    bind = op.get_bind()
    name = bind.scalar(sa.text("SELECT current_schema()"))
    if not name:
        raise RuntimeError("No migration schema selected")
    return bind.dialect.identifier_preparer.quote(name)


def upgrade():
    s = _schema()
    op.execute(f"""
        CREATE FUNCTION {s}.valid_role_search_terms(terms jsonb) RETURNS boolean
        LANGUAGE sql IMMUTABLE STRICT SET search_path = pg_catalog AS $$
        SELECT CASE WHEN jsonb_typeof(terms) <> 'array' THEN false
        WHEN jsonb_array_length(terms) NOT BETWEEN 1 AND 6 THEN false
        ELSE (
            SELECT bool_and(jsonb_typeof(term) = 'string' AND length(phrase) BETWEEN 1 AND 160)
                   AND count(*) = count(DISTINCT lower(phrase))
            FROM jsonb_array_elements(terms) AS item(term)
            CROSS JOIN LATERAL (
                SELECT btrim(regexp_replace(item.term #>> '{{}}', '[[:space:]]+', ' ', 'g')) AS phrase
            ) AS normalized
        ) END
        $$;
        REVOKE ALL ON FUNCTION {s}.valid_role_search_terms(jsonb) FROM PUBLIC;
    """)
    op.create_table(
        "role_suggestion",
        sa.Column("role_id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("candidate_id", sa.Uuid(), nullable=False),
        sa.Column("based_on_profile_version", sa.Integer(), nullable=False),
        sa.Column("role_title", sa.String(255), nullable=False),
        sa.Column("suggested_search_terms", JSONB(), nullable=False),
        sa.Column("reasoning", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Numeric(5, 4), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(
            ["candidate_id"], ["candidate_profile.candidate_id"], name="fk_role_suggestion_candidate", ondelete="RESTRICT",
        ),
        sa.CheckConstraint("confidence BETWEEN 0 AND 1", name="ck_role_suggestion_confidence"),
        sa.CheckConstraint(f"{s}.valid_role_search_terms(suggested_search_terms)", name="ck_role_suggestion_search_terms"),
    )
    op.create_index(
        "ix_role_suggestion_candidate_version_status", "role_suggestion",
        ["candidate_id", "based_on_profile_version", "status"],
    )
    op.create_index(
        "ix_role_suggestion_candidate_created_at", "role_suggestion", ["candidate_id", sa.text("created_at DESC")],
    )
    op.create_table(
        "role_suggestion_evidence",
        sa.Column("role_id", sa.Uuid(), primary_key=True),
        sa.Column("fact_id", sa.Uuid(), primary_key=True),
        sa.Column("evidence_reason", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["role_id"], ["role_suggestion.role_id"], name="fk_role_evidence_role", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["fact_id"], ["candidate_fact.fact_id"], name="fk_role_evidence_fact", ondelete="RESTRICT"),
    )
    op.create_index("ix_role_suggestion_evidence_fact_role", "role_suggestion_evidence", ["fact_id", "role_id"])
    op.execute(f"""
        CREATE FUNCTION {s}.guard_role_evidence() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT FROM {s}.role_suggestion AS role
                JOIN {s}.candidate_profile AS p USING (candidate_id)
                JOIN {s}.candidate_fact AS f ON f.candidate_id = role.candidate_id
                JOIN {s}.resume_parse_run AS r USING (parse_run_id)
                JOIN {s}.candidate_document AS d USING (document_id)
                WHERE role.role_id = NEW.role_id AND f.fact_id = NEW.fact_id
                  AND role.based_on_profile_version = p.profile_version
                  AND f.verification_status = 'confirmed' AND r.status = 'completed'
                  AND d.is_current_master AND d.candidate_id = role.candidate_id
                  AND NOT EXISTS (SELECT FROM {s}.candidate_fact child WHERE child.supersedes_fact_id = f.fact_id)
            ) THEN
                RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'role evidence is not eligible';
            END IF;
            RETURN NEW;
        END $$;
        REVOKE ALL ON FUNCTION {s}.guard_role_evidence() FROM PUBLIC;
        CREATE TRIGGER trg_guard_role_evidence BEFORE INSERT OR UPDATE ON {s}.role_suggestion_evidence
        FOR EACH ROW EXECUTE FUNCTION {s}.guard_role_evidence();
    """)
    op.execute(f"""
        CREATE FUNCTION {s}.persist_role_suggestions(
            p_user uuid, p_candidate uuid, p_master uuid, p_version integer, p_roles jsonb
        ) RETURNS void
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE actual_version integer;
        DECLARE actual_master uuid;
        DECLARE suggestion jsonb;
        DECLARE new_role uuid;
        BEGIN
            SELECT profile_version INTO actual_version FROM {s}.candidate_profile
            WHERE user_id = p_user AND candidate_id = p_candidate FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'candidate is unavailable';
            END IF;
            SELECT document_id INTO actual_master FROM {s}.candidate_document
            WHERE candidate_id = p_candidate AND is_current_master;
            IF actual_master IS NULL OR actual_master IS DISTINCT FROM p_master
               OR actual_version IS DISTINCT FROM p_version THEN
                RAISE EXCEPTION USING ERRCODE = '55000', MESSAGE = 'role profile is stale';
            END IF;
            IF EXISTS (
                SELECT FROM {s}.role_suggestion
                WHERE candidate_id = p_candidate AND based_on_profile_version = p_version
            ) THEN
                RAISE EXCEPTION USING ERRCODE = '23505', MESSAGE = 'roles already exist for profile version';
            END IF;
            IF jsonb_typeof(p_roles) IS DISTINCT FROM 'array' THEN
                RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'invalid role batch';
            END IF;
            IF jsonb_array_length(p_roles) NOT BETWEEN 1 AND 5 THEN
                RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'invalid role batch size';
            END IF;
            IF EXISTS (
                SELECT FROM jsonb_array_elements(p_roles) AS items(role)
                GROUP BY lower(btrim(role->>'role_title')) HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'duplicate role titles';
            END IF;
            FOR suggestion IN SELECT value FROM jsonb_array_elements(p_roles) LOOP
                IF jsonb_typeof(suggestion->'evidence') IS DISTINCT FROM 'array'
                   OR jsonb_typeof(suggestion->'confidence') IS DISTINCT FROM 'number'
                   OR NULLIF(btrim(suggestion->>'role_title'), '') IS NULL
                   OR NULLIF(btrim(suggestion->>'reasoning'), '') IS NULL THEN
                    RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'invalid role suggestion';
                END IF;
                IF jsonb_array_length(suggestion->'evidence') NOT BETWEEN 1 AND 5
                   OR (suggestion->>'confidence')::numeric NOT BETWEEN 0 AND 1 THEN
                    RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'invalid role evidence or confidence';
                END IF;
                INSERT INTO {s}.role_suggestion
                    (candidate_id, based_on_profile_version, role_title, suggested_search_terms, reasoning, confidence, status)
                VALUES (p_candidate, p_version, suggestion->>'role_title',
                        suggestion->'search_terms', suggestion->>'reasoning',
                        (suggestion->>'confidence')::numeric, 'suggested') RETURNING role_id INTO new_role;
                INSERT INTO {s}.role_suggestion_evidence (role_id, fact_id, evidence_reason)
                SELECT new_role, item.fact_id, NULLIF(btrim(item.evidence_reason), '')
                FROM jsonb_to_recordset(suggestion->'evidence') AS item(fact_id uuid, evidence_reason text);
            END LOOP;
        END $$;
        REVOKE ALL ON FUNCTION {s}.persist_role_suggestions(uuid, uuid, uuid, integer, jsonb) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION {s}.persist_role_suggestions(uuid, uuid, uuid, integer, jsonb) TO ajh_runtime;
        REVOKE ALL ON TABLE {s}.role_suggestion, {s}.role_suggestion_evidence FROM PUBLIC, ajh_runtime;
        GRANT SELECT ON TABLE {s}.role_suggestion, {s}.role_suggestion_evidence TO ajh_runtime;
    """)


def downgrade():
    s = _schema()
    op.execute(f"DROP FUNCTION {s}.persist_role_suggestions(uuid, uuid, uuid, integer, jsonb)")
    op.drop_table("role_suggestion_evidence")
    op.execute(f"DROP FUNCTION {s}.guard_role_evidence()")
    op.drop_table("role_suggestion")
    op.execute(f"DROP FUNCTION {s}.valid_role_search_terms(jsonb)")
