CREATE TABLE @SCHEMA@.job_requirement_review (
    review_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    candidate_id uuid NOT NULL REFERENCES @SCHEMA@.candidate_profile(candidate_id) ON DELETE RESTRICT,
    job_id uuid NOT NULL REFERENCES @SCHEMA@.job(job_id) ON DELETE RESTRICT,
    listing_snapshot_id uuid NOT NULL REFERENCES @SCHEMA@.job_listing_snapshot(listing_snapshot_id) ON DELETE RESTRICT,
    configuration_hash text NOT NULL CHECK (configuration_hash ~ '^[0-9a-f]{64}$'),
    review_version integer NOT NULL CHECK (review_version > 0),
    reviewed_by_user_id uuid NOT NULL REFERENCES @SCHEMA@.user_account(user_id) ON DELETE RESTRICT,
    reviewed_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    review_status varchar(16) NOT NULL CHECK (review_status IN ('draft','validated')),
    review_evidence jsonb NOT NULL,
    edit_version integer NOT NULL DEFAULT 1 CHECK (edit_version > 0),
    UNIQUE(candidate_id,job_id,review_version),
    UNIQUE(candidate_id,job_id,review_id),
    CONSTRAINT ck_job_review_evidence CHECK ((
        jsonb_typeof(review_evidence)='object'
        AND jsonb_typeof(review_evidence->'validation_configuration')='object'
        AND jsonb_typeof(review_evidence->'decisions')='array'
        AND jsonb_typeof(review_evidence->'baseline_groups')='array'
        AND jsonb_typeof(review_evidence->'validated_groups')='array'
        AND jsonb_typeof(review_evidence->'coverage')='object'
        AND jsonb_typeof(review_evidence->'unresolved_evidence_ids')='array'
        AND jsonb_typeof(review_evidence->'reviewed_full_listing')='boolean'
        AND (review_status='draft' OR (review_evidence->'coverage'->'checks_passed'='true'::jsonb
             AND review_evidence->'reviewed_full_listing'='true'::jsonb
             AND jsonb_array_length(review_evidence->'validated_groups')>0))
    ) IS TRUE)
);
CREATE UNIQUE INDEX uq_job_review_open_draft ON @SCHEMA@.job_requirement_review
    (candidate_id,job_id,listing_snapshot_id,configuration_hash) WHERE review_status='draft';
REVOKE ALL ON TABLE @SCHEMA@.job_requirement_review FROM PUBLIC,ajh_runtime;

CREATE FUNCTION @SCHEMA@.job_review_integrity() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
BEGIN
    IF TG_OP='DELETE' THEN
        RAISE EXCEPTION 'Requirement review history is immutable' USING ERRCODE='23514';
    END IF;
    IF TG_OP='UPDATE' THEN
        IF OLD.review_status='validated' OR NEW.edit_version<>OLD.edit_version+1
           OR (NEW.review_id,NEW.candidate_id,NEW.job_id,NEW.listing_snapshot_id,NEW.configuration_hash,
               NEW.review_version,NEW.reviewed_by_user_id)
              IS DISTINCT FROM (OLD.review_id,OLD.candidate_id,OLD.job_id,OLD.listing_snapshot_id,OLD.configuration_hash,
               OLD.review_version,OLD.reviewed_by_user_id)
           OR NEW.review_evidence->'baseline_groups' IS DISTINCT FROM OLD.review_evidence->'baseline_groups'
           OR NEW.review_evidence->'validation_configuration' IS DISTINCT FROM OLD.review_evidence->'validation_configuration' THEN
            RAISE EXCEPTION 'Invalid requirement review update' USING ERRCODE='23514';
        END IF;
    ELSIF NEW.review_status<>'draft' OR NEW.edit_version<>1 OR NOT EXISTS (
        SELECT FROM candidate_profile WHERE candidate_id=NEW.candidate_id AND user_id=NEW.reviewed_by_user_id
    ) OR NOT EXISTS (
        SELECT FROM job_listing_snapshot n JOIN job_source_listing l USING(listing_id)
        WHERE n.listing_snapshot_id=NEW.listing_snapshot_id AND l.job_id=NEW.job_id
    ) THEN
        RAISE EXCEPTION 'Requirement review ownership or snapshot mismatch' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER job_review_integrity BEFORE INSERT OR UPDATE OR DELETE ON @SCHEMA@.job_requirement_review
    FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.job_review_integrity();

CREATE FUNCTION @SCHEMA@.job_review_read(p_user uuid,p_candidate uuid,p_job uuid,p_review uuid,p_snapshot uuid,
                                         p_digest text,p_offset integer,p_limit integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE result jsonb;
BEGIN
    IF job_validation_context(p_user,p_candidate,p_job,true) IS NULL THEN RETURN NULL; END IF;
    IF p_offset NOT BETWEEN 0 AND 1000000 OR p_limit NOT BETWEEN 1 AND 60 THEN
        RAISE EXCEPTION 'Invalid review page' USING ERRCODE='22023';
    END IF;
    WITH owned AS MATERIALIZED (
        SELECT * FROM job_requirement_review r WHERE r.candidate_id=p_candidate AND r.job_id=p_job
          AND (p_review IS NULL OR r.review_id=p_review)
          AND (p_snapshot IS NULL OR r.listing_snapshot_id=p_snapshot)
          AND (p_digest IS NULL OR r.configuration_hash=p_digest)
    ), page AS (
        SELECT * FROM owned ORDER BY review_version DESC OFFSET p_offset LIMIT p_limit
    )
    SELECT jsonb_build_object('total',(SELECT count(*) FROM owned),'reviews',coalesce(jsonb_agg(
        CASE WHEN p_review IS NOT NULL OR p_snapshot IS NOT NULL THEN to_jsonb(page)
             ELSE to_jsonb(page)-'review_evidence'-'reviewed_by_user_id'-'candidate_id' END
        ORDER BY review_version DESC),'[]')) INTO result FROM page;
    RETURN result;
END $$;

CREATE FUNCTION @SCHEMA@.job_review_write(p_user uuid,p_candidate uuid,p_job uuid,p_action text,p_review uuid,
    p_edit integer,p_snapshot uuid,p_digest text,p_evidence jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
DECLARE ctx jsonb; changed job_requirement_review; version integer;
BEGIN
    PERFORM discovery_guard(p_user,p_candidate);
    PERFORM FROM candidate_profile WHERE candidate_id=p_candidate FOR UPDATE;
    ctx := job_validation_context(p_user,p_candidate,p_job,false);
    IF ctx IS NULL THEN RETURN NULL; END IF;
    PERFORM FROM job_source_listing WHERE listing_id=(ctx->>'listing_id')::uuid FOR UPDATE;
    PERFORM FROM job WHERE job_id=p_job FOR UPDATE;
    ctx := job_validation_context(p_user,p_candidate,p_job,false);
    IF ctx IS NULL OR (ctx->>'listing_snapshot_id')::uuid IS DISTINCT FROM p_snapshot
       OR ctx->>'listing_status'='unavailable' OR ctx->>'source_status' IN ('invalid','expired','fake') THEN
        RETURN NULL;
    END IF;
    IF p_action='create' AND p_review IS NULL AND p_edit IS NULL THEN
        IF EXISTS (SELECT FROM job_requirement_review WHERE candidate_id=p_candidate AND job_id=p_job
                    AND listing_snapshot_id=p_snapshot AND configuration_hash=p_digest AND review_status='draft') THEN
            RETURN NULL;
        END IF;
        SELECT coalesce(max(review_version),0)+1 INTO version FROM job_requirement_review
            WHERE candidate_id=p_candidate AND job_id=p_job;
        INSERT INTO job_requirement_review(candidate_id,job_id,listing_snapshot_id,configuration_hash,review_version,
            reviewed_by_user_id,review_status,review_evidence)
        VALUES(p_candidate,p_job,p_snapshot,p_digest,version,p_user,'draft',p_evidence) RETURNING * INTO changed;
    ELSIF p_action IN ('update','finalize') THEN
        UPDATE job_requirement_review
        SET review_evidence=p_evidence, edit_version=edit_version+1, reviewed_at=statement_timestamp(),
            review_status=CASE WHEN p_action='finalize' THEN 'validated' ELSE 'draft' END
        WHERE review_id=p_review AND candidate_id=p_candidate AND reviewed_by_user_id=p_user AND job_id=p_job
          AND edit_version=p_edit AND listing_snapshot_id=p_snapshot AND configuration_hash=p_digest AND review_status='draft'
          AND (p_action<>'finalize' OR (
              review_evidence->'decisions'=p_evidence->'decisions'
              AND review_evidence->'reviewed_full_listing'=p_evidence->'reviewed_full_listing'))
        RETURNING * INTO changed;
    END IF;
    IF changed.review_id IS NULL THEN RETURN NULL; END IF;
    RETURN to_jsonb(changed);
END $$;

ALTER TABLE @SCHEMA@.job_match ALTER COLUMN analysis_id DROP NOT NULL,
    ADD COLUMN review_id uuid,
    ADD CONSTRAINT ck_job_match_one_analysis CHECK (num_nonnulls(analysis_id,review_id)=1),
    ADD CONSTRAINT fk_job_match_review FOREIGN KEY (candidate_id,job_id,review_id)
        REFERENCES @SCHEMA@.job_requirement_review(candidate_id,job_id,review_id) ON DELETE RESTRICT;
CREATE UNIQUE INDEX uq_job_match_review_inputs ON @SCHEMA@.job_match(candidate_id,job_id,review_id,profile_version,
    candidate_fact_snapshot_hash,(score_breakdown->>'policy_version'),(score_breakdown->>'evaluation_period'),
    (score_breakdown->>'role_evidence_hash')) WHERE review_id IS NOT NULL;
CREATE INDEX ix_job_match_review ON @SCHEMA@.job_match(review_id) WHERE review_id IS NOT NULL;

CREATE FUNCTION @SCHEMA@.job_match_review_basis() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
BEGIN
    IF NEW.review_id IS NOT NULL AND NOT EXISTS (
        SELECT FROM job_requirement_review r
        WHERE r.review_id=NEW.review_id AND r.candidate_id=NEW.candidate_id AND r.job_id=NEW.job_id
          AND r.review_status='validated'
          AND (job_validation_context(r.reviewed_by_user_id,r.candidate_id,r.job_id,false)->>'listing_snapshot_id')::uuid
              =r.listing_snapshot_id
    ) THEN
        RAISE EXCEPTION 'Reviewed assessment basis denied' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER job_match_review_basis BEFORE INSERT ON @SCHEMA@.job_match
    FOR EACH ROW EXECUTE FUNCTION @SCHEMA@.job_match_review_basis();

REVOKE ALL ON FUNCTION @SCHEMA@.job_review_integrity(),@SCHEMA@.job_match_review_basis(),
    @SCHEMA@.job_review_read(uuid,uuid,uuid,uuid,uuid,text,integer,integer),
    @SCHEMA@.job_review_write(uuid,uuid,uuid,text,uuid,integer,uuid,text,jsonb) FROM PUBLIC,ajh_runtime;
GRANT EXECUTE ON FUNCTION @SCHEMA@.job_review_read(uuid,uuid,uuid,uuid,uuid,text,integer,integer),
    @SCHEMA@.job_review_write(uuid,uuid,uuid,text,uuid,integer,uuid,text,jsonb) TO ajh_runtime;

CREATE FUNCTION @SCHEMA@.job_match_write(p_user uuid,p_candidate uuid,p_job uuid,p_analysis uuid,p_review uuid,p_basis jsonb,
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
       OR num_nonnulls(p_analysis,p_review)<>1
       OR (p_analysis IS NOT NULL AND NOT EXISTS (
           SELECT FROM job_analysis a WHERE a.analysis_id=p_analysis AND a.job_id=p_job
           AND a.listing_snapshot_id=(ctx->>'listing_snapshot_id')::uuid AND a.analysis_status='completed'
           AND a.analysis_configuration=p_configuration AND a.configuration_hash=p_digest))
       OR (p_review IS NOT NULL AND NOT EXISTS (
           SELECT FROM job_requirement_review r WHERE r.review_id=p_review AND r.job_id=p_job
           AND r.candidate_id=p_candidate AND r.reviewed_by_user_id=p_user AND r.review_status='validated'
           AND r.listing_snapshot_id=(ctx->>'listing_snapshot_id')::uuid AND r.configuration_hash=p_digest
           AND r.review_evidence->'validation_configuration'=p_configuration))
       THEN RETURN NULL; END IF;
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
    INSERT INTO job_match(candidate_id,job_id,analysis_id,review_id,profile_version,candidate_fact_snapshot_hash,match_score,
                          eligibility_status,score_breakdown,matched_skills,missing_skills,match_reasons,evaluated_at)
    VALUES(p_candidate,p_job,p_analysis,p_review,(basis->>'profile_version')::integer,basis->>'fact_hash',score,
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
          AND analysis_id IS NOT DISTINCT FROM p_analysis AND review_id IS NOT DISTINCT FROM p_review
          AND profile_version=(basis->>'profile_version')::integer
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

CREATE OR REPLACE FUNCTION @SCHEMA@.job_match_write(p_user uuid,p_candidate uuid,p_job uuid,p_analysis uuid,p_basis jsonb,
                                        p_configuration jsonb,p_digest text,p_result jsonb) RETURNS uuid
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,@SCHEMA@,pg_temp AS $$
    SELECT job_match_write(p_user,p_candidate,p_job,p_analysis,NULL::uuid,p_basis,p_configuration,p_digest,p_result)
$$;

CREATE OR REPLACE FUNCTION @SCHEMA@.job_match_read(p_user uuid,p_candidate uuid,p_kind text,p_ids uuid[],p_configuration jsonb,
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
        SELECT m.*,coalesce(a.listing_snapshot_id,r.listing_snapshot_id) AS listing_snapshot_id,
               r.review_version,j.deadline_at,
               coalesce(m.profile_version=(basis->>'profile_version')::integer
                 AND m.candidate_fact_snapshot_hash=basis->>'fact_hash'
                 AND m.score_breakdown->>'role_evidence_hash'=basis->>'role_evidence_hash'
                 AND m.score_breakdown->>'evaluation_period'=basis->>'evaluation_period'
                 AND m.score_breakdown->>'policy_version'=p_policy
                 AND coalesce(a.analysis_configuration,r.review_evidence->'validation_configuration')=p_configuration
                 AND coalesce(a.configuration_hash,r.configuration_hash)=p_digest,false) AS inputs_current
        FROM job_match m LEFT JOIN job_analysis a USING(analysis_id)
        LEFT JOIN job_requirement_review r USING(review_id) JOIN job j ON j.job_id=m.job_id
        WHERE m.candidate_id=p_candidate
    ), contexts AS MATERIALIZED (
        SELECT o.*,CASE WHEN inputs_current THEN job_validation_context(p_user,p_candidate,o.job_id,false) END AS ctx
        FROM owned o
    ), eligible AS MATERIALIZED (
        SELECT *,row_number() OVER (PARTITION BY job_id ORDER BY (review_id IS NOT NULL) DESC,
                                          review_version DESC NULLS LAST,evaluated_at DESC,match_id) AS preferred
        FROM contexts WHERE listing_snapshot_id=(ctx->>'listing_snapshot_id')::uuid
           AND ctx->>'listing_status'<>'unavailable' AND ctx->>'source_status' NOT IN ('invalid','expired','fake')
    ), ranked AS MATERIALIZED (
        SELECT match_id,ctx->>'listing_status' AS availability,
               row_number() OVER (PARTITION BY eligibility_status,ctx->>'listing_status',score_breakdown->>'coverage_band'
                   ORDER BY match_score DESC,deadline_at ASC NULLS LAST,
                     coalesce(greatest((ctx->>'posted_at')::timestamptz,(ctx->>'source_updated_at')::timestamptz),
                              (ctx->>'retrieved_at')::timestamptz) DESC NULLS LAST,job_id) AS rank
        FROM eligible WHERE preferred=1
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
            'deadline_at',CASE WHEN rank IS NOT NULL THEN deadline_at END,
            'analysis_provenance',CASE WHEN review_id IS NOT NULL THEN 'human_reviewed' ELSE 'automatic' END,
            'review_id',review_id,'review_version',review_version,'evidence_snapshot_id',listing_snapshot_id,
            'evidence_fresh',coalesce(listing_snapshot_id=(ctx->>'listing_snapshot_id')::uuid,false)) ORDER BY position),'[]'))
    INTO result FROM page;
    RETURN result;
END $$;

REVOKE ALL ON FUNCTION @SCHEMA@.job_match_write(uuid,uuid,uuid,uuid,uuid,jsonb,jsonb,text,jsonb) FROM PUBLIC,ajh_runtime;
GRANT EXECUTE ON FUNCTION @SCHEMA@.job_match_write(uuid,uuid,uuid,uuid,uuid,jsonb,jsonb,text,jsonb) TO ajh_runtime;
