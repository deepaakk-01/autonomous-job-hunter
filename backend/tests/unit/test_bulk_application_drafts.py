from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException, Response
from pydantic import ValidationError
import pytest

from app.api.v1.endpoints import discovered_jobs as routes
from app.services.bulk_application_drafts import preview_batch
from app.services.candidate_resume import CandidateResume

KEY = "url-v1:" + "a"*64
SECOND = "posting-v1:" + "b"*64
THIRD = "url-v1:" + "c"*64


def profile():
    return CandidateResume(name="Demo Candidate", email="demo@example.com", location="Pune",
                           skills=[(1, "Python, FastAPI")])


def card(**updates):
    return {**{"title": "Python Intern", "employer": "Example Employer", "location": "Pune",
               "description": "Build Python and FastAPI APIs. Kubernetes and five years experience preferred.",
               "status": "unverified"}, **updates}


def test_drafts_mix_verified_and_unverified_without_synthesizing_answers():
    result = preview_batch(profile(), {KEY: card(), SECOND: card(status="verified_open", title="Backend Intern")},
                           [KEY, SECOND, KEY])
    assert len(result["drafts"]) == 2 and not result["skipped"]
    first, second = result["drafts"]
    assert first["needs_manual_check"] and not second["needs_manual_check"]
    assert "Demo Candidate" in first["resume_text"]
    assert "Example Employer" in first["cover_letter_text"]
    assert "Kubernetes" not in first["resume_text"]
    answers = {item["label"]: item["value"] for item in first["answers"]}
    assert answers["Email"] == "demo@example.com"
    assert answers["Available start date"] == answers["Phone"] == ""
    assert "destination" not in first and "application_id" not in first


def test_skips_selected_closed_or_missing_without_blocking_other_drafts():
    result = preview_batch(profile(), {KEY: card(selected="manual"), SECOND: card(status="closed"),
                                       THIRD: card()}, [KEY, SECOND, THIRD, "not-in-results"])
    assert [item["key"] for item in result["drafts"]] == [THIRD]
    assert len(result["skipped"]) == 3


def test_request_is_bounded_and_accepts_no_url_or_submit_fields():
    identifier = uuid4()
    with pytest.raises(ValidationError):
        routes.BulkDraftRequest(search_id=identifier, keys=[KEY] * 6)
    with pytest.raises(ValidationError):
        routes.BulkDraftRequest(search_id=identifier, keys=[KEY], submit=True)
    with pytest.raises(ValidationError):
        routes.BulkDraftRequest(search_id=identifier, keys=["https://example.com/jobs/1"])


def test_route_reads_authenticated_current_results_only_and_cannot_submit(monkeypatch):
    identifier = uuid4()
    identity, db = object(), object()
    owner = (uuid4(), uuid4())
    monkeypatch.setattr(routes, "_owner", lambda who: owner if who is identity else None)
    monkeypatch.setattr(routes, "read_results", lambda response, who, session: {
        "summary": {"search_id": str(identifier)}, "unverified_local": [{**card(), "key": KEY}]
    })
    monkeypatch.setattr(routes, "load_profile", lambda session, user, candidate: (
        None, None, profile(), None) if session is db and (user, candidate) == owner else None)
    monkeypatch.setattr(routes, "selection", lambda *a, **k: pytest.fail("Never write application state"))
    with pytest.raises(HTTPException) as e:
        routes.bulk_draft_previews(routes.BulkDraftRequest(search_id=uuid4(), keys=[KEY]), Response(), identity, db)
    assert e.value.status_code == 409
    response = Response()
    result = routes.bulk_draft_previews(routes.BulkDraftRequest(search_id=identifier, keys=[KEY, SECOND]),
                                       response, identity, db)
    assert response.headers["cache-control"] == "no-store"
    assert result["drafts"][0]["key"] == KEY
    assert result["skipped"][0]["key"] == SECOND


def test_review_pdf_has_all_sections_and_edited_answers(monkeypatch):
    from io import BytesIO
    from pypdf import PdfReader
    identifier = uuid4()
    prepared = preview_batch(profile(), {KEY: card()}, [KEY])
    draft = prepared["drafts"][0]
    monkeypatch.setattr(routes, "bulk_draft_previews", lambda *a, **k: prepared)
    answers = [item["value"] for item in draft["answers"]]
    answers[4] = "Available from 10 January & flexible"
    payload = routes.DraftPDFRequest(search_id=identifier, key=KEY,
                                     preview_hash=draft["preview_hash"], answers=answers)
    response = routes.download_draft_preview_pdf(payload, Response(), object(), object())
    assert response.media_type == "application/pdf"
    assert response.body.startswith(b"%PDF-")
    assert response.headers["cache-control"] == "no-store"
    pages = PdfReader(BytesIO(response.body)).pages
    assert len(pages) == 3
    assert "Tailored resume" in pages[0].extract_text()
    assert "Cover letter" in pages[1].extract_text()
    worksheet = pages[2].extract_text()
    assert "Answer worksheet" in worksheet and "Available from 10 January & flexible" in worksheet
    assert "Needs your answer" in worksheet and "DRAFT ONLY" in worksheet
    stale = payload.model_copy(update={"preview_hash": "0"*64})
    with pytest.raises(HTTPException) as error:
        routes.download_draft_preview_pdf(stale, Response(), object(), object())
    assert error.value.status_code == 409
