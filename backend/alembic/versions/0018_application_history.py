"""Read exact immutable application versions and retire legacy drafts from approval."""

from alembic import op
from sqlalchemy import text

revision = "0018_application_history"
down_revision = "0017_application_tailoring"
branch_labels = None
depends_on = None

_OLD = "IF package.snapshot_id IS DISTINCT FROM (item->>'snapshot_id')::uuid"
_NEW = "IF package.snapshot_data->>'template_version' IS DISTINCT FROM 'engineering-a4-v3'\n           OR package.snapshot_id IS DISTINCT FROM (item->>'snapshot_id')::uuid"


def _schema():
    bind = op.get_bind()
    return bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))


def _approval(schema, before, after):
    bind = op.get_bind()
    definition = bind.scalar(text("SELECT pg_get_functiondef(CAST(:name AS regprocedure))"),
                             {"name": f"{schema}.application_package_approve(uuid,uuid,jsonb)"})
    if definition.count(before) != 1:
        raise RuntimeError("Unexpected application approval function")
    bind.exec_driver_sql(definition.replace(before, after), execution_options={"no_parameters": True})


def upgrade():
    schema = _schema()
    op.get_bind().exec_driver_sql(f"""
    CREATE FUNCTION {schema}.application_package_versions(
        p_user uuid,p_candidate uuid,p_application uuid,p_snapshot uuid,p_collection text,p_offset integer
    ) RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path=pg_catalog,{schema},pg_temp AS $$
    DECLARE result jsonb;
    BEGIN
        PERFORM discovery_guard(p_user,p_candidate);
        SELECT coalesce(jsonb_agg(to_jsonb(card) ORDER BY generated_at DESC,snapshot_id),'[]') INTO result
        FROM (
          SELECT a.application_id,a.job_id,a.preparation_status,a.submitted_at,a.updated_at,
                 s.snapshot_id,s.snapshot_version,s.snapshot_hash,s.created_at AS generated_at,
                 (s.snapshot_id=latest.snapshot_id) AS is_latest,
                 CASE WHEN p_snapshot IS NOT NULL THEN s.snapshot_data ELSE s.snapshot_data-'files' END AS package,
                 EXISTS (SELECT FROM candidate_document d WHERE d.candidate_id=p_candidate AND d.is_current_master
                         AND d.document_id::text=s.snapshot_data->>'master_id')
                 AND s.snapshot_data->>'profile_version'=
                     (SELECT profile_version::text FROM candidate_profile WHERE candidate_id=p_candidate) AS current_resume
          FROM application a
          JOIN application_snapshot s ON s.application_id=a.application_id
          CROSS JOIN LATERAL (SELECT snapshot_id FROM application_snapshot
                               WHERE application_id=a.application_id ORDER BY snapshot_version DESC LIMIT 1) latest
          WHERE a.candidate_id=p_candidate AND
            CASE WHEN p_snapshot IS NOT NULL THEN a.application_id=p_application AND s.snapshot_id=p_snapshot
                 WHEN p_collection='current' THEN s.snapshot_id=latest.snapshot_id
                    AND s.snapshot_data->>'template_version'='engineering-a4-v3'
                 WHEN p_collection='history' THEN s.snapshot_id<>latest.snapshot_id
                    OR s.snapshot_data->>'template_version' IS DISTINCT FROM 'engineering-a4-v3'
                 ELSE false END
          ORDER BY s.created_at DESC,s.snapshot_id LIMIT 25 OFFSET greatest(p_offset,0)
        ) card;
        RETURN result;
    END $$;
    REVOKE ALL ON FUNCTION {schema}.application_package_versions(uuid,uuid,uuid,uuid,text,integer) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {schema}.application_package_versions(uuid,uuid,uuid,uuid,text,integer) TO ajh_runtime;
    """, execution_options={"no_parameters": True})
    _approval(schema, _OLD, _NEW)


def downgrade():
    schema = _schema()
    _approval(schema, _NEW, _OLD)
    op.execute(f"DROP FUNCTION {schema}.application_package_versions(uuid,uuid,uuid,uuid,text,integer)")
