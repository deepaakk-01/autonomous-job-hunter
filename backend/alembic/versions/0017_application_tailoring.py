"""Add separate AI tailoring consent and allow explicit snapshot regeneration."""

from alembic import op
from sqlalchemy import text

revision = "0017_application_tailoring"
down_revision = "0016_application_packages"
branch_labels = None
depends_on = None

_SETTINGS = ("purpose NOT IN ('resume_extraction', 'role_inference', 'job_requirement_analysis')",
             "purpose NOT IN ('resume_extraction', 'role_inference', 'job_requirement_analysis', 'application_tailoring')")
_OPERATION = ("WHEN operation IN ('role_inference', 'job_requirement_analysis') THEN operation",
              "WHEN operation IN ('role_inference', 'job_requirement_analysis', 'application_tailoring') THEN operation")
_PRIVACY = ("(purpose <> 'resume_extraction' OR allow_document_storage)",
            "(purpose NOT IN ('resume_extraction', 'application_tailoring') OR allow_document_storage)")
_APPROVED = ("ELSIF existing.preparation_status='manual_handoff' THEN RETURN existing.application_id;",
             "ELSIF existing.submitted_at IS NOT NULL OR (existing.preparation_status='manual_handoff'\n"
             "          AND p_package->>'regenerate' IS DISTINCT FROM 'true') THEN RETURN existing.application_id;")
_RESET = ("UPDATE application SET prepared_at=statement_timestamp(),updated_at=statement_timestamp()",
          "UPDATE application SET preparation_status='ready_for_approval',"
          "prepared_at=statement_timestamp(),updated_at=statement_timestamp()")


def _apply(reverse: bool) -> None:
    bind = op.get_bind()
    schema = bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))
    if reverse and bind.scalar(text(f"""SELECT EXISTS (
        SELECT FROM {schema}.workflow_run w WHERE w.workflow_type='application_tailoring'
        AND (w.status='started' OR EXISTS (SELECT FROM {schema}.budget_reservation b
        WHERE b.workflow_run_id=w.workflow_run_id AND b.reservation_status<>'settled')))""")):
        raise RuntimeError("Reconcile open application tailoring executions before downgrade")
    for signature, changes in (
        ("ai_settings(uuid,uuid,text,jsonb)", (_SETTINGS,)),
        ("ai_execution(uuid,uuid,text,jsonb)", (_OPERATION, _PRIVACY)),
        ("application_package_prepare(uuid,uuid,uuid,jsonb,jsonb)", (_APPROVED, _RESET)),
    ):
        sql = bind.scalar(text("SELECT pg_get_functiondef(CAST(:name AS regprocedure))"),
                          {"name": f"{schema}.{signature}"})
        for before, after in changes:
            if reverse:
                before, after = after, before
            if sql.count(before) != 1:
                raise RuntimeError(f"Unexpected predecessor body for {signature}")
            sql = sql.replace(before, after)
        bind.exec_driver_sql(sql, execution_options={"no_parameters": True})


def upgrade() -> None:
    _apply(False)


def downgrade() -> None:
    _apply(True)
