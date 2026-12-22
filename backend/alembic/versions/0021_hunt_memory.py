"""Persist independent candidate search scopes and canonical discovery observations."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0021_hunt_memory"
down_revision = "0020_hunt_query_planning"
branch_labels = None
depends_on = None


def upgrade():
    for table, key, columns in (
        ("hunt_search_scope", "scope_key", (
            sa.Column("profile_version", sa.Integer(), nullable=False),
            sa.Column("track", sa.Text(), nullable=False),
            sa.Column("state", JSONB(), nullable=False),
            sa.CheckConstraint("track IN ('local','remote')"),
        )),
        ("hunt_search_posting", "posting_key", (
            sa.Column("data", JSONB(), nullable=False),
            sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
            sa.Column("content_changed", sa.DateTime(timezone=True)),
            sa.CheckConstraint("last_seen >= first_seen"),
        )),
        ("hunt_search_session", "session_key", (
            sa.Column("scopes", JSONB(), nullable=False),
            sa.Column("summary", JSONB(), nullable=False),
        )),
    ):
        op.create_table(
            table, sa.Column("candidate_id", sa.Uuid(), sa.ForeignKey("candidate_profile.candidate_id", ondelete="RESTRICT"),
                             primary_key=True),
            sa.Column(key, sa.Text(), primary_key=True),
            *columns,
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("statement_timestamp()")),
        )
        op.create_index(f"ix_{table}_candidate_time", table, ["candidate_id", "updated_at"])

    bind = op.get_bind()
    schema = bind.dialect.identifier_preparer.quote_schema(bind.scalar(sa.text("SELECT current_schema()")))
    bind.exec_driver_sql(f"""
    CREATE FUNCTION {schema}.hunt_memory(p_user uuid, p_candidate uuid, p_action text, p_data jsonb)
    RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, {schema}, pg_temp AS $fn$
    DECLARE version integer;
    DECLARE item jsonb;
    DECLARE result jsonb;
    DECLARE runs jsonb;
    BEGIN
      SELECT profile_version INTO version FROM candidate_profile
        WHERE candidate_id=p_candidate AND user_id=p_user;
      IF NOT FOUND THEN RETURN NULL; END IF;
      IF p_action='save' THEN
        IF version IS DISTINCT FROM (p_data->>'version')::integer THEN
          RETURN jsonb_build_object('error','profile_changed');
        END IF;
        IF octet_length(p_data::text)>5500000 OR jsonb_array_length(p_data->'scopes')>2
          OR jsonb_array_length(p_data->'postings')>250 THEN
          RAISE EXCEPTION 'invalid_hunt_memory';
        END IF;
        FOR item IN SELECT value FROM jsonb_array_elements(p_data->'postings') LOOP
          INSERT INTO hunt_search_posting(candidate_id,posting_key,data,first_seen,last_seen)
            VALUES(p_candidate,item->>'key',item->'data',statement_timestamp(),statement_timestamp())
          ON CONFLICT(candidate_id,posting_key) DO UPDATE SET
            data=excluded.data || (hunt_search_posting.data - ARRAY['listing','sources','content_hash','check','quality','aliases']),
            content_changed=CASE WHEN excluded.data->>'content_hash' IS DISTINCT FROM hunt_search_posting.data->>'content_hash'
              THEN statement_timestamp() ELSE hunt_search_posting.content_changed END,
            last_seen=statement_timestamp(), updated_at=statement_timestamp();
        END LOOP;
        FOR item IN SELECT value FROM jsonb_array_elements(p_data->'scopes') LOOP
          INSERT INTO hunt_search_scope(candidate_id,scope_key,profile_version,track,state)
            VALUES(p_candidate,item->>'key',version,item->>'track',item->'state')
          ON CONFLICT(candidate_id,scope_key) DO UPDATE SET state=excluded.state,updated_at=statement_timestamp();
        END LOOP;
        INSERT INTO hunt_search_session(candidate_id,session_key,scopes,summary)
          VALUES(p_candidate,p_data->>'session',p_data->'active',p_data->'summary');
        RETURN jsonb_build_object('saved',true);
      ELSIF p_action='summarize' THEN
        UPDATE hunt_search_session SET summary=summary || (p_data->'summary')
          WHERE candidate_id=p_candidate AND session_key=p_data->>'session';
        RETURN jsonb_build_object('saved',FOUND);
      ELSIF p_action='scopes' THEN
        SELECT jsonb_object_agg(scope_key,state) INTO result FROM hunt_search_scope
          WHERE candidate_id=p_candidate AND profile_version=version AND scope_key IN
          (SELECT value FROM jsonb_array_elements_text(p_data->'keys'));
        RETURN coalesce(result,'{{}}'::jsonb);
      ELSIF p_action='postings' THEN
        SELECT jsonb_object_agg(posting_key,
          data || jsonb_build_object('first_seen',first_seen,'last_seen',last_seen,'content_changed',content_changed))
          INTO result FROM hunt_search_posting WHERE candidate_id=p_candidate
          AND posting_key IN (SELECT value FROM jsonb_array_elements_text(p_data->'keys'));
        RETURN coalesce(result,'{{}}'::jsonb);
      ELSIF p_action='aliases' THEN
        SELECT jsonb_object_agg(alias,posting_key) INTO result
          FROM (SELECT DISTINCT ON (alias.value) alias.value AS alias,p.posting_key
            FROM hunt_search_posting p CROSS JOIN LATERAL jsonb_array_elements_text(p.data->'aliases') alias
            WHERE p.candidate_id=p_candidate
              AND alias.value IN (SELECT value FROM jsonb_array_elements_text(p_data->'keys'))
            ORDER BY alias.value,(p.posting_key LIKE 'posting-v1:%') DESC,p.first_seen,p.posting_key) matched;
        RETURN coalesce(result,'{{}}'::jsonb);
      ELSIF p_action='history' THEN
        SELECT coalesce(jsonb_agg(to_jsonb(h) ORDER BY updated_at DESC),'[]'::jsonb) INTO runs
          FROM (SELECT session_key,scopes,summary,updated_at FROM hunt_search_session
            WHERE candidate_id=p_candidate ORDER BY updated_at DESC,session_key DESC LIMIT 30) h;
        RETURN runs;
      ELSE
        RAISE EXCEPTION 'invalid_hunt_memory_action';
      END IF;
    END $fn$;
    REVOKE ALL ON FUNCTION {schema}.hunt_memory(uuid,uuid,text,jsonb) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {schema}.hunt_memory(uuid,uuid,text,jsonb) TO ajh_runtime;
    """, execution_options={"no_parameters": True})


def downgrade():
    op.execute("DROP FUNCTION hunt_memory(uuid,uuid,text,jsonb)")
    for table in ("hunt_search_session", "hunt_search_posting", "hunt_search_scope"):
        op.drop_table(table)
