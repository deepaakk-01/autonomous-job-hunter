"""Admit verified public boards and extend the existing posting guards."""

from pathlib import Path

from alembic import op
import sqlalchemy as sa

revision = "0011_public_job_sources"
down_revision = "0010_job_discovery"
branch_labels = None
depends_on = None

# Freeze the seed list independently of the runtime registry.
SOURCES = (
    ("greenhouse", "duolingo", "Duolingo"), ("greenhouse", "roblox", "Roblox"),
    ("greenhouse", "mongodb", "MongoDB"), ("greenhouse", "airbnb", "Airbnb"),
    ("greenhouse", "dropbox", "Dropbox"), ("greenhouse", "elastic", "Elastic"),
    ("greenhouse", "okta", "Okta"), ("greenhouse", "affirm", "Affirm"),
    ("greenhouse", "brex", "Brex"), ("greenhouse", "chime", "Chime"),
    ("greenhouse", "asana", "Asana"), ("greenhouse", "lucidsoftware", "Lucid Software"),
    ("greenhouse", "slice", "Slice"), ("lever", "spotify", "Spotify"),
    ("ashby", "notion", "Notion"), ("ashby", "ramp", "Ramp"), ("ashby", "perplexity", "Perplexity"),
    ("ashby", "cohere", "Cohere"), ("ashby", "zapier", "Zapier"), ("ashby", "elevenlabs", "ElevenLabs"),
    ("ashby", "lovable", "Lovable"), ("ashby", "render", "Render"), ("ashby", "replit", "Replit"),
    ("smartrecruiters", "boschgroup", "Bosch Group"), ("smartrecruiters", "experian", "Experian"),
    ("smartrecruiters", "nielseniq", "NielsenIQ"), ("smartrecruiters", "sixt", "SIXT"),
    ("smartrecruiters", "accor", "Accor"), ("smartrecruiters", "westerndigital", "Western Digital"),
    ("smartrecruiters", "averydennison", "Avery Dennison"), ("smartrecruiters", "sgs", "SGS"),
    ("smartrecruiters", "eurofins", "Eurofins"), ("smartrecruiters", "coface", "Coface"),
    ("smartrecruiters", "acumatica", "Acumatica"),
)


def _replace_once(source, old, new):
    if source.count(old) != 1:
        raise RuntimeError("The frozen discovery function template changed")
    return source.replace(old, new, 1)


def _install_functions(connection, expanded):
    schema = connection.dialect.identifier_preparer.quote_schema(
        connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    )
    # Use the frozen definitions from 0010 to preserve all permissions,
    # publication checks and snapshot rules while changing the two guards.
    previous = Path(__file__).with_name("0010_job_discovery.sql").read_text(encoding="utf-8")
    for name in ("discovery_publish_listing", "discovery_finish"):
        marker = f"CREATE FUNCTION @SCHEMA@.{name}("
        body = marker + previous.split(marker, 1)[1].split("END $$;", 1)[0] + "END $$;"
        if expanded and name == "discovery_publish_listing":
            before = "           ELSE false END,false) THEN RAISE EXCEPTION 'Invalid posting identity'; END IF;"
            body = _replace_once(body, before, (
                "           WHEN 'ashby' THEN posting_id ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'\n"
                "           WHEN 'smartrecruiters' THEN posting_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$'\n" + before
            ))
        if expanded and name == "discovery_finish":
            body = _replace_once(body, "jsonb_array_length(p_jobs)>11200", "jsonb_array_length(p_jobs)>16800")
            body = _replace_once(body, "WHEN source_row.value->>'error_code'='run_limit' THEN NULL",
                                 "WHEN source_row.value->>'attempted'='false' OR source_row.value->>'error_code'='run_limit' THEN NULL")
        connection.exec_driver_sql(
            body.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1).replace("@SCHEMA@", schema),
            execution_options={"no_parameters": True},
        )


def upgrade():
    connection = op.get_bind()
    _install_functions(connection, True)
    connection.execute(sa.text("""
        INSERT INTO job_source(source_key,source_name,source_type,access_method,is_enabled)
        VALUES(:key,:name,'company_careers','public_api',true)
        ON CONFLICT(source_key) DO NOTHING
    """), [{"key": f"{provider}:global:{site}", "name": name} for provider, site, name in SOURCES])


def downgrade():
    connection = op.get_bind()
    keys = [f"{provider}:global:{site}" for provider, site, _ in SOURCES]
    connection.execute(sa.text("""
        DELETE FROM job_source s WHERE source_key=ANY(:keys)
        AND NOT EXISTS (SELECT FROM discovery_query q WHERE q.source_id=s.source_id)
        AND NOT EXISTS (SELECT FROM job_source_listing l WHERE l.source_id=s.source_id)
    """), {"keys": keys})
    _install_functions(connection, False)
