"""Admit reviewed discovery sources and exclude expired postings from action."""

from alembic import op
from sqlalchemy import text

revision = "0019_hunt_public_sources"
down_revision = "0018_application_history"
branch_labels = None
depends_on = None

_CAREERS = (
    ("career:global:kpitexperts.com", "KP ITexperts"),
    ("career:global:rayonweb.com", "RayonWeb Solutions"),
    ("career:global:livingai.in", "LivingAI Solutions"),
    ("career:global:www.iapfsai.com", "IAPFSAI Technologies"),
)
_KEYS = tuple(key for key, _ in _CAREERS) + ("himalayas:global:remote",)
_SOURCE_FILTER = "AND source_type='company_careers' AND access_method='public_api';"
_SCOPED_FILTER = (
    "AND ((source_type='company_careers' AND access_method='public_api') "
    "OR (board_key IN (" + ",".join(f"'{key}'" for key in _KEYS) + ") "
    "AND posting_id ~ '^[0-9a-f]{64}$')) "
    "AND ((metadata->>'expires_at') IS NULL OR (metadata->>'expires_at')::timestamptz>statement_timestamp());"
)
_CURRENT = "(s.snapshot_id=latest.snapshot_id) AS is_latest,"
_EXPIRED = "coalesce((s.snapshot_data->>'expires_at')::timestamptz<=statement_timestamp(),false)"


def _replace(schema, signature, old, new):
    bind = op.get_bind()
    value = bind.scalar(text("SELECT pg_get_functiondef(CAST(:name AS regprocedure))"),
                        {"name": f"{schema}.{signature}"})
    if value.count(old) != 1:
        raise RuntimeError(f"Unexpected predecessor body for {signature}")
    bind.exec_driver_sql(value.replace(old, new), execution_options={"no_parameters": True})


def _switch(reverse=False):
    bind = op.get_bind()
    schema = bind.dialect.identifier_preparer.quote_schema(bind.scalar(text("SELECT current_schema()")))
    for signature, old, new in (
        ("application_package_prepare(uuid,uuid,uuid,jsonb,jsonb)", _SOURCE_FILTER, _SCOPED_FILTER),
        ("application_package_approve(uuid,uuid,jsonb)", "IF owned.preparation_status='manual_handoff' THEN CONTINUE; END IF;",
         "IF (package.snapshot_data->>'expires_at')::timestamptz<=statement_timestamp() THEN "
         "RAISE EXCEPTION 'Application selection changed' USING ERRCODE='P0002'; END IF;\n"
         "        IF owned.preparation_status='manual_handoff' THEN CONTINUE; END IF;"),
        ("application_package_versions(uuid,uuid,uuid,uuid,text,integer)", _CURRENT, f"{_CURRENT} {_EXPIRED} AS source_expired,"),
        ("application_package_versions(uuid,uuid,uuid,uuid,text,integer)", "WHEN p_collection='current' THEN s.snapshot_id=latest.snapshot_id",
         f"WHEN p_collection='current' THEN NOT {_EXPIRED} AND s.snapshot_id=latest.snapshot_id"),
        ("application_package_versions(uuid,uuid,uuid,uuid,text,integer)", "WHEN p_collection='history' THEN s.snapshot_id<>latest.snapshot_id",
         f"WHEN p_collection='history' THEN {_EXPIRED} OR s.snapshot_id<>latest.snapshot_id"),
    ):
        _replace(schema, signature, new if reverse else old, old if reverse else new)
    for key, label in (*_CAREERS, ("himalayas:global:remote", "Himalayas")):
        if reverse:
            # Keep the source foreign keys on historical application evidence.
            bind.execute(text(f"UPDATE {schema}.job_source SET is_enabled=false WHERE source_key=:key"), {"key": key})
        else:
            bind.execute(text(f"""INSERT INTO {schema}.job_source(source_key,source_name,source_type,access_method,is_enabled)
                VALUES(:key,:label,:type,:access,true)
                ON CONFLICT(source_key) DO UPDATE SET is_enabled=true"""),
                {"key": key, "label": label, "type": "job_board" if key.startswith("himalayas:") else "company_careers",
                 "access": "public_api" if key.startswith("himalayas:") else "public_web"})


def upgrade():
    _switch()


def downgrade():
    _switch(reverse=True)
