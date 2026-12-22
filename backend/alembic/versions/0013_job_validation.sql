CREATE TABLE @SCHEMA@.job_listing_verification (
    verification_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    listing_id uuid NOT NULL,
    listing_snapshot_id uuid NOT NULL,
    checked_at timestamptz NOT NULL,
    outcome varchar(32) NOT NULL CHECK (outcome IN ('verified_open','unavailable','uncertain')),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object' AND octet_length(evidence::text) <= 8192),
    FOREIGN KEY (listing_id,listing_snapshot_id)
        REFERENCES @SCHEMA@.job_listing_snapshot(listing_id,listing_snapshot_id) ON DELETE RESTRICT
);
CREATE INDEX ix_validation_listing_time ON @SCHEMA@.job_listing_verification(listing_id,checked_at DESC,verification_id DESC);

CREATE TABLE @SCHEMA@.job_analysis (
    analysis_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id uuid NOT NULL REFERENCES @SCHEMA@.job(job_id) ON DELETE RESTRICT,
    listing_snapshot_id uuid NOT NULL REFERENCES @SCHEMA@.job_listing_snapshot(listing_snapshot_id) ON DELETE RESTRICT,
    analysis_version integer NOT NULL CHECK (analysis_version > 0),
    analysis_configuration jsonb NOT NULL,
    configuration_hash text NOT NULL,
    requirements jsonb NOT NULL,
    eligibility jsonb NOT NULL,
    analysis_status varchar(32) NOT NULL CHECK (analysis_status = 'completed'),
    model_provider varchar(128),
    model_name varchar(128),
    analyzed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(job_id,analysis_version),
    UNIQUE(listing_snapshot_id,configuration_hash)
);
CREATE INDEX ix_validation_analysis_job_time ON @SCHEMA@.job_analysis(job_id,analyzed_at DESC);
CREATE INDEX ix_validation_analysis_status_time ON @SCHEMA@.job_analysis(analysis_status,analyzed_at);

-- Only the definer functions below can publish rows on behalf of the runtime.
REVOKE ALL ON TABLE @SCHEMA@.job_listing_verification,@SCHEMA@.job_analysis FROM PUBLIC,ajh_runtime;
CREATE TRIGGER verification_append_only BEFORE UPDATE OR DELETE ON @SCHEMA@.job_listing_verification
    FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();
CREATE TRIGGER job_analysis_append_only BEFORE UPDATE OR DELETE ON @SCHEMA@.job_analysis
    FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();

CREATE FUNCTION @SCHEMA@.job_validation_context(p_user uuid,p_candidate uuid,p_job uuid,p_history boolean DEFAULT false)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE saved jsonb; current_listing job_source_listing%ROWTYPE; snapshot job_listing_snapshot%ROWTYPE;
BEGIN
    saved := validation_listing_context(p_user,p_candidate,p_job);
    IF saved IS NULL AND p_history THEN
        saved := discovery_read(p_user,p_candidate,'job',p_job,0,1);
    END IF;
    IF saved IS NULL THEN RETURN NULL; END IF;
    SELECT l.* INTO current_listing
    FROM job_source_listing l JOIN job_source s USING(source_id)
    WHERE l.job_id=p_job AND s.source_key=saved->>'source_key' AND (l.external_job_id=saved->>'posting_id'
        OR (p_history AND saved->>'posting_id' IS NULL AND EXISTS (
            SELECT FROM discovery_query_listing o JOIN discovery_query q USING(query_id)
            JOIN job_listing_snapshot n USING(listing_snapshot_id)
            WHERE q.candidate_id=p_candidate AND o.listing_id=l.listing_id
              AND n.observed_at=(saved->>'retrieved_at')::timestamptz
              AND n.observed_metadata->>'source_url'=saved->>'source_url'
        )))
    ORDER BY l.listing_id LIMIT 1;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO snapshot FROM job_listing_snapshot
    WHERE listing_id=current_listing.listing_id AND content_hash=current_listing.listing_hash
    ORDER BY observed_at DESC,listing_snapshot_id DESC LIMIT 1;
    RETURN saved || coalesce(snapshot.observed_metadata,'{}'::jsonb) || jsonb_build_object(
        'discovery_context',discovery_current_context(p_candidate),
        'listing_id',current_listing.listing_id,'listing_snapshot_id',snapshot.listing_snapshot_id,
        'discovery_observed_at',saved->'retrieved_at',
        'retrieved_at',coalesce(snapshot.observed_at,(saved->>'retrieved_at')::timestamptz),
        'description',coalesce(snapshot.source_description,saved->>'description'));
END $$;

CREATE FUNCTION @SCHEMA@.job_validation_store(p_user uuid,p_candidate uuid,p_job uuid,action text,data jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE ctx jsonb; listing job_source_listing%ROWTYPE; snapshot_id uuid; seen timestamptz;
    previous_check timestamptz; payload jsonb; observed_status text; new_source_status text;
    current_job_status text; can_project boolean; result jsonb; history jsonb;
    analysis job_analysis%ROWTYPE; version integer;
BEGIN
    ctx := job_validation_context(p_user,p_candidate,p_job,action='read' AND data->>'history'='true');
    IF ctx IS NULL THEN RETURN NULL; END IF;
    IF action='read' THEN
        SELECT coalesce(jsonb_agg(to_jsonb(rows) ORDER BY checked_at DESC,verification_id DESC),'[]'::jsonb)
        INTO history FROM (
            SELECT verification_id,listing_snapshot_id,checked_at,outcome,evidence
            FROM job_listing_verification WHERE listing_id=(ctx->>'listing_id')::uuid
            ORDER BY checked_at DESC,verification_id DESC LIMIT 12
        ) rows;
        SELECT * INTO analysis FROM job_analysis a WHERE a.listing_snapshot_id=(ctx->>'listing_snapshot_id')::uuid
          AND a.configuration_hash=data->>'configuration_hash' AND a.analysis_configuration=data->'configuration';
        RETURN jsonb_build_object('history',history,'analysis',CASE WHEN analysis.analysis_id IS NOT NULL THEN to_jsonb(analysis) END,
            'has_previous_analysis',EXISTS (SELECT FROM job_analysis a WHERE a.job_id=p_job));
    END IF;

    IF action='verify' THEN
        IF data->>'listing_id' IS DISTINCT FROM ctx->>'listing_id' THEN RETURN NULL; END IF;
        SELECT * INTO STRICT listing FROM job_source_listing WHERE listing_id=(ctx->>'listing_id')::uuid FOR UPDATE;
        SELECT listing_status INTO STRICT current_job_status FROM job WHERE job_id=p_job FOR UPDATE;
        snapshot_id := (data->>'listing_snapshot_id')::uuid;
        IF NOT EXISTS (SELECT FROM job_listing_snapshot n WHERE n.listing_snapshot_id=snapshot_id
            AND n.listing_id=listing.listing_id) THEN RETURN NULL; END IF;
        seen := (data->>'checked_at')::timestamptz;
        IF seen IS NULL OR seen > clock_timestamp() + interval '1 minute' THEN RETURN NULL; END IF;
        observed_status := data->>'outcome';
        payload := data->'live';
        SELECT max(checked_at) INTO previous_check FROM job_listing_verification WHERE listing_id=listing.listing_id;
        can_project := (previous_check IS NULL OR previous_check < seen) AND listing.last_seen_at <= seen
                       AND listing.listing_hash IS NOT DISTINCT FROM data->>'basis_hash';
        IF observed_status='verified_open' AND payload IS NOT NULL AND payload<>'null'::jsonb THEN
            IF payload->>'external_job_id' IS DISTINCT FROM listing.external_job_id
                OR payload->>'source_key' IS DISTINCT FROM ctx->>'source_key'
                OR payload->>'content_hash' IS NULL OR payload->>'description' IS NULL THEN RETURN NULL; END IF;
            SELECT n.listing_snapshot_id INTO snapshot_id FROM job_listing_snapshot n
            WHERE n.listing_id=listing.listing_id AND n.observed_at<=seen
            ORDER BY n.observed_at DESC,n.listing_snapshot_id DESC LIMIT 1;
            IF NOT EXISTS (SELECT FROM job_listing_snapshot n WHERE n.listing_snapshot_id=snapshot_id
                AND n.content_hash=payload->>'content_hash') THEN
                INSERT INTO job_listing_snapshot(listing_id,content_hash,source_description,observed_metadata,observed_at)
                VALUES(listing.listing_id,payload->>'content_hash',payload->>'description',payload->'metadata',seen)
                RETURNING listing_snapshot_id INTO snapshot_id;
            END IF;
            IF can_project THEN
                UPDATE job_source_listing SET listing_hash=payload->>'content_hash',last_seen_at=seen,
                    source_url=payload->'metadata'->>'source_url',source_description=payload->>'description'
                WHERE listing_id=listing.listing_id;
                UPDATE job SET job_title=payload->'metadata'->>'job_title', company_name=payload->'metadata'->>'company_name',
                    description=payload->>'description',location_text=payload->'metadata'->>'location_text',
                    posted_at=(payload->'metadata'->>'posted_at')::timestamptz,updated_at=seen
                WHERE job_id=p_job AND updated_at<seen;
            END IF;
        END IF;
        INSERT INTO job_listing_verification(listing_id,listing_snapshot_id,checked_at,outcome,evidence)
        VALUES(listing.listing_id,snapshot_id,seen,observed_status,data->'evidence');
        IF can_project AND listing.source_status NOT IN ('invalid','fake') THEN
            new_source_status := CASE
              WHEN observed_status='unavailable' THEN 'expired'
              WHEN observed_status='verified_open' AND payload IS NOT NULL AND payload<>'null'::jsonb
                   AND (listing.source_status<>'expired' OR data->>'reopen'='true') THEN 'reliable'
            END;
            IF new_source_status IS NOT NULL THEN
                UPDATE job_source_listing SET source_status=new_source_status WHERE listing_id=listing.listing_id;
            END IF;
            IF new_source_status='reliable' AND (current_job_status<>'unavailable' OR data->>'reopen'='true') THEN
                UPDATE job SET listing_status='verified_open' WHERE job_id=p_job;
            ELSIF new_source_status='expired' AND NOT EXISTS (
                SELECT FROM job_source_listing l WHERE l.job_id=p_job AND (l.source_status<>'expired' OR NOT EXISTS (
                    SELECT FROM job_listing_verification v WHERE v.listing_id=l.listing_id AND v.outcome='unavailable'
                      AND v.checked_at>=l.last_seen_at
                ))
            ) THEN
                UPDATE job SET listing_status='unavailable' WHERE job_id=p_job;
            END IF;
        END IF;
        RETURN jsonb_build_object('recorded',true,'projected',can_project);
    END IF;

    IF action='analysis' THEN
        IF ctx->>'listing_snapshot_id' IS DISTINCT FROM data->>'listing_snapshot_id'
            OR ctx->>'listing_status'='unavailable' OR ctx->>'source_status' IN ('invalid','expired','fake') THEN RETURN NULL; END IF;
        snapshot_id := (data->>'listing_snapshot_id')::uuid;
        IF NOT EXISTS (SELECT FROM budget_reservation b JOIN workflow_run w USING(workflow_run_id)
          WHERE b.reservation_id=(data->>'reservation_id')::uuid AND b.candidate_id=p_candidate
            AND b.reservation_status='reserved' AND w.workflow_type='job_requirement_analysis' AND w.status='started'
            AND EXISTS (SELECT FROM agent_run a WHERE a.workflow_run_id=w.workflow_run_id AND a.status IN ('completed','uncertain'))
        ) THEN RETURN NULL; END IF;
        -- This lock serializes version assignment across source representations.
        PERFORM FROM job WHERE job_id=p_job FOR UPDATE;
        IF (job_validation_context(p_user,p_candidate,p_job)->>'listing_snapshot_id') IS DISTINCT FROM snapshot_id::text THEN RETURN NULL; END IF;
        SELECT coalesce(max(analysis_version),0)+1 INTO version FROM job_analysis WHERE job_id=p_job;
        INSERT INTO job_analysis(job_id,listing_snapshot_id,analysis_version,analysis_configuration,configuration_hash,
            requirements,eligibility,analysis_status,model_provider,model_name)
        VALUES(p_job,snapshot_id,version,data->'configuration',data->>'configuration_hash',data->'requirements',
               data->'eligibility','completed',data->>'model_provider',data->>'model_name')
        ON CONFLICT (listing_snapshot_id,configuration_hash) DO NOTHING RETURNING to_jsonb(job_analysis) INTO result;
        RETURN result;
    END IF;
    RETURN NULL;
END $$;

REVOKE ALL ON FUNCTION @SCHEMA@.job_validation_context(uuid,uuid,uuid,boolean),
    @SCHEMA@.job_validation_store(uuid,uuid,uuid,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION @SCHEMA@.job_validation_context(uuid,uuid,uuid,boolean),
    @SCHEMA@.job_validation_store(uuid,uuid,uuid,text,jsonb) TO ajh_runtime;
