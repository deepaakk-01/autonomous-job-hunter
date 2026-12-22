import hashlib
from io import BytesIO
from uuid import UUID
from zipfile import ZipFile

import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from secrets import token_hex
from sqlalchemy import event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.models import CandidateDocument
from app.db.session import get_db
from app.main import app
from .test_identity_profile_migration import migrated_postgres_schema
from .test_authentication_http import _login, _register, auth_http_client

URL = "/api/v1/documents/resume"
PDF = b"%PDF-1.7 fixture"


@pytest.fixture
def upload(auth_http_client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "document_storage_root", tmp_path)
    return auth_http_client


@pytest.fixture
def postgres_upload(migrated_postgres_schema, tmp_path, monkeypatch):
    engine, _ = migrated_postgres_schema
    sessions = sessionmaker(bind=engine)

    def database():
        with sessions() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_db, database)
    monkeypatch.setattr(settings, "jwt_secret_key", SecretStr(token_hex(32)))
    monkeypatch.setattr(settings, "document_storage_root", tmp_path)
    with TestClient(app) as client:
        yield client, sessions


def account(client, email):
    registered = _register(client, email)
    assert registered.status_code == 201
    token = _login(client, email).json()["access_token"]
    return registered.json()["candidate_profile"]["candidate_id"], {"Authorization": f"Bearer {token}"}


def send(client, headers, data=PDF, filename="resume.pdf", **kwargs):
    return client.post(URL, headers=headers, files={"file": (filename, data)}, **kwargs)


def test_upload_requires_valid_identity(upload, tmp_path):
    client, sessions = upload
    _, valid = account(client, "owner@example.com")
    subject = jwt.decode(valid["Authorization"].split()[1], settings.jwt_secret_key.get_secret_value(),
                         algorithms=["HS256"])["sub"]
    expired = jwt.encode({"sub": subject, "iat": 1, "exp": 2}, settings.jwt_secret_key.get_secret_value(),
                         algorithm="HS256")
    for headers in ({}, {"Authorization": "Bearer invalid"}, {"Authorization": f"Bearer {expired}"}):
        assert send(client, headers).status_code == 401
    with sessions() as session:
        assert session.scalar(select(CandidateDocument)) is None
    assert not list(tmp_path.iterdir())


def test_upload_replacement_and_owner_isolation(postgres_upload, tmp_path):
    client, sessions = postgres_upload
    a, headers = account(client, "a@example.com")
    b, other_headers = account(client, "b@example.com")
    first = send(client, headers)
    other = send(client, other_headers)
    assert first.status_code == other.status_code == 201
    docx = BytesIO()
    with ZipFile(docx, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types>wordprocessingml.document</Types>")
        archive.writestr("word/document.xml", "<document/>")
    with sessions.begin() as session:
        old = session.get(CandidateDocument, UUID(first.json()["document_id"]))
        old.document_status = "test-history"
        old_key = old.storage_key
    replacement = send(client, headers, docx.getvalue(), "replacement.docx", params={"candidate_id": b})
    assert replacement.status_code == 201
    assert replacement.json() == {"document_id": str(UUID(replacement.json()["document_id"])),
                                   "document_status": "uploaded"}
    with sessions() as session:
        old, current, foreign = [session.get(CandidateDocument, UUID(r.json()["document_id"]))
                                 for r in (first, replacement, other)]
        assert old.candidate_id == current.candidate_id == UUID(a)
        assert old.document_status == "test-history" and not old.is_current_master
        assert old.storage_key == old_key != current.storage_key
        assert current.is_current_master and current.is_immutable
        assert foreign.candidate_id == UUID(b) and foreign.is_current_master
        for record, contents in ((old, PDF), (current, docx.getvalue()), (foreign, PDF)):
            key = record.storage_key
            assert (tmp_path / key[:2] / f"{key[2:]}.blob").read_bytes() == contents
            assert record.file_hash == hashlib.sha256(contents).hexdigest()


@pytest.mark.parametrize("filename,data,code", [
    ("empty.pdf", b"", 422), ("a.txt", PDF, 415), ("a.pdf", b"wrong", 415),
    ("a.docx", PDF, 415), ("big.pdf", PDF + b"x", 413),
    ("large.pdf", PDF + bytes(65537), 413),
], ids=["empty", "extension", "pdf-signature", "docx-signature", "file-limit", "body-limit"])
def test_rejected_upload(upload, monkeypatch, tmp_path, filename, data, code):
    client, _ = upload
    _, headers = account(client, "a@example.com")
    monkeypatch.setattr(settings, "resume_upload_max_bytes", len(PDF))
    response = send(client, headers, data, filename)
    assert response.status_code == code
    assert set(response.json()) == {"detail"}
    assert not list(tmp_path.iterdir())


def test_client_cannot_set_lifecycle_or_ownership(upload, tmp_path):
    client, _ = upload
    _, headers = account(client, "a@example.com")
    for field in ("document_status", "candidate_id", "user_id"):
        response = client.post(URL, headers=headers, files={"file": ("a.pdf", PDF)},
                               data={field: "untrusted"})
        assert response.status_code == 422
    assert not list(tmp_path.iterdir())


def test_failed_replacement_rolls_back_and_removes_new_blob(postgres_upload, tmp_path):
    client, sessions = postgres_upload
    _, headers = account(client, "a@example.com")
    previous = send(client, headers)
    assert previous.status_code == 201
    initial_files = set(tmp_path.rglob("*.blob"))

    def fail_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO candidate_document"):
            raise OperationalError("private database details", {}, Exception())

    engine = sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", fail_insert)
    try:
        response = send(client, headers)
    finally:
        event.remove(engine, "before_cursor_execute", fail_insert)
    assert response.status_code == 503
    assert response.json() == {"detail": "Resume could not be stored"}
    assert set(tmp_path.rglob("*.blob")) == initial_files
    with sessions() as session:
        only = session.scalars(select(CandidateDocument)).one()
        assert only.is_current_master and str(only.document_id) == previous.json()["document_id"]
