"""Advance the profile version when the current master or eligible facts change."""
import sqlalchemy as sa
from alembic import op

revision = "0007_role_profile_version"
down_revision = "0006_candidate_fact_review"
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
        CREATE FUNCTION {s}.version_current_master_change() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF OLD.is_current_master = NEW.is_current_master THEN
                    RETURN NULL;
                END IF;
            ELSIF NOT NEW.is_current_master THEN
                RETURN NULL;
            END IF;

            -- A replacement demotes the prior master and inserts a new one.
            -- Count the new current row once, or the demotion if no master remains.
            IF NEW.is_current_master THEN
                IF NOT EXISTS (
                    SELECT FROM {s}.candidate_document AS d
                    WHERE d.document_id = NEW.document_id AND d.is_current_master
                ) THEN RETURN NULL; END IF;
            ELSIF EXISTS (
                SELECT FROM {s}.candidate_document AS d
                WHERE d.candidate_id = NEW.candidate_id AND d.is_current_master
            ) THEN RETURN NULL;
            END IF;

            UPDATE {s}.candidate_profile
            SET profile_version = profile_version + 1
            WHERE candidate_id = NEW.candidate_id;
            RETURN NULL;
        END $$;
        REVOKE ALL ON FUNCTION {s}.version_current_master_change() FROM PUBLIC;
        CREATE CONSTRAINT TRIGGER trg_version_current_master_change
        AFTER INSERT OR UPDATE OF is_current_master ON {s}.candidate_document
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION {s}.version_current_master_change();
    """)
    op.execute(f"""
        CREATE FUNCTION {s}.version_confirmed_fact_change() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE changed boolean;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                changed := (NEW.verification_status = 'confirmed') <> (OLD.verification_status = 'confirmed')
                    AND NOT EXISTS (SELECT FROM {s}.candidate_fact child WHERE child.supersedes_fact_id = NEW.fact_id);
            ELSE
                changed := NEW.verification_status = 'confirmed' OR EXISTS (
                    SELECT FROM {s}.candidate_fact source
                    WHERE source.fact_id = NEW.supersedes_fact_id
                      AND source.candidate_id = NEW.candidate_id AND source.parse_run_id = NEW.parse_run_id
                      AND source.verification_status = 'confirmed'
                );
            END IF;
            IF changed AND EXISTS (
                SELECT FROM {s}.resume_parse_run AS r JOIN {s}.candidate_document AS d USING (document_id)
                WHERE r.parse_run_id = NEW.parse_run_id AND r.status = 'completed'
                  AND d.candidate_id = NEW.candidate_id AND d.is_current_master
            ) THEN
                UPDATE {s}.candidate_profile
                SET profile_version = profile_version + 1
                WHERE candidate_id = NEW.candidate_id;
            END IF;
            RETURN NULL;
        END $$;
        REVOKE ALL ON FUNCTION {s}.version_confirmed_fact_change() FROM PUBLIC;
        CREATE TRIGGER trg_version_confirmed_fact_change
        AFTER INSERT OR UPDATE OF verification_status ON {s}.candidate_fact FOR EACH ROW
        EXECUTE FUNCTION {s}.version_confirmed_fact_change();
    """)


def downgrade():
    s = _schema()
    op.execute(f"DROP TRIGGER trg_version_confirmed_fact_change ON {s}.candidate_fact")
    op.execute(f"DROP FUNCTION {s}.version_confirmed_fact_change()")
    op.execute(f"DROP TRIGGER trg_version_current_master_change ON {s}.candidate_document")
    op.execute(f"DROP FUNCTION {s}.version_current_master_change()")
