from __future__ import annotations

import hashlib
import io
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core import config as config_module
from app.db.session import get_db as get_database_session
from app.main import app
from app.models import CandidateDocument
from .test_identity_profile_migration import (
    _new_candidate,
    _new_document,
    migrated_postgres_schema,
)

_JWT_SECRET = "runtime-role-test-signing-key-0123456789abcdef0123456789abcdef"
_UPLOAD_URL = "/api/v1/documents/resume"
_PDF = b"%PDF-1.7 restricted runtime role fixture"


@pytest.fixture
def runtime_api(
    migrated_postgres_schema: tuple[Engine, object],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[tuple[TestClient, sessionmaker[Session], Engine, Path]]:
    _, alembic_config = migrated_postgres_schema
    runtime_url = alembic_config.attributes["runtime_url"]
    runtime_engine = create_engine(runtime_url, pool_pre_ping=True)
    runtime_sessions = sessionmaker(bind=runtime_engine, expire_on_commit=False)
    monkeypatch.setattr(
        config_module.settings, "jwt_secret_key", SecretStr(_JWT_SECRET)
    )
    monkeypatch.setattr(config_module.settings, "document_storage_root", tmp_path)
    original_overrides = app.dependency_overrides.copy()

    def override_get_db() -> Iterator[Session]:
        with runtime_sessions() as session:
            yield session

    app.dependency_overrides[get_database_session] = override_get_db
    try:
        with TestClient(app) as client:
            yield client, runtime_sessions, runtime_engine, tmp_path
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        runtime_engine.dispose()


def test_runtime_role_attributes_ownership_and_effective_grants(
    migrated_postgres_schema: tuple[Engine, object],
) -> None:
    _, alembic_config = migrated_postgres_schema
    admin_engine = create_engine(alembic_config.attributes["admin_url"])
    runtime_url = alembic_config.attributes["runtime_url"]
    runtime_engine = create_engine(runtime_url)
    try:
        with runtime_engine.connect() as connection:
            assert connection.scalar(text("SELECT current_user")) == "ajh_runtime"
            schema_name = connection.scalar(text("SELECT current_schema()"))

        with admin_engine.connect() as connection:
            role_state = connection.execute(
                text(
                    "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, "
                    "rolreplication, rolbypassrls "
                    "FROM pg_catalog.pg_roles WHERE rolname = 'ajh_runtime'"
                )
            ).one()
            assert tuple(role_state) == (False, False, False, False, False, False)
            assert connection.scalar(
                text(
                    "SELECT NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members "
                    "WHERE member = (SELECT oid FROM pg_catalog.pg_roles "
                    "WHERE rolname = 'ajh_runtime'))"
                )
            )
            assert connection.scalar(
                text(
                    "SELECT pg_catalog.pg_get_userbyid(nspowner) "
                    "FROM pg_catalog.pg_namespace WHERE nspname = :schema"
                ),
                {"schema": schema_name},
            ) == "ajh_migrator"

            relation_names = {
                name: f"{schema_name}.{name}"
                for name in ("user_account", "candidate_profile", "candidate_document")
            }
            assert connection.scalar(
                text(
                    "SELECT bool_and(pg_catalog.pg_get_userbyid(relowner) = 'ajh_migrator') "
                    "FROM pg_catalog.pg_class AS relation "
                    "JOIN pg_catalog.pg_namespace AS namespace "
                    "ON namespace.oid = relation.relnamespace "
                    "WHERE namespace.nspname = :schema AND relation.relname IN "
                    "('user_account', 'candidate_profile', 'candidate_document', "
                    "'alembic_version')"
                ),
                {"schema": schema_name},
            )
            assert connection.scalar(
                text(
                    "SELECT pg_catalog.pg_get_userbyid(proowner) "
                    "FROM pg_catalog.pg_proc AS function "
                    "JOIN pg_catalog.pg_namespace AS namespace "
                    "ON namespace.oid = function.pronamespace "
                    "WHERE namespace.nspname = :schema "
                    "AND function.proname = 'guard_candidate_document_immutability'"
                ),
                {"schema": schema_name},
            ) == "ajh_migrator"

            runtime_db_rights = connection.execute(
                text(
                    "SELECT has_database_privilege('ajh_runtime', current_database(), 'CONNECT'), "
                    "has_database_privilege('ajh_runtime', current_database(), 'CREATE'), "
                    "has_database_privilege('ajh_runtime', current_database(), 'TEMPORARY'), "
                    "has_schema_privilege('ajh_runtime', :schema, 'USAGE'), "
                    "has_schema_privilege('ajh_runtime', :schema, 'CREATE')"
                ),
                {"schema": schema_name},
            ).one()
            assert tuple(runtime_db_rights) == (True, False, False, True, False)

            def privileges(relation: str) -> tuple[bool, ...]:
                return tuple(
                    connection.execute(
                        text(
                            "SELECT has_table_privilege('ajh_runtime', :relation, 'SELECT'), "
                            "has_table_privilege('ajh_runtime', :relation, 'INSERT'), "
                            "has_table_privilege('ajh_runtime', :relation, 'UPDATE'), "
                            "has_table_privilege('ajh_runtime', :relation, 'DELETE'), "
                            "has_table_privilege('ajh_runtime', :relation, 'TRUNCATE'), "
                            "has_table_privilege('ajh_runtime', :relation, 'TRIGGER')"
                        ),
                        {"relation": relation},
                    ).one()
                )

            assert privileges(relation_names["user_account"]) == (
                True, True, False, False, False, False
            )
            assert privileges(relation_names["candidate_profile"]) == (
                True, True, False, False, False, False
            )
            assert privileges(relation_names["candidate_document"]) == (
                True, True, False, False, False, False
            )
            assert connection.scalar(
                text(
                    "SELECT has_column_privilege('ajh_runtime', :relation, 'updated_at', 'UPDATE')"
                ),
                {"relation": relation_names["candidate_profile"]},
            )
            assert not connection.scalar(
                text(
                    "SELECT has_column_privilege('ajh_runtime', :relation, 'country_code', 'UPDATE')"
                ),
                {"relation": relation_names["candidate_profile"]},
            )
            for column in ("document_status", "is_current_master"):
                assert connection.scalar(
                    text(
                        "SELECT has_column_privilege('ajh_runtime', :relation, :column, 'UPDATE')"
                    ),
                    {"relation": relation_names["candidate_document"], "column": column},
                )
            for column in ("file_hash", "storage_key", "is_immutable", "candidate_id"):
                assert not connection.scalar(
                    text(
                        "SELECT has_column_privilege('ajh_runtime', :relation, :column, 'UPDATE')"
                    ),
                    {"relation": relation_names["candidate_document"], "column": column},
                )
    finally:
        runtime_engine.dispose()
        admin_engine.dispose()


def test_runtime_role_cannot_bypass_schema_or_document_protections(
    migrated_postgres_schema: tuple[Engine, object],
) -> None:
    migration_engine, alembic_config = migrated_postgres_schema
    runtime_engine = create_engine(alembic_config.attributes["runtime_url"])
    candidate = _new_candidate("runtime-permission@example.test")
    document = _new_document(
        candidate.candidate_id,
        document_type="master_resume",
        is_current_master=True,
        is_immutable=True,
    )
    with Session(migration_engine) as session:
        session.add(candidate)
        session.flush()
        document.candidate_id = candidate.candidate_id
        session.add(document)
        session.commit()
        document_id = document.document_id

    attempts = (
        ("CREATE TABLE runtime_forbidden_table (id integer)", {}),
        (
            "ALTER TABLE candidate_document DISABLE TRIGGER "
            "trg_candidate_document_immutability",
            {},
        ),
        (
            "DROP TRIGGER trg_candidate_document_immutability "
            "ON candidate_document",
            {},
        ),
        (
            "UPDATE candidate_document SET file_hash = 'tampered' "
            "WHERE document_id = :document_id",
            {"document_id": document_id},
        ),
        (
            "UPDATE candidate_document SET is_immutable = false "
            "WHERE document_id = :document_id",
            {"document_id": document_id},
        ),
        (
            "DELETE FROM candidate_document WHERE document_id = :document_id",
            {"document_id": document_id},
        ),
        ("TRUNCATE candidate_document", {}),
        ("CREATE ROLE ajh_runtime_escalation LOGIN", {}),
        ("SET ROLE ajh_migrator", {}),
    )
    try:
        for statement, parameters in attempts:
            with runtime_engine.connect() as connection:
                with pytest.raises(DBAPIError):
                    with connection.begin():
                        connection.execute(text(statement), parameters)

        with runtime_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE candidate_document SET document_status = :status "
                    "WHERE document_id = :document_id"
                ),
                {"status": "runtime-lifecycle-update", "document_id": document_id},
            )

        with Session(migration_engine) as session:
            persisted = session.get(CandidateDocument, document_id)
            assert persisted is not None
            assert persisted.is_immutable is True
            assert persisted.is_current_master is True
            assert persisted.document_status == "runtime-lifecycle-update"
    finally:
        runtime_engine.dispose()


def test_alembic_uses_migration_url_instead_of_runtime_url(
    migrated_postgres_schema: tuple[Engine, object],
) -> None:
    _, alembic_config = migrated_postgres_schema
    migration_url = alembic_config.attributes["migration_url"]
    backend_directory = Path(__file__).parents[2]
    environment = {
        **__import__("os").environ,
        "MIGRATION_DATABASE_URL": migration_url.render_as_string(hide_password=False),
        "DATABASE_URL": "postgresql+psycopg://ajh_runtime@127.0.0.1:1/unused",
    }
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-m", "alembic", "current"],
        cwd=backend_directory,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, "Alembic did not use MIGRATION_DATABASE_URL"


def test_authentication_and_resume_replacement_work_with_runtime_role(
    runtime_api: tuple[TestClient, sessionmaker[Session], Engine, Path],
) -> None:
    client, sessions, _, storage_root = runtime_api

    first_registration = client.post(
        "/api/v1/auth/register",
        json={"email": "runtime-a@example.com", "password": "runtime test password"},
    )
    second_registration = client.post(
        "/api/v1/auth/register",
        json={"email": "runtime-b@example.com", "password": "runtime test password"},
    )
    assert first_registration.status_code == second_registration.status_code == 201
    first_user = first_registration.json()
    second_user = second_registration.json()

    login = client.post(
        "/api/v1/auth/login",
        json={"email": "runtime-a@example.com", "password": "runtime test password"},
    )
    second_login = client.post(
        "/api/v1/auth/login",
        json={"email": "runtime-b@example.com", "password": "runtime test password"},
    )
    assert login.status_code == second_login.status_code == 200
    first_token = login.json()["access_token"]
    second_token = second_login.json()["access_token"]
    headers = {"Authorization": f"Bearer {first_token}"}

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["user_id"] == first_user["user_id"]
    assert me.json()["candidate_profile"]["candidate_id"] == (
        first_user["candidate_profile"]["candidate_id"]
    )

    first_upload = client.post(
        _UPLOAD_URL,
        headers=headers,
        files={"file": ("first.pdf", io.BytesIO(_PDF), "application/pdf")},
    )
    other_upload = client.post(
        _UPLOAD_URL,
        headers={"Authorization": f"Bearer {second_token}"},
        files={"file": ("other.pdf", io.BytesIO(_PDF), "application/pdf")},
    )
    replacement = client.post(
        _UPLOAD_URL,
        headers=headers,
        params={"candidate_id": second_user["candidate_profile"]["candidate_id"]},
        files={
            "file": (
                "replacement.pdf",
                io.BytesIO(b"%PDF-1.7 runtime replacement bytes"),
                "application/pdf",
            )
        },
    )
    assert first_upload.status_code == other_upload.status_code == replacement.status_code == 201

    first_id = UUID(first_upload.json()["document_id"])
    other_id = UUID(other_upload.json()["document_id"])
    replacement_id = UUID(replacement.json()["document_id"])
    with sessions() as session:
        first_doc = session.get(CandidateDocument, first_id)
        second_doc = session.get(CandidateDocument, replacement_id)
        other_doc = session.get(CandidateDocument, other_id)
        assert first_doc is not None and second_doc is not None and other_doc is not None
        assert first_doc.candidate_id == second_doc.candidate_id == UUID(
            first_user["candidate_profile"]["candidate_id"]
        )
        assert first_doc.document_status == "uploaded"
        assert not first_doc.is_current_master and first_doc.is_immutable
        assert second_doc.is_current_master and second_doc.is_immutable
        assert other_doc.candidate_id == UUID(second_user["candidate_profile"]["candidate_id"])
        assert other_doc.is_current_master
        file_records = [
            (first_doc.storage_key, _PDF),
            (second_doc.storage_key, b"%PDF-1.7 runtime replacement bytes"),
            (other_doc.storage_key, _PDF),
        ]
        for storage_key, expected_bytes in file_records:
            stored_file = storage_root / storage_key[:2] / f"{storage_key[2:]}.blob"
            assert stored_file.read_bytes() == expected_bytes
        assert first_doc.file_hash == hashlib.sha256(_PDF).hexdigest()
        assert second_doc.file_hash == hashlib.sha256(
            b"%PDF-1.7 runtime replacement bytes"
        ).hexdigest()
        assert other_doc.file_hash == hashlib.sha256(_PDF).hexdigest()
