"""Store owned selection state and protect removed packages from stale approval."""

from alembic import op
from sqlalchemy import text

revision = "0022_hunt_selection"
down_revision = "0021_hunt_memory"
branch_labels = None
depends_on = None

_OLD = "IF owned.application_id IS NULL THEN RAISE EXCEPTION 'Application selection changed' USING ERRCODE='P0002'; END IF;"
_NEW = (
    "IF owned.application_id IS NULL OR EXISTS (SELECT FROM hunt_search_posting "
    "WHERE candidate_id=p_candidate AND data->>'application_id'=owned.application_id::text "
    "AND data->>'selection_origin'='removed') THEN "
    "RAISE EXCEPTION 'Application selection changed' USING ERRCODE='P0002'; END IF;"
)
_EXPIRED = "coalesce((s.snapshot_data->>'expires_at')::timestamptz<=statement_timestamp(),false)"
_REMOVED = ("EXISTS (SELECT FROM hunt_search_posting WHERE candidate_id=p_candidate "
            "AND data->>'application_id'=a.application_id::text AND data->>'selection_origin'='removed')")


def _switch(bind, schema, reverse=False):
    for signature, changes in (
        ("application_package_approve(uuid,uuid,jsonb)", ((_OLD, _NEW),)),
        ("application_package_versions(uuid,uuid,uuid,uuid,text,integer)", (
            (f"{_EXPIRED} AS source_expired,", f"{_EXPIRED} AS source_expired, {_REMOVED} AS selection_removed,"),
            (f"THEN NOT {_EXPIRED} AND s.snapshot_id=latest.snapshot_id",
             f"THEN NOT {_EXPIRED} AND NOT {_REMOVED} AND s.snapshot_id=latest.snapshot_id"),
            (f"THEN {_EXPIRED} OR s.snapshot_id<>latest.snapshot_id",
             f"THEN {_EXPIRED} OR {_REMOVED} OR s.snapshot_id<>latest.snapshot_id"),
        )),
    ):
        sql = bind.scalar(text("SELECT pg_get_functiondef(CAST(:name AS regprocedure))"), {"name": f"{schema}.{signature}"})
        for old, new in changes:
            if reverse:
                old, new = new, old
            if sql.count(old) != 1:
                raise RuntimeError(f"Unexpected predecessor body for {signature}")
            sql = sql.replace(old, new)
        bind.exec_driver_sql(sql, execution_options={"no_parameters": True})


def upgrade():
    bind = op.get_bind()
    schema = bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))
    bind.exec_driver_sql(f"""
    CREATE FUNCTION {schema}.hunt_selection(p_user uuid,p_candidate uuid,p_action text,p_data jsonb)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,{schema},pg_temp AS $fn$
    DECLARE entry hunt_search_posting;
    DECLARE owned application;
    DECLARE choice text := p_data->>'key';
    DECLARE output jsonb;
    DECLARE selected_origin text;
    BEGIN
      IF NOT EXISTS (SELECT FROM candidate_profile WHERE candidate_id=p_candidate AND user_id=p_user)
      THEN RETURN NULL; END IF;
      IF p_action='queue' THEN
        SELECT coalesce(jsonb_agg(to_jsonb(p) ORDER BY updated_at DESC),'[]'::jsonb) INTO output
        FROM (SELECT posting_key,data->>'selection_origin' AS origin,data->>'selection_status' AS status,
          data->>'application_id' AS application_id,data->>'selection_reason' AS reason,
          data->'listing'->>'job_title' AS title,data->'listing'->>'company_name' AS employer,
          data->'listing'->>'source_url' AS url,updated_at FROM hunt_search_posting
          WHERE candidate_id=p_candidate AND data->>'selection_origin' IN ('manual','automatic')
          ORDER BY updated_at DESC LIMIT 250) p;
        RETURN output;
      END IF;
      IF p_action IN ('set','remove') THEN
        PERFORM FROM candidate_profile WHERE candidate_id=p_candidate FOR UPDATE;
      END IF;
      SELECT * INTO entry FROM hunt_search_posting WHERE candidate_id=p_candidate AND posting_key=choice;
      IF NOT FOUND THEN RETURN NULL; END IF;
      IF p_action='check' THEN
        UPDATE hunt_search_posting SET data=data || jsonb_build_object('check',p_data->'check')
          WHERE candidate_id=p_candidate AND posting_key=choice;
        RETURN jsonb_build_object('saved',true);
      END IF;
      SELECT a.* INTO owned FROM application a JOIN job j USING(job_id)
        WHERE a.candidate_id=p_candidate AND (j.canonical_key=choice OR
          a.application_id::text=entry.data->>'application_id') LIMIT 1;
      IF p_action='get' THEN
        RETURN entry.data || jsonb_build_object('existing_application_id',owned.application_id,
          'existing_status',owned.preparation_status);
      ELSIF p_action='remove' THEN
        IF entry.data->>'selection_origin' NOT IN ('manual','automatic')
          OR entry.data->>'selection_origin' IS NULL THEN RETURN NULL; END IF;
        IF owned.preparation_status='manual_handoff' OR owned.submitted_at IS NOT NULL THEN
          RETURN jsonb_build_object('error','selection_already_approved');
        END IF;
        UPDATE hunt_search_posting SET data=data || jsonb_build_object('selection_origin','removed'),
          updated_at=statement_timestamp() WHERE candidate_id=p_candidate AND posting_key=choice;
        RETURN jsonb_build_object('removed',true);
      ELSIF p_action='set' THEN
        selected_origin := p_data->>'origin';
        IF selected_origin NOT IN ('automatic','manual') OR selected_origin IS NULL THEN RETURN NULL; END IF;
        IF selected_origin='automatic' AND entry.data->>'selection_origin' IN ('manual','removed') THEN RETURN NULL; END IF;
        IF entry.data->>'selection_origin' IN ('manual','automatic') THEN
          selected_origin := entry.data->>'selection_origin';
        END IF;
        UPDATE hunt_search_posting SET data=data || jsonb_build_object('selection_origin',selected_origin,
          'application_id',owned.application_id,'selection_status',
          CASE WHEN owned.application_id IS NOT NULL THEN 'prepared' ELSE 'pending' END,
          'selection_reason',left(p_data->>'reason',400)),updated_at=statement_timestamp()
          WHERE candidate_id=p_candidate AND posting_key=choice;
        RETURN jsonb_build_object('origin',selected_origin,'application_id',owned.application_id,
          'status',CASE WHEN owned.application_id IS NOT NULL THEN 'prepared' ELSE 'pending' END);
      END IF;
      RAISE EXCEPTION 'invalid_hunt_selection_action';
    END $fn$;
    REVOKE ALL ON FUNCTION {schema}.hunt_selection(uuid,uuid,text,jsonb) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {schema}.hunt_selection(uuid,uuid,text,jsonb) TO ajh_runtime;
    """, execution_options={"no_parameters": True})
    _switch(bind, schema)


def downgrade():
    bind = op.get_bind()
    schema = bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))
    _switch(bind, schema, True)
    op.execute("DROP FUNCTION hunt_selection(uuid,uuid,text,jsonb)")
