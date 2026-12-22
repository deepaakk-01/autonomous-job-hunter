"""Allow job query planning under its own recorded AI consent."""

from alembic import op
from sqlalchemy import text

revision = "0020_hunt_query_planning"
down_revision = "0019_hunt_public_sources"
branch_labels = None
depends_on = None


def _switch(reverse=False):
    bind = op.get_bind()
    schema = bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))
    changes = (
        ("ai_settings(uuid,uuid,text,jsonb)",
         "purpose NOT IN ('resume_extraction', 'role_inference', 'job_requirement_analysis', 'application_tailoring')",
         "purpose NOT IN ('resume_extraction', 'role_inference', 'job_requirement_analysis', 'application_tailoring', 'job_query_planning', 'job_external_search')"),
        ("ai_execution(uuid,uuid,text,jsonb)",
         "WHEN operation IN ('role_inference', 'job_requirement_analysis', 'application_tailoring') THEN operation",
         "WHEN operation IN ('role_inference', 'job_requirement_analysis', 'application_tailoring', 'job_query_planning') THEN operation"),
    )
    if reverse and bind.scalar(text(f"""SELECT EXISTS (
        SELECT FROM {schema}.workflow_run w WHERE w.workflow_type='job_query_planning'
        AND (w.status='started' OR EXISTS (
            SELECT FROM {schema}.budget_reservation b WHERE b.workflow_run_id=w.workflow_run_id
            AND b.reservation_status<>'settled')))""")):
        raise RuntimeError("Reconcile open job query planning executions before downgrade")
    for signature, old, new in changes:
        sql = bind.scalar(text("SELECT pg_get_functiondef(CAST(:name AS regprocedure))"),
                          {"name": f"{schema}.{signature}"})
        if reverse:
            old, new = new, old
        if sql.count(old) != 1:
            raise RuntimeError(f"Unexpected predecessor body for {signature}")
        bind.exec_driver_sql(sql.replace(old, new), execution_options={"no_parameters": True})


def upgrade():
    _switch()


def downgrade():
    _switch(True)
