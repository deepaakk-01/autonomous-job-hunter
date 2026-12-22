
import hashlib
import io
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, insert, inspect, select, text
from sqlalchemy.engine import Engine, URL
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app.models import CandidateDocument, CandidateProfile, UserAccount
from app.services.resume_upload import (
    CandidateProfileNotFoundError,
    ResumeUploadService,
)
from app.storage.local_filesystem import LocalFilesystemDocumentStorage


@pytest.fixture
def migrated_postgres_schema(
    postgres_test_role_urls: dict[str, URL | bool],
    request: pytest.FixtureRequest,
) -> Iterator[tuple[Engine, Config]]:
    admin_url = postgres_test_role_urls["admin_url"]
    migration_url = postgres_test_role_urls["migration_url"]
    runtime_url = postgres_test_role_urls["runtime_url"]
    assert isinstance(admin_url, URL)
    assert isinstance(migration_url, URL)
    assert isinstance(runtime_url, URL)

    admin_engine = create_engine(admin_url)
    schema_name = f"ajh_test_{uuid4().hex}"
    migration_schema_url = migration_url.update_query_dict(
        {"options": f"-csearch_path={schema_name}"}
    )
    runtime_schema_url = runtime_url.update_query_dict(
        {"options": f"-csearch_path={schema_name}"}
    )
    migration_engine = create_engine(migration_schema_url)
    config = Config(str(Path(__file__).parents[2] / "alembic.ini"))

    try:
        with admin_engine.begin() as connection:
            connection.execute(
                text(f'CREATE SCHEMA "{schema_name}" AUTHORIZATION ajh_migrator')
            )
            connection.execute(
                text(f'GRANT USAGE ON SCHEMA "{schema_name}" TO ajh_runtime')
            )

        with migration_engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")

        config.attributes["runtime_url"] = runtime_schema_url
        config.attributes["migration_url"] = migration_schema_url
        config.attributes["admin_url"] = admin_url
        yield migration_engine, config
    finally:
        try:
            with migration_engine.connect() as connection:
                config.attributes["connection"] = connection
                if getattr(request, "param", None) == "expect_unsettled_job_analysis":
                    with pytest.raises(RuntimeError, match="Reconcile open job analysis reservations before downgrade"):
                        command.downgrade(config, "0012_validation_read")
                elif getattr(request, "param", None) == "expect_requirement_review_history":
                    with pytest.raises(RuntimeError, match="Preserve requirement review history before downgrade"):
                        command.downgrade(config, "0014_job_matching")
                elif getattr(request, "param", None) == "expect_prepared_applications":
                    with pytest.raises(RuntimeError, match="Preserve prepared application history before downgrade"):
                        command.downgrade(config, "0015_job_requirement_review")
                else:
                    command.downgrade(config, "base")
        finally:
            migration_engine.dispose()
            with admin_engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            admin_engine.dispose()


def _new_user(email: str) -> UserAccount:
    now = datetime.now(UTC)
    return UserAccount(
        user_id=uuid4(),
        email=email,
        password_hash="test-only-password-hash",
        account_status="test-provided-value",
        created_at=now,
        updated_at=now,
    )


def _new_candidate(email: str) -> CandidateProfile:
    now = datetime.now(UTC)
    return CandidateProfile(
        candidate_id=uuid4(),
        user_account=_new_user(email),
        profile_version=1,
        created_at=now,
        updated_at=now,
    )


def _new_document(
    candidate_id: UUID,
    *,
    document_type: str = "other",
    storage_key: str | None = None,
    parent_document_id: UUID | None = None,
    is_current_master: bool = False,
    is_immutable: bool = False,
    mime_type: str | None = None,
) -> CandidateDocument:
    return CandidateDocument(
        document_id=uuid4(),
        candidate_id=candidate_id,
        parent_document_id=parent_document_id,
        document_type=document_type,
        storage_key=storage_key if storage_key is not None else f"test/{uuid4()}",
        file_hash=f"test-hash-{uuid4()}",
        mime_type=mime_type,
        document_status="test-provided-value",
        is_current_master=is_current_master,
        is_immutable=is_immutable,
        created_at=datetime.now(UTC),
    )


def test_upgrade_creates_only_the_approved_tables_for_this_slice(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    inspector = inspect(engine)

    assert tables == {
        "user_account", "candidate_profile", "candidate_document",
        "resume_parse_run", "candidate_fact", "fact_evidence", "candidate_fact_review",
        "role_suggestion", "role_suggestion_evidence",
        "workflow_run", "agent_run", "budget_setting", "budget_reservation",
        "model_usage_record", "candidate_privacy_setting", "user_consent", "audit_log",
        "job_source", "job", "job_source_listing", "job_listing_snapshot",
        "discovery_query", "discovery_query_listing",
        "job_listing_verification", "job_analysis", "job_match", "job_match_fact", "job_requirement_review",
        "application", "application_snapshot", "application_approval",
    }
    assert {item["name"] for item in inspector.get_unique_constraints("user_account")} == {
        "uq_user_account_email"
    }
    assert {
        item["name"] for item in inspector.get_unique_constraints("candidate_profile")
    } == {"uq_candidate_profile_user_id", "uq_ai_profile_owner"}
    assert inspector.get_foreign_keys("candidate_profile")[0]["referred_table"] == "user_account"
    assert inspector.get_check_constraints("user_account") == []
    assert inspector.get_check_constraints("candidate_profile") == []
    document_uniques = {
        item["name"]
        for item in inspector.get_unique_constraints("candidate_document")
    }
    assert document_uniques == {
        "uq_candidate_document_storage_key",
        "uq_candidate_document_candidate_document",
    }
    document_foreign_keys = {
        item["name"]: item for item in inspector.get_foreign_keys("candidate_document")
    }
    assert set(document_foreign_keys) == {
        "fk_candidate_document_candidate_id_candidate_profile",
        "fk_candidate_document_parent_same_candidate",
    }
    assert document_foreign_keys[
        "fk_candidate_document_candidate_id_candidate_profile"
    ]["options"]["ondelete"] == "RESTRICT"
    assert document_foreign_keys["fk_candidate_document_parent_same_candidate"][
        "options"
    ]["ondelete"] == "RESTRICT"
    document_checks = inspector.get_check_constraints("candidate_document")
    assert [item["name"] for item in document_checks] == [
        "ck_candidate_document_current_master_immutable_type"
    ]
    all_document_indexes = {
        item["name"]: item for item in inspector.get_indexes("candidate_document")
    }
    constraint_backing_indexes = {
        item["duplicates_constraint"]
        for item in all_document_indexes.values()
        if item.get("duplicates_constraint") is not None
    }
    assert constraint_backing_indexes == document_uniques
    document_indexes = {
        name: item
        for name, item in all_document_indexes.items()
        if item.get("duplicates_constraint") is None
    }
    assert set(document_indexes) == {
        "ix_candidate_document_candidate_created_at",
        "ix_candidate_document_candidate_parent_document",
        "uq_candidate_document_current_master",
    }
    assert document_indexes["uq_candidate_document_current_master"]["unique"] is True
    assert document_indexes[
        "uq_candidate_document_current_master"
    ]["dialect_options"]["postgresql_where"] == "is_current_master"


def test_required_and_nullable_columns_follow_the_model(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    inspector = inspect(engine)
    user_columns = {column["name"]: column for column in inspector.get_columns("user_account")}
    profile_columns = {
        column["name"]: column
        for column in inspector.get_columns("candidate_profile")
    }
    document_columns = {
        column["name"]: column
        for column in inspector.get_columns("candidate_document")
    }

    assert all(
        not user_columns[name]["nullable"]
        for name in (
            "user_id",
            "email",
            "password_hash",
            "account_status",
            "created_at",
            "updated_at",
        )
    )
    assert all(
        not profile_columns[name]["nullable"]
        for name in ("candidate_id", "user_id", "profile_version", "created_at", "updated_at")
    )
    assert all(
        profile_columns[name]["nullable"]
        for name in ("country_code", "linkedin_url", "github_url")
    )
    assert all(column["default"] is None for column in user_columns.values())
    assert all(column["default"] is None for column in profile_columns.values())
    assert all(
        not document_columns[name]["nullable"]
        for name in (
            "document_id",
            "candidate_id",
            "document_type",
            "storage_key",
            "file_hash",
            "document_status",
            "is_current_master",
            "is_immutable",
            "created_at",
        )
    )
    assert document_columns["parent_document_id"]["nullable"] is True
    assert document_columns["mime_type"]["nullable"] is True
    assert document_columns["is_current_master"]["default"] == "false"
    assert document_columns["is_immutable"]["default"] == "false"

    with Session(engine) as session:
        candidate = _new_candidate(f"nullable-{uuid4()}@example.test")
        candidate.country_code = None
        candidate.linkedin_url = None
        candidate.github_url = None
        session.add(candidate)
        session.commit()

        session.add(
            _new_document(
                candidate_id=candidate.candidate_id,
                parent_document_id=None,
                mime_type=None,
            )
        )
        session.commit()


def test_candidate_document_required_nullable_and_unique_rules(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    candidate = _new_candidate(f"document-fields-{uuid4()}@example.test")
    now = datetime.now(UTC)

    with Session(engine) as session:
        session.add(candidate)
        session.commit()
        candidate_id = candidate.candidate_id

        defaulted_document_id = uuid4()
        defaulted_storage_key = f"required/{uuid4()}"
        with engine.begin() as connection:
            defaults = connection.execute(
                insert(CandidateDocument.__table__)
                .values(
                    document_id=defaulted_document_id,
                    candidate_id=candidate_id,
                    parent_document_id=None,
                    document_type="other",
                    storage_key=defaulted_storage_key,
                    file_hash="test-hash",
                    mime_type=None,
                    document_status="test-provided-value",
                    created_at=datetime.now(UTC),
                )
                .returning(
                    CandidateDocument.__table__.c.is_current_master,
                    CandidateDocument.__table__.c.is_immutable,
                    CandidateDocument.__table__.c.parent_document_id,
                    CandidateDocument.__table__.c.mime_type,
                )
            ).one()
        assert defaults.is_current_master is False
        assert defaults.is_immutable is False
        assert defaults.parent_document_id is None
        assert defaults.mime_type is None

        duplicate_key = _new_document(
            candidate_id=candidate_id,
            storage_key=defaulted_storage_key,
        )
        session.add(duplicate_key)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

    required_values = {
        "document_id": uuid4(),
        "candidate_id": candidate_id,
        "document_type": "other",
        "storage_key": f"required/{uuid4()}",
        "file_hash": "test-hash",
        "document_status": "test-provided-value",
        "created_at": now,
    }
    for missing_field in required_values:
        values = dict(required_values)
        values.pop(missing_field)
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(CandidateDocument.__table__.insert().values(**values))


def test_candidate_document_owner_and_same_candidate_parent_constraints(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    first_candidate = _new_candidate(f"document-owner-a-{uuid4()}@example.test")
    second_candidate = _new_candidate(f"document-owner-b-{uuid4()}@example.test")

    with Session(engine) as session:
        session.add_all([first_candidate, second_candidate])
        session.commit()

        parent = _new_document(candidate_id=first_candidate.candidate_id)
        session.add(parent)
        session.commit()

        child = _new_document(
            candidate_id=first_candidate.candidate_id,
            document_type="tailored_resume",
        )
        child.parent_document = parent
        assert child.candidate_id == first_candidate.candidate_id
        session.add(child)
        session.commit()

        cross_candidate_child = _new_document(
            candidate_id=second_candidate.candidate_id,
            document_type="tailored_resume",
        )
        cross_candidate_child.parent_document = parent
        assert cross_candidate_child.candidate_id == second_candidate.candidate_id
        session.add(cross_candidate_child)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        invalid_owner = _new_document(candidate_id=uuid4())
        session.add(invalid_owner)
        with pytest.raises(IntegrityError):
            session.commit()


def test_current_master_partial_unique_and_check_constraints(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    first_candidate = _new_candidate(f"master-a-{uuid4()}@example.test")
    second_candidate = _new_candidate(f"master-b-{uuid4()}@example.test")
    invalid_candidate = _new_candidate(f"master-invalid-{uuid4()}@example.test")

    with Session(engine) as session:
        session.add_all([first_candidate, second_candidate, invalid_candidate])
        session.commit()

        first_master = _new_document(
            candidate_id=first_candidate.candidate_id,
            document_type="master_resume",
            is_current_master=True,
            is_immutable=True,
        )
        session.add(first_master)
        session.commit()

        duplicate_master = _new_document(
            candidate_id=first_candidate.candidate_id,
            document_type="master_resume",
            is_current_master=True,
            is_immutable=True,
        )
        session.add(duplicate_master)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        second_master = _new_document(
            candidate_id=second_candidate.candidate_id,
            document_type="master_resume",
            is_current_master=True,
            is_immutable=True,
        )
        session.add(second_master)
        session.commit()

        for invalid_master in (
            _new_document(
                candidate_id=invalid_candidate.candidate_id,
                document_type="master_resume",
                is_current_master=True,
                is_immutable=False,
            ),
            _new_document(
                candidate_id=invalid_candidate.candidate_id,
                document_type="other",
                is_current_master=True,
                is_immutable=True,
            ),
        ):
            session.add(invalid_master)
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()


def test_candidate_document_migration_downgrade_preserves_identity_tables(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, config = migrated_postgres_schema
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0001_identity_profile")

    tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    assert tables == {"user_account", "candidate_profile"}


def test_database_rejects_missing_required_values(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    now = datetime.now(UTC)
    with engine.connect() as connection:
        with pytest.raises(IntegrityError):
            with connection.begin():
                connection.execute(
                    insert(UserAccount).values(
                        user_id=uuid4(),
                        password_hash="test-only-password-hash",
                        account_status="test-provided-value",
                        created_at=now,
                        updated_at=now,
                    )
                )

        with pytest.raises(IntegrityError):
            with connection.begin():
                connection.execute(
                    insert(UserAccount).values(
                        user_id=uuid4(),
                        email=f"required-{uuid4()}@example.test",
                        password_hash="test-only-password-hash",
                        account_status="test-provided-value",
                        created_at=now,
                        updated_at=now,
                    )
                )
                connection.execute(
                    insert(CandidateProfile).values(
                        candidate_id=uuid4(),
                        user_id=connection.execute(
                            text("SELECT user_id FROM user_account ORDER BY created_at DESC LIMIT 1")
                        ).scalar_one(),
                        created_at=now,
                        updated_at=now,
                    )
                )


def test_foreign_key_and_unique_constraints_are_enforced(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    now = datetime.now(UTC)
    user = _new_user(f"unique-{uuid4()}@example.test")
    profile = CandidateProfile(
        candidate_id=uuid4(),
        user_account=user,
        profile_version=1,
        created_at=now,
        updated_at=now,
    )

    with Session(engine) as session:
        session.add(profile)
        session.commit()
        user_id = user.user_id

        session.add(_new_user(user.email))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(
            CandidateProfile(
                candidate_id=uuid4(),
                user_id=user_id,
                profile_version=1,
                created_at=now,
                updated_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        session.add(
            CandidateProfile(
                candidate_id=uuid4(),
                user_id=uuid4(),
                profile_version=1,
                created_at=now,
                updated_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_user_account_delete_is_restricted_until_candidate_profile_is_deleted(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    user = _new_user(f"delete-restrict-{uuid4()}@example.test")
    profile = CandidateProfile(
        candidate_id=uuid4(),
        user_account=user,
        profile_version=1,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    with Session(engine) as session:
        session.add(profile)
        session.commit()
        user_id = user.user_id

        persisted_user = session.get(UserAccount, user_id)
        assert persisted_user is not None
        with pytest.raises(IntegrityError):
            session.delete(persisted_user)
            session.commit()
        session.rollback()

        persisted_profile = session.get(CandidateProfile, profile.candidate_id)
        assert persisted_profile is not None
        session.delete(persisted_profile)
        session.commit()

        persisted_user = session.get(UserAccount, user_id)
        assert persisted_user is not None
        session.delete(persisted_user)
        session.commit()
        assert session.get(UserAccount, user_id) is None


def test_migration_downgrades_cleanly(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, config = migrated_postgres_schema
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "base")

    tables = set(inspect(engine).get_table_names())
    assert "user_account" not in tables
    assert "candidate_profile" not in tables


def test_resume_upload_persists_hash_and_replaces_master_without_overwriting(
    migrated_postgres_schema: tuple[Engine, Config], tmp_path: Path
) -> None:
    engine, _ = migrated_postgres_schema
    candidate = _new_candidate(f"resume-upload-{uuid4()}@example.test")
    contents = b"%PDF-1.7 approved test fixture"
    storage = LocalFilesystemDocumentStorage(tmp_path)
    service = ResumeUploadService(storage=storage, max_bytes=1024)

    with Session(engine) as session:
        session.add(candidate)
        candidate_id = candidate.candidate_id
        session.commit()

        first = service.upload_master_resume(
            session,
            candidate_id=candidate_id,
            filename="candidate-original.pdf",
            stream=io.BytesIO(contents),
            document_status="test-provided-value",
        )
        first_id, first_key = first.document_id, first.storage_key
        assert first.file_hash == hashlib.sha256(contents).hexdigest()
        assert first.document_type == "master_resume"
        assert first.is_current_master is True
        assert first.is_immutable is True
        first_path = tmp_path / first_key[:2] / f"{first_key[2:]}.blob"
        assert first_path.read_bytes() == contents
        assert "candidate-original.pdf" not in first_key

        # Close the read transaction caused by accessing expired ORM attributes.
        # The upload service owns its transaction and requires an idle session.
        session.rollback()

        second = service.upload_master_resume(
            session,
            candidate_id=candidate_id,
            filename="candidate-original.pdf",
            stream=io.BytesIO(contents),
            document_status="test-provided-value",
        )
        assert second.document_id != first_id
        assert second.storage_key != first_key
        assert second.file_hash == hashlib.sha256(contents).hexdigest()
        assert second.is_current_master is True
        assert first_path.read_bytes() == contents

        persisted = session.scalars(
            select(CandidateDocument)
            .where(CandidateDocument.candidate_id == candidate_id)
            .order_by(CandidateDocument.created_at, CandidateDocument.document_id)
        ).all()
        assert len(persisted) == 2
        old_record = next(item for item in persisted if item.document_id == first_id)
        assert old_record.is_current_master is False
        assert old_record.is_immutable is True


def test_resume_upload_rejects_missing_candidate_and_cleans_stored_object(
    migrated_postgres_schema: tuple[Engine, Config], tmp_path: Path
) -> None:
    engine, _ = migrated_postgres_schema
    storage = LocalFilesystemDocumentStorage(tmp_path)
    service = ResumeUploadService(storage=storage, max_bytes=1024)

    with Session(engine) as session:
        with pytest.raises(CandidateProfileNotFoundError):
            service.upload_master_resume(
                session,
                candidate_id=uuid4(),
                filename="resume.pdf",
                stream=io.BytesIO(b"%PDF-1.7 test"),
                document_status="test-provided-value",
            )

    assert list(tmp_path.rglob("*.blob")) == []


def test_resume_upload_database_failure_cleans_stored_object(
    migrated_postgres_schema: tuple[Engine, Config], tmp_path: Path
) -> None:
    engine, _ = migrated_postgres_schema
    candidate = _new_candidate(f"resume-db-failure-{uuid4()}@example.test")
    storage = LocalFilesystemDocumentStorage(tmp_path)
    service = ResumeUploadService(storage=storage, max_bytes=1024)

    with Session(engine) as session:
        session.add(candidate)
        candidate_id = candidate.candidate_id
        session.commit()
        with pytest.raises(DataError):
            service.upload_master_resume(
                session,
                candidate_id=candidate_id,
                filename="resume.pdf",
                stream=io.BytesIO(b"%PDF-1.7 test"),
                document_status="x" * 33,
            )
        session.rollback()

    assert list(tmp_path.rglob("*.blob")) == []


def test_candidate_document_immutability_migration_downgrades_and_upgrades(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, config = migrated_postgres_schema

    def enforcement_objects_present() -> tuple[bool, bool]:
        with engine.connect() as connection:
            trigger_exists = connection.scalar(
                text(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM pg_catalog.pg_trigger AS trigger
                        JOIN pg_catalog.pg_class AS relation
                          ON relation.oid = trigger.tgrelid
                        JOIN pg_catalog.pg_namespace AS schema
                          ON schema.oid = relation.relnamespace
                        WHERE trigger.tgname = 'trg_candidate_document_immutability'
                          AND relation.relname = 'candidate_document'
                          AND schema.nspname = current_schema()
                          AND NOT trigger.tgisinternal
                    )
                    """
                )
            )
            function_exists = connection.scalar(
                text(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM pg_catalog.pg_proc AS function
                        JOIN pg_catalog.pg_namespace AS schema
                          ON schema.oid = function.pronamespace
                        WHERE function.proname = 'guard_candidate_document_immutability'
                          AND schema.nspname = current_schema()
                    )
                    """
                )
            )
        return bool(trigger_exists), bool(function_exists)

    assert enforcement_objects_present() == (True, True)

    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0002_candidate_document")
    assert enforcement_objects_present() == (False, False)

    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    assert enforcement_objects_present() == (True, True)


def test_immutable_candidate_document_rejects_protected_direct_sql_updates(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    first_candidate = _new_candidate(f"immutable-owner-a-{uuid4()}@example.test")
    second_candidate = _new_candidate(f"immutable-owner-b-{uuid4()}@example.test")

    with Session(engine) as session:
        session.add_all([first_candidate, second_candidate])
        session.commit()
        first_candidate_id = first_candidate.candidate_id
        second_candidate_id = second_candidate.candidate_id

        document = _new_document(
            first_candidate_id,
            document_type="master_resume",
            is_current_master=True,
            is_immutable=True,
            mime_type="application/pdf",
        )
        session.add(document)
        session.commit()
        document_id = document.document_id
        original_created_at = document.created_at
        original_storage_key = document.storage_key
        original_file_hash = document.file_hash

    attempted_updates = (
        ("document_id = :value", {"value": uuid4()}),
        ("candidate_id = :value", {"value": second_candidate_id}),
        ("parent_document_id = :value", {"value": uuid4()}),
        ("document_type = :value", {"value": "tailored_resume"}),
        ("storage_key = :value", {"value": f"changed/{uuid4()}"}),
        ("file_hash = :value", {"value": "changed-hash"}),
        ("mime_type = :value", {"value": "application/octet-stream"}),
        ("is_immutable = :value", {"value": False}),
        ("created_at = :value", {"value": datetime.now(UTC)}),
        (
            "storage_key = :storage_key, is_current_master = false",
            {"storage_key": f"changed/{uuid4()}"},
        ),
    )
    for assignment, values in attempted_updates:
        with engine.connect() as connection:
            with pytest.raises(IntegrityError):
                with connection.begin():
                    connection.execute(
                        text(
                            f"UPDATE candidate_document SET {assignment} "
                            "WHERE document_id = :document_id"
                        ),
                        {**values, "document_id": document_id},
                    )

    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE candidate_document SET document_status = :status "
                "WHERE document_id = :document_id"
            ),
            {"status": "test-history", "document_id": document_id},
        )

    with Session(engine) as session:
        persisted = session.get(CandidateDocument, document_id)
        assert persisted is not None
        assert persisted.candidate_id == first_candidate_id
        assert persisted.document_id == document_id
        assert persisted.is_current_master is True
        assert persisted.is_immutable is True
        assert persisted.document_status == "test-history"
        assert persisted.storage_key == original_storage_key
        assert persisted.file_hash == original_file_hash
        assert persisted.created_at == original_created_at


def test_immutable_candidate_document_rejects_direct_sql_delete_and_flag_bypass(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    candidate = _new_candidate(f"immutable-delete-{uuid4()}@example.test")

    with Session(engine) as session:
        session.add(candidate)
        session.commit()
        document = _new_document(
            candidate.candidate_id,
            document_type="master_resume",
            is_current_master=True,
            is_immutable=True,
        )
        session.add(document)
        session.commit()
        document_id = document.document_id

    with engine.connect() as connection:
        with pytest.raises(IntegrityError):
            with connection.begin():
                connection.execute(
                    text(
                        "UPDATE candidate_document SET is_immutable = false "
                        "WHERE document_id = :document_id"
                    ),
                    {"document_id": document_id},
                )

    with engine.connect() as connection:
        with pytest.raises(IntegrityError):
            with connection.begin():
                connection.execute(
                    text(
                        "DELETE FROM candidate_document "
                        "WHERE document_id = :document_id"
                    ),
                    {"document_id": document_id},
                )

    with Session(engine) as session:
        persisted = session.get(CandidateDocument, document_id)
        assert persisted is not None
        assert persisted.is_immutable is True
        assert persisted.is_current_master is True


def test_immutable_candidate_document_allows_only_master_demotion(
    migrated_postgres_schema: tuple[Engine, Config],
) -> None:
    engine, _ = migrated_postgres_schema
    candidate = _new_candidate(f"immutable-demotion-{uuid4()}@example.test")

    with Session(engine) as session:
        session.add(candidate)
        session.commit()
        document = _new_document(
            candidate.candidate_id,
            document_type="master_resume",
            is_current_master=True,
            is_immutable=True,
        )
        session.add(document)
        session.commit()
        document_id = document.document_id

    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE candidate_document SET is_current_master = false "
                "WHERE document_id = :document_id"
            ),
            {"document_id": document_id},
        )

    with engine.connect() as connection:
        with pytest.raises(IntegrityError):
            with connection.begin():
                connection.execute(
                    text(
                        "UPDATE candidate_document SET is_current_master = true "
                        "WHERE document_id = :document_id"
                    ),
                    {"document_id": document_id},
                )
    with engine.connect() as connection:
        with pytest.raises(IntegrityError):
            with connection.begin():
                connection.execute(
                    text(
                        "DELETE FROM candidate_document "
                        "WHERE document_id = :document_id"
                    ),
                    {"document_id": document_id},
                )

    with Session(engine) as session:
        persisted = session.get(CandidateDocument, document_id)
        assert persisted is not None
        assert persisted.is_current_master is False
        assert persisted.is_immutable is True


def test_resume_replacement_preserves_other_candidates_and_prior_history(
    migrated_postgres_schema: tuple[Engine, Config], tmp_path: Path
) -> None:
    engine, _ = migrated_postgres_schema
    first_candidate = _new_candidate(f"replacement-owner-a-{uuid4()}@example.test")
    second_candidate = _new_candidate(f"replacement-owner-b-{uuid4()}@example.test")
    contents = b"%PDF-1.7 immutable replacement fixture"
    service = ResumeUploadService(
        storage=LocalFilesystemDocumentStorage(tmp_path),
        max_bytes=1024,
    )

    with Session(engine) as session:
        session.add_all([first_candidate, second_candidate])
        session.commit()
        first_candidate_id = first_candidate.candidate_id
        second_candidate_id = second_candidate.candidate_id

        other_candidate_master = _new_document(
            second_candidate_id,
            document_type="master_resume",
            storage_key=f"preserved/{uuid4()}",
            is_current_master=True,
            is_immutable=True,
        )
        session.add(other_candidate_master)
        session.commit()
        other_document_id = other_candidate_master.document_id
        other_storage_key = other_candidate_master.storage_key
        session.rollback()

        first = service.upload_master_resume(
            session,
            candidate_id=first_candidate_id,
            filename="first.pdf",
            stream=io.BytesIO(contents),
            document_status="uploaded",
        )
        first_document_id = first.document_id
        first_storage_key = first.storage_key
        session.rollback()

        second = service.upload_master_resume(
            session,
            candidate_id=first_candidate_id,
            filename="replacement.pdf",
            stream=io.BytesIO(b"%PDF-1.7 replacement bytes"),
            document_status="uploaded",
        )
        second_document_id = second.document_id
        second_storage_key = second.storage_key
        session.rollback()

        documents = session.scalars(
            select(CandidateDocument).where(
                CandidateDocument.document_id.in_(
                    [first_document_id, second_document_id, other_document_id]
                )
            )
        ).all()
        by_id = {item.document_id: item for item in documents}

        assert by_id[first_document_id].is_current_master is False
        assert by_id[first_document_id].is_immutable is True
        assert by_id[first_document_id].document_status == "uploaded"
        assert by_id[second_document_id].is_current_master is True
        assert by_id[second_document_id].is_immutable is True
        assert by_id[second_document_id].candidate_id == first_candidate_id
        assert by_id[other_document_id].is_current_master is True
        assert by_id[other_document_id].candidate_id == second_candidate_id
        assert by_id[other_document_id].storage_key == other_storage_key

    first_path = tmp_path / first_storage_key[:2] / f"{first_storage_key[2:]}.blob"
    second_path = tmp_path / second_storage_key[:2] / f"{second_storage_key[2:]}.blob"
    assert first_path.read_bytes() == contents
    assert second_path.read_bytes() == b"%PDF-1.7 replacement bytes"
