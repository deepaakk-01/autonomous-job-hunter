"""Create the durable AI execution ledger and restrict writes to scoped functions."""
import sqlalchemy as sa
from alembic import op

revision = "0009_ai_execution"
down_revision = "0008_role_suggestions"
branch_labels = None
depends_on = None

TABLES = ('workflow_run', 'agent_run', 'budget_setting', 'budget_reservation', 'model_usage_record', 'candidate_privacy_setting', 'user_consent', 'audit_log')

DDL = """
CREATE TABLE workflow_run (
	workflow_run_id UUID DEFAULT gen_random_uuid() NOT NULL, 
	candidate_id UUID NOT NULL, 
	workflow_type VARCHAR(64) NOT NULL, 
	status VARCHAR(24) NOT NULL, 
	started_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	error_code VARCHAR(128), 
	error_message TEXT, 
	PRIMARY KEY (workflow_run_id), 
	CONSTRAINT uq_ai_workflow_candidate_id UNIQUE (candidate_id, workflow_run_id), 
	CONSTRAINT ck_ai_workflow_time CHECK (completed_at >= started_at), 
	FOREIGN KEY(candidate_id) REFERENCES candidate_profile (candidate_id) ON DELETE RESTRICT
);
CREATE INDEX ix_ai_workflow_candidate_time ON workflow_run (candidate_id, started_at DESC);
CREATE INDEX ix_ai_workflow_status_time ON workflow_run (status, started_at);
CREATE INDEX ix_ai_workflow_type_status ON workflow_run (workflow_type, status);
CREATE TABLE agent_run (
	agent_run_id UUID DEFAULT gen_random_uuid() NOT NULL, 
	workflow_run_id UUID NOT NULL, 
	agent_name VARCHAR(128) NOT NULL, 
	status VARCHAR(24) NOT NULL, 
	retry_count INTEGER DEFAULT 0 NOT NULL, 
	started_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	error_code VARCHAR(128), 
	PRIMARY KEY (agent_run_id), 
	CONSTRAINT uq_ai_agent_workflow_id UNIQUE (workflow_run_id, agent_run_id), 
	CONSTRAINT ck_ai_agent_time_retry CHECK (completed_at >= started_at AND retry_count >= 0 OR completed_at IS NULL AND retry_count >= 0), 
	FOREIGN KEY(workflow_run_id) REFERENCES workflow_run (workflow_run_id) ON DELETE RESTRICT
);
CREATE INDEX ix_ai_agent_name_status_time ON agent_run (agent_name, status, started_at DESC);
CREATE INDEX ix_ai_agent_workflow_time ON agent_run (workflow_run_id, started_at);
CREATE TABLE budget_setting (
	budget_id UUID DEFAULT gen_random_uuid() NOT NULL, 
	candidate_id UUID NOT NULL, 
	budget_cap NUMERIC(18, 6) NOT NULL, 
	currency CHAR(3) NOT NULL, 
	reset_period VARCHAR(24) NOT NULL, 
	period_start DATE NOT NULL, 
	period_end DATE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (budget_id), 
	CONSTRAINT uq_ai_budget_candidate UNIQUE (candidate_id), 
	CONSTRAINT ck_ai_budget_period CHECK (period_end >= period_start), 
	FOREIGN KEY(candidate_id) REFERENCES candidate_profile (candidate_id) ON DELETE RESTRICT
);
CREATE INDEX ix_ai_budget_period ON budget_setting (period_start, period_end);
CREATE TABLE budget_reservation (
	reservation_id UUID DEFAULT gen_random_uuid() NOT NULL, 
	candidate_id UUID NOT NULL, 
	workflow_run_id UUID NOT NULL, 
	reserved_amount NUMERIC(18, 6) NOT NULL, 
	actual_amount NUMERIC(18, 6), 
	currency CHAR(3) NOT NULL, 
	reservation_status VARCHAR(24) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	settled_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (reservation_id), 
	FOREIGN KEY(candidate_id, workflow_run_id) REFERENCES workflow_run (candidate_id, workflow_run_id) ON DELETE RESTRICT, 
	CONSTRAINT ck_ai_reservation_time CHECK (settled_at >= created_at), 
	FOREIGN KEY(candidate_id) REFERENCES candidate_profile (candidate_id) ON DELETE RESTRICT, 
	FOREIGN KEY(workflow_run_id) REFERENCES workflow_run (workflow_run_id) ON DELETE RESTRICT
);
CREATE INDEX ix_ai_reservation_candidate_status_time ON budget_reservation (candidate_id, reservation_status, created_at);
CREATE INDEX ix_ai_reservation_workflow ON budget_reservation (workflow_run_id);
CREATE TABLE model_usage_record (
	usage_id UUID DEFAULT gen_random_uuid() NOT NULL, 
	candidate_id UUID NOT NULL, 
	workflow_run_id UUID NOT NULL, 
	agent_run_id UUID, 
	provider VARCHAR(128) NOT NULL, 
	model VARCHAR(128) NOT NULL, 
	input_tokens INTEGER DEFAULT 0 NOT NULL, 
	output_tokens INTEGER DEFAULT 0 NOT NULL, 
	cost NUMERIC(18, 8) NOT NULL, 
	currency CHAR(3) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (usage_id), 
	FOREIGN KEY(candidate_id, workflow_run_id) REFERENCES workflow_run (candidate_id, workflow_run_id) ON DELETE RESTRICT, 
	FOREIGN KEY(workflow_run_id, agent_run_id) REFERENCES agent_run (workflow_run_id, agent_run_id) ON DELETE RESTRICT, 
	CONSTRAINT ck_ai_usage_tokens CHECK (input_tokens >= 0 AND output_tokens >= 0), 
	FOREIGN KEY(candidate_id) REFERENCES candidate_profile (candidate_id) ON DELETE RESTRICT, 
	FOREIGN KEY(workflow_run_id) REFERENCES workflow_run (workflow_run_id) ON DELETE RESTRICT, 
	FOREIGN KEY(agent_run_id) REFERENCES agent_run (agent_run_id) ON DELETE RESTRICT
);
CREATE INDEX ix_ai_usage_agent ON model_usage_record (agent_run_id);
CREATE INDEX ix_ai_usage_candidate_time ON model_usage_record (candidate_id, created_at DESC);
CREATE INDEX ix_ai_usage_provider_model_time ON model_usage_record (provider, model, created_at);
CREATE INDEX ix_ai_usage_workflow_time ON model_usage_record (workflow_run_id, created_at);
CREATE TABLE candidate_privacy_setting (
	privacy_setting_id UUID DEFAULT gen_random_uuid() NOT NULL, 
	candidate_id UUID NOT NULL, 
	retention_days INTEGER NOT NULL, 
	allow_profile_processing BOOLEAN NOT NULL, 
	allow_document_storage BOOLEAN NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (privacy_setting_id), 
	CONSTRAINT uq_ai_privacy_candidate UNIQUE (candidate_id), 
	CONSTRAINT ck_ai_privacy_retention CHECK (retention_days >= 0), 
	FOREIGN KEY(candidate_id) REFERENCES candidate_profile (candidate_id) ON DELETE RESTRICT
);
CREATE TABLE user_consent (
	consent_id UUID DEFAULT gen_random_uuid() NOT NULL, 
	user_id UUID NOT NULL, 
	consent_type VARCHAR(64) NOT NULL, 
	policy_version VARCHAR(64) NOT NULL, 
	accepted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	revoked_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (consent_id), 
	CONSTRAINT ck_ai_consent_time CHECK (revoked_at >= accepted_at), 
	FOREIGN KEY(user_id) REFERENCES user_account (user_id) ON DELETE RESTRICT
);
CREATE INDEX ix_ai_consent_type_version ON user_consent (consent_type, policy_version);
CREATE INDEX ix_ai_consent_user_type_time ON user_consent (user_id, consent_type, accepted_at DESC);
CREATE TABLE audit_log (
	audit_id UUID DEFAULT gen_random_uuid() NOT NULL, 
	user_id UUID NOT NULL, 
	candidate_id UUID, 
	action_type VARCHAR(64) NOT NULL, 
	entity_type VARCHAR(64) NOT NULL, 
	entity_id UUID, 
	action_details JSONB DEFAULT '{}' NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (audit_id), 
	FOREIGN KEY(candidate_id, user_id) REFERENCES candidate_profile (candidate_id, user_id) ON DELETE RESTRICT, 
	FOREIGN KEY(user_id) REFERENCES user_account (user_id) ON DELETE RESTRICT, 
	FOREIGN KEY(candidate_id) REFERENCES candidate_profile (candidate_id) ON DELETE RESTRICT
);
CREATE INDEX ix_ai_audit_action_time ON audit_log (action_type, created_at DESC);
CREATE INDEX ix_ai_audit_candidate_time ON audit_log (candidate_id, created_at DESC);
CREATE INDEX ix_ai_audit_entity_time ON audit_log (entity_type, entity_id, created_at DESC);
CREATE INDEX ix_ai_audit_user_time ON audit_log (user_id, created_at DESC);
"""


def _schema():
    bind = op.get_bind()
    return bind.dialect.identifier_preparer.quote(bind.scalar(sa.text("SELECT current_schema()")))


def upgrade():
    s = _schema()
    op.create_unique_constraint("uq_ai_profile_owner", "candidate_profile", ["candidate_id", "user_id"])
    op.execute(DDL)
    op.execute(f"""
        CREATE FUNCTION {s}.ai_lock(p_user uuid, p_candidate uuid) RETURNS void
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, {s}, pg_temp AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtextextended('ajh-ai-ledger:' || p_candidate::text, 0));
            IF NOT EXISTS (SELECT FROM candidate_profile WHERE candidate_id = p_candidate AND user_id = p_user) THEN
                RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='ai_candidate_unavailable';
            END IF;
        END $$;

        CREATE FUNCTION {s}.ai_period_start() RETURNS date
        LANGUAGE sql STABLE SET search_path = pg_catalog AS $$
        SELECT date_trunc('month', statement_timestamp() AT TIME ZONE 'UTC')::date
        $$;

        CREATE FUNCTION {s}.ai_totals(p_candidate uuid, p_period date)
        RETURNS TABLE(spent numeric, outstanding numeric)
        LANGUAGE sql STABLE SET search_path = pg_catalog, {s}, pg_temp AS $$
        SELECT coalesce(sum(b.actual_amount) FILTER (
            WHERE b.reservation_status = 'settled' AND (b.settled_at AT TIME ZONE 'UTC')::date >= p_period
        ), 0), coalesce(sum(greatest(b.reserved_amount, (
            SELECT ceil(coalesce(sum(u.cost), 0) * 1000000) / 1000000
            FROM model_usage_record u WHERE u.workflow_run_id = b.workflow_run_id
        ))) FILTER (WHERE b.reservation_status IN ('reserved', 'uncertain')), 0)
        FROM budget_reservation b WHERE b.candidate_id = p_candidate
        $$;

        CREATE FUNCTION {s}.ai_settings(p_user uuid, p_candidate uuid, action text, data jsonb) RETURNS jsonb
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, {s}, pg_temp AS $$
        DECLARE period date := ai_period_start();
        DECLARE expiry date := (period + interval '1 month - 1 day')::date;
        DECLARE purpose text := data->>'purpose';
        DECLARE version text := '2026-12-03-v1';
        DECLARE consent uuid;
        DECLARE privacy candidate_privacy_setting%ROWTYPE;
        DECLARE cap numeric;
        DECLARE accrued numeric;
        DECLARE open_amount numeric;
        BEGIN
            PERFORM ai_lock(p_user, p_candidate);
            SELECT * INTO privacy FROM candidate_privacy_setting WHERE candidate_id = p_candidate;
            IF action IN ('accept', 'revoke') THEN
                IF purpose IS NULL OR purpose NOT IN ('resume_extraction', 'role_inference')
                   OR data->>'version' IS DISTINCT FROM version THEN
                    RAISE EXCEPTION 'ai_disclosure_changed';
                END IF;
                SELECT consent_id INTO consent FROM user_consent
                WHERE user_id = p_user AND consent_type = purpose AND policy_version = version AND revoked_at IS NULL;
                IF action = 'accept' AND consent IS NULL THEN
                    INSERT INTO user_consent(user_id, consent_type, policy_version) VALUES(p_user, purpose, version)
                    RETURNING consent_id INTO consent;
                    INSERT INTO audit_log(user_id, candidate_id, action_type, entity_type, entity_id, action_details)
                    VALUES(p_user, p_candidate, 'ai_consent_accepted', 'user_consent', consent,
                           jsonb_build_object('purpose', purpose, 'policy_version', version));
                ELSIF action = 'revoke' AND consent IS NOT NULL THEN
                    UPDATE user_consent SET revoked_at = statement_timestamp() WHERE consent_id = consent;
                    INSERT INTO audit_log(user_id, candidate_id, action_type, entity_type, entity_id, action_details)
                    VALUES(p_user, p_candidate, 'ai_consent_revoked', 'user_consent', consent,
                           jsonb_build_object('purpose', purpose, 'policy_version', version));
                END IF;
            ELSIF action = 'privacy' THEN
                IF jsonb_typeof(data->'allow_profile_processing') IS DISTINCT FROM 'boolean' THEN
                    RAISE EXCEPTION 'ai_privacy_choices_required';
                END IF;
                IF privacy.privacy_setting_id IS NULL THEN
                    IF jsonb_typeof(data->'retention_days') IS DISTINCT FROM 'number'
                       OR (data->>'retention_days')::integer < 1
                       OR jsonb_typeof(data->'allow_document_storage') IS DISTINCT FROM 'boolean' THEN
                        RAISE EXCEPTION 'ai_privacy_choices_required';
                    END IF;
                    INSERT INTO candidate_privacy_setting(candidate_id, retention_days, allow_profile_processing, allow_document_storage)
                    VALUES(p_candidate, (data->>'retention_days')::integer, (data->>'allow_profile_processing')::boolean,
                           (data->>'allow_document_storage')::boolean) RETURNING * INTO privacy;
                ELSE
                    IF privacy.allow_profile_processing = (data->>'allow_profile_processing')::boolean THEN
                        RETURN ai_settings(p_user, p_candidate, 'read', '{{}}'::jsonb);
                    END IF;
                    UPDATE candidate_privacy_setting SET allow_profile_processing = (data->>'allow_profile_processing')::boolean,
                        updated_at = statement_timestamp() WHERE candidate_id = p_candidate RETURNING * INTO privacy;
                END IF;
                INSERT INTO audit_log(user_id, candidate_id, action_type, entity_type, entity_id, action_details)
                VALUES(p_user, p_candidate, 'ai_privacy_updated', 'candidate_privacy_setting', privacy.privacy_setting_id,
                       jsonb_build_object('allow_profile_processing', privacy.allow_profile_processing,
                           'allow_document_storage', privacy.allow_document_storage, 'retention_days', privacy.retention_days));
            ELSIF action = 'budget' THEN
                cap := (data->>'cap')::numeric;
                IF cap IS NULL OR cap < 0 OR cap >= 1000000000000 OR round(cap, 6) <> cap THEN
                    RAISE EXCEPTION 'ai_invalid_budget';
                END IF;
                PERFORM 1 FROM budget_setting WHERE candidate_id = p_candidate FOR UPDATE;
                SELECT spent, outstanding INTO accrued, open_amount FROM ai_totals(p_candidate, period);
                IF cap < accrued + open_amount THEN RAISE EXCEPTION 'ai_budget_has_obligations'; END IF;
                INSERT INTO budget_setting(candidate_id, budget_cap, currency, reset_period, period_start, period_end)
                VALUES(p_candidate, cap, 'USD', 'utc_calendar_month', period, expiry)
                ON CONFLICT(candidate_id) DO UPDATE SET budget_cap = EXCLUDED.budget_cap,
                    period_start = EXCLUDED.period_start, period_end = EXCLUDED.period_end, updated_at = statement_timestamp();
            ELSIF action IS DISTINCT FROM 'read' THEN
                RAISE EXCEPTION 'ai_invalid_action';
            END IF;
            SELECT budget_cap INTO cap FROM budget_setting WHERE candidate_id = p_candidate;
            SELECT spent, outstanding INTO accrued, open_amount FROM ai_totals(p_candidate, period);
            RETURN jsonb_build_object(
                'consents', (SELECT coalesce(jsonb_object_agg(consent_type, consent_id), '{{}}'::jsonb) FROM user_consent
                   WHERE user_id = p_user AND policy_version = version AND revoked_at IS NULL),
                'privacy', CASE WHEN privacy.privacy_setting_id IS NULL THEN NULL ELSE jsonb_build_object(
                    'allow_profile_processing', privacy.allow_profile_processing, 'allow_document_storage', privacy.allow_document_storage,
                    'retention_days', privacy.retention_days) END,
                'route_frozen', EXISTS (SELECT FROM workflow_run w JOIN budget_reservation b USING (workflow_run_id)
                    WHERE w.error_code = 'cost_ceiling_breached' AND b.reservation_status <> 'settled'),
                'budget', jsonb_build_object('cap', coalesce(cap, 0)::text, 'spent', accrued::text,
                    'outstanding', open_amount::text, 'currency', 'USD', 'period_start', period, 'period_end', expiry,
                    'unresolved_reservations', (SELECT count(*) FROM budget_reservation WHERE candidate_id = p_candidate
                      AND reservation_status IN ('reserved', 'uncertain')))
            );
        END $$;
        REVOKE ALL ON FUNCTION {s}.ai_lock(uuid,uuid), {s}.ai_period_start(), {s}.ai_totals(uuid,date),
            {s}.ai_settings(uuid,uuid,text,jsonb) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION {s}.ai_settings(uuid,uuid,text,jsonb) TO ajh_runtime;
    """)
    _execution_functions(s)
    op.execute(f"REVOKE ALL ON TABLE {', '.join(f'{s}.{name}' for name in TABLES)} FROM PUBLIC, ajh_runtime")


def downgrade():
    s = _schema()
    for signature in ('ai_execution(uuid,uuid,text,jsonb)', 'ai_settings(uuid,uuid,text,jsonb)',
                      'ai_totals(uuid,date)', 'ai_period_start()', 'ai_lock(uuid,uuid)'):
        op.execute(f"DROP FUNCTION {s}.{signature}")
    for name in reversed(TABLES):
        op.drop_table(name)
    op.drop_constraint("uq_ai_profile_owner", "candidate_profile", type_="unique")


def _execution_functions(s):
    op.execute(f"""
        CREATE FUNCTION {s}.ai_execution(p_user uuid, p_candidate uuid, action text, data jsonb) RETURNS jsonb
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, {s}, pg_temp AS $$
        DECLARE period date := ai_period_start();
        DECLARE purpose text;
        DECLARE operation text := data->>'operation';
        DECLARE consent uuid := (data->>'consent_id')::uuid;
        DECLARE reservation budget_reservation%ROWTYPE;
        DECLARE workflow workflow_run%ROWTYPE;
        DECLARE attempt agent_run%ROWTYPE;
        DECLARE cap numeric;
        DECLARE ceiling numeric;
        DECLARE accrued numeric;
        DECLARE exposure numeric;
        DECLARE actual numeric;
        DECLARE attempt_count integer;
        DECLARE exceeded boolean := coalesce((data->>'ceiling_breached')::boolean, false);
        BEGIN
            PERFORM ai_lock(p_user, p_candidate);
            IF action IN ('reconcile', 'interrupt') AND session_user <> 'ajh_migrator' THEN
                RAISE EXCEPTION USING ERRCODE='42501', MESSAGE='ai_reconciliation_denied';
            END IF;
            IF action <> 'reserve' THEN
                SELECT * INTO reservation FROM budget_reservation WHERE candidate_id = p_candidate
                    AND reservation_id = (data->>'reservation_id')::uuid FOR UPDATE;
                IF NOT FOUND OR reservation.reservation_status = 'settled' THEN RAISE EXCEPTION 'ai_reservation_inactive'; END IF;
                SELECT * INTO workflow FROM workflow_run WHERE workflow_run_id = reservation.workflow_run_id;
                operation := workflow.workflow_type;
            END IF;
            purpose := CASE WHEN operation = 'role_inference' THEN 'role_inference'
                WHEN operation IN ('resume_extraction', 'resume_recovery') THEN 'resume_extraction' END;
            IF purpose IS NULL THEN RAISE EXCEPTION 'ai_invalid_action'; END IF;
            IF action IN ('reserve', 'authorize', 'start') THEN
                IF NOT EXISTS (SELECT FROM candidate_privacy_setting WHERE candidate_id = p_candidate
                    AND allow_profile_processing AND (purpose = 'role_inference' OR allow_document_storage)) THEN
                    RAISE EXCEPTION 'profile_processing_restricted';
                END IF;
                IF action = 'reserve' THEN
                    SELECT consent_id INTO consent FROM user_consent WHERE user_id = p_user AND consent_type = purpose
                        AND policy_version = '2026-12-03-v1' AND revoked_at IS NULL;
                END IF;
                IF consent IS NULL OR NOT EXISTS (SELECT FROM user_consent WHERE consent_id = consent
                    AND user_id = p_user AND consent_type = purpose AND policy_version = '2026-12-03-v1' AND revoked_at IS NULL) THEN
                    RAISE EXCEPTION 'recorded_consent_required';
                END IF;
                IF NOT EXISTS (SELECT FROM candidate_document WHERE candidate_id = p_candidate
                    AND document_id = (data->>'document_id')::uuid AND is_current_master AND document_type = 'master_resume') THEN
                    RAISE EXCEPTION 'ai_source_changed';
                END IF;
                IF EXISTS (SELECT FROM workflow_run w JOIN budget_reservation b USING (workflow_run_id)
                    WHERE w.error_code = 'cost_ceiling_breached' AND b.reservation_status <> 'settled') THEN
                    RAISE EXCEPTION 'unverifiable_provider_cost';
                END IF;
                IF action <> 'reserve' AND (workflow.status <> 'started' OR reservation.reservation_status <> 'reserved') THEN
                    RAISE EXCEPTION 'ai_reservation_inactive';
                END IF;
            END IF;
            IF action = 'reserve' THEN
                ceiling := (data->>'ceiling')::numeric;
                IF operation = 'role_inference' AND EXISTS (
                    SELECT FROM workflow_run WHERE candidate_id = p_candidate
                        AND workflow_type = operation AND status = 'started'
                ) THEN RAISE EXCEPTION 'active_inference'; END IF;
                IF operation = 'role_inference' AND EXISTS (
                    SELECT FROM role_suggestion r JOIN candidate_profile p USING (candidate_id)
                    WHERE r.candidate_id = p_candidate AND r.based_on_profile_version = p.profile_version
                      AND r.status = 'suggested'
                ) THEN RAISE EXCEPTION 'roles_already_available'; END IF;
                IF data->>'currency' IS DISTINCT FROM 'USD' OR ceiling IS NULL OR ceiling < 0
                    OR ceiling >= 1000000000000 OR round(ceiling, 6) <> ceiling THEN
                    RAISE EXCEPTION 'unverifiable_provider_cost';
                END IF;
                INSERT INTO budget_setting(candidate_id, budget_cap, currency, reset_period, period_start, period_end)
                VALUES(p_candidate, 0, 'USD', 'utc_calendar_month', period, (period + interval '1 month - 1 day')::date)
                ON CONFLICT(candidate_id) DO UPDATE SET period_start = EXCLUDED.period_start, period_end = EXCLUDED.period_end
                    WHERE budget_setting.period_start <> EXCLUDED.period_start;
                SELECT budget_cap INTO cap FROM budget_setting WHERE candidate_id = p_candidate FOR UPDATE;
                SELECT spent, outstanding INTO accrued, exposure FROM ai_totals(p_candidate, period);
                IF ceiling > 0 AND cap = 0 THEN RAISE EXCEPTION 'budget_configuration_required'; END IF;
                IF ceiling > 0 AND accrued + exposure + ceiling > cap THEN RAISE EXCEPTION 'budget_exhausted'; END IF;
                INSERT INTO workflow_run(candidate_id, workflow_type, status) VALUES(p_candidate, operation, 'started')
                    RETURNING * INTO workflow;
                INSERT INTO budget_reservation(candidate_id, workflow_run_id, reserved_amount, currency, reservation_status)
                VALUES(p_candidate, workflow.workflow_run_id, ceiling, 'USD', 'reserved') RETURNING * INTO reservation;
                RETURN jsonb_build_object('reservation_id', reservation.reservation_id, 'consent_id', consent);
            ELSIF action = 'start' THEN
                SELECT count(*) INTO attempt_count FROM agent_run WHERE workflow_run_id = workflow.workflow_run_id;
                IF attempt_count >= 4 THEN RAISE EXCEPTION 'external_attempt_limit'; END IF;
                IF EXISTS (SELECT FROM agent_run WHERE workflow_run_id = workflow.workflow_run_id AND status = 'started') THEN
                    RAISE EXCEPTION 'ai_attempt_already_active';
                END IF;
                INSERT INTO agent_run(workflow_run_id, agent_name, status, retry_count)
                VALUES(workflow.workflow_run_id, operation, 'started', attempt_count) RETURNING * INTO attempt;
                RETURN jsonb_build_object('attempt_id', attempt.agent_run_id);
            ELSIF action IN ('finish', 'reconcile') THEN
                SELECT * INTO attempt FROM agent_run WHERE workflow_run_id = workflow.workflow_run_id
                    AND agent_run_id = (data->>'attempt_id')::uuid FOR UPDATE;
                IF NOT FOUND OR (action = 'finish' AND (attempt.status <> 'started' OR workflow.status <> 'started'))
                    OR (action = 'reconcile' AND (attempt.status <> 'uncertain' OR workflow.status <> 'interrupted')) THEN
                    RAISE EXCEPTION 'ai_attempt_inactive';
                END IF;
                actual := (data->>'cost')::numeric;
                IF actual IS NOT NULL AND actual >= 0 AND actual < 10000000000 AND round(actual, 8) = actual
                    AND length(data->>'provider') BETWEEN 1 AND 128 AND length(data->>'model') BETWEEN 1 AND 128
                    AND (data->>'input_tokens')::integer >= 0 AND (data->>'output_tokens')::integer >= 0 THEN
                    INSERT INTO model_usage_record(candidate_id, workflow_run_id, agent_run_id, provider, model, input_tokens,
                         output_tokens, cost, currency)
                    VALUES(p_candidate, workflow.workflow_run_id, attempt.agent_run_id, data->>'provider', data->>'model',
                        (data->>'input_tokens')::integer, (data->>'output_tokens')::integer, actual, 'USD');
                    UPDATE agent_run SET status = 'completed', completed_at = statement_timestamp() WHERE agent_run_id = attempt.agent_run_id;
                ELSE
                    IF action = 'reconcile' THEN RAISE EXCEPTION 'ai_receipt_incomplete'; END IF;
                    UPDATE agent_run SET status = 'uncertain', completed_at = statement_timestamp(), error_code = 'receipt_unavailable'
                        WHERE agent_run_id = attempt.agent_run_id;
                END IF;
                SELECT coalesce(sum(cost), 0) INTO actual FROM model_usage_record WHERE workflow_run_id = workflow.workflow_run_id;
                IF exceeded OR (action = 'finish' AND actual > reservation.reserved_amount) THEN
                    UPDATE workflow_run SET status = 'interrupted', error_code = 'cost_ceiling_breached', completed_at = statement_timestamp()
                        WHERE workflow_run_id = workflow.workflow_run_id;
                    UPDATE budget_reservation SET reservation_status = 'uncertain' WHERE reservation_id = reservation.reservation_id;
                END IF;
            ELSIF action IN ('close', 'interrupt') THEN
                IF action = 'interrupt' OR EXISTS (SELECT FROM agent_run WHERE workflow_run_id = workflow.workflow_run_id AND status <> 'completed')
                    OR (workflow.error_code = 'cost_ceiling_breached' AND session_user <> 'ajh_migrator') THEN
                    UPDATE agent_run SET status = 'uncertain', completed_at = statement_timestamp(), error_code = 'dispatch_uncertain'
                        WHERE workflow_run_id = workflow.workflow_run_id AND status = 'started';
                    UPDATE workflow_run SET status = 'interrupted', completed_at = coalesce(completed_at, statement_timestamp()),
                        error_code = coalesce(error_code, 'unsettled_execution') WHERE workflow_run_id = workflow.workflow_run_id;
                    UPDATE budget_reservation SET reservation_status = 'uncertain' WHERE reservation_id = reservation.reservation_id;
                ELSE
                    SELECT coalesce(sum(cost), 0) INTO actual FROM model_usage_record WHERE workflow_run_id = workflow.workflow_run_id;
                    UPDATE budget_reservation SET reservation_status = 'settled', actual_amount = ceil(actual * 1000000) / 1000000,
                        settled_at = statement_timestamp() WHERE reservation_id = reservation.reservation_id;
                    UPDATE workflow_run SET status = CASE WHEN workflow.status = 'interrupted' THEN 'interrupted' ELSE 'completed' END,
                        completed_at = coalesce(completed_at, statement_timestamp()) WHERE workflow_run_id = workflow.workflow_run_id;
                END IF;
            ELSIF action IS DISTINCT FROM 'authorize' THEN
                RAISE EXCEPTION 'ai_invalid_action';
            END IF;
            RETURN '{{}}'::jsonb;
        END $$;
        REVOKE ALL ON FUNCTION {s}.ai_execution(uuid,uuid,text,jsonb) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION {s}.ai_execution(uuid,uuid,text,jsonb) TO ajh_runtime;
    """)

