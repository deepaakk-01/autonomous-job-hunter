"""Persist verification evidence and version-bound public job analyses."""

from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0013_job_validation"
down_revision = "0012_validation_read"
branch_labels = None
depends_on = None

_PURPOSES = ("purpose NOT IN ('resume_extraction', 'role_inference')",
             "purpose NOT IN ('resume_extraction', 'role_inference', 'job_requirement_analysis')")
_OPERATIONS = ("WHEN operation = 'role_inference' THEN 'role_inference'",
               "WHEN operation IN ('role_inference', 'job_requirement_analysis') THEN operation")
_PRIVACY = ("(purpose = 'role_inference' OR allow_document_storage)",
            "(purpose <> 'resume_extraction' OR allow_document_storage)")
_SOURCE = ("IF NOT EXISTS (SELECT FROM candidate_document WHERE candidate_id = p_candidate\n"
           "                    AND document_id = (data->>'document_id')::uuid AND is_current_master AND document_type = 'master_resume') THEN",
           "IF (purpose = 'job_requirement_analysis' AND NOT EXISTS (SELECT FROM job_validation_context("
           "p_user,p_candidate,(data->>'job_id')::uuid) AS expected(context)\n"
           "                    WHERE expected.context->>'listing_snapshot_id'=data->>'listing_snapshot_id'\n"
           "                      AND expected.context->>'listing_status'<>'unavailable'\n"
           "                      AND expected.context->>'source_status' NOT IN ('invalid','expired','fake')))\n"
           "                    OR (purpose <> 'job_requirement_analysis' AND NOT EXISTS (SELECT FROM candidate_document WHERE candidate_id = p_candidate\n"
           "                    AND document_id = (data->>'document_id')::uuid AND is_current_master AND document_type = 'master_resume')) THEN")


def _schema():
    bind = op.get_bind()
    return bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))


def _update_ledger(schema, *, reverse=False):
    # Apply minimal, reversible changes to the installed owner functions. Fail
    # on an unexpected predecessor instead of silently replacing its policy.
    for name, replacements in (("ai_settings", [_PURPOSES]), ("ai_execution", [_OPERATIONS, _PRIVACY, _SOURCE])):
        definition = op.get_bind().scalar(text("SELECT pg_get_functiondef(CAST(:function AS regprocedure))"),
                                          {"function": f"{schema}.{name}(uuid,uuid,text,jsonb)"})
        for old, new in replacements:
            if reverse:
                old, new = new, old
            if definition.count(old) != 1:
                raise RuntimeError(f"Unexpected predecessor body for {name}")
            definition = definition.replace(old, new)
        op.get_bind().exec_driver_sql(definition, execution_options={"no_parameters": True})


def upgrade():
    schema = _schema()
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8").replace("@SCHEMA@", schema))
    _update_ledger(schema)


def downgrade():
    schema = _schema()
    if op.get_bind().scalar(text(f"""SELECT EXISTS (SELECT FROM {schema}.workflow_run
        WHERE workflow_type='job_requirement_analysis' AND status='started')""")):
        raise RuntimeError("Resolve active job analysis executions before downgrade")
    # Ledger and consent records are retained for existing reconciliation and audit.
    # A downgrade would make their purpose unreadable to the prior ledger, so
    # refuse it while exposure still needs operator reconciliation.
    if op.get_bind().scalar(text(f"""SELECT EXISTS (SELECT FROM {schema}.workflow_run w
        JOIN {schema}.budget_reservation b USING(workflow_run_id)
        WHERE w.workflow_type='job_requirement_analysis' AND b.reservation_status<>'settled')""")):
        raise RuntimeError("Reconcile open job analysis reservations before downgrade")
    _update_ledger(schema, reverse=True)
    for name in ("job_validation_store(uuid,uuid,uuid,text,jsonb)", "job_validation_context(uuid,uuid,uuid,boolean)"):
        op.execute(f"DROP FUNCTION {schema}.{name}")
    op.drop_table("job_analysis")
    op.drop_table("job_listing_verification")
