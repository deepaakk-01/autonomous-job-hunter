CREATE UNIQUE INDEX uq_match_analysis_job ON @SCHEMA@.job_analysis(job_id,analysis_id);

CREATE TABLE @SCHEMA@.job_match (
    match_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    candidate_id uuid NOT NULL REFERENCES @SCHEMA@.candidate_profile(candidate_id) ON DELETE RESTRICT,
    job_id uuid NOT NULL REFERENCES @SCHEMA@.job(job_id) ON DELETE RESTRICT,
    analysis_id uuid NOT NULL,
    profile_version integer NOT NULL,
    candidate_fact_snapshot_hash text NOT NULL CHECK (candidate_fact_snapshot_hash ~ '^[0-9a-f]{64}$'),
    match_score numeric(5,2) NOT NULL CHECK (match_score BETWEEN 0 AND 100),
    eligibility_status varchar(32) NOT NULL CHECK (eligibility_status IN ('eligible','ineligible','unknown')),
    score_breakdown jsonb NOT NULL CHECK ((
        jsonb_typeof(score_breakdown)='object'
        AND score_breakdown->>'policy_version' ~ '^v[0-9]+[.][0-9]+$'
        AND score_breakdown->>'evaluation_period'=to_char((evaluated_at AT TIME ZONE 'UTC')::date,'YYYY-MM-DD')
        AND score_breakdown->>'role_evidence_hash' ~ '^[0-9a-f]{64}$'
        AND score_breakdown->>'coverage_band' IN ('100','90_to_100','80_to_90')
        AND (score_breakdown->>'coverage')::numeric BETWEEN 80 AND 100
        AND jsonb_typeof(score_breakdown->'comparison')='object'
    ) IS TRUE),
    matched_skills jsonb NOT NULL,
    missing_skills jsonb NOT NULL,
    match_reasons jsonb NOT NULL,
    evaluated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (job_id,analysis_id) REFERENCES @SCHEMA@.job_analysis(job_id,analysis_id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX uq_job_match_inputs ON @SCHEMA@.job_match(candidate_id,job_id,analysis_id,profile_version,
    candidate_fact_snapshot_hash,(score_breakdown->>'policy_version'),(score_breakdown->>'evaluation_period'),
    (score_breakdown->>'role_evidence_hash'));
CREATE INDEX ix_job_match_candidate_score ON @SCHEMA@.job_match(candidate_id,match_score DESC,evaluated_at DESC);
CREATE INDEX ix_job_match_candidate_job ON @SCHEMA@.job_match(candidate_id,job_id,evaluated_at DESC);
CREATE INDEX ix_job_match_analysis ON @SCHEMA@.job_match(analysis_id);

CREATE TABLE @SCHEMA@.job_match_fact (
    match_id uuid NOT NULL REFERENCES @SCHEMA@.job_match(match_id) ON DELETE RESTRICT,
    fact_id uuid NOT NULL REFERENCES @SCHEMA@.candidate_fact(fact_id) ON DELETE RESTRICT,
    relation_type varchar(35) NOT NULL CHECK (relation_type IN
        ('supports_requirement','documents_explicit_gap','supports_and_documents_explicit_gap')),
    evidence_detail jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (match_id,fact_id)
);
CREATE INDEX ix_job_match_fact_reverse ON @SCHEMA@.job_match_fact(fact_id,match_id);
REVOKE ALL ON TABLE @SCHEMA@.job_match,@SCHEMA@.job_match_fact FROM PUBLIC,ajh_runtime;
CREATE TRIGGER job_match_append_only BEFORE UPDATE OR DELETE ON @SCHEMA@.job_match
    FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();
CREATE TRIGGER job_match_fact_append_only BEFORE UPDATE OR DELETE ON @SCHEMA@.job_match_fact
    FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.discovery_terminal();

CREATE FUNCTION @SCHEMA@.job_match_fact_owner() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM job_match m JOIN candidate_fact f USING(candidate_id)
                   WHERE m.match_id=NEW.match_id AND f.fact_id=NEW.fact_id) THEN
        RAISE EXCEPTION 'Match fact ownership denied' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER job_match_fact_owner BEFORE INSERT ON @SCHEMA@.job_match_fact
    FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.job_match_fact_owner();

CREATE FUNCTION @SCHEMA@.job_match_profile(p_user uuid,p_candidate uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE master uuid; version integer; facts jsonb; fact_ids jsonb; roles jsonb;
BEGIN
    PERFORM discovery_guard(p_user,p_candidate);
    SELECT d.document_id,p.profile_version INTO master,version
    FROM candidate_profile p JOIN candidate_document d USING(candidate_id)
    WHERE p.candidate_id=p_candidate AND d.is_current_master AND d.document_type='master_resume';
    IF master IS NULL THEN RETURN NULL; END IF;
    SELECT coalesce(jsonb_agg(jsonb_build_array(f.fact_id,f.fact_type,f.fact_value) ORDER BY f.fact_id),'[]'),
           coalesce(jsonb_agg(f.fact_id ORDER BY f.fact_id),'[]')
    INTO facts,fact_ids FROM candidate_fact f JOIN resume_parse_run r USING(parse_run_id)
    WHERE f.candidate_id=p_candidate AND r.document_id=master AND r.status='completed'
      AND f.verification_status='confirmed'
      AND NOT EXISTS (SELECT FROM candidate_fact child WHERE child.supersedes_fact_id=f.fact_id);
    SELECT coalesce(jsonb_agg(jsonb_build_array(r.role_id,r.role_title,e.fact_id,e.evidence_reason)
                             ORDER BY r.role_id,e.fact_id),'[]') INTO roles
    FROM role_suggestion r JOIN role_suggestion_evidence e USING(role_id)
    WHERE r.candidate_id=p_candidate AND r.based_on_profile_version=version AND r.status='suggested'
      AND fact_ids ? e.fact_id::text;
    RETURN jsonb_build_object('profile_version',version,'master_id',master,'fact_ids',fact_ids,
        'fact_hash',encode(sha256(convert_to(jsonb_build_array(p_candidate,master,version,facts)::text,'UTF8')),'hex'),
        'role_evidence_hash',encode(sha256(convert_to(roles::text,'UTF8')),'hex'),
        'evaluation_period',(statement_timestamp() AT TIME ZONE 'UTC')::date);
END $$;

CREATE FUNCTION @SCHEMA@.job_match_write(p_user uuid,p_candidate uuid,p_job uuid,p_analysis uuid,p_basis jsonb,
                                        p_configuration jsonb,p_digest text,p_result jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE basis jsonb; ctx jsonb; chosen uuid; inserted uuid; breakdown jsonb; comparison jsonb; eligibility text;
        score numeric; evidence_roles jsonb;
BEGIN
    PERFORM discovery_guard(p_user,p_candidate);
    PERFORM FROM candidate_profile WHERE candidate_id=p_candidate FOR UPDATE;
    ctx := job_validation_context(p_user,p_candidate,p_job,false);
    IF ctx IS NULL THEN RETURN NULL; END IF;
    PERFORM FROM job_source_listing WHERE listing_id=(ctx->>'listing_id')::uuid FOR UPDATE;
    PERFORM FROM job WHERE job_id=p_job FOR UPDATE;
    ctx := job_validation_context(p_user,p_candidate,p_job,false);
    basis := job_match_profile(p_user,p_candidate);
    IF basis IS NULL OR basis IS DISTINCT FROM p_basis OR ctx IS NULL OR ctx->>'listing_status'='unavailable'
       OR ctx->>'listing_status' IS DISTINCT FROM p_result->>'availability'
       OR ctx->>'source_status' IS DISTINCT FROM p_result->>'source_status'
       OR ctx->>'source_status' IN ('invalid','expired','fake')
       OR NOT EXISTS (SELECT FROM job_analysis a WHERE a.analysis_id=p_analysis AND a.job_id=p_job
          AND a.listing_snapshot_id=(ctx->>'listing_snapshot_id')::uuid AND a.analysis_status='completed'
          AND a.analysis_configuration=p_configuration AND a.configuration_hash=p_digest) THEN RETURN NULL; END IF;
    comparison := p_result-'suitability'-'eligibility_status'-'match_id'-'evaluated_at'-'assessment_status'-'cohort_rank'-'deadline_at';
    eligibility := p_result->>'eligibility_status';
    breakdown := p_result->'suitability';
    score := (breakdown->>'score')::numeric;
    IF ((p_result->>'job_id')::uuid=p_job AND p_result->>'comparison_state'='current_analysis'
        AND breakdown->>'policy_version'='v1.0' AND breakdown->>'evaluation_period'=basis->>'evaluation_period'
        AND eligibility IN ('eligible','ineligible','unknown') AND score BETWEEN 0 AND 100) IS NOT TRUE THEN
        RAISE EXCEPTION 'Invalid match payload' USING ERRCODE='22023';
    END IF;
    IF EXISTS (
        SELECT FROM jsonb_array_elements(comparison->'comparisons') g
        CROSS JOIN LATERAL jsonb_array_elements(g->'candidate_evidence') f
        WHERE NOT coalesce(basis->'fact_ids' ? (f->>'fact_id'),false)
    ) OR EXISTS (
        SELECT FROM jsonb_array_elements(breakdown->'role_alignment'->'candidate_evidence') f
        WHERE NOT coalesce(basis->'fact_ids' ? (f->>'fact_id'),false)
    ) THEN
        RAISE EXCEPTION 'Assessment fact snapshot denied' USING ERRCODE='23514';
    END IF;
    SELECT coalesce(jsonb_agg(ref ORDER BY ref),'[]') INTO evidence_roles FROM (
        SELECT jsonb_build_object('evidence_id',g->'requirement'->'evidence_id','kind',g->'requirement'->'kind',
               'fact_id',f->'fact_id','role',
               CASE WHEN g->>'satisfied'='true' THEN 'supports_requirement' ELSE 'documents_explicit_gap' END) AS ref
        FROM jsonb_array_elements(comparison->'comparisons') g
        CROSS JOIN LATERAL jsonb_array_elements(g->'candidate_evidence') f
        WHERE g->>'satisfied' IN ('true','false')
        UNION ALL
        SELECT jsonb_build_object('evidence_id',NULL,'kind','career_role_relevance','fact_id',f->'fact_id',
                                  'role','supports_requirement')
        FROM jsonb_array_elements(breakdown->'role_alignment'->'candidate_evidence') f
    ) cited;
    breakdown := breakdown || jsonb_build_object('role_evidence_hash',basis->>'role_evidence_hash',
        'comparison',comparison,'fact_evidence_roles',evidence_roles);
    INSERT INTO job_match(candidate_id,job_id,analysis_id,profile_version,candidate_fact_snapshot_hash,match_score,
                          eligibility_status,score_breakdown,matched_skills,missing_skills,match_reasons,evaluated_at)
    VALUES(p_candidate,p_job,p_analysis,(basis->>'profile_version')::integer,basis->>'fact_hash',score,
           eligibility,breakdown,
           coalesce((SELECT jsonb_agg(g->'requirement'->'items') FROM jsonb_array_elements(comparison->'comparisons') g
                     WHERE g->'requirement'->>'kind'='skill' AND g->>'satisfied'='true'),'[]'),
           coalesce((SELECT jsonb_agg(g->'requirement'->'items') FROM jsonb_array_elements(comparison->'comparisons') g
                     WHERE g->'requirement'->>'kind'='skill' AND g->>'satisfied'='false'),'[]'),
           coalesce((SELECT jsonb_agg(g->'explanation') FROM jsonb_array_elements(comparison->'comparisons') g),'[]'),
           statement_timestamp())
    ON CONFLICT DO NOTHING RETURNING match_id INTO inserted;
    IF inserted IS NULL THEN
        SELECT match_id INTO STRICT chosen FROM job_match WHERE candidate_id=p_candidate AND job_id=p_job
          AND analysis_id=p_analysis AND profile_version=(basis->>'profile_version')::integer
          AND candidate_fact_snapshot_hash=basis->>'fact_hash'
          AND score_breakdown->>'policy_version'='v1.0' AND score_breakdown->>'evaluation_period'=basis->>'evaluation_period'
          AND score_breakdown->>'role_evidence_hash'=basis->>'role_evidence_hash';
        RETURN chosen;
    END IF;
    INSERT INTO job_match_fact(match_id,fact_id,relation_type,evidence_detail)
    SELECT inserted,(ref->>'fact_id')::uuid,CASE WHEN bool_and(ref->>'role'='supports_requirement') THEN 'supports_requirement'
        WHEN bool_and(ref->>'role'='documents_explicit_gap') THEN 'documents_explicit_gap'
        ELSE 'supports_and_documents_explicit_gap' END,
        jsonb_build_object('requirements',jsonb_agg((ref-'fact_id') ORDER BY ref))
    FROM jsonb_array_elements(evidence_roles) ref GROUP BY ref->>'fact_id';
    RETURN inserted;
END $$;

CREATE FUNCTION @SCHEMA@.job_match_read(p_user uuid,p_candidate uuid,p_kind text,p_ids uuid[],p_configuration jsonb,
                                      p_digest text,p_policy text,p_offset integer,p_limit integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE basis jsonb; result jsonb;
BEGIN
    PERFORM discovery_guard(p_user,p_candidate);
    IF p_kind NOT IN ('current','history','ids') OR p_offset NOT BETWEEN 0 AND 1000000
        OR p_limit NOT BETWEEN 1 AND 60 OR coalesce(cardinality(p_ids),0)>4 THEN
        RAISE EXCEPTION 'Invalid match page' USING ERRCODE='22023';
    END IF;
    basis := job_match_profile(p_user,p_candidate);
    WITH owned AS MATERIALIZED (
        SELECT m.*,a.listing_snapshot_id,j.deadline_at,
               coalesce(m.profile_version=(basis->>'profile_version')::integer
                 AND m.candidate_fact_snapshot_hash=basis->>'fact_hash'
                 AND m.score_breakdown->>'role_evidence_hash'=basis->>'role_evidence_hash'
                 AND m.score_breakdown->>'evaluation_period'=basis->>'evaluation_period'
                 AND m.score_breakdown->>'policy_version'=p_policy
                 AND a.analysis_configuration=p_configuration AND a.configuration_hash=p_digest,false) AS inputs_current
        FROM job_match m JOIN job_analysis a USING(analysis_id) JOIN job j ON j.job_id=m.job_id
        WHERE m.candidate_id=p_candidate
    ), contexts AS MATERIALIZED (
        SELECT o.*,CASE WHEN inputs_current THEN job_validation_context(p_user,p_candidate,o.job_id,false) END AS ctx
        FROM owned o
    ), ranked AS MATERIALIZED (
        SELECT match_id,ctx->>'listing_status' AS availability,
               row_number() OVER (PARTITION BY eligibility_status,ctx->>'listing_status',score_breakdown->>'coverage_band'
                   ORDER BY match_score DESC,deadline_at ASC NULLS LAST,
                     coalesce(greatest((ctx->>'posted_at')::timestamptz,(ctx->>'source_updated_at')::timestamptz),
                              (ctx->>'retrieved_at')::timestamptz) DESC NULLS LAST,job_id) AS rank
        FROM contexts WHERE listing_snapshot_id=(ctx->>'listing_snapshot_id')::uuid
           AND ctx->>'listing_status'<>'unavailable' AND ctx->>'source_status' NOT IN ('invalid','expired','fake')
    ), visible AS (
        SELECT c.*,r.rank,r.availability
        FROM contexts c LEFT JOIN ranked r USING(match_id)
        WHERE (p_kind='current' AND r.rank IS NOT NULL) OR p_kind='history'
           OR (p_kind='ids' AND c.match_id=ANY(p_ids))
    ), numbered AS (
        SELECT v.*,row_number() OVER (ORDER BY
            CASE WHEN p_kind='current' THEN eligibility_status END,
            CASE WHEN p_kind='current' THEN availability END DESC,
            CASE WHEN p_kind='current' THEN CASE score_breakdown->>'coverage_band'
                WHEN '100' THEN 1 WHEN '90_to_100' THEN 2 ELSE 3 END END,
            CASE WHEN p_kind='current' THEN rank END,
            evaluated_at DESC,match_id) AS position
        FROM visible v
    ), page AS (
        SELECT * FROM numbered ORDER BY position OFFSET p_offset LIMIT p_limit
    )
    SELECT jsonb_build_object('total',(SELECT count(*) FROM numbered),'jobs',
        coalesce(jsonb_agg((score_breakdown->'comparison') || jsonb_build_object(
            'suitability',(score_breakdown-'comparison'-'role_evidence_hash') || jsonb_build_object('score',match_score::text),
            'availability',coalesce(availability,score_breakdown->'comparison'->>'availability'),
            'source_status',coalesce(ctx->>'source_status',score_breakdown->'comparison'->>'source_status'),
            'eligibility_status',eligibility_status,'match_id',match_id,'evaluated_at',evaluated_at,'cohort_rank',rank,
            'assessment_status',CASE WHEN rank IS NULL THEN 'historical' ELSE 'current' END,
            'deadline_at',CASE WHEN rank IS NOT NULL THEN deadline_at END) ORDER BY position),'[]'))
    INTO result FROM page;
    RETURN result;
END $$;

REVOKE ALL ON FUNCTION @SCHEMA@.job_match_fact_owner(),@SCHEMA@.job_match_profile(uuid,uuid),
    @SCHEMA@.job_match_write(uuid,uuid,uuid,uuid,jsonb,jsonb,text,jsonb),
    @SCHEMA@.job_match_read(uuid,uuid,text,uuid[],jsonb,text,text,integer,integer) FROM PUBLIC,ajh_runtime;
GRANT EXECUTE ON FUNCTION @SCHEMA@.job_match_profile(uuid,uuid),
    @SCHEMA@.job_match_write(uuid,uuid,uuid,uuid,jsonb,jsonb,text,jsonb),
    @SCHEMA@.job_match_read(uuid,uuid,text,uuid[],jsonb,text,text,integer,integer) TO ajh_runtime;
