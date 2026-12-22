"""Grant the restricted runtime role its current application permissions.

Revision ID: 0004_runtime_permissions
Revises: 0003_doc_immutable
Create Date: 2026-12-01
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_runtime_permissions"
down_revision: Union[str, Sequence[str], None] = "0003_doc_immutable"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _schema_name() -> str:
    bind = op.get_bind()
    schema = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    if schema is None:
        raise RuntimeError("No current PostgreSQL schema is selected")
    return bind.dialect.identifier_preparer.quote(schema)


def _qualified(name: str) -> str:
    bind = op.get_bind()
    return f"{_schema_name()}.{bind.dialect.identifier_preparer.quote(name)}"


def upgrade() -> None:
    bind = op.get_bind()
    roles_exist = bind.execute(
        sa.text(
            "SELECT count(*) = 2 FROM pg_catalog.pg_roles "
            "WHERE rolname IN ('ajh_migrator', 'ajh_runtime')"
        )
    ).scalar_one()
    if not roles_exist:
        raise RuntimeError(
            "Create ajh_migrator and ajh_runtime before applying runtime grants"
        )

    roles_are_restricted = bind.execute(
        sa.text(
            "SELECT bool_and(NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole "
            "AND NOT rolreplication AND NOT rolbypassrls AND NOT rolinherit) "
            "FROM pg_catalog.pg_roles "
            "WHERE rolname IN ('ajh_migrator', 'ajh_runtime')"
        )
    ).scalar_one()
    role_membership_exists = bind.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members "
            "WHERE member IN (SELECT oid FROM pg_catalog.pg_roles "
            "WHERE rolname IN ('ajh_migrator', 'ajh_runtime')))"
        )
    ).scalar_one()
    if not roles_are_restricted or role_membership_exists:
        raise RuntimeError(
            "ajh_migrator and ajh_runtime must be NOINHERIT roles without "
            "cluster privileges or role memberships"
        )

    public_escalation_exists = bind.execute(
        sa.text(
            "SELECT EXISTS ("
            "SELECT 1 FROM pg_catalog.pg_database AS database "
            "CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(" 
            "database.datacl, pg_catalog.acldefault('d', database.datdba))) AS acl "
            "WHERE database.datname = current_database() AND acl.grantee = 0 "
            "AND acl.privilege_type IN ('CREATE', 'TEMPORARY'))"
        )
    ).scalar_one()
    public_schema_create_exists = bind.execute(
        sa.text(
            "SELECT EXISTS ("
            "SELECT 1 FROM pg_catalog.pg_namespace AS namespace "
            "CROSS JOIN LATERAL pg_catalog.aclexplode(COALESCE(" 
            "namespace.nspacl, pg_catalog.acldefault('n', namespace.nspowner))) AS acl "
            "WHERE namespace.nspname = current_schema() AND acl.grantee = 0 "
            "AND acl.privilege_type = 'CREATE')"
        )
    ).scalar_one()
    if public_escalation_exists or public_schema_create_exists:
        raise RuntimeError(
            "Revoke PUBLIC database CREATE/TEMP and schema CREATE privileges "
            "before granting the restricted runtime role"
        )

    schema = _schema_name()
    user_table = _qualified("user_account")
    profile_table = _qualified("candidate_profile")
    document_table = _qualified("candidate_document")
    integrity_function = _qualified("guard_candidate_document_immutability")

    op.execute(
        f"REVOKE ALL PRIVILEGES ON TABLE {user_table}, {profile_table}, "
        f"{document_table} FROM PUBLIC, ajh_runtime"
    )
    op.execute(
        f"GRANT SELECT, INSERT ON TABLE {user_table}, {profile_table}, "
        f"{document_table} TO ajh_runtime"
    )
    # SELECT FOR UPDATE on candidate_profile requires UPDATE on at least one
    # column. The upload service only needs this permission to serialize
    # replacements, so it is limited to the non-key timestamp column.
    op.execute(
        f"GRANT UPDATE (updated_at) ON TABLE {profile_table} TO ajh_runtime"
    )
    op.execute(
        f"GRANT UPDATE (document_status, is_current_master) "
        f"ON TABLE {document_table} TO ajh_runtime"
    )
    op.execute(
        f"REVOKE EXECUTE ON FUNCTION {integrity_function}() FROM PUBLIC"
    )


def downgrade() -> None:
    user_table = _qualified("user_account")
    profile_table = _qualified("candidate_profile")
    document_table = _qualified("candidate_document")
    integrity_function = _qualified("guard_candidate_document_immutability")

    op.execute(
        f"REVOKE ALL PRIVILEGES ON TABLE {user_table}, {profile_table}, "
        f"{document_table} FROM ajh_runtime"
    )
    op.execute(
        f"GRANT EXECUTE ON FUNCTION {integrity_function}() TO PUBLIC"
    )
