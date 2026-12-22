"""Read-only, posting-specific checks on the existing server registry."""

from datetime import UTC, datetime
import re
from time import monotonic
from typing import Literal
from urllib.parse import parse_qs, urlsplit

import httpx
from pydantic import BaseModel

from app.integrations.job_boards import (
    BOARDS, MAX_RECORDS, Board, Listing, PublicBoards, SourceError, _error_code,
    _listing_url, _object, _smart_public, _text, _timestamp, normalize, smart_posting_id, uuid_posting_id,
)

Availability = Literal["verified_open", "unavailable", "uncertain"]
ApplicationAvailability = Literal["open", "closed", "expired", "unverified"]


class SourceCheck(BaseModel):
    availability: Availability
    evidence: str
    checked_at: datetime
    identity_issue: bool = False
    destination_issue: bool = False
    attempted: bool = True
    reopen: bool = False
    employer_label: str | None = None
    listing: Listing | None = None
    application_status: ApplicationAvailability | None = None
    application_source: str | None = None


def _posting_id(board: Board, url: str) -> str | None:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    last = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    if board.provider in {"lever", "ashby"}:
        posting_id = uuid_posting_id(last)
    elif board.provider == "smartrecruiters":
        # The saved read contract exposes only the URL. A numeric ID has
        # a clear boundary before the slug; an opaque ID may not.
        match = re.match(r"^([0-9]{1,30})(?:-|$)", last)
        posting_id = match[1] if match else None
    elif board.detail_query_id and parsed.netloc.lower() == board.detail_host:
        ids = set(parse_qs(parsed.query, keep_blank_values=True).get("gh_jid", ()))
        posting_id = next(iter(ids)) if len(ids) == 1 else None
    else:
        posting_id = last if re.fullmatch(r"[1-9][0-9]{0,19}", last) else None
    if board.provider == "greenhouse" and not re.fullmatch(r"[1-9][0-9]{0,19}", posting_id or ""):
        return None
    return posting_id if posting_id and _listing_url(url, board, posting_id) else None


def discovered_ats_posting(listing: Listing) -> tuple[Board, str, str] | None:
    """Resolve unambiguous posting identifiers on supported vendor origins."""
    matches = {}
    for url in (listing.source_url, *listing.alternate_apply_urls):
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        path = parts.path.rstrip("/")
        if parts.netloc in {"boards.greenhouse.io", "job-boards.greenhouse.io",
                            "boards.eu.greenhouse.io", "job-boards.eu.greenhouse.io"}:
            provider, pattern = "greenhouse", r"/([A-Za-z0-9_-]{1,80})/jobs/[1-9][0-9]{0,19}"
        elif parts.netloc in {"jobs.lever.co", "jobs.eu.lever.co"}:
            provider, pattern = "lever", r"/([A-Za-z0-9_-]{1,80})/[0-9a-fA-F-]{36}"
            path = path.removesuffix("/apply")
        elif parts.netloc == "jobs.ashbyhq.com":
            provider, pattern = "ashby", r"/([A-Za-z0-9_-]{1,80})/[0-9a-fA-F-]{36}"
            path = path.removesuffix("/application")
        elif parts.netloc in {"jobs.smartrecruiters.com", "www.smartrecruiters.com"}:
            provider, pattern = "smartrecruiters", r"/([A-Za-z0-9_-]{1,80})/[0-9]{1,30}(?:-[A-Za-z0-9_-]{1,220})?"
        else:
            continue
        if match := re.fullmatch(pattern, path):
            board = Board(provider, match[1], listing.company_name,
                          region="eu" if ".eu." in parts.netloc else "global")
            detail = parts._replace(path=path, fragment="", query="").geturl()
            if identifier := _posting_id(board, detail):
                matches[board.key, identifier] = (board, detail, identifier)
    return next(iter(matches.values())) if len(matches) == 1 else None


class PublicPostingVerifier:
    def __init__(self, client: httpx.Client, *, deadline: float):
        self.boards = PublicBoards(client, deadline=deadline)
        self.deadline = deadline
        self._ashby = {}

    def _page(self, host: str, path: str, params: dict, deadline: float, cap: int):
        # Same HTTP limits, provider pacing and Retry-After handling as discovery.
        return self.boards._page(host, path, params, deadline, cap, lambda: None)

    def check(self, source_key: str, source_url: str, posting_id: str | None = None, *,
              application_only: bool = False) -> SourceCheck:
        board = next((board for board in BOARDS if board.key == source_key), None)
        return self.check_board(board, source_url, posting_id, application_only=application_only)

    def check_board(self, board: Board | None, source_url: str, posting_id: str | None = None, *,
                    application_only: bool = False) -> SourceCheck:
        def result(availability: Availability, evidence: str, **kwargs) -> SourceCheck:
            return SourceCheck(availability=availability, evidence=evidence, checked_at=datetime.now(UTC), **kwargs)

        if monotonic() >= self.deadline:
            return result("uncertain", "The source check reached its retrieval window.", attempted=False)
        if board is None:
            return result("uncertain", "The saved source is outside the verified board registry.", identity_issue=True)
        if board.provider == "smartrecruiters" and posting_id is not None:
            posting_id = smart_posting_id(posting_id)
            if posting_id and not _listing_url(source_url, board, posting_id):
                posting_id = None
        else:
            derived_id = _posting_id(board, source_url)
            posting_id = derived_id if posting_id is None or derived_id == posting_id else None
        if posting_id is None:
            return result("uncertain", "The saved URL does not provide an unambiguous identity on the verified board.",
                          identity_issue=True)
        deadline = min(self.deadline, monotonic() + 8)
        try:
            if board.provider == "ashby":
                if board.key not in self._ashby:
                    data = _object(self._page("api.ashbyhq.com", f"/posting-api/job-board/{board.site}", {},
                                              deadline, board.response_bytes))
                    if not isinstance(data.get("jobs"), list):
                        raise SourceError("invalid_response")
                    self._ashby[board.key] = data["jobs"][:MAX_RECORDS]
                row = next((_object(row) for row in self._ashby[board.key]
                            if isinstance(_object(row).get("jobUrl"), str)
                            and _listing_url(row["jobUrl"], board, posting_id)), None)
                if row is None or row.get("isListed") is not True:
                    return result("uncertain", "The bounded public board response did not confirm a listed posting.")
            elif board.provider == "greenhouse":
                host = "boards-api.eu.greenhouse.io" if board.region == "eu" else "boards-api.greenhouse.io"
                row = _object(self._page(host, f"/v1/boards/{board.site}/jobs/{posting_id}",
                                          {"questions": "true"} if application_only else {}, deadline, board.response_bytes))
            elif board.provider == "lever":
                host = "api.eu.lever.co" if board.region == "eu" else "api.lever.co"
                row = _object(self._page(host, f"/v0/postings/{board.site}/{posting_id}", {"mode": "json"},
                                          deadline, board.response_bytes))
            else:
                row = _object(self._page("api.smartrecruiters.com", f"/v1/companies/{board.site}/postings/{posting_id}",
                                          {}, deadline, board.response_bytes))
                # Validate publisher and posting before using negative status evidence.
                publisher = _object(row.get("company")).get("identifier")
                if row.get("id") != posting_id or not isinstance(publisher, str) or publisher.lower() != board.site.lower():
                    return result("uncertain", "The source response did not confirm the expected employer and posting.",
                                  identity_issue=True)
                if row.get("active") is False:
                    return result("unavailable", "The provider explicitly marked this posting inactive.",
                                  application_status="closed", application_source=source_url)
                if not _smart_public(row):
                    return result("uncertain", "The provider did not confirm public visibility.")
            listing = normalize(board, row, datetime.now(UTC))
            if listing is None or listing.external_job_id != posting_id:
                return result("uncertain", "The source response did not confirm a usable listing with the expected identity.",
                              identity_issue=True)
            reopen = board.provider == "smartrecruiters" and row.get("active") is True
            if board.provider == "greenhouse":
                closes_at = _timestamp(row.get("application_deadline"))
                if closes_at is not None and closes_at <= datetime.now(UTC):
                    return result("unavailable", "The employer ATS application deadline has passed.",
                                  application_status="expired", application_source=source_url)
                reopen = closes_at is not None
                if (application_only and _greenhouse_application_fields(row.get("questions"))
                        and (not row.get("applyUrl") or listing.apply_url)):
                    listing = listing.model_copy(update={"expires_at": closes_at})
                    return result("verified_open", "The employer ATS returned a job-specific application form.",
                                  listing=listing, application_status="open", application_source=source_url)
            company = _object(row.get("company")).get("name") if board.provider == "smartrecruiters" else row.get("company_name")
            return result("verified_open", "The provider returned the expected posting through its public publishing interface.",
                          listing=listing, employer_label=_text(company, 255) or None, reopen=reopen,
                          destination_issue=bool(row.get("applyUrl")) and listing.apply_url is None)
        except (SourceError, httpx.HTTPError, ValueError, RecursionError) as error:
            if application_only and isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 410:
                return result("unavailable", "The exact employer ATS posting was explicitly removed.",
                              application_status="closed", application_source=source_url)
            messages = {
                "timeout": "The source check timed out or reached its retrieval window.",
                "rate_limited": "The source is rate limited.",
                "response_limit": "The source response exceeded the validation limit.",
                "invalid_response": "The source response could not be validated.",
            }
            return result("uncertain", messages.get(_error_code(error), "The source did not confirm publication or closure."))


def _greenhouse_application_fields(questions: object) -> bool:
    if not isinstance(questions, list):
        return False
    names = {field.get("name") for question in questions if isinstance(question, dict)
             for fields in [question.get("fields")] if isinstance(fields, list)
             for field in fields if isinstance(field, dict) and isinstance(field.get("name"), str)}
    return "email" in names and bool(names & {"first_name", "last_name", "resume", "resume_text"})
