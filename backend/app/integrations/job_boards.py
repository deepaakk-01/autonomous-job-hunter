"""Read-only public job board adapters. Board IDs are controlled by the server."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html import unescape
import json
import re
from threading import Lock
from time import monotonic, sleep
from typing import Literal, Protocol
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
from lxml import etree, html
from pydantic import BaseModel


@dataclass(frozen=True)
class Board:
    provider: Literal["greenhouse", "lever", "ashby", "smartrecruiters"]
    site: str
    company: str
    region: Literal["global", "eu"] = "global"
    detail_host: str | None = None
    detail_prefix: str = "/detail/"
    response_bytes: int = 8_000_000
    detail_query_id: bool = False
    india_advertised: bool = False

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.region}:{self.site.lower()}"


BOARDS = (
    Board("greenhouse", "datadog", "Datadog", detail_host="careers.datadoghq.com"),
    Board("lever", "applydigital", "Apply Digital"),
    Board("greenhouse", "figma", "Figma"),
    Board("greenhouse", "cloudflare", "Cloudflare", response_bytes=16_000_000),
    Board("greenhouse", "coinbase", "Coinbase", detail_host="www.coinbase.com", detail_prefix="/careers/positions/"),
    Board("greenhouse", "anthropic", "Anthropic", response_bytes=16_000_000),
    Board("greenhouse", "scaleai", "Scale AI"),
    Board("greenhouse", "gitlab", "GitLab"),
    Board("greenhouse", "canonical", "Canonical"),
    Board("greenhouse", "coursera", "Coursera"),
    Board("greenhouse", "discord", "Discord"),
    Board("greenhouse", "purestorage", "Pure Storage"),
    Board("greenhouse", "sofi", "SoFi", detail_host="sofi.com", detail_prefix="/careers/job/"),
    Board("lever", "palantir", "Palantir"),
    Board("greenhouse", "duolingo", "Duolingo", detail_host="careers.duolingo.com", detail_prefix="/jobs/", india_advertised=True),
    Board("greenhouse", "roblox", "Roblox", detail_host="careers.roblox.com", detail_prefix="/jobs/", india_advertised=True),
    Board("greenhouse", "mongodb", "MongoDB", detail_host="www.mongodb.com", detail_prefix="/careers/job/",
          detail_query_id=True, india_advertised=True, response_bytes=16_000_000),
    Board("greenhouse", "airbnb", "Airbnb", detail_host="careers.airbnb.com", detail_prefix="/positions/", india_advertised=True),
    Board("greenhouse", "dropbox", "Dropbox", detail_host="jobs.dropbox.com", detail_prefix="/listing/"),
    Board("greenhouse", "elastic", "Elastic", detail_host="jobs.elastic.co", detail_prefix="/jobs",
          detail_query_id=True, india_advertised=True, response_bytes=16_000_000),
    Board("greenhouse", "okta", "Okta", detail_host="www.okta.com", detail_prefix="/company/careers/opportunity/",
          india_advertised=True, response_bytes=16_000_000),
    Board("greenhouse", "affirm", "Affirm"),
    Board("greenhouse", "brex", "Brex", detail_host="www.brex.com", detail_prefix="/careers/"),
    Board("greenhouse", "chime", "Chime"),
    Board("greenhouse", "asana", "Asana", detail_host="www.asana.com", detail_prefix="/jobs/apply/"),
    Board("greenhouse", "lucidsoftware", "Lucid Software"),
    Board("greenhouse", "slice", "Slice", detail_host="slice.careers", detail_prefix="/careers-listing", detail_query_id=True),
    Board("lever", "spotify", "Spotify"),
    Board("ashby", "notion", "Notion", india_advertised=True),
    Board("ashby", "ramp", "Ramp"),
    Board("ashby", "Perplexity", "Perplexity"),
    Board("ashby", "cohere", "Cohere"),
    Board("ashby", "zapier", "Zapier", india_advertised=True),
    Board("ashby", "ElevenLabs", "ElevenLabs", india_advertised=True),
    Board("ashby", "lovable", "Lovable"),
    Board("ashby", "render", "Render"),
    Board("ashby", "replit", "Replit"),
    Board("smartrecruiters", "BoschGroup", "Bosch Group", india_advertised=True),
    Board("smartrecruiters", "Experian", "Experian", india_advertised=True),
    Board("smartrecruiters", "NielsenIQ", "NielsenIQ", india_advertised=True),
    Board("smartrecruiters", "SIXT", "SIXT"),
    Board("smartrecruiters", "Accor", "Accor"),
    Board("smartrecruiters", "WesternDigital", "Western Digital"),
    Board("smartrecruiters", "AveryDennison", "Avery Dennison"),
    Board("smartrecruiters", "SGS", "SGS"),
    Board("smartrecruiters", "Eurofins", "Eurofins"),
    Board("smartrecruiters", "Coface", "Coface"),
    Board("smartrecruiters", "Acumatica", "Acumatica"),
)

PAGE_SIZE = 100
MAX_PAGES = 3
MAX_RECORDS = 700
SMART_PAGE_SIZE = 50
SMART_DETAIL_LIMIT = 6
DESCRIPTION_LIMIT = 16_000
DESCRIPTION_LIMIT_MARKER = "[Posting text omitted by retrieval limit]"
_lock = Lock()
_retry_after: dict[str, float] = {}
_next_request: dict[str, float] = {}


class Listing(BaseModel):
    source_key: str
    external_job_id: str
    company_name: str
    job_title: str
    description: str
    location_text: str | None = None
    source_work_mode: str | None = None
    source_employment_type: str | None = None
    posted_at: datetime | None = None
    publication_source: str | None = None
    source_updated_at: datetime | None = None
    source_current_openings: bool = False
    source_url: str
    apply_url: str | None = None
    alternate_apply_urls: tuple[str, ...] = ()
    retrieved_at: datetime
    source_seniority: tuple[str, ...] = ()
    expires_at: datetime | None = None
    source_expired: bool = False
    source_closed: bool = False
    source_timezones: tuple[float, ...] = ()
    publisher: str | None = None
    salary: str | None = None
    experience_requirements: tuple[str, ...] = ()
    discovery_only: bool = False
    search_track: Literal["local", "remote"] | None = None


class SourceReport(BaseModel):
    source_key: str
    company_name: str
    retrieved: int
    malformed: int
    truncated: bool
    raw_postings: int = 0
    records_limited: int = 0
    unlisted: int = 0
    attempted: bool = True
    error: Literal["timeout", "rate_limited", "source_unavailable", "invalid_response", "response_limit", "run_limit",
                   "credentials_rejected", "quota_exhausted", "subscription_inactive"] | None = None


class JobConnector(Protocol):
    def retrieve(self, board: Board) -> tuple[SourceReport, list[Listing]]: ...


class SourceError(Exception):
    def __init__(self, code: str):
        self.code = code


def _text(value: object, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _description(value: object, *, incomplete: bool = False) -> str:
    if not isinstance(value, str):
        return ""
    sections = []
    length = 0
    for line in value.splitlines():
        line = " ".join(line.split())
        if not line:
            continue
        length += len(line) + 1
        if length > DESCRIPTION_LIMIT - len(DESCRIPTION_LIMIT_MARKER):
            incomplete = True
            break
        sections.append(line)
    if incomplete:
        sections.append(DESCRIPTION_LIMIT_MARKER)
    return "\n".join(sections)


def _repair_job_text(value: str) -> str:
    if not any(mark in value for mark in ("Ã", "Â", "â€", "ðŸ")):
        return value
    words = re.split(r"(\s+)", value)
    for i, word in enumerate(words):
        if any(mark in word for mark in ("Ã", "Â", "â€", "ðŸ")):
            try:
                words[i] = word.encode("cp1252").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
    return "".join(words)


def _plain_html(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    snippet = value[:80_000]
    # Remote OK supplies HTML or entity-encoded HTML. Let the parser decode text entities once.
    if not re.search(r"<[a-zA-Z][^<>]*>", snippet) and re.search(r"&lt;/?[a-zA-Z][^&]*&gt;", snippet):
        snippet = unescape(snippet)
    root = html.fragment_fromstring(snippet, create_parent="div")
    for element in root.xpath(".//script | .//style | .//template | .//noscript | .//iframe | .//object"):
        element.drop_tree()
    segments = []
    blocks = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}
    for event, element in etree.iterwalk(root, events=("start", "end")):
        if element.tag in blocks:
            segments.append("\n")
        if event == "start" and element.text and isinstance(element.tag, str):
            segments.append(element.text)
        if event == "end" and element.tail:
            segments.append(element.tail)
    return _description(_repair_job_text("".join(segments)), incomplete=len(value) > 80_000)


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value)
        return date if date.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def uuid_posting_id(value: object) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", value):
        return None
    try:
        return str(UUID(value))
    except ValueError:
        return None


def smart_posting_id(value: object) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value) else None


def _listing_url(value: object, board: Board, external_id: str, *, apply: bool = False) -> str | None:
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if url.scheme != "https":
        return None
    if board.provider == "lever":
        host = "jobs.eu.lever.co" if board.region == "eu" else "jobs.lever.co"
        path = f"/{board.site}/{external_id}" + ("/apply" if apply else "")
        valid = url.netloc.lower() == host and url.path.rstrip("/") == path
    elif board.provider == "ashby":
        parts = url.path.rstrip("/").split("/")[1:]
        valid = (url.netloc.lower() == "jobs.ashbyhq.com" and len(parts) == (3 if apply else 2)
                 and parts[0].lower() == board.site.lower() and uuid_posting_id(parts[1]) == external_id
                 and (not apply or parts[2] == "application"))
    elif board.provider == "smartrecruiters":
        parts = url.path.rstrip("/").split("/")[1:]
        valid = (url.netloc.lower() in {"jobs.smartrecruiters.com", "www.smartrecruiters.com"} and len(parts) == 2
                 and parts[0].lower() == board.site.lower()
                 and (parts[1] == external_id or parts[1].startswith(external_id + "-")))
    elif apply:
        return None
    else:
        valid = url.netloc.lower() in {
            "boards.greenhouse.io", "job-boards.greenhouse.io",
            "boards.eu.greenhouse.io", "job-boards.eu.greenhouse.io",
        } and url.path.rstrip("/") == f"/{board.site}/jobs/{external_id}"
        if board.detail_host and url.netloc.lower() == board.detail_host:
            if board.detail_query_id:
                ids = parse_qs(url.query).get("gh_jid", [])
                valid = url.path.rstrip("/") == board.detail_prefix.rstrip("/") and set(ids) == {external_id}
            else:
                valid = url.path.rstrip("/") == f"{board.detail_prefix}{external_id}"
    return value if valid else None


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _ashby_id(board: Board, row: dict) -> str | None:
    url = row.get("jobUrl")
    if not isinstance(url, str):
        return None
    try:
        external_id = uuid_posting_id(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    except ValueError:
        return None
    if not external_id or not _listing_url(url, board, external_id):
        return None
    if "id" in row and uuid_posting_id(row["id"]) != external_id:
        return None
    return external_id


def _smart_public(row: dict) -> bool:
    visibility = row.get("visibility")
    return row.get("active") is not False and (
        visibility is None or isinstance(visibility, str) and visibility.casefold() == "public"
    )


def normalize(board: Board, row: object, retrieved_at: datetime) -> Listing | None:
    if not isinstance(row, dict):
        return None
    raw_id = row.get("id")
    if board.provider == "greenhouse":
        if type(raw_id) is not int or not 0 < raw_id < 10**20 or row.get("internal_job_id") is None:
            return None
        external_id = str(raw_id)
        title = _text(row.get("title"), 255)
        location = row.get("location")
        location = location.get("name") if isinstance(location, dict) else None
        description = _plain_html(row.get("content"))
        url = _listing_url(row.get("absolute_url"), board, external_id)
        extra = {"posted_at": _timestamp(row.get("first_published")),
                 "source_updated_at": _timestamp(row.get("updated_at"))}
    elif board.provider == "lever":
        external_id = uuid_posting_id(raw_id)
        if external_id is None:
            return None
        title = _text(row.get("text"), 255)
        categories = row.get("categories")
        categories = categories if isinstance(categories, dict) else {}
        location = categories.get("location")
        parts = [_description(row.get("descriptionPlain")) or _plain_html(row.get("description"))]
        sections = row.get("lists")
        if isinstance(sections, list):
            for section in sections[:20]:
                if isinstance(section, dict):
                    parts.extend((_text(section.get("text"), 200), _plain_html(section.get("content"))))
        parts.append(_description(row.get("additionalPlain")) or _plain_html(row.get("additional")))
        description = _description("\n".join(parts))
        url = _listing_url(row.get("hostedUrl"), board, external_id)
        extra = {
            "apply_url": _listing_url(row.get("applyUrl"), board, external_id, apply=True),
            "source_work_mode": _text(row.get("workplaceType"), 80) or None,
            "source_employment_type": _text(categories.get("commitment"), 120) or None,
        }
    elif board.provider == "ashby":
        external_id = _ashby_id(board, row)
        if external_id is None or row.get("isListed") is not True:
            return None
        title = _text(row.get("title"), 255)
        locations = [_text(row.get("location"), 200)]
        secondary = row.get("secondaryLocations")
        if isinstance(secondary, list):
            locations += [_text(_object(item).get("location"), 200) for item in secondary[:16]]
        location = "; ".join(dict.fromkeys(filter(None, locations)))
        description = _description(row.get("descriptionPlain")) or _plain_html(row.get("descriptionHtml"))
        url = _listing_url(row.get("jobUrl"), board, external_id)
        extra = {
            "apply_url": _listing_url(row.get("applyUrl"), board, external_id, apply=True),
            "source_work_mode": _text(row.get("workplaceType"), 80) or None,
            "source_employment_type": _text(row.get("employmentType"), 120) or None,
            "posted_at": _timestamp(row.get("publishedAt")),
        }
    else:
        external_id = smart_posting_id(raw_id)
        publisher = _text(_object(row.get("company")).get("identifier"), 80)
        if external_id is None or publisher.lower() != board.site.lower() or not _smart_public(row):
            return None
        title = _text(row.get("name"), 255)
        place = _object(row.get("location"))
        location = _text(place.get("fullLocation"), 500) or ", ".join(
            filter(None, (_text(place.get(field), 120) for field in ("city", "region", "country")))
        )
        sections = _object(_object(row.get("jobAd")).get("sections"))
        parts = [_plain_html(_object(sections.get("jobDescription")).get("text"))]
        for section, default_title in (("qualifications", "Qualifications"), ("additionalInformation", "Additional information")):
            block = _object(sections.get(section))
            content = _plain_html(block.get("text"))
            if content:
                title_text = _text(block.get("title"), 100).rstrip(": ") or default_title
                parts.append(f"{title_text}:\n{content}")
        description = _description("\n".join(parts))
        url = _listing_url(row.get("postingUrl"), board, external_id)
        extra = {
            "apply_url": _listing_url(row.get("applyUrl"), board, external_id, apply=True),
            "source_work_mode": "Hybrid" if place.get("hybrid") is True else "Remote" if place.get("remote") is True else None,
            "source_employment_type": _text(_object(row.get("typeOfEmployment")).get("label"), 120) or None,
            "posted_at": _timestamp(row.get("releasedDate")),
        }
    if not all((title, url, description)) or description == DESCRIPTION_LIMIT_MARKER:
        return None
    return Listing(
        source_key=board.key, external_job_id=external_id, company_name=board.company,
        job_title=title, description=description, location_text=_text(location, 500) or None,
        source_url=url, retrieved_at=retrieved_at, **extra,
    )


def _cooldown(value: str | None) -> float:
    if value is not None:
        try:
            if value.isascii() and value.isdigit():
                return float(value)
            return max(0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    return 60


class PublicBoards:
    def __init__(self, client: httpx.Client, *, deadline: float = float("inf"),
                 prioritizes_title: Callable[[str], bool] | None = None):
        self.client = client
        self.deadline = deadline
        self.prioritizes_title = prioritizes_title

    def for_titles(self, prioritizes_title: Callable[[str], bool]) -> "PublicBoards":
        return PublicBoards(self.client, deadline=self.deadline, prioritizes_title=prioritizes_title)

    def _page(self, host: str, path: str, params: dict, deadline: float, max_bytes: int,
              mark_attempt: Callable[[], None], *, status_callback: Callable[[int], None] | None = None) -> object:
        if monotonic() >= deadline:
            raise SourceError("timeout")
        with _lock:
            now = monotonic()
            if _retry_after.get(host, 0) > now:
                raise SourceError("rate_limited")
            slot = now
            if host == "api.smartrecruiters.com":
                slot = max(now, _next_request.get(host, 0))
                if slot >= deadline:
                    raise SourceError("timeout")
                _next_request[host] = slot + 0.15
        if slot > now:
            sleep(slot - now)
            with _lock:
                if _retry_after.get(host, 0) > monotonic():
                    raise SourceError("rate_limited")
        if monotonic() >= deadline:
            raise SourceError("timeout")
        mark_attempt()
        with self.client.stream(
            "GET", f"https://{host}{path}", params=params,
            headers={"Accept": "application/json", "Accept-Encoding": "identity"},
        ) as response:
            if status_callback:
                status_callback(response.status_code)
            if response.status_code == 429:
                with _lock:
                    _retry_after[host] = max(
                        _retry_after.get(host, 0), monotonic() + _cooldown(response.headers.get("Retry-After")),
                    )
                raise SourceError("rate_limited")
            response.raise_for_status()
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise SourceError("invalid_response")
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=16_384):
                if monotonic() >= deadline:
                    raise SourceError("timeout")
                if len(body) + len(chunk) > max_bytes:
                    raise SourceError("response_limit")
                body.extend(chunk)
        return json.loads(body)

    def _smart(self, board: Board, deadline: float, mark_attempt: Callable[[], None]) -> tuple[SourceReport, list[Listing]]:
        host = "api.smartrecruiters.com"
        path = f"/v1/companies/{board.site}/postings"
        titles: dict[str, str] = {}
        items: list[Listing] = []
        raw = malformed = limited = unlisted = 0
        error = None
        truncated = False
        for page in range(MAX_PAGES):
            try:
                offset = page * SMART_PAGE_SIZE
                data = _object(self._page(host, path, {"offset": offset, "limit": SMART_PAGE_SIZE},
                                          deadline, board.response_bytes, mark_attempt))
                rows, total = data.get("content"), data.get("totalFound")
                if not isinstance(rows, list) or type(total) is not int or total < 0:
                    raise SourceError("invalid_response")
                raw += len(rows)
                limited += max(0, len(rows) - SMART_PAGE_SIZE)
                for item in rows[:SMART_PAGE_SIZE]:
                    item = _object(item)
                    posting_id = smart_posting_id(item.get("id"))
                    title = _text(item.get("name"), 255)
                    company = _text(_object(item.get("company")).get("identifier"), 80)
                    if not posting_id or not title or company.lower() != board.site.lower():
                        malformed += 1
                    elif not _smart_public(item):
                        unlisted += 1
                    elif posting_id in titles:
                        limited += 1
                    else:
                        titles[posting_id] = title
                truncated = len(rows) > SMART_PAGE_SIZE or total > offset + len(rows)
                if not truncated or not rows:
                    break
            except (SourceError, httpx.HTTPError, ValueError, RecursionError) as exc:
                error = _error_code(exc)
                break
        # A small exploration allowance keeps description-only matches possible.
        priority, other = [], []
        for posting_id, title in titles.items():
            group = priority if self.prioritizes_title and self.prioritizes_title(title) else other
            group.append(posting_id)
        selected = (priority[:SMART_DETAIL_LIMIT - bool(other)] + other + priority)[:SMART_DETAIL_LIMIT]
        limited += len(titles) - len(selected)
        for index, posting_id in enumerate(selected):
            try:
                row = _object(self._page(host, f"{path}/{posting_id}", {}, deadline, board.response_bytes, mark_attempt))
                if row.get("id") != posting_id:
                    malformed += 1
                elif not _smart_public(row):
                    unlisted += 1
                else:
                    item = normalize(board, row, datetime.now(UTC))
                    if item is None:
                        malformed += 1
                    else:
                        items.append(item)
            except (SourceError, httpx.HTTPError, ValueError, RecursionError) as exc:
                error = _error_code(exc)
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
                    # The listing disappeared after the collection request.
                    limited += 1
                    continue
                limited += len(selected) - index
                break
        if not items and malformed and error is None and not limited:
            error = "invalid_response"
        return SourceReport(
            source_key=board.key, company_name=board.company, retrieved=len(items), malformed=malformed,
            truncated=truncated or bool(limited), raw_postings=raw, records_limited=limited,
            unlisted=unlisted, error=error,
        ), items

    def retrieve(self, board: Board) -> tuple[SourceReport, list[Listing]]:
        items: list[Listing] = []
        malformed, raw, limited, truncated, error = 0, 0, 0, False, None
        unlisted = 0
        attempted = False

        def mark_attempt():
            nonlocal attempted
            attempted = True

        try:
            if monotonic() >= self.deadline:
                raise SourceError("run_limit")
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", board.site):
                raise SourceError("invalid_response")
            deadline = min(monotonic() + 12, self.deadline)
            if board.provider == "smartrecruiters":
                report, items = self._smart(board, deadline, mark_attempt)
                return report.model_copy(update={"attempted": attempted}), items
            greenhouse = board.provider == "greenhouse"
            ashby = board.provider == "ashby"
            if greenhouse:
                host, path = "boards-api.greenhouse.io", f"/v1/boards/{board.site}/jobs"
            elif ashby:
                host, path = "api.ashbyhq.com", f"/posting-api/job-board/{board.site}"
            else:
                host = "api.eu.lever.co" if board.region == "eu" else "api.lever.co"
                path = f"/v0/postings/{board.site}"
            for page in range(1 if greenhouse or ashby else MAX_PAGES):
                params = {"content": "true"} if greenhouse else {} if ashby else {
                    "mode": "json", "skip": page * PAGE_SIZE, "limit": PAGE_SIZE,
                }
                data = self._page(host, path, params, deadline, board.response_bytes, mark_attempt)
                rows = _object(data).get("jobs") if greenhouse or ashby else data
                if not isinstance(rows, list):
                    raise SourceError("invalid_response")
                limit = MAX_RECORDS if greenhouse or ashby else PAGE_SIZE
                raw += len(rows)
                limited += max(0, len(rows) - limit)
                seen_at = datetime.now(UTC)
                for row in rows[:limit]:
                    if ashby and _object(row).get("isListed") is False:
                        unlisted += 1
                        continue
                    item = normalize(board, row, seen_at)
                    if item is None:
                        malformed += 1
                    else:
                        items.append(item)
                truncated = len(rows) > limit
                if greenhouse or ashby or len(rows) < PAGE_SIZE or truncated:
                    break
            else:
                truncated = True
        except SourceError as exc:
            error = exc.code
        except httpx.TimeoutException:
            error = "timeout"
        except httpx.HTTPError:
            error = "source_unavailable"
        except (ValueError, RecursionError):
            error = "invalid_response"
        if malformed and not items and error is None:
            error = "invalid_response"
        return SourceReport(source_key=board.key, company_name=board.company, retrieved=len(items),
                            malformed=malformed, truncated=truncated, raw_postings=raw,
                            records_limited=limited, unlisted=unlisted, attempted=attempted, error=error), items


def _error_code(error: Exception) -> str:
    if isinstance(error, SourceError):
        return error.code
    if isinstance(error, httpx.TimeoutException):
        return "timeout"
    if isinstance(error, httpx.HTTPError):
        return "source_unavailable"
    return "invalid_response"
