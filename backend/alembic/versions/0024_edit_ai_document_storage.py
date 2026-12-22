"""Allow candidates to update their saved document-storage preference."""

from alembic import op
from sqlalchemy import text

revision = "0024_edit_ai_document_storage"
down_revision = "0023_application_availability"
branch_labels = None
depends_on = None

_PRIOR = """IF privacy.allow_profile_processing = (data->>'allow_profile_processing')::boolean THEN
                        RETURN ai_settings(p_user, p_candidate, 'read', '{}'::jsonb);
                    END IF;
                    UPDATE candidate_privacy_setting SET allow_profile_processing = (data->>'allow_profile_processing')::boolean,
                        updated_at = statement_timestamp() WHERE candidate_id = p_candidate RETURNING * INTO privacy;"""
_EDITABLE = """IF data ? 'allow_document_storage'
                       AND jsonb_typeof(data->'allow_document_storage') IS DISTINCT FROM 'boolean' THEN
                        RAISE EXCEPTION 'ai_privacy_choices_required';
                    END IF;
                    IF privacy.allow_profile_processing = (data->>'allow_profile_processing')::boolean
                       AND privacy.allow_document_storage =
                           coalesce((data->>'allow_document_storage')::boolean, privacy.allow_document_storage) THEN
                        RETURN ai_settings(p_user, p_candidate, 'read', '{}'::jsonb);
                    END IF;
                    UPDATE candidate_privacy_setting
                    SET allow_profile_processing = (data->>'allow_profile_processing')::boolean,
                        allow_document_storage = coalesce((data->>'allow_document_storage')::boolean, privacy.allow_document_storage),
                        updated_at = statement_timestamp()
                    WHERE candidate_id = p_candidate RETURNING * INTO privacy;"""


def _replace(old, new):
    bind = op.get_bind()
    schema = bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))
    signature = f"{schema}.ai_settings(uuid,uuid,text,jsonb)"
    sql = bind.scalar(text("SELECT pg_get_functiondef(CAST(:name AS regprocedure))"), {"name": signature})
    if sql.count(old) != 1:
        raise RuntimeError("Unexpected predecessor for candidate AI settings")
    bind.exec_driver_sql(sql.replace(old, new), execution_options={"no_parameters": True})


def upgrade():
    _replace(_PRIOR, _EDITABLE)


def downgrade():
    _replace(_EDITABLE, _PRIOR)
