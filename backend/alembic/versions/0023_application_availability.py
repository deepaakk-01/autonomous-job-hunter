"""Persist application availability and guard approval against confirmed closure."""

from alembic import op
from sqlalchemy import text

revision = "0023_application_availability"
down_revision = "0022_hunt_selection"
branch_labels = None
depends_on = None

_APPROVE = "IF owned.application_id IS NULL OR EXISTS (SELECT FROM hunt_search_posting "
_PLAN_GUARD = (
    "IF owned.application_id IS NULL OR EXISTS (SELECT FROM hunt_search_posting h JOIN job j "
    "ON j.canonical_key=h.posting_key WHERE j.job_id=owned.job_id AND h.candidate_id=p_candidate "
    "AND (h.data->'check'->>'application_status' IN ('closed','expired') "
    "OR (h.data#>>'{check,listing,expires_at}')::timestamptz <= statement_timestamp() "
    "OR (h.data#>>'{listing,expires_at}')::timestamptz <= statement_timestamp())) "
    "OR EXISTS (SELECT FROM hunt_search_posting "
)
_LOCK = "IF p_action IN ('set','remove') THEN"
_VERSIONS = "WHERE a.candidate_id=p_candidate AND"
_OWNED_VERSIONS = _VERSIONS + " (p_application IS NULL OR a.application_id=p_application) AND"
_SAVE = "IF p_action='save' THEN"
_SAVE_LOCK = """IF p_action='save' THEN
        SELECT profile_version INTO version FROM candidate_profile
          WHERE candidate_id=p_candidate AND user_id=p_user FOR UPDATE;
        IF NOT FOUND THEN RETURN NULL; END IF;"""
_POSTING_WRITE = "data=excluded.data || (hunt_search_posting.data - ARRAY['listing','sources','content_hash','check','quality','aliases']),"
_PRESERVE_CLOSURE = """data=excluded.data || (hunt_search_posting.data - ARRAY['listing','sources','content_hash','check','quality','aliases'])
              || CASE WHEN hunt_search_posting.data->'check'->>'application_status' IN ('closed','expired')
                 THEN jsonb_build_object('check',hunt_search_posting.data->'check') ELSE '{}'::jsonb END,"""
_CHECK = """WHERE candidate_id=p_candidate AND posting_key=choice;
        RETURN jsonb_build_object('saved',true);"""
_NEW_CHECK = """WHERE candidate_id=p_candidate AND posting_key=choice
          AND coalesce((data->'check'->>'at')::timestamptz,'-infinity') <= (p_data->'check'->>'at')::timestamptz
          AND NOT (coalesce(data->'check'->>'application_status','') IN ('closed','expired')
                   AND p_data->'check'->>'application_status'='unverified');
        RETURN jsonb_build_object('saved',FOUND);"""


def _apply(bind, schema, reverse=False):
    for signature, changes in (
        ("application_package_approve(uuid,uuid,jsonb)", ((_APPROVE, _PLAN_GUARD),)),
        ("application_package_versions(uuid,uuid,uuid,uuid,text,integer)", ((_VERSIONS, _OWNED_VERSIONS),)),
        ("hunt_selection(uuid,uuid,text,jsonb)", ((_LOCK, "IF p_action IN ('set','remove','check') THEN"), (_CHECK, _NEW_CHECK))),
        ("hunt_memory(uuid,uuid,text,jsonb)", ((_SAVE, _SAVE_LOCK), (_POSTING_WRITE, _PRESERVE_CLOSURE))),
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
    _apply(bind, schema)
    bind.exec_driver_sql(f"""
    CREATE FUNCTION {schema}.record_application_availability(
        p_user uuid, p_candidate uuid, p_application uuid, p_listing jsonb, p_check jsonb)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,{schema},pg_temp AS $fn$
    DECLARE identity text;
    BEGIN
      PERFORM discovery_guard(p_user,p_candidate);
      PERFORM FROM candidate_profile WHERE candidate_id=p_candidate FOR UPDATE;
      SELECT j.canonical_key INTO identity FROM application a JOIN job j USING(job_id)
        WHERE a.candidate_id=p_candidate AND a.application_id=p_application;
      IF identity IS NULL OR octet_length(p_listing::text)>28000 OR octet_length(p_check::text)>32000
         OR coalesce(p_check->>'application_status','') NOT IN ('open','closed','expired','unverified')
         OR p_check->>'at' IS NULL THEN RETURN NULL; END IF;
      INSERT INTO hunt_search_posting(candidate_id,posting_key,data,first_seen,last_seen)
        VALUES(p_candidate,identity,jsonb_build_object('listing',p_listing,'sources','[]'::jsonb,'aliases','[]'::jsonb,
          'quality',0,'check',p_check),statement_timestamp(),statement_timestamp())
      ON CONFLICT(candidate_id,posting_key) DO UPDATE SET data=hunt_search_posting.data || jsonb_build_object('check',p_check)
        WHERE coalesce((hunt_search_posting.data->'check'->>'at')::timestamptz,'-infinity') <= (p_check->>'at')::timestamptz
          AND NOT (coalesce(hunt_search_posting.data->'check'->>'application_status','') IN ('closed','expired')
                   AND p_check->>'application_status'='unverified');
      RETURN (SELECT data->'check' FROM hunt_search_posting WHERE candidate_id=p_candidate AND posting_key=identity);
    END $fn$;
    REVOKE ALL ON FUNCTION {schema}.record_application_availability(uuid,uuid,uuid,jsonb,jsonb) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {schema}.record_application_availability(uuid,uuid,uuid,jsonb,jsonb) TO ajh_runtime;
    """, execution_options={"no_parameters": True})


def downgrade():
    bind = op.get_bind()
    schema = bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))
    op.execute("DROP FUNCTION record_application_availability(uuid,uuid,uuid,jsonb,jsonb)")
    _apply(bind, schema, True)
