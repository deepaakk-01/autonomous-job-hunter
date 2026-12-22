"""Authenticated candidate-owned stateful job discovery API."""

from copy import deepcopy
from datetime import UTC, datetime
from functools import lru_cache
import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.orm import Session

from app.agents.job_hunt import SearchRole, source_role_hints
from app.agents.role_context import PostgresRoleContext
from app.api.v1.endpoints.job_hunt import Admission, Database, Identity, Preference, Preferences, _SLOTS, _owner
from app.core.config import settings
from app.integrations.job_boards import Listing
from app.services.candidate_resume import SourceLink, candidate_resume, repository_url, web_url
from app.services.discovery_persistence import DiscoveryUnavailable, _candidate_lock
from app.services.document_reading import DocumentReadError
from app.services.hunt_applications import prepare_selection
from app.services.bulk_application_drafts import LIMIT, preview_batch
from app.services.bulk_review_pdf import review_pdf
from app.services.hunt_locations import expand_location
from app.services.hunt_freshness import freshness
from app.services.hunt_memory import application_status, memory, merge_indexed_duplicates, selection
from app.services.hunt_query_builder import search_label
from app.services.hunt_shortlist import visible
from app.services.resume_parsing import ResumeParsingError, ResumeParsingService
from app.services.role_suggestions import current_roles
from app.services.stateful_discovery import SearchScopeChanged, search

router = APIRouter(prefix="/job-hunt", tags=["Discovered jobs"])


class SearchPreferences(Preferences):
    remote_location: Preference = ""
    incremental: bool = False
    local_only: bool = False


@lru_cache(maxsize=24)
def parsed_master(bind, candidate, master):
    with Session(bind) as session:
        parsed = ResumeParsingService(include_links=True).parse_document(session, candidate_id=candidate, document_id=master)
    resume = parsed.extracted_text.replace("\x7f", "")
    return resume, candidate_resume(resume, tuple(SourceLink(url, label) for url, label in parsed.source_links))


def load_profile(session, user, candidate, payload=None):
    snapshot = PostgresRoleContext.read(session, candidate)
    if snapshot is None:
        raise HTTPException(409, detail={"code": "master_resume_required"})
    stored = current_roles(session, user_id=user, candidate_id=candidate)
    try:
        resume, saved = parsed_master(session.get_bind(), candidate, snapshot.master_id)
    except (DocumentReadError, ResumeParsingError):
        raise HTTPException(422, detail={"code": "resume_unreadable"}) from None
    if not resume.strip() or len(resume) > 36_000 or len(resume.splitlines()) > 280:
        raise HTTPException(422, detail={"code": "resume_unreadable"})
    profile = deepcopy(saved)
    if payload:
        if payload.current_location:
            profile.location = payload.current_location
        for label, url in payload.profile_links.items():
            profile.profiles[label] = web_url(url)
        for title, url in payload.project_links.items():
            projects = [project for project in profile.projects if project.title == title]
            if len(projects) != 1:
                raise HTTPException(422, detail={"code": "unrecognized_project"})
            projects[0].repo = repository_url(url)
    roles = (tuple(SearchRole(item.role_title, item.suggested_search_terms)
                   for item in sorted(stored, key=lambda item: item.confidence, reverse=True))
             or source_role_hints(resume))
    if payload and payload.role:
        roles = (SearchRole(payload.role),)
    return snapshot, resume, profile, roles


def _present(state, snapshot, profile, remote):
    summary = state["summary"]
    results = visible(state, snapshot, profile, remote)
    cards = [*results["local"], *results["remote"], *results["unverified_local"], *results["unverified_remote"]]
    now = datetime.now(UTC)
    counts = dict.fromkeys(("closed", "expired", "stale", "undated"), 0)
    for row in merge_indexed_duplicates(state["rows"], now=now).values():
        status = application_status(row, now)
        if status in {"closed", "expired"}:
            counts[status] += 1
        else:
            priority, posted = freshness(Listing.model_validate(row["listing"]), row.get("check") or {}, now)
            if not priority:
                counts["stale" if posted else "undated"] += 1
    active = {card["key"] for card in (*results["local"], *results["remote"])}
    shown = {card["key"]: card for card in cards}
    report_cards = [card for card in shown.values() if not summary.get("local_only") or card["track"] == "local"]
    providers = _provider_details(summary, report_cards, active)
    return {"summary": {**summary, **counts, "providers": providers,
                        "providers_searched": sum(report["attempted"] for report in providers),
                        "providers_unavailable": sum(report["status"] != "complete" for report in providers),
                        "active_local": len(results["local"]), "active_remote": len(results["remote"]),
                        "visible": len(shown), "new": sum(card["new"] for card in shown.values()),
                        "previous": sum(not card["new"] for card in shown.values()),
                        "verified": len(active), "unverified": len(shown.keys() - active)}, **results}


_PROVIDER_NAMES = {"indeed": "Indeed", "jsearch": "JSearch", "tavily": "Tavily",
                   "remoteok": "Remote OK", "himalayas": "Himalayas", "greenhouse": "Greenhouse",
                   "lever": "Lever", "ashby": "Ashby", "smartrecruiters": "SmartRecruiters"}


def _provider_details(summary, cards, active):
    reports = {}
    for item in summary.get("providers", ()):
        if not isinstance(item, dict):
            continue
        key = item.get("source_key") or item.get("provider") or item.get("company_name")
        if not key:
            continue
        family = key.split(":")[0]
        report = reports.setdefault(key, {
            "source_key": key, "company_name": item.get("company_name") or _PROVIDER_NAMES.get(family, family.title()),
            "attempted": False, "requests": 0, "retrieved": 0, "normalized_records": 0, "errors": [],
            "invalid": 0, "limited": 0, "unlisted": 0,
            "complete": False, "partial": False, "open": 0, "unverified": 0,
        })
        report["attempted"] |= bool(item.get("attempted"))
        if family in {"jsearch", "indeed", "tavily", "remoteok"}:
            report["requests"] += int(bool(item.get("attempted")))
        report["retrieved"] += item.get("raw_postings") or item.get("retrieved") or 0
        report["normalized_records"] += item.get("retrieved") or 0
        report["invalid"] += item.get("malformed") or 0
        report["limited"] += item.get("records_limited") or 0
        report["unlisted"] += item.get("unlisted") or 0
        if error := item.get("error"):
            if error not in report["errors"]:
                report["errors"].append(error)
        report["partial"] |= bool(item.get("truncated"))
        report["complete"] |= bool(item.get("attempted") and not error)
    for card in cards:
        for key in {source["provider"] for source in card["sources"]} & reports.keys():
            reports[key]["open" if card["key"] in active else "unverified"] += 1
    for key, report in reports.items():
        complete = report.pop("complete")
        partial = report.pop("partial") or bool(report["errors"])
        report["status"] = ("partial" if partial else "complete") if complete else "unavailable"
        report.update(summary.get("acquisition", {}).get(key, {}))
    return list(reports.values())


@router.get("/results")
def read_results(response: Response, identity: Identity, session: Database):
    response.headers["Cache-Control"] = "no-store"
    user, candidate = _owner(identity)
    recent = memory(session, user, candidate, "history")
    if not recent:
        return None
    latest = recent[0]
    scopes = memory(session, user, candidate, "scopes", keys=list(latest["scopes"].values()))
    if not scopes:
        return None
    snapshot, _, profile, _ = load_profile(session, user, candidate)
    states = {track: scopes[key] for track, key in latest["scopes"].items() if key in scopes}
    keys = list(dict.fromkeys(key for state in states.values() for key in state.get("jobs", ())))
    rows = memory(session, user, candidate, "postings", keys=keys)
    summary = latest["summary"]
    return _present({"summary": summary, "states": states, "rows": rows}, snapshot, profile,
                    summary.get("remote_override") or summary.get("residence_override") or profile.location)


class BulkDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    search_id: UUID
    keys: list[Annotated[str, StringConstraints(pattern=r"^(?:posting|url)-v1:[0-9a-f]{64}$")]] = Field(
        min_length=1, max_length=LIMIT
    )


@router.post("/draft-previews")
def bulk_draft_previews(payload: BulkDraftRequest, response: Response, identity: Identity, session: Database):
    # Read only from the authenticated candidate's current run. No URLs or job text
    # accepted from the client, and no calls to an employer or external AI.
    response.headers["Cache-Control"] = "no-store"
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, detail={"code": "job_hunt_busy"})
    try:
        current = read_results(response, identity, session)
        if not current or str(current["summary"].get("search_id")) != str(payload.search_id):
            raise HTTPException(409, detail={"code": "draft_search_stale"})
        _, _, profile, _ = load_profile(session, *_owner(identity))
        cards = {card["key"]: card for track in ("local", "remote", "unverified_local", "unverified_remote")
                 for card in current.get(track, ())}
        return preview_batch(profile, cards, payload.keys)
    finally:
        _SLOTS.release()


class DraftPDFRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    search_id: UUID
    key: Annotated[str, StringConstraints(pattern=r"^(?:posting|url)-v1:[0-9a-f]{64}$")]
    preview_hash: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    answers: list[Annotated[str, StringConstraints(max_length=1600)]] = Field(min_length=7, max_length=7)


@router.post("/draft-preview-pdf", response_class=Response)
def download_draft_preview_pdf(payload: DraftPDFRequest, response: Response, identity: Identity, session: Database):
    # Rebuild the authenticated preview rather than rendering client-provided documents.
    result = bulk_draft_previews(BulkDraftRequest(search_id=payload.search_id, keys=[payload.key]),
                                 response, identity, session)
    if not result["drafts"] or result["drafts"][0]["preview_hash"] != payload.preview_hash:
        raise HTTPException(409, detail={"code": "draft_search_stale"})
    return Response(review_pdf(result["drafts"][0], payload.answers), media_type="application/pdf",
                    headers={"Cache-Control": "no-store",
                             "Content-Disposition": 'attachment; filename="application-draft-review.pdf"'})


@router.post("/searches")
def start_search(payload: SearchPreferences, response: Response, identity: Identity, session: Database,
                 admission: Admission):
    response.headers["Cache-Control"] = "no-store"
    if any(value and not search_label(value.replace(",", " ")) for value in
           (payload.location, payload.current_location, payload.remote_location, payload.role)):
        raise HTTPException(422, detail={"code": "invalid_search_terms"})
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, detail={"code": "job_hunt_busy"})
    try:
        user, candidate = _owner(identity)
        snapshot, resume, profile, roles = load_profile(session, user, candidate, payload)
        if not roles and not payload.external_processing_authorized:
            raise HTTPException(422, detail={"code": "target_role_needed"})
        bind = session.get_bind()
        session.rollback()
        with _candidate_lock(bind, candidate):
            state, context = search(bind, user=user, candidate=candidate, master=snapshot.master_id,
                version=snapshot.profile_version, profile=profile, roles=roles, location=payload.location,
                remote_location=payload.remote_location, mode=payload.work_mode, employment=payload.employment_type,
                relocation=payload.relocation, incremental=payload.incremental, admission=admission,
                ai_authorized=payload.external_processing_authorized, role_preference=payload.role, confirmed=snapshot.facts,
                residence_override=payload.current_location, local_only=payload.local_only)
            if not payload.local_only and (not state["summary"]["cached"] or state["summary"]["verification_confirmed"]):
                cards = visible(state, snapshot, profile, context["eligible_from"])
                prepared = prepare_selection(bind, user, candidate, snapshot, resume, profile, context["roles"],
                    [*cards["local"], *cards["remote"]], local=context["local"], eligible_from=context["eligible_from"],
                    work_mode=payload.work_mode, employment=payload.employment_type, relocation=payload.relocation,
                    limit=settings.hunt_automatic_limit)
                prepared.pop("reason")
                prepared.pop("verification_attempts")
                prepared.pop("verification_confirmed")
                state["summary"].update(prepared)
                with Session(bind) as writer, writer.begin():
                    memory(writer, user, candidate, "summarize", session=state["summary"]["search_id"], summary=prepared)
                    state["rows"] = memory(writer, user, candidate, "postings", keys=list(state["rows"]))
            return _present(state, snapshot, profile, context["eligible_from"])
    except DiscoveryUnavailable:
        raise HTTPException(429, detail={"code": "job_hunt_busy"}) from None
    except SearchScopeChanged:
        raise HTTPException(409, detail={"code": "profile_changed"}) from None
    finally:
        _SLOTS.release()


@router.get("/selection")
def application_queue(response: Response, identity: Identity, session: Database):
    response.headers["Cache-Control"] = "no-store"
    return selection(session, *_owner(identity), "queue")


@router.post("/selection/{key}")
def manual_select(key: str, response: Response, identity: Identity, session: Database):
    response.headers["Cache-Control"] = "no-store"
    if not re.fullmatch(r"(?:posting|url)-v1:[0-9a-f]{64}", key):
        raise HTTPException(404, detail={"code": "discovery_unavailable"})
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, detail={"code": "job_hunt_busy"})
    try:
        user, candidate = _owner(identity)
        snapshot, resume, profile, roles = load_profile(session, user, candidate)
        bind = session.get_bind()
        session.rollback()
        with _candidate_lock(bind, candidate):
            with Session(bind) as reader:
                row = selection(reader, user, candidate, "get", key=key)
                recent = memory(reader, user, candidate, "history")
                if not row or not recent:
                    raise HTTPException(404, detail={"code": "discovery_unavailable"})
                if application_status(row, datetime.now(UTC)) in {"closed", "expired"}:
                    raise HTTPException(409, detail={"code": "application_no_longer_open"})
                latest = recent[0]
                at = memory(reader, user, candidate, "scopes", keys=list(latest["scopes"].values()))
                track = next((item for item, scope in latest["scopes"].items() if key in at.get(scope, {}).get("jobs", ())), None)
                if not track:
                    raise HTTPException(404, detail={"code": "discovery_unavailable"})
                summary = latest["summary"]
            if summary.get("residence_override"):
                profile.location = summary["residence_override"]
            prepared = prepare_selection(bind, user, candidate, snapshot, resume, profile, roles,
                [{"key": key, "track": track}], local=expand_location(summary["local_location"], profile.location),
                eligible_from=summary["remote_override"] or profile.location, work_mode=summary["work_mode"],
                employment=summary["employment_type"], relocation=summary["relocation"], limit=1, manual=True)
            with Session(bind) as writer, writer.begin():
                current = selection(writer, user, candidate, "get", key=key)
                if current and application_status(current, datetime.now(UTC)) in {"closed", "expired"}:
                    raise HTTPException(409, detail={"code": "application_no_longer_open"})
                return selection(writer, user, candidate, "set", key=key, origin="manual", reason=prepared["reason"])
    except DiscoveryUnavailable:
        raise HTTPException(429, detail={"code": "job_hunt_busy"}) from None
    finally:
        _SLOTS.release()


@router.delete("/selection/{key}")
def remove_selection(key: str, response: Response, identity: Identity, session: Database):
    response.headers["Cache-Control"] = "no-store"
    result = selection(session, *_owner(identity), "remove", key=key)
    if not result:
        raise HTTPException(404, detail={"code": "discovery_unavailable"})
    if result.get("error"):
        raise HTTPException(409, detail={"code": result["error"]})
    session.commit()
    return result
