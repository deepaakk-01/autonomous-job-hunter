"""Bounded search through the configured public job data providers."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from ipaddress import ip_address
from itertools import zip_longest
import json
import re
from threading import Lock
from time import monotonic
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from app.integrations.job_boards import (
    Listing, SourceError, SourceReport, _cooldown, _description, _error_code, _object, _plain_html, _text, _timestamp,
)
from app.integrations.indexed_job_evidence import enrich_indexed, experience_lines
from app.integrations.job_verification import discovered_ats_posting
from app.integrations.workday_verification import workday_posting
from app.services.hunt_query_builder import search_label

JSEARCH = "jsearch:global:search"
INDEED = "indeed:global:search"
TAVILY = "tavily:global:search"
REMOTE_OK = "remoteok:global:remote"
SEARCH_PROVIDERS = (JSEARCH, INDEED, TAVILY)
READ_SECONDS = {JSEARCH: 45, INDEED: 30}
_CAP = 2_000_000
_TRACKING = frozenset({"ref", "source", "gclid", "fbclid", "trk", "trackingid", "gh_src"})
_JOB_PATH = re.compile(r"/(?:jobs?|careers?|vacanc(?:y|ies)|positions?|job-listings?|viewjob|recruitment)(?:[-/]|$)", re.I)
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}", re.I)
# Domain filters use the search provider's public index, never a direct portal crawl.
INDEXED_PORTALS = ("wellfound.com", "naukri.com", "foundit.in", "internshala.com", "cutshort.io",
                   "instahyre.com", "glassdoor.com", "linkedin.com", "indeed.com")
EMPLOYER_ATS_DOMAINS = (
    "job-boards.greenhouse.io", "boards.greenhouse.io", "job-boards.eu.greenhouse.io", "boards.eu.greenhouse.io",
    "jobs.lever.co", "jobs.eu.lever.co", "jobs.ashbyhq.com", "jobs.smartrecruiters.com", "myworkdayjobs.com",
)
_COOLDOWNS: dict[str, float] = {}
_SUBSCRIPTION_RECHECK: dict[str, float] = {}
_COOLDOWN_LOCK = Lock()


class ProviderCoolingDown(SourceError):
    pass


def public_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 1500 or re.search(r"[\x00-\x20\x7f\\<>\"']", value):
        return ""
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if (parts.scheme != "https" or parts.username is not None or parts.password is not None
                or parts.port not in {None, 443} or not _HOST.fullmatch(host)
                or host.endswith((".localhost", ".internal", ".local", ".test", ".example", ".invalid", ".onion"))
                or re.search(r"%(?:00|0a|0d|5c)", value, re.I)):
            return ""
        try:
            ip_address(host)
        except ValueError:
            return value
    except ValueError:
        pass
    return ""


def _indeed_job_key(parts) -> str | None:
    try:
        allowed = (parts.scheme in {"http", "https"}
                   and re.fullmatch(r"(?:[a-z]{2}\.|www\.)?indeed\.com", parts.hostname or "", re.I)
                   and parts.username is None and parts.password is None and parts.port in {None, 80, 443})
    except ValueError:
        return None
    if not allowed:
        return None
    path = parts.path.rstrip("/")
    if match := re.fullmatch(r"/job/[a-zA-Z0-9_-]+-([0-9a-fA-F]{16})", path):
        return match[1].lower()
    if path in {"/viewjob", "/rc/clk"}:
        keys = {value.lower() for name, value in parse_qsl(parts.query, keep_blank_values=True) if name == "jk"}
        if len(keys) == 1 and re.fullmatch(r"[0-9a-f]{16}", identifier := next(iter(keys))):
            return identifier
    return None


def canonical_url(url: str) -> str:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").casefold().removeprefix("www.")
    path = parsed.path.rstrip("/") or "/"
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
             if not k.casefold().startswith("utm_") and k.casefold() not in _TRACKING]
    if host == "linkedin.com" and (match := re.search(r"/jobs/view/(?:[^/]*-)?(\d+)$", path)):
        path, query = f"/jobs/view/{match[1]}", []
    if identifier := _indeed_job_key(parsed):
        host, path, query = "indeed.com", "/viewjob", [("jk", identifier)]
        parsed = parsed._replace(fragment="")
    return urlunsplit(("https", host, path, urlencode(sorted(query)), parsed.fragment))


@dataclass(frozen=True)
class SearchTask:
    provider: str
    track: Literal["local", "remote"]
    role: str
    place: str
    country: str
    site: str = ""
    cursor: str = ""
    window: Literal["today", "3days", "week", "month"] = "week"
    intent: Literal["", "employer_careers", "employer_ats"] = ""

    @property
    def key(self) -> str:
        identity = (self.provider, self.track, self.role.casefold(), self.place.casefold(),
                    self.country, self.site, self.cursor, self.window)
        return sha256(json.dumps(identity + ((self.intent,) if self.intent else ())).encode()).hexdigest()

    @property
    def query(self) -> str:
        if not search_label(self.role) or (self.place and not search_label(self.place.replace(",", " "))):
            raise ValueError("invalid_search_terms")
        purpose = ("careers hiring in" if self.intent == "employer_careers" else "careers jobs in") if self.intent else (
            "remote jobs" if self.track == "remote" else "jobs in")
        return " ".join(filter(None, (self.role, purpose, self.place, f"site:{self.site}" if self.site else "")))


@dataclass
class SearchBatch:
    report: SourceReport
    listings: list[Listing]
    task: SearchTask | None = None
    cursor: str = ""
    credits: int | None = None
    diagnostic: dict | None = None


def _salary(row: dict) -> str | None:
    if isinstance(row.get("job_salary_string"), str):
        return _text(row["job_salary_string"], 100) or None
    if isinstance(row.get("job_salary"), str):
        return _text(row["job_salary"], 100) or None
    values = [str(value) for key in ("job_min_salary", "job_max_salary")
              if type(value := row.get(key)) in {int, float} and 0 < value < float("inf")]
    period = _text(row.get("job_salary_period"), 30)
    return " ".join(filter(None, (" – ".join(values), period))) if values else None


def _publish_time(row: dict, field: str) -> datetime | None:
    if parsed := _timestamp(row.get(f"{field}_datetime_utc")):
        return parsed
    stamp = row.get(f"{field}_timestamp")
    if type(stamp) in {int, float}:
        try:
            return datetime.fromtimestamp(stamp, UTC)
        except (ValueError, OSError, OverflowError):
            pass
    return None


def _application_url(value: object) -> str:
    url = public_url(value)
    if not url and isinstance(value, str) and len(value) <= 1500:
        # The Indeed data provider can return HTTP job permalinks. Recover the
        # documented HTTPS listing URL only for its exact public job key.
        try:
            if not re.search(r"[\x00-\x20\x7f\\<>\"']", value):
                parts = urlsplit(value)
                if identifier := _indeed_job_key(parts):
                    url = public_url(f"https://{parts.hostname}/viewjob?jk={identifier}")
        except ValueError:
            pass
    if not url:
        return ""
    parts = urlsplit(url)
    terminal = parts.path.rstrip("/").rsplit("/", 1)[-1].casefold()
    if terminal in {"", "jobs", "job", "search", "careers", "vacancies", "openings", "positions"}:
        identifiers = {"jk", "job", "jobid", "job_id", "gh_jid", "requisitionid", "postingid"}
        if not any(key.casefold() in identifiers and item for key, item in parse_qsl(parts.query)):
            return ""
    return url


def jsearch_listing(row: dict, task: SearchTask, now: datetime, *, reject=None) -> Listing | None:
    candidates = [item for item in (row.get("apply_options") or [])[:16] if isinstance(item, dict)] if isinstance(
        row.get("apply_options") or [], list) else []
    apply = _application_url(row.get("job_apply_link"))
    direct = next((url for item in candidates if item.get("is_direct") is True
                   and (url := _application_url(item.get("apply_link")))), "")
    original = direct or apply or next((url for item in candidates if (url := _application_url(item.get("apply_link")))), "")
    title, employer = _text(row.get("job_title"), 255), _text(row.get("employer_name"), 255)
    if not (original and title):
        if reject:
            reject("Missing occupation title" if not title else "Missing supported individual listing URL")
        return None
    location = _text(row.get("job_location"), 200) or ", ".join(filter(None, (
        _text(row.get("job_city"), 80), _text(row.get("job_state"), 80), _text(row.get("job_country"), 40),
    )))
    mode = "remote" if row.get("job_is_remote") is True else None
    requirements = _object(row.get("job_highlights")).get("Qualifications")
    evidence = tuple(_text(x, 240) for x in requirements[:8] if isinstance(x, str)) if isinstance(requirements, list) else ()
    identifier = _text(row.get("job_id"), 1500) or canonical_url(original)
    return enrich_indexed(Listing(
        source_key=JSEARCH, external_job_id=sha256(identifier.encode()).hexdigest(), company_name=employer,
        job_title=title, description=_plain_html(row.get("job_description") or row.get("job_description_html")),
        location_text=location or None,
        source_work_mode=mode, source_employment_type=_text(row.get("job_employment_type"), 60) or None,
        source_url=original, apply_url=direct or apply or original, publisher=_text(row.get("job_publisher"), 100) or None,
        alternate_apply_urls=tuple(dict.fromkeys(url for url in (
            apply, *(_application_url(item.get("apply_link")) for item in candidates)
        ) if url and url != original)),
        posted_at=_publish_time(row, "job_posted_at"), retrieved_at=now, salary=_salary(row),
        experience_requirements=evidence, discovery_only=True, search_track=task.track,
    ), now, keep_unavailable=True)


def indeed_listing(row: dict, task: SearchTask, now: datetime, *, reject=None) -> Listing | None:
    job = jsearch_listing(row, task, now)
    if job is None and re.fullmatch(r"[0-9a-fA-F]{16}", str(row.get("job_uid") or "")):
        # This is a public listing identity, not confirmation of an active
        # application destination.
        fallback = f"https://www.indeed.com/viewjob?jk={row['job_uid'].lower()}"
        job = jsearch_listing({**row, "job_apply_link": fallback}, task, now)
        if job is not None:
            job = job.model_copy(update={"apply_url": None})
    if job is None or not (identifier := _text(row.get("job_id"), 255) or _text(row.get("job_uid"), 100)):
        if reject:
            if not _text(row.get("job_title"), 255):
                reject("Missing occupation title")
            elif job is None:
                reject("Missing supported individual listing URL")
            else:
                reject("Missing Indeed posting identity")
        return None
    description = job.description or _plain_html(row.get("job_description_html"))
    levels = row.get("job_indeed_experience_levels")
    employment = row.get("job_employment_types")
    return job.model_copy(update={
        "source_key": INDEED, "external_job_id": identifier,
        "publisher": job.publisher or "Indeed",
        "description": description,
        "posted_at": _publish_time(row, "job_published_at") or job.posted_at,
        "source_expired": row.get("job_indeed_expired") is True,
        "source_work_mode": "hybrid" if row.get("job_indeed_is_hybrid") is True else job.source_work_mode,
        "source_employment_type": job.source_employment_type or (
            _text(employment[0], 60) if isinstance(employment, list) and employment else None),
        "source_seniority": tuple(_text(value, 80) for value in levels[:4] if isinstance(value, str))
        if isinstance(levels, list) else (),
        "experience_requirements": tuple(dict.fromkeys((*experience_lines(description), *job.experience_requirements)))[:8],
    })


def tavily_listing(row: dict, task: SearchTask, now: datetime, *, reject=None) -> Listing | None:
    url = public_url(row.get("url"))
    title = _text(row.get("title"), 255)
    if not url or not title:
        if reject:
            reject("Missing occupation title" if not title else "Missing safe listing URL")
        return None
    parsed = urlsplit(url)
    if task.track == "local" and task.site in INDEXED_PORTALS:
        host = parsed.hostname or ""
        if host != task.site and not host.endswith("." + task.site):
            if reject:
                reject("Result is outside the requested portal")
            return None
    terminal = parsed.path.rstrip("/").rsplit("/", 1)[-1].lower()
    job = Listing(source_key=TAVILY, external_job_id=sha256(canonical_url(url).encode()).hexdigest(),
                  company_name="", job_title=title, description=_description(row.get("content")),
                  source_url=url, retrieved_at=now, publisher=parsed.hostname,
                  discovery_only=True, search_track=task.track)
    workday = task.track == "local" and workday_posting(job)
    exact_ats = workday or discovered_ats_posting(job)
    if task.intent == "employer_ats" and (not exact_ats or (not workday and parsed.hostname not in EMPLOYER_ATS_DOMAINS)):
        if reject:
            reject("Not a supported employer vacancy URL")
        return None
    if not exact_ats and (
        not _JOB_PATH.search(parsed.path) or terminal in {"jobs", "job", "careers", "openings", "search", "positions"}
        or re.search(r"^\d[\d,]*\s.+\bjobs?\b|\b(?:jobs in|jobs near|job search|latest jobs|\d+ jobs)\b", title, re.I)
    ):
        if reject:
            reject("General or non-job-specific search result")
        return None
    result = enrich_indexed(job, now, keep_unavailable=True)
    if result is None and workday and task.intent == "employer_ats":
        return job
    if result is None and reject:
        reject("Search excerpt lacks vacancy evidence")
    return result


def remoteok_listing(row: dict, now: datetime) -> Listing | None:
    url = public_url(row.get("url"))
    if not url or (urlsplit(url).hostname or "").removeprefix("www.") != "remoteok.com":
        return None
    if not urlsplit(url).path.startswith("/remote-jobs/"):
        return None
    title, company = _text(row.get("position"), 255), _text(row.get("company"), 255)
    identifier = str(row.get("id", ""))
    if not title or not company or not identifier.isdigit():
        return None
    return Listing(source_key=REMOTE_OK, external_job_id=identifier, job_title=title, company_name=company,
                   description=_plain_html(row.get("description")), publisher="Remote OK",
                   location_text=_text(row.get("location"), 200) or None, source_work_mode="remote", salary=_salary({
                       "job_min_salary": row.get("salary_min"), "job_max_salary": row.get("salary_max"),
                   }), source_url=url, apply_url=url, posted_at=_timestamp(row.get("date")), retrieved_at=now,
                   discovery_only=True, search_track="remote")


class SearchProviders:
    def __init__(self, client: httpx.Client, *, deadline: float, jsearch_key: str = "", indeed_key: str = "",
                 tavily_key: str = ""):
        self.client, self.deadline = client, deadline
        self.keys = {JSEARCH: jsearch_key, INDEED: indeed_key, TAVILY: tavily_key}

    def _json(self, method: str, url: str, *, provider: str, diagnostic: dict | None = None, **kwargs):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise ProviderCoolingDown("run_limit")
        host = urlsplit(url).hostname
        with _COOLDOWN_LOCK:
            if _SUBSCRIPTION_RECHECK.get(provider, 0) > monotonic():
                raise ProviderCoolingDown("subscription_inactive")
            if _COOLDOWNS.get(provider, 0) > monotonic():
                raise ProviderCoolingDown("rate_limited")
        read_timeout = min(READ_SECONDS.get(provider, 6), remaining)
        if diagnostic is not None:
            diagnostic.update(read_timeout_seconds=round(read_timeout, 2), connect_timeout_seconds=round(min(3, remaining), 2))
        with self.client.stream(method, url, follow_redirects=False,
                                timeout=httpx.Timeout(read_timeout, connect=min(3, remaining)), **kwargs) as response:
            if diagnostic is not None:
                diagnostic["http_status"] = response.status_code
            if response.status_code == 403 and host == "api.openwebninja.com":
                with _COOLDOWN_LOCK:
                    _SUBSCRIPTION_RECHECK[provider] = monotonic() + 900
                raise SourceError("subscription_inactive")
            if response.status_code in {401, 403}:
                raise SourceError("credentials_rejected")
            if response.status_code in {402, 432, 433}:
                raise SourceError("quota_exhausted")
            if response.status_code == 429:
                with _COOLDOWN_LOCK:
                    _COOLDOWNS[provider] = monotonic() + _cooldown(response.headers.get("Retry-After"))
                raise SourceError("rate_limited")
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes(chunk_size=16_384):
                if monotonic() >= self.deadline:
                    raise SourceError("run_limit")
                data.extend(chunk)
                if len(data) > _CAP:
                    raise SourceError("response_limit")
            return json.loads(data)

    def execute(self, task: SearchTask) -> SearchBatch:
        started = monotonic()
        diagnostic = {"track": task.track, "country": task.country.lower(), "location": task.place,
                      "date_window": task.window, "remote_only": task.track == "remote",
                      "continuation": bool(task.cursor), "http_status": None}
        # Saved request diagnostics contain short occupation/location parameters and never a cursor, key or response body.
        def finish(result):
            report = result.report
            outcome = ("not_dispatched" if not report.attempted else
                       "partial" if report.retrieved and (report.error or report.truncated or report.malformed) else
                       "failed" if report.error or (report.raw_postings and not report.retrieved) else
                       "successful" if report.retrieved else "empty")
            result.diagnostic = {**diagnostic, "duration_ms": round((monotonic()-started) * 1000),
                                 "attempted": result.report.attempted, "error": result.report.error, "outcome": outcome,
                                 "raw_records": result.report.raw_postings, "invalid": result.report.malformed,
                                 "normalized": result.report.retrieved, "next_page": bool(result.cursor)}
            return result

        provider = task.provider
        if provider not in self.keys or not self.keys[provider]:
            return finish(self._batch(provider, [], 0, task=task, error="source_unavailable", attempted=False))
        try:
            query = task.query
            diagnostic["query"] = task.role if provider == INDEED else query
            if provider == JSEARCH:
                params = {"query": query, "num_pages": "1", "date_posted": task.window}
                if task.country:
                    params["country"] = task.country.lower()
                if task.track == "remote":
                    params["work_from_home"] = "true"
                if task.cursor:
                    params["cursor"] = task.cursor
                response = self._json("GET", "https://api.openwebninja.com/jsearch/search-v2",
                                      provider=provider, diagnostic=diagnostic, params=params, headers={"x-api-key": self.keys[provider]})
                data = _object(_object(response).get("data"))
                rows, cursor = data.get("jobs"), _text(data.get("cursor"), 2000)
                normalize, credits = jsearch_listing, None
            elif provider == INDEED:
                page = int(task.cursor) if task.cursor else 1
                if not 1 <= page <= 50:
                    raise ValueError("invalid_indeed_page")
                diagnostic["page"] = page
                params = {"query": task.role, "page": page, "num_pages": 1, "date_posted": task.window}
                if task.country:
                    params["country"] = task.country.lower()
                if task.place and task.place != "worldwide":
                    params["location"] = task.place
                if task.track == "remote":
                    params["work_from_home"] = "true"
                response = _object(self._json("GET", "https://api.openwebninja.com/realtime-indeed-data/search",
                    provider=provider, diagnostic=diagnostic, params=params, headers={"x-api-key": self.keys[provider]}))
                rows = response.get("data")
                cursor = str(page + 1) if isinstance(rows, list) and rows and page < 50 else ""
                normalize, credits = indeed_listing, None
            else:
                portal = task.site if task.track == "local" and task.site in INDEXED_PORTALS else ""
                if portal:
                    diagnostic["portal_domain"] = portal
                domains = [portal] if portal else (
                    list(EMPLOYER_ATS_DOMAINS) if task.track == "local" and task.intent == "employer_ats" else [])
                if task.intent:
                    diagnostic["search_intent"] = task.intent
                response = _object(self._json("POST", "https://api.tavily.com/search",
                    provider=provider, diagnostic=diagnostic,
                    headers={"Authorization": "Bearer " + self.keys[provider]}, json={
                        "query": query, "search_depth": "basic", "max_results": 7, "auto_parameters": False,
                        "time_range": {"today": "day", "3days": "week"}.get(task.window, task.window),
                        "include_answer": False, "include_raw_content": False, "include_usage": True,
                        **({"include_domains": domains} if domains else {}),
                    }))
                rows, cursor = response.get("results"), ""
                usage = _object(response.get("usage")).get("credits")
                normalize, credits = tavily_listing, usage if type(usage) is int and usage >= 0 else None
            if not isinstance(rows, list):
                raise SourceError("invalid_response")
            now = datetime.now(UTC)
            rejections = {}

            def rejected(reason):
                rejections[reason] = rejections.get(reason, 0) + 1

            listings = [job for row in rows[:20] if (job := normalize(_object(row), task, now, reject=rejected))]
            diagnostic["normalization_rejections"] = rejections
            return finish(self._batch(provider, listings, len(rows), task=task, cursor=cursor,
                                      credits=credits, limited=max(0, len(rows) - 20)))
        except (SourceError, httpx.HTTPError, ValueError, RecursionError) as error:
            code = _error_code(error)
            if isinstance(error, httpx.TimeoutException):
                diagnostic["timeout_phase"] = type(error).__name__
                if monotonic() >= self.deadline:
                    code = "run_limit"
            return finish(self._batch(provider, [], 0, task=task, error=code,
                                      attempted=not isinstance(error, ProviderCoolingDown)))

    def remote_ok(self) -> SearchBatch:
        started = monotonic()
        diagnostic = {"track": "remote", "remote_only": True, "date_window": "feed order", "http_status": None}
        try:
            rows = self._json("GET", "https://remoteok.com/api", provider=REMOTE_OK, diagnostic=diagnostic)
            if not isinstance(rows, list):
                raise SourceError("invalid_response")
            rows = [row for row in rows if isinstance(row, dict) and "id" in row]
            now = datetime.now(UTC)
            listings = [job for row in rows[:150] if (job := remoteok_listing(row, now))]
            batch = self._batch(REMOTE_OK, listings, len(rows), limited=max(0, len(rows) - 150))
        except (SourceError, httpx.HTTPError, ValueError, RecursionError) as error:
            batch = self._batch(REMOTE_OK, [], 0, error=_error_code(error), attempted=not isinstance(error, ProviderCoolingDown))
        batch.diagnostic = {**diagnostic, "duration_ms": round((monotonic()-started)*1000),
                            "raw_records": batch.report.raw_postings, "normalized": batch.report.retrieved,
                            "error": batch.report.error, "attempted": batch.report.attempted}
        return batch

    @staticmethod
    def _batch(provider, listings, raw, *, task=None, cursor="", credits=None, error=None, attempted=True, limited=0):
        labels = {JSEARCH: "JSearch", INDEED: "Indeed", TAVILY: "Tavily", REMOTE_OK: "Remote OK"}
        report = SourceReport(source_key=provider, company_name=labels.get(provider, provider),
                              retrieved=len(listings), malformed=max(0, raw - len(listings) - limited),
                              raw_postings=raw, truncated=bool(limited), records_limited=limited, error=error,
                              attempted=attempted)
        return SearchBatch(report, listings, task, cursor, credits)

    def search(self, tasks: list[SearchTask], *, remote: bool, admitted: Callable[[], bool]) -> list[SearchBatch]:
        def run(provider, group):
            batches = []
            for task in group:
                if not admitted():
                    break
                batch = self.execute(task)
                batches.append(batch)
                if not batch.report.attempted or batch.report.error in {
                    "credentials_rejected", "subscription_inactive", "quota_exhausted", "rate_limited", "timeout", "run_limit",
                }:
                    break
            return batches

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = []
            for provider, tracks in ((JSEARCH, ("local", "remote")), (INDEED, ("remote", "local")),
                                     (TAVILY, ("remote", "local"))):
                groups = [[task for task in tasks if task.provider == provider and task.track == track] for track in tracks]
                if provider in {JSEARCH, INDEED}:
                    futures.extend(pool.submit(run, provider, group) for group in groups if group)
                    continue
                ordered = [task for pair in zip_longest(*groups) for task in pair if task is not None]
                futures.append(pool.submit(run, provider, ordered))
            remote_feed = pool.submit(self.remote_ok) if remote else None
            result = [item for future in futures for item in future.result()]
            return result + ([remote_feed.result()] if remote_feed else [])
