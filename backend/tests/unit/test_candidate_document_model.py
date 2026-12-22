from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.inspection import inspect
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateIndex

from app.models import CandidateDocument, CandidateProfile


def test_candidate_document_has_exact_erd_columns_and_physical_types() -> None:
    table = CandidateDocument.__table__

    assert list(table.columns.keys()) == [
        "document_id",
        "candidate_id",
        "parent_document_id",
        "document_type",
        "storage_key",
        "file_hash",
        "mime_type",
        "document_status",
        "is_current_master",
        "is_immutable",
        "created_at",
    ]
    assert isinstance(table.c.document_id.type, Uuid)
    assert isinstance(table.c.candidate_id.type, Uuid)
    assert isinstance(table.c.parent_document_id.type, Uuid)
    assert isinstance(table.c.document_type.type, String)
    assert table.c.document_type.type.length == 32
    assert isinstance(table.c.storage_key.type, Text)
    assert isinstance(table.c.file_hash.type, Text)
    assert isinstance(table.c.mime_type.type, String)
    assert table.c.mime_type.type.length == 127
    assert isinstance(table.c.document_status.type, String)
    assert table.c.document_status.type.length == 32
    assert isinstance(table.c.is_current_master.type, Boolean)
    assert isinstance(table.c.is_immutable.type, Boolean)
    assert str(table.c.is_current_master.server_default.arg) == "false"
    assert str(table.c.is_immutable.server_default.arg) == "false"
    assert isinstance(table.c.created_at.type, DateTime)
    assert table.c.created_at.type.timezone is True
    assert table.c.created_at.server_default is None

    assert {
        column.name for column in table.columns if not column.nullable
    } == {
        "document_id",
        "candidate_id",
        "document_type",
        "storage_key",
        "file_hash",
        "document_status",
        "is_current_master",
        "is_immutable",
        "created_at",
    }


def test_candidate_document_has_only_approved_keys_checks_and_indexes() -> None:
    table = CandidateDocument.__table__
    uniques = {
        constraint.name: tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }

    assert uniques == {
        "uq_candidate_document_storage_key": ("storage_key",),
        "uq_candidate_document_candidate_document": ("candidate_id", "document_id"),
    }
    assert checks == {
        "ck_candidate_document_current_master_immutable_type": (
            "NOT is_current_master OR "
            "(is_immutable AND document_type = 'master_resume')"
        )
    }

    indexes = {index.name: index for index in table.indexes}
    assert set(indexes) == {
        "ix_candidate_document_candidate_created_at",
        "ix_candidate_document_candidate_parent_document",
        "uq_candidate_document_current_master",
    }
    master_index = indexes["uq_candidate_document_current_master"]
    assert master_index.unique is True
    assert str(master_index.dialect_options["postgresql"]["where"]) == (
        "is_current_master"
    )
    assert "created_at DESC" in str(
        CreateIndex(indexes["ix_candidate_document_candidate_created_at"]).compile(
            dialect=postgresql.dialect()
        )
    )

    foreign_keys = {constraint.name: constraint for constraint in table.foreign_key_constraints}
    assert set(foreign_keys) == {
        "fk_candidate_document_candidate_id_candidate_profile",
        "fk_candidate_document_parent_same_candidate",
    }
    assert all(foreign_key.ondelete == "RESTRICT" for foreign_key in foreign_keys.values())
    assert foreign_keys["fk_candidate_document_parent_same_candidate"].column_keys == [
        "candidate_id",
        "parent_document_id",
    ]


def test_candidate_document_relationships_are_registered_without_cascades() -> None:
    configure_mappers()
    document_relationships = inspect(CandidateDocument).relationships
    profile_documents = inspect(CandidateProfile).relationships["documents"]

    assert document_relationships["candidate_profile"].back_populates == "documents"
    assert document_relationships["parent_document"].uselist is False
    assert document_relationships["parent_document"].viewonly is False
    assert document_relationships["derived_documents"].uselist is True
    assert document_relationships["derived_documents"].viewonly is False
    assert document_relationships["parent_document"].synchronize_pairs == [
        (CandidateDocument.document_id, CandidateDocument.parent_document_id)
    ]
    assert document_relationships["derived_documents"].synchronize_pairs == [
        (CandidateDocument.document_id, CandidateDocument.parent_document_id)
    ]
    assert profile_documents.uselist is True
    assert profile_documents.cascade.delete is False
