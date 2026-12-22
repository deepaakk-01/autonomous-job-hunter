"""Persist candidate-owned discovery runs and shared source observations."""

from pathlib import Path

from alembic import op

revision = "0010_job_discovery"
down_revision = "0009_ai_execution"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    schema = connection.dialect.identifier_preparer.quote_schema(
        connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    )
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    connection.exec_driver_sql(sql.replace("@SCHEMA@", schema), execution_options={"no_parameters": True})


def downgrade():
    op.execute("""
        DROP FUNCTION discovery_read(uuid,uuid,text,uuid,integer,integer);
        DROP FUNCTION discovery_finish(uuid,uuid,uuid,jsonb,jsonb,text);
        DROP FUNCTION discovery_begin(uuid,uuid,integer,jsonb,text,text[]);
        DROP FUNCTION discovery_publish_listing(uuid,jsonb);
        DROP FUNCTION discovery_current_context(uuid);
        DROP FUNCTION discovery_interrupt(uuid,text);
        DROP FUNCTION discovery_guard(uuid,uuid);
        DROP TRIGGER discovery_workflow_immutable ON workflow_run;
        DROP TABLE discovery_query_listing, job_listing_snapshot, job_source_listing, job, discovery_query, job_source;
        DELETE FROM workflow_run WHERE workflow_type = 'job_discovery';
        DROP FUNCTION discovery_terminal();
        ALTER TABLE role_suggestion DROP CONSTRAINT uq_discovery_role_owner;
        ALTER TABLE workflow_run DROP CONSTRAINT ck_workflow_discovery_context, DROP COLUMN discovery_context;
    """)
