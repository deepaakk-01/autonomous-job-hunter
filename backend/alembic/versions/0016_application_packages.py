"""Persist prepared application packages and their explicit approvals."""

from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0016_application_packages"
down_revision = "0015_job_requirement_review"
branch_labels = None
depends_on = None


def _schema():
    bind = op.get_bind()
    return bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))


def upgrade():
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8").replace("@SCHEMA@", _schema()))


def downgrade():
    schema = _schema()
    if op.get_bind().scalar(text(f"SELECT EXISTS(SELECT FROM {schema}.application)")):
        raise RuntimeError("Preserve prepared application history before downgrade")
    for function in ("application_package_read(uuid,uuid,uuid,boolean,integer)",
                     "application_package_approve(uuid,uuid,jsonb)", "application_package_prepare(uuid,uuid,uuid,jsonb,jsonb)"):
        op.execute(f"DROP FUNCTION {schema}.{function}")
    for table in ("application_approval", "application_snapshot", "application"):
        op.drop_table(table)
