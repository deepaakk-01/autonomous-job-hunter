"""Browser contracts against an isolated schema, with public board calls stubbed."""

from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from uuid import UUID, uuid4

from docx import Document
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject
import pytest
from reportlab.pdfgen import canvas
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.api.v1.endpoints import job_hunt
from app.agents import job_hunt as hunt_agent
from app.integrations.job_boards import BOARDS, Listing, SourceReport
from app.integrations.hunt_sources import REMOTE, public_identity
from app.integrations.job_verification import SourceCheck
from app.services.external_execution import Blocker, ExecutionDenied, ExecutionScope
from app.services.postgres_execution import POLICY_VERSION, PostgresExecutionLedger
from .test_identity_profile_migration import migrated_postgres_schema
from .test_runtime_permissions import runtime_api


def synthetic_resume() -> bytes:
    document = Document()
    for line in (
        "Avery Synthetic", "Skills", "Payroll reconciliation and spreadsheet reporting.",
        "Work experience", "Payroll Analyst at Synthetic Example Ltd", "January 2020 to January 2024",
        "Reconciled payroll reports in Excel and documented adjustments.",
        "Education", "Diploma in Accounting",
    ):
        document.add_paragraph(line)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def synthetic_pdf_resume() -> bytes:
    source = BytesIO()
    pdf = canvas.Canvas(source)
    body = pdf.beginText(72, 720)
    for line in (
        "Avery Synthetic", "Skills", "Payroll reconciliation and spreadsheet reporting.",
        "Work experience", "Payroll Ana~lyst at Synthetic Example Ltd",
        "Reconciled payroll reports in Excel and documented adjustments.",
    ):
        body.textLine(line)
    pdf.drawText(body)
    pdf.save()
    writer = PdfWriter(clone_from=PdfReader(source))
    # Reproduce the source PDF condition with a real ToUnicode map.
    mapping = DecodedStreamObject()
    mapping.set_data(b"1 beginbfchar\n<7E> <007F>\nendbfchar\n")
    font = writer.pages[0]["/Resources"]["/Font"]["/F1"].get_object()
    font[NameObject("/ToUnicode")] = mapping
    output = BytesIO()
    writer.write(output)
    result = output.getvalue()
    assert "Ana\x7flyst" in PdfReader(BytesIO(result)).pages[0].extract_text()
    return result


def stub_boards(monkeypatch):
    monkeypatch.setattr(job_hunt.HuntSources, "search", lambda *_: [])
    board = next(board for board in BOARDS if board.provider == "greenhouse" and board.site == "figma")
    now = datetime.now(UTC)
    postings = [
        Listing(
            source_key=board.key, external_job_id=str(posting_id), company_name="Figma",
            job_title=title, description="Remote worldwide.\nRequired qualifications\nExperience with payroll reconciliation and Excel.",
            location_text="Example City", source_work_mode="remote",
            source_url=f"https://job-boards.greenhouse.io/figma/jobs/{posting_id}", retrieved_at=now,
        )
        for posting_id, title in ((87990001, "Payroll Analyst"), (87990002, "Payroll Analyst, Operations"))
    ]

    class Boards:
        def __init__(self, *_args, **_options):
            pass

        def retrieve(self, selected):
            return SourceReport(source_key=selected.key, company_name=selected.company, retrieved=len(postings),
                                malformed=0, truncated=False, raw_postings=len(postings)), postings

    class Verifier:
        def __init__(self, *_args, **_options):
            pass

        def check(self, listing):
            return SourceCheck(availability="verified_open", application_status="open", application_source=listing.source_url,
                               evidence="Synthetic public source fixture", checked_at=now,
                               listing=next(item for item in postings if item.external_job_id == listing.external_job_id))

    monkeypatch.setattr(job_hunt, "BOARDS", (board,))
    monkeypatch.setattr(job_hunt, "PublicBoards", Boards)
    monkeypatch.setattr(job_hunt, "ApplicationVerifier", Verifier)
    return postings


def account(client):
    credentials = {"email": f"synthetic-{uuid4().hex}@example.com", "password": "Synthetic-Test-Secret-01234"}
    assert client.post("/api/v1/auth/register", json=credentials).status_code == 201
    response = client.post("/api/v1/auth/login", json=credentials)
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def upload(client, auth, resume_format="docx"):
    if resume_format == "pdf":
        content, mime = synthetic_pdf_resume(), "application/pdf"
    else:
        content = synthetic_resume()
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    response = client.post("/api/v1/documents/resume", headers=auth, files={
        "file": (f"synthetic.{resume_format}", content, mime),
    })
    assert response.status_code == 201
    return response.json()["document_id"]


def selection(row):
    return {key: row[key] for key in ("application_id", "snapshot_id", "snapshot_hash")}


@pytest.mark.parametrize("migrated_postgres_schema", ["expect_prepared_applications"], indirect=True)
def test_public_remote_source_persists_with_attribution_and_approved_apply_url(runtime_api, monkeypatch):
    from datetime import timedelta

    client, _, _, _ = runtime_api
    stub_boards(monkeypatch)
    monkeypatch.setattr(job_hunt, "BOARDS", ())
    now = datetime.now(UTC)
    url = "https://himalayas.app/companies/example/jobs/payroll-analyst"
    remote = Listing(source_key=REMOTE, external_job_id=public_identity(url), source_url=url,
                     apply_url=url + "?utm_source=api", retrieved_at=now, expires_at=now + timedelta(days=2),
                     company_name="Synthetic employer", job_title="Payroll Analyst",
                     description="Maintain payroll reconciliation with Excel.", source_work_mode="remote",
                     location_text="Worldwide remote")
    monkeypatch.setattr(job_hunt.HuntSources, "search", lambda *_: [(
        SourceReport(source_key=REMOTE, company_name="Himalayas", retrieved=1, raw_postings=1,
                     malformed=0, truncated=False), [remote],
    )])
    monkeypatch.setattr(job_hunt.ApplicationVerifier, "check", lambda *_:
                        SourceCheck(availability="verified_open", application_status="open",
                                    application_source=remote.source_url, listing=remote, checked_at=now, evidence="fixture"))
    auth = account(client)
    upload(client, auth)
    hunt = client.post("/api/v1/job-hunt", headers=auth, json={})
    assert hunt.status_code == 200 and hunt.json()["coverage"]["accessible_remote"] == 1
    cards = client.get("/api/v1/applications", headers=auth).json()
    assert len(cards) == 1 and cards[0]["source_name"] == "Himalayas" and cards[0]["listing_url"] == url
    approved = client.post("/api/v1/applications/approve", headers=auth, json={
        "confirmed": True, "packages": [selection(cards[0])],
    })
    assert approved.status_code == 200
    assert client.get("/api/v1/applications", headers=auth).json()[0]["destination"] == remote.apply_url


@pytest.mark.parametrize("migrated_postgres_schema", ["expect_prepared_applications"], indirect=True)
@pytest.mark.parametrize("resume_format", ["docx", "pdf"])
def test_job_hunt_upload_prepare_review_approve_and_handoff(runtime_api, monkeypatch, resume_format):
    client, sessions, _, _ = runtime_api
    postings = stub_boards(monkeypatch)
    assert client.post("/api/v1/job-hunt", json={}).status_code == 401
    auth = account(client)
    other = account(client)
    assert client.post("/api/v1/job-hunt", json={}, headers=auth).status_code == 409
    master = upload(client, auth, resume_format)
    if resume_format == "pdf":
        identity = client.get("/api/v1/auth/me", headers=auth).json()
        scope = ExecutionScope(UUID(identity["user_id"]), UUID(identity["candidate_profile"]["candidate_id"]),
                               UUID(master), "application_tailoring")
        settings_url = "/api/v1/ai/settings"
        consent = {"version": POLICY_VERSION, "accepted": True}
        assert client.put(f"{settings_url}/privacy", headers=auth, json={
            "allow_profile_processing": True, "allow_document_storage": True, "retention_days": 90,
        }).status_code == 200
        assert client.put(f"{settings_url}/consent/role_inference", headers=auth, json=consent).status_code == 200
        ledger = PostgresExecutionLedger(sessions)
        with pytest.raises(ExecutionDenied) as denied:
            ledger.reserve(scope, currency="USD", maximum_cost=Decimal(0))
        assert denied.value.blockers == (Blocker.CONSENT_REQUIRED,)
        assert client.put(f"{settings_url}/consent/application_tailoring", headers=auth, json=consent).status_code == 200
        reservation = ledger.reserve(scope, currency="USD", maximum_cost=Decimal(0))
        reservation.authorize()
        reservation.close()
    profile = client.get("/api/v1/job-hunt/profile", headers=auth).json()
    assert profile["suggested_roles"] == ["payroll analyst"]
    assert profile["confirmed_fact_count"] == 0
    assert client.post("/api/v1/job-hunt", headers=auth, json={"candidate_id": str(uuid4())}).status_code == 422
    if resume_format == "pdf":
        original_builder = hunt_agent.build_package

        def build_legacy(*args, **kwargs):
            package = original_builder(*args, **kwargs)
            del package["template_version"]
            package["basis"] = "a" * 64
            return package

        with monkeypatch.context() as legacy:
            legacy.setattr(hunt_agent, "build_package", build_legacy)
            assert len(client.post("/api/v1/job-hunt", json={}, headers=auth).json()["applications"]) == 2
            assert client.get("/api/v1/applications", headers=auth).json() == []
            history = client.get("/api/v1/applications?collection=history", headers=auth).json()
            assert len(history) == 2 and all(row["status"] == "historical" and row["is_latest"] for row in history)
            assert client.post("/api/v1/applications/approve", headers=auth, json={
                "confirmed": True, "packages": [selection(history[0])],
            }).status_code == 409

    result = client.post("/api/v1/job-hunt", json={}, headers=auth)
    assert result.status_code == 200, result.text
    assert (result.json()["verified"], len(result.json()["applications"])) == (2, 2)
    assert result.json()["preparation_failure_reasons"] == {}
    drafts = client.get("/api/v1/applications", headers=auth).json()
    assert len(drafts) == 2
    assert all(item["status"] == "ready_for_approval" and item["destination"] is None for item in drafts)
    assert client.get("/api/v1/applications", headers=other).json() == []
    sample = drafts[0]
    assert "Payroll Analyst at Synthetic Example Ltd" in sample["resume_text"]
    assert "\x7f" not in sample["resume_text"]
    assert "Reconciled payroll reports in Excel" in sample["resume_text"]
    assert f"I’m applying for the {sample['title']} position at Figma." in sample["cover_letter_text"]
    filename = f"/api/v1/applications/{sample['application_id']}/files"
    for suffix in ("resume.pdf", "cover-letter.pdf", "resume.docx", "cover-letter.docx"):
        path = f"{filename}/{suffix}?snapshot_id={sample['snapshot_id']}"
        assert client.get(path, headers=other).status_code == 404
        download = client.get(path, headers=auth)
        assert download.status_code == 200
        assert download.headers["cache-control"] == "no-store"
        buffer = BytesIO(download.content)
        extracted = (" ".join(page.extract_text() for page in PdfReader(buffer).pages) if suffix.endswith(".pdf")
                     else " ".join(paragraph.text for paragraph in Document(buffer).paragraphs))
        assert "payroll" in extracted.lower()

    # A repeated hunt does not regenerate a new snapshot or duplicate applications.
    repeated = client.post("/api/v1/job-hunt", json={}, headers=auth)
    assert set(repeated.json()["applications"]) == {item["application_id"] for item in drafts}
    assert [selection(item) for item in client.get("/api/v1/applications", headers=auth).json()] == [
        selection(item) for item in drafts
    ]

    approve = "/api/v1/applications/approve"
    selected = [selection(item) for item in drafts]
    assert client.post(approve, headers=other, json={"confirmed": True, "packages": selected}).status_code == 409
    assert client.post(approve, headers=auth, json={"confirmed": False, "packages": selected}).status_code == 422
    stale = [selected[0], {**selected[1], "snapshot_hash": "0" * 64}]
    assert client.post(approve, headers=auth, json={"confirmed": True, "packages": stale}).status_code == 409
    assert all(row["status"] == "ready_for_approval" for row in client.get("/api/v1/applications", headers=auth).json())

    # Updated listing content forces a different exact approval snapshot.
    postings[0].description += " Experience with spreadsheet reporting is preferred."
    postings[0].retrieved_at = datetime.now(UTC)
    assert client.post("/api/v1/job-hunt", json={}, headers=auth).status_code == 200
    assert client.post(approve, headers=auth, json={"confirmed": True, "packages": selected}).status_code == 409
    current = client.get("/api/v1/applications", headers=auth).json()
    assert len({row["snapshot_id"] for row in current} - {row["snapshot_id"] for row in drafts}) == 1
    approved = [selection(row) for row in current]
    response = client.post(approve, headers=auth, json={"confirmed": True, "packages": approved})
    assert response.status_code == 200 and response.json() == {"approved": 2}
    rows = client.get("/api/v1/applications", headers=auth).json()
    assert all(row["status"] == "awaiting_action" and row["submitted_at"] is None for row in rows)
    assert all(row["destination"].startswith("https://job-boards.greenhouse.io/figma/jobs/") for row in rows)
    assert client.post(approve, headers=auth, json={"confirmed": True, "packages": approved}).status_code == 200
    old_row = current[0]
    def version_download(row, auth_headers):
        return client.get(f"/api/v1/applications/{row['application_id']}/files/resume.pdf?snapshot_id={row['snapshot_id']}",
                          headers=auth_headers)
    approved_bytes = version_download(old_row, auth).content
    old = next(item for item in postings if item.job_title == old_row["title"])
    old.description += "\nReconcile payroll records and prepare weekly Excel reports."
    old.retrieved_at = datetime.now(UTC)
    regenerated = client.post("/api/v1/job-hunt", headers=auth, json={
        "regenerate_application_id": old_row["application_id"],
    })
    assert regenerated.status_code == 200 and regenerated.json()["applications"] == [old_row["application_id"]]
    rows = client.get("/api/v1/applications", headers=auth).json()
    new = next(row for row in rows if row["application_id"] == old_row["application_id"])
    assert len(rows) == 2 and new["snapshot_id"] != old_row["snapshot_id"]
    assert new["status"] == "ready_for_approval" and new["destination"] is None
    assert new["template_version"] == "engineering-a4-v3" and new["is_latest"]
    assert new["snapshot_version"] > old_row["snapshot_version"]
    history = client.get("/api/v1/applications?collection=history", headers=auth).json()
    assert any(row["snapshot_id"] == old_row["snapshot_id"] and row["status"] == "historical" and row["destination"] is None
               for row in history)
    assert version_download(old_row, auth).content == approved_bytes
    assert version_download(old_row, other).status_code == 404
    assert version_download(new, auth).status_code == 200
    assert client.post(approve, headers=auth, json={"confirmed": True, "packages": [selection(old_row)]}).status_code == 409
    with sessions() as runtime, pytest.raises(DBAPIError, match="permission denied"):
        runtime.execute(text("DELETE FROM application_snapshot"))
