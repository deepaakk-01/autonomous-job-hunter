"""Persist candidate-owned requirement reviews and reviewed match evidence."""

from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0015_job_requirement_review"
down_revision = "0014_job_matching"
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
    if op.get_bind().scalar(text(f"SELECT EXISTS(SELECT FROM {schema}.job_requirement_review)")):
        raise RuntimeError("Preserve requirement review history before downgrade")

    previous = Path(__file__).with_name("0014_job_matching.sql").read_text(encoding="utf-8")
    start = previous.index("CREATE FUNCTION @SCHEMA@.job_match_write(")
    end = previous.index("REVOKE ALL ON FUNCTION", start)
    op.execute(previous[start:end].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION").replace("@SCHEMA@", schema))
    for function in (
        "job_match_write(uuid,uuid,uuid,uuid,uuid,jsonb,jsonb,text,jsonb)",
        "job_review_write(uuid,uuid,uuid,text,uuid,integer,uuid,text,jsonb)",
        "job_review_read(uuid,uuid,uuid,uuid,uuid,text,integer,integer)",
    ):
        op.execute(f"DROP FUNCTION {schema}.{function}")
    op.execute(f"DROP TRIGGER job_match_review_basis ON {schema}.job_match")
    op.execute(f"DROP FUNCTION {schema}.job_match_review_basis()")
    op.drop_column("job_match", "review_id")
    op.alter_column("job_match", "analysis_id", nullable=False)
    op.drop_table("job_requirement_review")
    op.execute(f"DROP FUNCTION {schema}.job_review_integrity()")
