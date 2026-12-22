CREATE TABLE @SCHEMA@.application (
    application_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    candidate_id uuid NOT NULL REFERENCES @SCHEMA@.candidate_profile(candidate_id) ON DELETE RESTRICT,
    job_id uuid NOT NULL REFERENCES @SCHEMA@.job(job_id) ON DELETE RESTRICT,
    preparation_status varchar(32) NOT NULL,
    application_status varchar(32), duplicate_check_status varchar(32) NOT NULL,
    prepared_at timestamptz, submitted_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(candidate_id,job_id)
);
CREATE INDEX ix_application_package_candidate ON @SCHEMA@.application(candidate_id,updated_at DESC);

CREATE TABLE @SCHEMA@.application_snapshot (
    snapshot_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    application_id uuid NOT NULL REFERENCES @SCHEMA@.application(application_id) ON DELETE RESTRICT,
    snapshot_version integer NOT NULL CHECK(snapshot_version>0),
    snapshot_hash text NOT NULL,
    snapshot_data jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(application_id,snapshot_version), UNIQUE(application_id,snapshot_id)
);
CREATE TABLE @SCHEMA@.application_approval (
    approval_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    application_id uuid NOT NULL REFERENCES @SCHEMA@.application(application_id) ON DELETE RESTRICT,
    snapshot_id uuid NOT NULL,
    approved_by_user_id uuid NOT NULL REFERENCES @SCHEMA@.user_account(user_id) ON DELETE RESTRICT,
    decided_at timestamptz NOT NULL DEFAULT now(),
    invalidated_at timestamptz, invalidation_reason text,
    UNIQUE(application_id,approval_id), UNIQUE(application_id,snapshot_id),
    FOREIGN KEY(application_id,snapshot_id) REFERENCES @SCHEMA@.application_snapshot(application_id,snapshot_id) ON DELETE RESTRICT
);
CREATE TRIGGER application_snapshot_append_only BEFORE UPDATE OR DELETE ON @SCHEMA@.application_snapshot
    FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();
CREATE TRIGGER application_approval_append_only BEFORE UPDATE OR DELETE ON @SCHEMA@.application_approval
    FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();
REVOKE ALL ON TABLE @SCHEMA@.application,@SCHEMA@.application_snapshot,@SCHEMA@.application_approval FROM PUBLIC,ajh_runtime;

CREATE FUNCTION @SCHEMA@.application_package_prepare(p_user uuid,p_candidate uuid,p_master uuid,p_posting jsonb,p_package jsonb)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE source_row uuid; canonical uuid; source_listing uuid; listing_snapshot uuid; latest_seen timestamptz; latest_hash text;
        existing application; previous application_snapshot;
        board_key text := p_posting->>'source_key'; posting_id text := p_posting->>'external_job_id'; expected_key text;
        metadata jsonb := p_posting->'metadata'; checked timestamptz := (p_posting->>'retrieved_at')::timestamptz;
BEGIN
    PERFORM discovery_guard(p_user,p_candidate);
    PERFORM FROM candidate_profile WHERE candidate_id=p_candidate FOR UPDATE;
    IF NOT EXISTS (SELECT FROM candidate_document WHERE document_id=p_master AND candidate_id=p_candidate AND is_current_master)
       OR p_package->>'master_id' IS DISTINCT FROM p_master::text
       OR p_package->>'profile_version' IS DISTINCT FROM
           (SELECT profile_version::text FROM candidate_profile WHERE candidate_id=p_candidate)
       OR coalesce(p_package->>'basis','') !~ '^[0-9a-f]{64}$'
       OR jsonb_typeof(p_package->'files') IS DISTINCT FROM 'object' THEN RETURN NULL; END IF;
    SELECT source_id INTO source_row FROM job_source WHERE source_key=board_key AND is_enabled
        AND source_type='company_careers' AND access_method='public_api';
    IF source_row IS NULL OR posting_id IS NULL THEN RETURN NULL; END IF;
    expected_key := 'posting-v1:' || encode(sha256(convert_to(
        '["' || replace(board_key,':','","') || '","' || posting_id || '"]','UTF8')),'hex');
    IF expected_key IS DISTINCT FROM p_posting->>'canonical_key' THEN RETURN NULL; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('ajh:posting:' || expected_key,0));
    INSERT INTO job(canonical_key,company_name,job_title,description,location_text,listing_status,posted_at)
    VALUES(p_posting->>'canonical_key',metadata->>'company_name',metadata->>'job_title',p_posting->>'description',
           metadata->>'location_text','uncertain',(metadata->>'posted_at')::timestamptz)
    ON CONFLICT(canonical_key) DO NOTHING RETURNING job_id INTO canonical;
    IF canonical IS NULL THEN SELECT job_id INTO canonical FROM job WHERE canonical_key=p_posting->>'canonical_key'; END IF;
    IF EXISTS (SELECT FROM job WHERE job_id=canonical AND listing_status='unavailable') THEN RETURN NULL; END IF;
    INSERT INTO job_source_listing(job_id,source_id,external_job_id,source_url,source_description,source_status,
                                   listing_hash,first_seen_at,last_seen_at)
    VALUES(canonical,source_row,p_posting->>'external_job_id',metadata->>'source_url',p_posting->>'description','uncertain',
           p_posting->>'content_hash',checked,checked)
    ON CONFLICT(source_id,external_job_id) WHERE external_job_id IS NOT NULL DO NOTHING;
    SELECT listing_id INTO source_listing FROM job_source_listing WHERE job_id=canonical AND source_id=source_row
        AND external_job_id=p_posting->>'external_job_id';
    IF source_listing IS NULL THEN RETURN NULL; END IF;
    PERFORM FROM job_source_listing WHERE listing_id=source_listing FOR UPDATE;
    SELECT listing_snapshot_id,observed_at,content_hash INTO listing_snapshot,latest_seen,latest_hash FROM job_listing_snapshot
        WHERE listing_id=source_listing ORDER BY observed_at DESC,listing_snapshot_id DESC LIMIT 1;
    IF listing_snapshot IS NULL OR latest_hash IS DISTINCT FROM p_posting->>'content_hash' THEN
        IF latest_seen >= checked THEN RETURN NULL; END IF;
        INSERT INTO job_listing_snapshot(listing_id,content_hash,source_description,observed_metadata,observed_at)
        VALUES(source_listing,p_posting->>'content_hash',p_posting->>'description',metadata,checked)
        RETURNING listing_snapshot_id INTO listing_snapshot;
    END IF;
    p_package := p_package || jsonb_build_object('listing_snapshot_id',listing_snapshot);
    SELECT * INTO existing FROM application WHERE candidate_id=p_candidate AND job_id=canonical;
    IF existing.application_id IS NULL THEN
        INSERT INTO application(candidate_id,job_id,preparation_status,duplicate_check_status,prepared_at)
        VALUES(p_candidate,canonical,'ready_for_approval','uncertain',statement_timestamp()) RETURNING * INTO existing;
    ELSIF existing.preparation_status='manual_handoff' THEN RETURN existing.application_id;
    END IF;
    SELECT * INTO previous FROM application_snapshot WHERE application_id=existing.application_id ORDER BY snapshot_version DESC LIMIT 1;
    IF previous.snapshot_data->>'basis' IS DISTINCT FROM p_package->>'basis'
       OR previous.snapshot_data->>'profile_version' IS DISTINCT FROM p_package->>'profile_version'
       OR previous.snapshot_data->>'listing_snapshot_id' IS DISTINCT FROM p_package->>'listing_snapshot_id' THEN
        INSERT INTO application_snapshot(application_id,snapshot_version,snapshot_hash,snapshot_data)
        VALUES(existing.application_id,coalesce(previous.snapshot_version,0)+1,
               encode(sha256(convert_to(p_package::text,'UTF8')),'hex'),p_package);
        UPDATE application SET prepared_at=statement_timestamp(),updated_at=statement_timestamp()
          WHERE application_id=existing.application_id;
    END IF;
    RETURN existing.application_id;
END $$;

CREATE FUNCTION @SCHEMA@.application_package_approve(p_user uuid,p_candidate uuid,p_items jsonb)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE item jsonb; owned application; package application_snapshot;
BEGIN
    PERFORM discovery_guard(p_user,p_candidate);
    PERFORM FROM candidate_profile WHERE candidate_id=p_candidate FOR UPDATE;
    IF jsonb_typeof(p_items) IS DISTINCT FROM 'array' THEN RETURN 0; END IF;
    IF jsonb_array_length(p_items) NOT BETWEEN 1 AND 10 THEN RETURN 0; END IF;
    FOR item IN SELECT value FROM jsonb_array_elements(p_items) ORDER BY value->>'application_id' LOOP
        SELECT * INTO owned FROM application WHERE candidate_id=p_candidate AND application_id=(item->>'application_id')::uuid;
        IF owned.application_id IS NULL THEN RAISE EXCEPTION 'Application selection changed' USING ERRCODE='P0002'; END IF;
        SELECT * INTO package FROM application_snapshot WHERE application_id=owned.application_id ORDER BY snapshot_version DESC LIMIT 1;
        IF package.snapshot_id IS DISTINCT FROM (item->>'snapshot_id')::uuid
           OR package.snapshot_hash IS DISTINCT FROM item->>'snapshot_hash' THEN
            RAISE EXCEPTION 'Application selection changed' USING ERRCODE='P0002';
        END IF;
        IF owned.preparation_status='manual_handoff' THEN CONTINUE; END IF;
        IF NOT EXISTS (SELECT FROM candidate_document WHERE candidate_id=p_candidate AND is_current_master
                       AND document_id::text=package.snapshot_data->>'master_id')
           OR package.snapshot_data->>'profile_version' IS DISTINCT FROM
              (SELECT profile_version::text FROM candidate_profile WHERE candidate_id=p_candidate)
           OR EXISTS (SELECT FROM job WHERE job_id=owned.job_id AND listing_status='unavailable')
           OR EXISTS (SELECT FROM job_listing_snapshot approved_post
                      JOIN job_listing_snapshot newer ON newer.listing_id=approved_post.listing_id
                          AND newer.observed_at>approved_post.observed_at
                      WHERE approved_post.listing_snapshot_id=(package.snapshot_data->>'listing_snapshot_id')::uuid
                          AND newer.content_hash<>approved_post.content_hash) THEN
            RAISE EXCEPTION 'Application selection changed' USING ERRCODE='P0002';
        END IF;
        INSERT INTO application_approval(application_id,snapshot_id,approved_by_user_id)
        VALUES(owned.application_id,package.snapshot_id,p_user);
        UPDATE application SET preparation_status='manual_handoff',updated_at=statement_timestamp()
          WHERE application_id=owned.application_id;
    END LOOP;
    RETURN jsonb_array_length(p_items);
END $$;

CREATE FUNCTION @SCHEMA@.application_package_read(p_user uuid,p_candidate uuid,p_id uuid,p_files boolean,p_offset integer)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE result jsonb;
BEGIN
    PERFORM discovery_guard(p_user,p_candidate);
    SELECT coalesce(jsonb_agg(to_jsonb(row_data) ORDER BY updated_at DESC,application_id),'[]') INTO result FROM (
        SELECT a.application_id,a.job_id,a.preparation_status,a.application_status,a.submitted_at,a.updated_at,
               s.snapshot_id,s.snapshot_hash,CASE WHEN p_files AND p_id IS NOT NULL THEN s.snapshot_data
                    ELSE s.snapshot_data-'files' END AS package,
               EXISTS (SELECT FROM candidate_document d WHERE d.candidate_id=p_candidate AND d.is_current_master
                       AND d.document_id::text=s.snapshot_data->>'master_id')
               AND s.snapshot_data->>'profile_version' =
                   (SELECT profile_version::text FROM candidate_profile WHERE candidate_id=p_candidate) AS current_resume
        FROM application a CROSS JOIN LATERAL (
            SELECT * FROM application_snapshot WHERE application_id=a.application_id ORDER BY snapshot_version DESC LIMIT 1
        ) s WHERE a.candidate_id=p_candidate AND (p_id IS NULL OR a.application_id=p_id)
        ORDER BY a.updated_at DESC,a.application_id LIMIT 25 OFFSET greatest(p_offset,0)
    ) row_data;
    RETURN result;
END $$;

REVOKE ALL ON FUNCTION @SCHEMA@.application_package_prepare(uuid,uuid,uuid,jsonb,jsonb),
    @SCHEMA@.application_package_approve(uuid,uuid,jsonb),@SCHEMA@.application_package_read(uuid,uuid,uuid,boolean,integer)
    FROM PUBLIC,ajh_runtime;
GRANT EXECUTE ON FUNCTION @SCHEMA@.application_package_prepare(uuid,uuid,uuid,jsonb,jsonb),
    @SCHEMA@.application_package_approve(uuid,uuid,jsonb),@SCHEMA@.application_package_read(uuid,uuid,uuid,boolean,integer) TO ajh_runtime;
