"""Persist evidence-bound jobs and publish scoped assessment reads."""

from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0014_job_matching"
down_revision = "0013_job_validation"
branch_labels = None
depends_on = None


def _schema():
    bind = op.get_bind()
    return bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))


def upgrade():
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    op.execute(sql.replace("@SCHEMA@", _schema()))


def downgrade():
    schema = _schema()
    for function in ("job_match_read(uuid,uuid,text,uuid[],jsonb,text,text,integer,integer)",
                     "job_match_write(uuid,uuid,uuid,uuid,jsonb,jsonb,text,jsonb)", "job_match_profile(uuid,uuid)"):
        op.execute(f"DROP FUNCTION {schema}.{function}")
    op.drop_table("job_match_fact")
    op.execute(f"DROP FUNCTION {schema}.job_match_fact_owner()")
    op.drop_table("job_match")
    op.execute(f"DROP INDEX {schema}.uq_match_analysis_job")
