ALTER TABLE @SCHEMA@.workflow_run ADD COLUMN discovery_context jsonb,
    ADD CONSTRAINT ck_workflow_discovery_context CHECK (
        (workflow_type <> 'job_discovery' AND discovery_context IS NULL) OR
        (workflow_type = 'job_discovery' AND discovery_context IS NOT NULL
         AND jsonb_typeof(discovery_context) = 'object'
         AND discovery_context ?& ARRAY['profile_version','role_plan_digest']
         AND jsonb_typeof(discovery_context->'profile_version') = 'number'
         AND discovery_context->>'profile_version' ~ '^-?[0-9]+$'
         AND jsonb_typeof(discovery_context->'role_plan_digest') = 'string'
         AND discovery_context->>'role_plan_digest' ~ '^[0-9a-f]{64}$'
         AND status IN ('started','completed','partial','failed','interrupted'))
    );
ALTER TABLE @SCHEMA@.role_suggestion ADD CONSTRAINT uq_discovery_role_owner UNIQUE(candidate_id,role_id);

CREATE TABLE @SCHEMA@.job_source (
    source_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), source_key varchar(128) NOT NULL UNIQUE,
    source_name varchar(255) NOT NULL, source_type varchar(32) NOT NULL, access_method varchar(32) NOT NULL,
    terms_url text, is_enabled boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE @SCHEMA@.discovery_query (
    query_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), workflow_run_id uuid,
    candidate_id uuid NOT NULL REFERENCES @SCHEMA@.candidate_profile ON DELETE RESTRICT,
    source_id uuid NOT NULL REFERENCES @SCHEMA@.job_source ON DELETE RESTRICT, role_id uuid,
    search_query text NOT NULL, status varchar(32) NOT NULL,
    result_count integer NOT NULL DEFAULT 0, executed_at timestamptz, error_code varchar(128), error_message text,
    UNIQUE (query_id,source_id), UNIQUE (workflow_run_id,source_id),
    CONSTRAINT ck_discovery_result_count CHECK (result_count >= 0),
    CONSTRAINT ck_discovery_query_status CHECK (status IN ('pending','completed','partial','failed','interrupted')),
    FOREIGN KEY (candidate_id,workflow_run_id) REFERENCES @SCHEMA@.workflow_run(candidate_id,workflow_run_id) ON DELETE RESTRICT,
    FOREIGN KEY (candidate_id,role_id) REFERENCES @SCHEMA@.role_suggestion(candidate_id,role_id) ON DELETE RESTRICT
);
CREATE TABLE @SCHEMA@.job (
    job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), canonical_key varchar(255) NOT NULL UNIQUE,
    company_name varchar(255) NOT NULL, job_title varchar(255) NOT NULL, description text NOT NULL,
    location_text text, country_code char(2), work_mode varchar(16), employment_type varchar(32), seniority varchar(32),
    listing_status varchar(32) NOT NULL, posted_at timestamptz, deadline_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_discovery_job_status CHECK (listing_status IN ('uncertain','verified_open','unavailable'))
);
CREATE TABLE @SCHEMA@.job_source_listing (
    listing_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id uuid NOT NULL REFERENCES @SCHEMA@.job ON DELETE RESTRICT,
    source_id uuid NOT NULL REFERENCES @SCHEMA@.job_source ON DELETE RESTRICT,
    query_id uuid, external_job_id varchar(255), source_url text NOT NULL, source_description text,
    source_status varchar(32) NOT NULL, listing_hash text, first_seen_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(), UNIQUE(listing_id,source_id),
    CONSTRAINT ck_discovery_listing_seen CHECK (last_seen_at >= first_seen_at),
    FOREIGN KEY (query_id,source_id) REFERENCES @SCHEMA@.discovery_query(query_id,source_id) ON DELETE RESTRICT
);
CREATE TABLE @SCHEMA@.job_listing_snapshot (
    listing_snapshot_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    listing_id uuid NOT NULL REFERENCES @SCHEMA@.job_source_listing ON DELETE RESTRICT,
    content_hash text NOT NULL, source_description text, observed_metadata jsonb NOT NULL DEFAULT '{}',
    observed_at timestamptz NOT NULL DEFAULT now(), UNIQUE(listing_id,listing_snapshot_id)
);
CREATE TABLE @SCHEMA@.discovery_query_listing (
    query_id uuid NOT NULL, listing_id uuid NOT NULL, source_id uuid NOT NULL, listing_snapshot_id uuid NOT NULL,
    PRIMARY KEY(query_id,listing_id),
    FOREIGN KEY (query_id,source_id) REFERENCES @SCHEMA@.discovery_query(query_id,source_id) ON DELETE RESTRICT,
    FOREIGN KEY (listing_id,source_id) REFERENCES @SCHEMA@.job_source_listing(listing_id,source_id) ON DELETE RESTRICT,
    FOREIGN KEY (listing_id,listing_snapshot_id) REFERENCES @SCHEMA@.job_listing_snapshot(listing_id,listing_snapshot_id) ON DELETE RESTRICT
);
CREATE INDEX ix_discovery_source_enabled ON @SCHEMA@.job_source(is_enabled,source_type);
CREATE INDEX ix_discovery_query_candidate_time ON @SCHEMA@.discovery_query(candidate_id,executed_at DESC);
CREATE INDEX ix_discovery_query_source_status ON @SCHEMA@.discovery_query(source_id,status,executed_at DESC);
CREATE INDEX ix_discovery_query_role ON @SCHEMA@.discovery_query(role_id);
CREATE INDEX ix_discovery_job_status_deadline ON @SCHEMA@.job(listing_status,deadline_at);
CREATE INDEX ix_discovery_job_country_mode ON @SCHEMA@.job(country_code,work_mode,listing_status);
CREATE INDEX ix_discovery_job_company_title ON @SCHEMA@.job(company_name,job_title);
CREATE UNIQUE INDEX uq_discovery_external_id ON @SCHEMA@.job_source_listing(source_id,external_job_id) WHERE external_job_id IS NOT NULL;
CREATE INDEX ix_discovery_listing_job_source ON @SCHEMA@.job_source_listing(job_id,source_id);
CREATE INDEX ix_discovery_listing_source_seen ON @SCHEMA@.job_source_listing(source_id,source_status,last_seen_at DESC);
CREATE INDEX ix_discovery_listing_query ON @SCHEMA@.job_source_listing(query_id);
CREATE INDEX ix_discovery_snapshot_listing_time ON @SCHEMA@.job_listing_snapshot(listing_id,observed_at DESC);
CREATE INDEX ix_discovery_snapshot_hash ON @SCHEMA@.job_listing_snapshot(content_hash);
CREATE INDEX ix_discovery_observation_listing ON @SCHEMA@.discovery_query_listing(listing_id);

INSERT INTO @SCHEMA@.job_source(source_key,source_name,source_type,access_method,is_enabled)
SELECT source_key, label, 'company_careers', 'public_api', true FROM (VALUES
    ('greenhouse:global:datadog','Datadog'), ('lever:global:applydigital','Apply Digital'),
    ('greenhouse:global:figma','Figma'), ('greenhouse:global:cloudflare','Cloudflare'),
    ('greenhouse:global:coinbase','Coinbase'), ('greenhouse:global:anthropic','Anthropic'),
    ('greenhouse:global:scaleai','Scale AI'), ('greenhouse:global:gitlab','GitLab'),
    ('greenhouse:global:canonical','Canonical'), ('greenhouse:global:coursera','Coursera'),
    ('greenhouse:global:discord','Discord'), ('greenhouse:global:purestorage','Pure Storage'),
    ('greenhouse:global:sofi','SoFi'), ('lever:global:palantir','Palantir')
) AS boards(source_key,label);

CREATE FUNCTION @SCHEMA@.discovery_guard(p_user uuid,p_candidate uuid) RETURNS void
LANGUAGE plpgsql STABLE SET search_path = pg_catalog,@SCHEMA@,pg_temp AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM candidate_profile p JOIN user_account u USING(user_id)
        WHERE p.candidate_id=p_candidate AND u.user_id=p_user AND u.account_status='active'
    ) THEN
        RAISE EXCEPTION 'Discovery identity denied' USING ERRCODE='42501';
    END IF;
END $$;

CREATE FUNCTION @SCHEMA@.discovery_current_context(p_candidate uuid) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = pg_catalog,@SCHEMA@,pg_temp AS $$
    SELECT jsonb_build_object('profile_version',p.profile_version,'role_plan_digest',
        encode(sha256(convert_to(jsonb_agg(jsonb_build_array(r.role_id,r.role_title,r.suggested_search_terms)
                                           ORDER BY r.role_id)::text,'UTF8')),'hex'))
    FROM candidate_profile p JOIN role_suggestion r USING(candidate_id)
    WHERE p.candidate_id=p_candidate AND p.profile_version=r.based_on_profile_version AND r.status='suggested'
      AND EXISTS (SELECT FROM candidate_document d WHERE d.candidate_id=p.candidate_id AND d.is_current_master)
    GROUP BY p.profile_version
$$;

CREATE FUNCTION @SCHEMA@.discovery_terminal() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog,@SCHEMA@,pg_temp AS $$
BEGIN
    IF TG_TABLE_NAME='workflow_run' THEN
        IF OLD.workflow_type='job_discovery' THEN
            IF TG_OP='DELETE' OR OLD.status<>'started' THEN RAISE EXCEPTION 'Discovery workflow is immutable'; END IF;
            IF NEW.status='started' OR NEW.workflow_type<>OLD.workflow_type
                OR NEW.discovery_context IS DISTINCT FROM OLD.discovery_context
                OR (NEW.workflow_run_id,NEW.candidate_id,NEW.started_at) IS DISTINCT FROM
                   (OLD.workflow_run_id,OLD.candidate_id,OLD.started_at) THEN
                RAISE EXCEPTION 'Invalid discovery workflow transition';
            END IF;
        ELSIF TG_OP='UPDATE' AND NEW.workflow_type='job_discovery' THEN
            RAISE EXCEPTION 'Cannot convert a workflow to discovery';
        END IF;
    ELSIF TG_TABLE_NAME='discovery_query' THEN
        IF TG_OP='DELETE' OR OLD.status<>'pending' THEN RAISE EXCEPTION 'Discovery query is immutable'; END IF;
        IF NEW.status='pending' OR (NEW.query_id,NEW.workflow_run_id,NEW.candidate_id,NEW.source_id,NEW.role_id,NEW.search_query)
            IS DISTINCT FROM (OLD.query_id,OLD.workflow_run_id,OLD.candidate_id,OLD.source_id,OLD.role_id,OLD.search_query) THEN
            RAISE EXCEPTION 'Invalid discovery query transition';
        END IF;
    ELSIF TG_TABLE_NAME='job_source_listing' THEN
        IF TG_OP='DELETE' OR (NEW.listing_id,NEW.job_id,NEW.source_id,NEW.external_job_id,NEW.query_id,NEW.first_seen_at)
            IS DISTINCT FROM (OLD.listing_id,OLD.job_id,OLD.source_id,OLD.external_job_id,OLD.query_id,OLD.first_seen_at) THEN
            RAISE EXCEPTION 'Listing identity is immutable';
        END IF;
    ELSIF TG_TABLE_NAME='job' THEN
        IF TG_OP='DELETE' OR (NEW.job_id,NEW.canonical_key) IS DISTINCT FROM (OLD.job_id,OLD.canonical_key) THEN
            RAISE EXCEPTION 'Job identity is immutable';
        END IF;
    ELSE
        RAISE EXCEPTION 'Discovery observations and snapshots are immutable';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER discovery_workflow_immutable BEFORE UPDATE OR DELETE ON @SCHEMA@.workflow_run FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();
CREATE TRIGGER discovery_query_immutable BEFORE UPDATE OR DELETE ON @SCHEMA@.discovery_query FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();
CREATE TRIGGER discovery_listing_immutable BEFORE UPDATE OR DELETE ON @SCHEMA@.job_source_listing FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();
CREATE TRIGGER discovery_job_immutable BEFORE UPDATE OR DELETE ON @SCHEMA@.job FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();
CREATE TRIGGER discovery_snapshot_immutable BEFORE UPDATE OR DELETE ON @SCHEMA@.job_listing_snapshot FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();
CREATE TRIGGER discovery_observation_immutable BEFORE UPDATE OR DELETE ON @SCHEMA@.discovery_query_listing FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();

CREATE FUNCTION @SCHEMA@.discovery_interrupt(p_run uuid,p_code text) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog,@SCHEMA@,pg_temp AS $$
BEGIN
    UPDATE discovery_query SET status='interrupted',error_code=p_code WHERE workflow_run_id=p_run AND status='pending';
    UPDATE workflow_run SET status='interrupted',completed_at=clock_timestamp(),error_code=p_code
    WHERE workflow_run_id=p_run AND workflow_type='job_discovery' AND status='started';
END $$;

CREATE FUNCTION @SCHEMA@.discovery_begin(p_user uuid,p_candidate uuid,p_version integer,p_roles jsonb,p_plan text,p_sources text[])
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE ctx jsonb; run_id uuid; stale_run uuid; enabled_keys text[];
BEGIN
    PERFORM discovery_guard(p_user,p_candidate);
    IF NOT pg_try_advisory_xact_lock(hashtextextended('ajh:job-discovery:' || p_candidate::text,0)) THEN
        RETURN jsonb_build_object('error','job_discovery_busy');
    END IF;
    PERFORM FROM candidate_profile WHERE candidate_id=p_candidate FOR UPDATE;
    FOR stale_run IN SELECT workflow_run_id FROM workflow_run
        WHERE candidate_id=p_candidate AND workflow_type='job_discovery' AND status='started'
    LOOP
        PERFORM discovery_interrupt(stale_run,'abandoned_run');
    END LOOP;
    ctx := discovery_current_context(p_candidate);
    IF ctx IS NULL OR ctx IS DISTINCT FROM jsonb_build_object('profile_version',p_version,
        'role_plan_digest',encode(sha256(convert_to(p_roles::text,'UTF8')),'hex')) THEN
        RETURN jsonb_build_object('error','job_discovery_profile_changed');
    END IF;
    enabled_keys := ARRAY(SELECT source_key FROM job_source
        WHERE source_key=ANY(p_sources) AND is_enabled AND source_type='company_careers' AND access_method='public_api');
    IF cardinality(enabled_keys)=0 THEN RETURN jsonb_build_object('error','job_sources_unavailable'); END IF;
    INSERT INTO workflow_run(candidate_id,workflow_type,status,discovery_context)
        VALUES(p_candidate,'job_discovery','started',ctx) RETURNING workflow_run_id INTO run_id;
    INSERT INTO discovery_query(workflow_run_id,candidate_id,source_id,search_query,status)
        SELECT run_id,p_candidate,source_id,p_plan,'pending' FROM job_source WHERE source_key=ANY(enabled_keys);
    RETURN jsonb_build_object('run_id',run_id,'sources',enabled_keys);
END $$;

CREATE FUNCTION @SCHEMA@.discovery_publish_listing(p_query uuid,p_item jsonb) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE source uuid; existing job_source_listing%ROWTYPE; canonical_id uuid; snapshot_id uuid;
    prior_hash text; board_key text; posting_id text := p_item->>'external_job_id';
    expected_key text; seen_at timestamptz := (p_item->>'retrieved_at')::timestamptz;
    metadata jsonb := p_item->'metadata'; fingerprint text := p_item->>'content_hash';
BEGIN
    SELECT q.source_id,s.source_key INTO STRICT source,board_key
        FROM discovery_query q JOIN job_source s USING(source_id) WHERE q.query_id=p_query;
    IF NOT coalesce(CASE split_part(board_key,':',1)
           WHEN 'greenhouse' THEN posting_id ~ '^[1-9][0-9]{0,19}$'
           WHEN 'lever' THEN posting_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
           ELSE false END,false) THEN RAISE EXCEPTION 'Invalid posting identity'; END IF;
    expected_key := 'posting-v1:' || encode(sha256(convert_to(
        '["' || replace(board_key,':','","') || '","' || posting_id || '"]','UTF8')),'hex');
    IF expected_key IS DISTINCT FROM p_item->>'canonical_key' THEN RAISE EXCEPTION 'Invalid canonical key'; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('ajh:posting:' || expected_key,0));
    SELECT * INTO existing FROM job_source_listing
        WHERE source_id=source AND external_job_id=p_item->>'external_job_id' FOR UPDATE;
    IF NOT FOUND THEN
        INSERT INTO job(canonical_key,company_name,job_title,description,location_text,listing_status,posted_at,updated_at)
        VALUES(p_item->>'canonical_key',metadata->>'company_name',metadata->>'job_title',p_item->>'description',
               metadata->>'location_text','uncertain',(metadata->>'posted_at')::timestamptz,seen_at)
        ON CONFLICT(canonical_key) DO NOTHING;
        SELECT job_id INTO STRICT canonical_id FROM job WHERE canonical_key=p_item->>'canonical_key' FOR UPDATE;
        INSERT INTO job_source_listing(job_id,source_id,query_id,external_job_id,source_url,source_description,
                                       source_status,listing_hash,first_seen_at,last_seen_at)
        VALUES(canonical_id,source,p_query,p_item->>'external_job_id',metadata->>'source_url',p_item->>'description',
               'uncertain',fingerprint,seen_at,seen_at)
        ON CONFLICT(source_id,external_job_id) WHERE external_job_id IS NOT NULL DO NOTHING;
        SELECT * INTO STRICT existing FROM job_source_listing
            WHERE source_id=source AND external_job_id=p_item->>'external_job_id' FOR UPDATE;
    END IF;
    SELECT listing_snapshot_id,content_hash INTO snapshot_id,prior_hash FROM job_listing_snapshot
        WHERE listing_id=existing.listing_id AND observed_at<=seen_at
          AND (seen_at<existing.last_seen_at OR fingerprint IS DISTINCT FROM existing.listing_hash
               OR content_hash=fingerprint)
        ORDER BY observed_at DESC,(content_hash=existing.listing_hash) DESC,listing_snapshot_id DESC LIMIT 1;
    -- When an older observation differs from the current projection, give
    -- it an explicit historical snapshot. Keep the latest observed content
    -- available for later unchanged observations.
    IF snapshot_id IS NULL OR prior_hash IS DISTINCT FROM fingerprint
       OR (seen_at>existing.last_seen_at AND fingerprint IS DISTINCT FROM existing.listing_hash) THEN
        INSERT INTO job_listing_snapshot(listing_id,content_hash,source_description,observed_metadata,observed_at)
        VALUES(existing.listing_id,fingerprint,p_item->>'description',metadata,seen_at)
        RETURNING listing_snapshot_id INTO snapshot_id;
    END IF;
    IF seen_at>existing.last_seen_at THEN
        UPDATE job_source_listing SET last_seen_at=seen_at,listing_hash=fingerprint,source_url=metadata->>'source_url',
                                      source_description=p_item->>'description' WHERE listing_id=existing.listing_id;
        UPDATE job SET company_name=metadata->>'company_name',job_title=metadata->>'job_title',
                       description=p_item->>'description',location_text=metadata->>'location_text',
                       updated_at=seen_at,posted_at=(metadata->>'posted_at')::timestamptz
        WHERE job_id=existing.job_id AND updated_at<seen_at;
    END IF;
    INSERT INTO discovery_query_listing(query_id,listing_id,source_id,listing_snapshot_id)
        VALUES(p_query,existing.listing_id,source,snapshot_id) ON CONFLICT(query_id,listing_id) DO NOTHING;
END $$;

CREATE FUNCTION @SCHEMA@.discovery_read(p_user uuid,p_candidate uuid,p_kind text,p_id uuid,p_offset integer,p_limit integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE ctx jsonb; owned_run workflow_run%ROWTYPE; page jsonb; source_summary jsonb; total_count bigint;
BEGIN
    PERFORM discovery_guard(p_user,p_candidate);
    IF p_offset NOT BETWEEN 0 AND 1000000 OR p_limit NOT BETWEEN 1 AND 60 THEN
        RAISE EXCEPTION 'Invalid discovery pagination';
    END IF;
    ctx := discovery_current_context(p_candidate);
    IF p_kind='history' THEN
        SELECT count(*) INTO total_count FROM workflow_run WHERE candidate_id=p_candidate AND workflow_type='job_discovery';
        SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.started_at DESC,r.run_id DESC),'[]') INTO page FROM (
            SELECT w.workflow_run_id AS run_id,w.status,w.started_at,w.completed_at,w.error_code,
                   (w.discovery_context->>'profile_version')::integer AS profile_version,
                   coalesce(w.discovery_context=ctx,false) AS is_current
            FROM workflow_run w WHERE w.candidate_id=p_candidate AND w.workflow_type='job_discovery'
            ORDER BY w.started_at DESC,w.workflow_run_id DESC OFFSET p_offset LIMIT p_limit
        ) r;
        RETURN jsonb_build_object('runs',page,'total',total_count);
    END IF;
    IF p_kind='run' THEN
        SELECT * INTO owned_run FROM workflow_run
        WHERE workflow_run_id=p_id AND candidate_id=p_candidate AND workflow_type='job_discovery';
        IF NOT FOUND THEN RETURN NULL; END IF;
        SELECT coalesce(jsonb_agg(to_jsonb(q) ORDER BY q.source_key),'[]') INTO source_summary FROM (
            SELECT s.source_key,s.source_name,q.status,q.result_count,q.error_code,q.executed_at
            FROM discovery_query q JOIN job_source s USING(source_id) WHERE q.workflow_run_id=p_id
        ) q;
    ELSIF p_kind NOT IN ('current','job') THEN
        RAISE EXCEPTION 'Unknown discovery read';
    END IF;
    WITH observations AS (
        SELECT DISTINCT ON (j.job_id) j.job_id,j.listing_status,s.source_key,l.source_status,
          n.observed_at,n.source_description,n.observed_metadata,w.started_at,
          coalesce(w.discovery_context=ctx,false) AS is_current
        FROM discovery_query q
        JOIN workflow_run w USING(workflow_run_id)
        JOIN discovery_query_listing o USING(query_id)
        JOIN job_source_listing l USING(listing_id)
        JOIN job j USING(job_id)
        JOIN job_source s ON s.source_id=l.source_id
        JOIN job_listing_snapshot n ON n.listing_snapshot_id=o.listing_snapshot_id
        WHERE q.candidate_id=p_candidate AND w.candidate_id=p_candidate AND w.workflow_type='job_discovery'
          AND w.status IN ('completed','partial')
          AND CASE p_kind
                WHEN 'current' THEN w.discovery_context=ctx AND j.listing_status<>'unavailable'
                   AND l.source_status NOT IN ('invalid','fake','expired')
                WHEN 'run' THEN w.workflow_run_id=p_id
                WHEN 'job' THEN j.job_id=p_id
              END
        ORDER BY j.job_id,(n.content_hash=l.listing_hash) DESC NULLS LAST,n.observed_at DESC,
                 w.started_at DESC,n.listing_snapshot_id DESC
    ), rows AS (
        SELECT * FROM observations ORDER BY started_at DESC,job_id OFFSET p_offset LIMIT p_limit
    )
    SELECT (SELECT count(*) FROM observations),coalesce(jsonb_agg(
        observed_metadata || jsonb_build_object('job_id',job_id,'listing_status',listing_status,'source_key',source_key,
          'source_status',source_status,'retrieved_at',observed_at,'description',source_description,'is_current',is_current)
        ORDER BY started_at DESC,job_id),'[]') INTO total_count,page FROM rows;
    IF p_kind='job' THEN RETURN page->0; END IF;
    IF p_kind='run' THEN
        RETURN jsonb_build_object('run_id',owned_run.workflow_run_id,'status',owned_run.status,
            'profile_version',(owned_run.discovery_context->>'profile_version')::integer,
            'is_current',coalesce(owned_run.discovery_context=ctx,false),'started_at',owned_run.started_at,
            'completed_at',owned_run.completed_at,'error_code',owned_run.error_code,'sources',source_summary,
            'jobs',page,'total',total_count);
    END IF;
    RETURN jsonb_build_object('jobs',page,'total',total_count);
END $$;

CREATE FUNCTION @SCHEMA@.discovery_finish(p_user uuid,p_candidate uuid,p_run uuid,p_reports jsonb,p_jobs jsonb,p_interrupt text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE run workflow_run%ROWTYPE; source_row record; query_key uuid; item jsonb; summary text;
BEGIN
    PERFORM discovery_guard(p_user,p_candidate);
    IF NOT pg_try_advisory_xact_lock(hashtextextended('ajh:job-discovery:' || p_candidate::text,0)) THEN
        RAISE EXCEPTION 'Discovery execution is active' USING ERRCODE='55000';
    END IF;
    PERFORM FROM candidate_profile WHERE candidate_id=p_candidate FOR UPDATE;
    SELECT * INTO STRICT run FROM workflow_run
        WHERE workflow_run_id=p_run AND candidate_id=p_candidate AND workflow_type='job_discovery' FOR UPDATE;
    IF run.status<>'started' THEN RETURN run.status; END IF;
    IF p_interrupt IS NOT NULL OR discovery_current_context(p_candidate) IS DISTINCT FROM run.discovery_context THEN
        PERFORM discovery_interrupt(p_run,CASE WHEN p_interrupt='execution_error' THEN 'execution_error' ELSE 'role_context_changed' END);
        RETURN 'interrupted';
    END IF;
    IF jsonb_typeof(p_reports) IS DISTINCT FROM 'array' OR jsonb_typeof(p_jobs) IS DISTINCT FROM 'array'
       OR jsonb_array_length(p_jobs)>11200 THEN RAISE EXCEPTION 'Invalid discovery results'; END IF;
    -- Fixed identity order across candidates avoids reversed listing lock acquisition.
    FOR item IN SELECT value FROM jsonb_array_elements(p_jobs)
        ORDER BY value->>'source_key',value->>'external_job_id'
    LOOP
        SELECT q.query_id INTO STRICT query_key FROM discovery_query q JOIN job_source s USING(source_id)
        WHERE q.workflow_run_id=p_run AND s.source_key=item->>'source_key';
        PERFORM discovery_publish_listing(query_key,item);
    END LOOP;
    IF jsonb_array_length(p_reports)<>(SELECT count(*) FROM discovery_query WHERE workflow_run_id=p_run) THEN
        RAISE EXCEPTION 'Invalid discovery source summary';
    END IF;
    FOR source_row IN
        SELECT q.query_id,r.value FROM discovery_query q JOIN job_source s USING(source_id)
        JOIN jsonb_array_elements(p_reports) r ON r.value->>'source_key'=s.source_key WHERE q.workflow_run_id=p_run
    LOOP
        UPDATE discovery_query q SET status=source_row.value->>'status',
            executed_at=CASE WHEN source_row.value->>'error_code'='run_limit' THEN NULL ELSE clock_timestamp() END,
            error_code=CASE WHEN source_row.value->>'error_code' IN ('timeout','rate_limited','source_unavailable',
                'invalid_response','response_limit','run_limit','page_limit') THEN source_row.value->>'error_code' END,
            result_count=(SELECT count(*) FROM discovery_query_listing o WHERE o.query_id=q.query_id)
        WHERE q.query_id=source_row.query_id AND source_row.value->>'status' IN ('completed','partial','failed');
    END LOOP;
    IF EXISTS (SELECT FROM discovery_query WHERE workflow_run_id=p_run AND status='pending') THEN
        RAISE EXCEPTION 'Discovery source was not finalized';
    END IF;
    IF EXISTS (SELECT FROM discovery_query WHERE workflow_run_id=p_run AND status='failed' AND result_count<>0) THEN
        RAISE EXCEPTION 'Failed discovery source has observations';
    END IF;
    SELECT CASE WHEN bool_and(status='completed') THEN 'completed' WHEN bool_and(status='failed') THEN 'failed'
                ELSE 'partial' END INTO summary FROM discovery_query WHERE workflow_run_id=p_run;
    UPDATE workflow_run SET status=summary,completed_at=clock_timestamp() WHERE workflow_run_id=p_run;
    RETURN summary;
END $$;

REVOKE ALL ON TABLE @SCHEMA@.discovery_query_listing,@SCHEMA@.job_listing_snapshot,@SCHEMA@.job_source_listing,
    @SCHEMA@.job,@SCHEMA@.discovery_query,@SCHEMA@.job_source FROM PUBLIC,ajh_runtime;
REVOKE ALL ON FUNCTION @SCHEMA@.discovery_guard(uuid,uuid), @SCHEMA@.discovery_current_context(uuid),
    @SCHEMA@.discovery_interrupt(uuid,text), @SCHEMA@.discovery_terminal(), @SCHEMA@.discovery_publish_listing(uuid,jsonb),
    @SCHEMA@.discovery_begin(uuid,uuid,integer,jsonb,text,text[]), @SCHEMA@.discovery_finish(uuid,uuid,uuid,jsonb,jsonb,text),
    @SCHEMA@.discovery_read(uuid,uuid,text,uuid,integer,integer) FROM PUBLIC,ajh_runtime;
GRANT EXECUTE ON FUNCTION @SCHEMA@.discovery_begin(uuid,uuid,integer,jsonb,text,text[]),
    @SCHEMA@.discovery_finish(uuid,uuid,uuid,jsonb,jsonb,text),
    @SCHEMA@.discovery_read(uuid,uuid,text,uuid,integer,integer) TO ajh_runtime;
