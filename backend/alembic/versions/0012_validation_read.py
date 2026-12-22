"""Expose the latest source revision of a current, candidate-owned saved job."""

from alembic import op

revision = "0012_validation_read"
down_revision = "0011_public_job_sources"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    schema = connection.dialect.identifier_preparer.quote_schema(
        connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    )
    op.execute(f"""
        CREATE FUNCTION {schema}.validation_listing_context(p_user uuid,p_candidate uuid,p_job uuid)
        RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,{schema},pg_temp AS $$
        DECLARE context jsonb; saved jsonb;
        BEGIN
            PERFORM discovery_guard(p_user,p_candidate);
            context := discovery_current_context(p_candidate);
            SELECT n.observed_metadata || jsonb_build_object(
                'job_id',j.job_id,'listing_status',j.listing_status,'source_key',s.source_key,
                'source_status',l.source_status,'retrieved_at',n.observed_at,'description',n.source_description,
                'is_current',true,'posting_id',l.external_job_id,'listing_revision',l.listing_hash
            ) INTO saved
            FROM discovery_query q
            JOIN workflow_run w USING(workflow_run_id)
            JOIN discovery_query_listing o USING(query_id)
            JOIN job_source_listing l USING(listing_id)
            JOIN job j USING(job_id)
            JOIN job_source s ON s.source_id=l.source_id
            JOIN job_listing_snapshot n ON n.listing_snapshot_id=o.listing_snapshot_id
            WHERE j.job_id=p_job AND q.candidate_id=p_candidate AND w.candidate_id=p_candidate
              AND w.workflow_type='job_discovery' AND w.status IN ('completed','partial')
              AND w.discovery_context=context
            ORDER BY (n.content_hash=l.listing_hash) DESC NULLS LAST,n.observed_at DESC,
                     w.started_at DESC,n.listing_snapshot_id DESC
            LIMIT 1;
            RETURN saved;
        END $$;
        REVOKE ALL ON FUNCTION {schema}.validation_listing_context(uuid,uuid,uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION {schema}.validation_listing_context(uuid,uuid,uuid) TO ajh_runtime;
    """)


def downgrade():
    op.execute("DROP FUNCTION validation_listing_context(uuid,uuid,uuid)")
