"""Bounded reads from reviewed careers origins and the public Himalayas API."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import re
from threading import Lock
from time import monotonic
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from lxml import etree, html

from app.integrations.job_boards import Listing, PublicBoards, SourceError, SourceReport, _cooldown, _description, _error_code, _object, _plain_html, _text
from app.integrations.job_verification import SourceCheck
from app.integrations.indexed_job_evidence import vacancy_expiry, vacancy_publication
from app.services.hunt_eligibility import locality_matches, metro_matches
from app.services.hunt_search_plan import SearchQuery

REMOTE = "himalayas:global:remote"
_REMOTE_PATH = re.compile(r"/companies/[a-z0-9][a-z0-9-]{0,100}/jobs/[a-z0-9][a-z0-9-]{0,180}")
_CAREER_PATH = re.compile(r"/careers/?(?:[a-z0-9][a-z0-9-]{0,100}/?)?")
_FRAGMENT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,100}")
_UA = "AutonomousJobHunter"
_DIRECTORY_DETAIL = re.compile(r"/career/[a-z0-9][a-z0-9-]{0,100}/?")
_CITY_LABEL = re.compile(r"[^\W\d_][\w .'-]{0,70}\Z")
_MAX_PAGE = 1_200_000
_cache_lock = Lock()
_remote_cache: dict[tuple[tuple[str, str], ...], tuple[float, dict]] = {}
_career_cooldown: dict[str, float] = {}


@dataclass(frozen=True)
class CareerSite:
    host: str
    name: str
    root: str
    location: str
    structured: bool = True
    directory: bool = False

    @property
    def key(self) -> str:
        return f"career:global:{self.host}"


CAREER_SITES = (
    CareerSite("kpitexperts.com", "KP ITexperts", "/careers/", "Mohali, India", False),
    CareerSite("rayonweb.com", "RayonWeb Solutions", "/careers", "Mohali, India"),
    CareerSite("livingai.in", "LivingAI Solutions", "/careers/", "Bengaluru, India"),
    CareerSite("www.iapfsai.com", "IAPFSAI Technologies", "/careers", "Bengaluru, India"),
    CareerSite("suryahospitals.com", "Surya Hospitals", "/careers", "India", directory=True),
)


def pinned_url(value: object, host: str, path_pattern: re.Pattern, *, fragment: bool = False,
               query: bool = False) -> str | None:
    if not isinstance(value, str) or len(value) > 520 or any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value:
        return None
    try:
        url = urlsplit(value)
        if (url.scheme != "https" or url.netloc not in {host, "www." + host}
                or not path_pattern.fullmatch(url.path) or (url.query and not query)
                or (url.fragment and (not fragment or not _FRAGMENT.fullmatch(url.fragment)))):
            return None
        return url._replace(netloc=host).geturl()
    except ValueError:
        return None


def public_identity(url: str) -> str:
    return sha256(url.encode()).hexdigest()


def source_name(key: str) -> str | None:
    if key == REMOTE:
        return "Himalayas"
    return next((site.name for site in CAREER_SITES if site.key == key), None)


def _date(value: object, *, end: bool = False) -> datetime | None:
    try:
        if type(value) is int:
            return datetime.fromtimestamp(value, UTC)
        if isinstance(value, str):
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed + timedelta(days=1) if end and len(value) == 10 else parsed
    except (ValueError, OSError, OverflowError):
        pass
    return None


def _remote_listing(row: dict, now: datetime, *, keep_expired: bool = False) -> Listing | None:
    guid = pinned_url(row.get("guid"), "himalayas.app", _REMOTE_PATH)
    apply = pinned_url(row.get("applicationLink"), "himalayas.app", _REMOTE_PATH, query=True)
    title, employer = _text(row.get("title"), 255), _text(row.get("companyName"), 255)
    description = _plain_html(row.get("description"))
    restrictions, zones = row.get("locationRestrictions"), row.get("timezoneRestrictions")
    expiry = _date(row.get("expiryDate"), end=True)
    if (not guid or not apply or urlsplit(guid).path != urlsplit(apply).path or not title or not employer
            or not expiry or (expiry <= now and not keep_expired) or not description or not isinstance(restrictions, list)
            or any(not isinstance(place, str) or not place.strip() for place in restrictions)
            or not isinstance(zones, list) or len(zones) > 50
            or any(type(zone) not in {int, float} or not -12 <= zone <= 14 for zone in zones)):
        return None
    # The public API defines [] as worldwide. Time-zone restrictions are separate
    # and remain an explicit condition requiring confirmation.
    loc = "Remote within " + ", ".join(restrictions[:30]) if restrictions else "Worldwide remote"
    return Listing(source_key=REMOTE, external_job_id=public_identity(guid), job_title=title, company_name=employer,
                   description=description, location_text=loc, source_work_mode="remote",
                   source_employment_type=_text(row.get("employmentType"), 100) or None,
                   source_seniority=tuple(value for value in row.get("seniority") or [] if isinstance(value, str))[:4],
                   source_timezones=tuple(zones),
                   source_updated_at=_date(row.get("pubDate")), expires_at=expiry, source_url=guid,
                   apply_url=row["applicationLink"], retrieved_at=now)


def himalayas_posting_url(url: str) -> str | None:
    return pinned_url(url, "himalayas.app", _REMOTE_PATH)


def _directory_url(site: CareerSite, value: str) -> str | None:
    url = pinned_url(value, site.host, _DIRECTORY_DETAIL, query=True)
    if not url:
        return None
    address = urlsplit(url)
    query = parse_qsl(address.query, keep_blank_values=True)
    if len(query) != 1 or query[0][0] != "location" or not _CITY_LABEL.fullmatch(query[0][1]):
        return None
    return address._replace(query=urlencode(query)).geturl()


def _directory_rows(site: CareerSite, document) -> dict[str, tuple[str, str, str]]:
    rows = {}
    conflicts = set()
    for row in document.xpath('//div[contains(concat(" ", normalize-space(@class), " "), " openings-box ")]')[:120]:
        if row.xpath("ancestor-or-self::*[@hidden or @aria-hidden='true']"):
            continue
        names = []
        for cls in ("job-title", "job-details", "job-type"):
            nodes = row.xpath('.//div[contains(concat(" ",normalize-space(@class)," "), $cls)]', cls=f" {cls} ")
            names.append(_text(nodes[0].text_content(), 100) if len(nodes) == 1 else "")
        title, city, employment = names
        if not title or not city:
            continue
        for anchor in row.xpath(".//a[@href]"):
            if "apply" not in anchor.text_content().casefold():
                continue
            url = _directory_url(site, urljoin(f"https://{site.host}{site.root}", anchor.get("href")))
            if not url or dict(parse_qsl(urlsplit(url).query))["location"].casefold() != city.casefold():
                continue
            entry = (title, city, employment)
            if url in rows and rows[url] != entry:
                conflicts.add(url)
            rows[url] = entry
    return {url: data for url, data in rows.items() if url not in conflicts}


def _directory_listing(site: CareerSite, url: str, entry: tuple[str, str, str], document, now: datetime) -> Listing | None:
    title, city, employment = entry
    headings = [" ".join(h.split()) for h in document.xpath("//h1/text()") if h.strip()]
    if headings != [title] or _directory_url(site, url) != url:
        return None
    sections = document.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," job-openings-left ")]')
    if len(sections) != 1 or len(description := _source_document_body(sections[0])) < 90:
        return None
    apply = f"https://{site.host}/careerpost"
    open_form = False
    for form in document.xpath("//form[@action=$action and translate(@method,'POST','post')='post']", action=apply):
        if form.xpath("ancestor-or-self::*[@hidden or @aria-hidden='true']"):
            continue
        title_bound = form.xpath(".//input[@type='hidden' and @name='job_title']/@value")
        city_bound = form.xpath(".//input[@type='hidden' and @name='city']/@value")
        if title_bound != [title] or city_bound != [city]:
            continue
        if (form.xpath(".//input[@type='email' and not(@disabled)]")
                and form.xpath(".//input[@type='file' and not(@disabled)]")
                and form.xpath(".//button[@type='submit' and not(@disabled)]")):
            open_form = True
            break
    return Listing(source_key=site.key, external_job_id=public_identity(url), company_name=site.name,
                   job_title=title, description=description, location_text=f"{city}, {site.location}",
                   source_work_mode="on-site", source_employment_type=employment or None,
                   source_url=url, apply_url=url if open_form else None,
                   posted_at=vacancy_publication(description), expires_at=vacancy_expiry(description),
                   source_current_openings=open_form, retrieved_at=now)


def reviewed_career_posting(listing: Listing) -> tuple[CareerSite, str] | None:
    matches = set()
    for candidate in (listing.source_url, *listing.alternate_apply_urls):
        for site in CAREER_SITES:
            if url := (_directory_url(site, candidate) if site.directory
                       else pinned_url(candidate, site.host, _CAREER_PATH, fragment=True)):
                parts = urlsplit(url)
                if parts.fragment or parts.path.rstrip("/") != site.root.rstrip("/"):
                    matches.add((site, url))
    return next(iter(matches)) if len(matches) == 1 else None


def _structured_rows(document):
    def visit(value, depth):
        if depth > 6:
            return
        if isinstance(value, list):
            for item in value[:80]:
                yield from visit(item, depth + 1)
        elif isinstance(value, dict):
            kinds = value.get("@type", [])
            if kinds == "JobPosting" or isinstance(kinds, list) and "JobPosting" in kinds:
                yield value
            elif "@graph" in value:
                yield from visit(value["@graph"], depth + 1)
    for script in document.xpath('//script[@type="application/ld+json"]/text()')[:12]:
        try:
            yield from visit(json.loads(script), 0)
        except (ValueError, RecursionError):
            continue


def _source_document_body(node) -> str:
    for form in node.xpath(".//form"):
        form.drop_tree()
    return _plain_html(html.tostring(node, encoding="unicode"))


def _career_listing(site: CareerSite, current: str, document, row: dict, now: datetime) -> Listing | None:
    declared = row.get("url") or row.get("@id") or current
    url = pinned_url(declared, site.host, _CAREER_PATH, fragment=True)
    title = _text(row.get("title"), 255)
    # Require an on-page anchor or the exact detail path to corroborate identity.
    if not isinstance(declared, str) or not url or not title or urlsplit(url).path != urlsplit(current).path:
        return None
    fragment = urlsplit(url).fragment
    if fragment:
        nodes = document.xpath('//*[@id=$id]', id=fragment)
        if len(nodes) != 1:
            return None
        body = _source_document_body(nodes[0])
    else:
        if urlsplit(current).path == site.root:
            return None
        main = document.xpath("//main")
        body = _source_document_body(main[0]) if main else ""
    description = _description(_plain_html(row.get("description")) + "\n" + body)
    expiry = _date(row.get("validThrough"), end=True) or vacancy_expiry(description)
    if len(description) < 90:
        return None
    raw = row.get("jobLocation")
    places = []
    for place in (raw if isinstance(raw, list) else [raw])[:8]:
        address = _object(_object(place).get("address"))
        country = _text(address.get("addressCountry"), 70)
        city = _text(address.get("addressLocality"), 100)
        country = "India" if country == "IN" else country
        if city or country:
            places.append(", ".join(filter(None, (city, country))))
    # Location headlines are employer evidence, not the office location from
    # configuration. Use only the site's explicit published location lines.
    if not places:
        place = next((line for line in body.splitlines()
                      if len(line) < 75 and locality_matches(site.location.split(",")[0], line)), "")
        if place:
            places.append(place)
    mode = "remote" if row.get("jobLocationType") == "TELECOMMUTE" else None
    if not fragment and pinned_url(current, site.host, _CAREER_PATH) is None:
        return None
    return Listing(source_key=site.key, external_job_id=public_identity(url), job_title=title,
                   company_name=site.name, description=description, location_text=" / ".join(places) or None,
                   source_work_mode=mode, source_employment_type=_text(row.get("employmentType"), 100) or None,
                   posted_at=_date(row.get("datePosted")) or vacancy_publication(description),
                   expires_at=expiry, source_url=url, apply_url=url, retrieved_at=now)


def _kpit(site: CareerSite, current: str, document, now: datetime) -> list[Listing]:
    results = []
    for article in document.xpath('//article[contains(concat(" ",normalize-space(@class)," ")," job ")]')[:35]:
        title = _text(" ".join(article.xpath(".//h3/text()")), 255)
        body = _source_document_body(article)
        expiry = vacancy_expiry(body)
        if not title or len(body) < 100:
            continue
        location = _text(article.get("data-loc"), 100)
        mode = ("on-site" if "onsite" in location.casefold() else
                "hybrid" if "hybrid" in location.casefold() else "remote" if "remote" in location.casefold() else None)
        # The employer publishes cards on one page without job-specific hrefs.
        # A real browser text fragment identifies the exact card without
        # claiming the employer supplies a separate posting URL.
        url = f"{current}#:~:text={quote(title, safe='')}"
        results.append(Listing(source_key=site.key, external_job_id=public_identity(url), job_title=title,
                               company_name=site.name, description=body, location_text=location or None,
                               source_work_mode=mode, source_employment_type="internship" if "intern" in title.casefold() else None,
                               source_url=url, apply_url=current, posted_at=vacancy_publication(body[:800]),
                               expires_at=expiry, retrieved_at=now))
    return results


class HuntSources:
    def __init__(self, client: httpx.Client, *, deadline: float):
        self.client = client
        self.deadline = deadline
        self.public = PublicBoards(client, deadline=deadline)
        self._pages: dict[str, bytes] = {}
        self._robots: dict[str, RobotFileParser] = {}
        self.remote_requests: list[dict] = []

    def _body(self, host: str, path: str, *, refresh: bool = False) -> bytes:
        url = f"https://{host}{path}"
        if url in self._pages and not refresh:
            return self._pages[url]
        if monotonic() >= self.deadline:
            raise SourceError("timeout")
        with _cache_lock:
            if _career_cooldown.get(host, 0) > monotonic():
                raise SourceError("rate_limited")
        with self.client.stream("GET", url, headers={"User-Agent": _UA, "Accept-Encoding": "identity"}) as response:
            if response.status_code == 429:
                with _cache_lock:
                    _career_cooldown[host] = monotonic() + _cooldown(response.headers.get("Retry-After"))
                raise SourceError("rate_limited")
            response.raise_for_status()
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise SourceError("invalid_response")
            data = bytearray()
            for chunk in response.iter_bytes(chunk_size=16_384):
                if monotonic() >= self.deadline:
                    raise SourceError("timeout")
                data.extend(chunk)
                if len(data) > _MAX_PAGE:
                    raise SourceError("response_limit")
        self._pages[url] = bytes(data)
        return self._pages[url]

    def _career_document(self, site: CareerSite, path: str, *, refresh: bool = False):
        if not (_CAREER_PATH.fullmatch(path) or
                (site.directory and _directory_url(site, f"https://{site.host}{path}"))):
            raise SourceError("invalid_response")
        if site.host not in self._robots:
            rules = self._body(site.host, "/robots.txt").decode("utf-8", errors="replace").splitlines()
            robot = RobotFileParser()
            robot.parse(rules)
            self._robots[site.host] = robot
        if not self._robots[site.host].can_fetch(_UA, f"https://{site.host}{path}"):
            raise SourceError("source_unavailable")
        return html.fromstring(self._body(site.host, path, refresh=refresh))

    def _career_page(self, site: CareerSite, path: str, *, refresh: bool = False):
        document = self._career_document(site, path, refresh=refresh)
        current = f"https://{site.host}{path}"
        now = datetime.now(UTC)
        if not site.structured:
            return document, _kpit(site, current, document, now)
        return document, [result for row in _structured_rows(document)
                          if (result := _career_listing(site, current, document, row, now))]

    def search(self, queries: tuple[SearchQuery, ...], title_matches) -> list[tuple[SourceReport, list[Listing]]]:
        reports = []
        local = [query for query in queries if not query.remote]
        for site in CAREER_SITES:
            if not any((locality_matches(query.country, site.location) if site.directory else
                        metro_matches(query.location.split(",")[0], site.location) if query.location
                        else locality_matches(query.country, site.location)) for query in local):
                continue
            listings, error = [], None
            raw = 0
            try:
                if site.directory:
                    document = self._career_document(site, site.root)
                    rows = _directory_rows(site, document)
                    for url, entry in [item for item in rows.items() if title_matches(item[1][0]) and any(
                        not query.location or metro_matches(query.location.split(",")[0], item[1][1])
                        for query in local
                    )][:5]:
                        raw += 1
                        target = urlsplit(url)
                        detail = self._career_document(site, target.path + "?" + target.query)
                        if posting := _directory_listing(site, url, entry, detail, datetime.now(UTC)):
                            listings.append(posting)
                else:
                    document, listings = self._career_page(site, site.root)
                    raw += len(listings)
                if not site.directory and site.structured and not listings:
                    anchors = document.xpath('//main//a[@href]/@href') or document.xpath('//a[@href]/@href')
                    paths = dict.fromkeys(urlsplit(url).path for href in anchors[:240]
                        if (url := pinned_url(urljoin(f"https://{site.host}{site.root}", href), site.host, _CAREER_PATH))
                        and urlsplit(url).path.rstrip("/") != site.root.rstrip("/"))
                    ordered = sorted(paths, key=lambda path: not title_matches(path.rsplit("/", 1)[-1].replace("-", " ")))
                    for path in ordered[:5]:
                        _, rows = self._career_page(site, path)
                        raw += len(rows)
                        listings.extend(rows)
            except (SourceError, httpx.HTTPError, ValueError, RecursionError, etree.LxmlError) as exc:
                error = _error_code(exc)
            reports.append((SourceReport(source_key=site.key, company_name=site.name, retrieved=len(listings),
                                         raw_postings=raw, malformed=0, truncated=False, error=error), listings))
        remote_queries = [query for query in queries if query.remote][:6]
        if remote_queries:
            rows, raw, dropped, error = [], 0, 0, None
            for query in remote_queries:
                params = {"q": query.keywords, "ai_training": "hide", "sort": "recent"}
                if query.country:
                    params["country"] = query.country
                else:
                    params["worldwide"] = "true"
                if query.employment:
                    params["employment_type"] = {
                        "full-time": "Full Time", "part-time": "Part Time", "internship": "Intern", "contract": "Contractor",
                    }[query.employment]
                began = monotonic()
                detail = {"provider": REMOTE, "track": "remote", "query": query.keywords, "location": query.country,
                          "date_window": "recent sort", "remote_only": True, "http_status": None,
                          "raw_records": 0, "normalized": 0, "error": None, "attempted": False}
                try:
                    key = tuple(sorted(params.items()))
                    with _cache_lock:
                        cached = _remote_cache.get(key)
                    if cached and monotonic() - cached[0] < 300:
                        result = cached[1]
                        detail["cache_hit"] = True
                    else:
                        result = _object(self.public._page("himalayas.app", "/jobs/api/search", params,
                            self.deadline, _MAX_PAGE, lambda: detail.update(attempted=True),
                            status_callback=lambda status: detail.update(http_status=status)))
                        with _cache_lock:
                            if len(_remote_cache) >= 96:
                                _remote_cache.pop(next(iter(_remote_cache)))
                            _remote_cache[key] = (monotonic(), result)
                    jobs = result.get("jobs")
                    if not isinstance(jobs, list):
                        raise SourceError("invalid_response")
                    now = datetime.now(UTC)
                    raw += len(jobs)
                    detail["raw_records"] = len(jobs)
                    for item in jobs[:20]:
                        if listing := _remote_listing(_object(item), now, keep_expired=True):
                            rows.append(listing)
                            detail["normalized"] += 1
                        else:
                            dropped += 1
                except (SourceError, httpx.HTTPError, ValueError, RecursionError) as exc:
                    error = _error_code(exc)
                    detail["error"] = error
                    if error in {"timeout", "rate_limited"}:
                        break
                finally:
                    self.remote_requests.append({**detail, "duration_ms": round((monotonic()-began)*1000)})
            reports.append((SourceReport(source_key=REMOTE, company_name="Himalayas", retrieved=len(rows),
                                         raw_postings=raw, malformed=dropped, truncated=False, error=error), rows))
        return reports

    def application_page(self, listing: Listing):
        """Return the already retrieved vacancy section from a reviewed employer."""
        site = next((site for site in CAREER_SITES if site.key == listing.source_key), None)
        if not site or site.directory:
            return None
        address = urlsplit(listing.source_url)
        body = self._pages.get(f"https://{site.host}{address.path}")
        if body is None:
            return None
        page = html.fromstring(body)
        if not site.structured:
            nodes = [node for node in page.xpath("//article[.//h3]") if
                     _text(" ".join(node.xpath(".//h3/text()")), 255) == listing.job_title]
        elif address.fragment:
            nodes = page.xpath("//*[@id=$target]", target=address.fragment)
        else:
            nodes = page.xpath("//main")
        return (nodes[0], site.host) if len(nodes) == 1 else None

    def verify(self, listing: Listing, *, application_only: bool = False) -> SourceCheck:
        def result(availability, evidence, **kwargs):
            return SourceCheck(availability=availability, evidence=evidence, checked_at=datetime.now(UTC), **kwargs)

        try:
            if listing.source_key == REMOTE:
                url = himalayas_posting_url(listing.source_url)
                if not url or public_identity(url) != listing.external_job_id:
                    return result("uncertain", "The remote listing identity is invalid.", identity_issue=True)
                data = self.public._page("himalayas.app", "/jobs/api" + urlsplit(url).path, {},
                                         self.deadline, _MAX_PAGE, lambda: None)
                current = _remote_listing(_object(_object(data).get("job")), datetime.now(UTC), keep_expired=application_only)
            else:
                site = next((site for site in CAREER_SITES if site.key == listing.source_key), None)
                if not site or public_identity(listing.source_url) != listing.external_job_id:
                    return result("uncertain", "The employer listing identity is invalid.", identity_issue=True)
                if site.directory:
                    url = _directory_url(site, listing.source_url)
                    if url != listing.source_url:
                        return result("uncertain", "The employer listing identity is invalid.", identity_issue=True)
                    directory = self._career_document(site, site.root, refresh=True)
                    entry = _directory_rows(site, directory).get(url)
                    if entry is None:
                        return result("uncertain", "The opening was not listed in the current employer directory.")
                    target = urlsplit(url)
                    detail = self._career_document(site, target.path + "?" + target.query, refresh=True)
                    current = _directory_listing(site, url, entry, detail, datetime.now(UTC))
                    if application_only and current and current.source_current_openings:
                        expiry = current.expires_at
                        if expiry and expiry <= datetime.now(UTC):
                            return result("unavailable", "The deadline on the employer’s opening has passed.",
                                          application_status="expired", application_source=url)
                        return result("verified_open", "The official current openings list links to this vacancy and its matching application form.",
                                      listing=current, application_status="open", application_source=url)
                else:
                    path = urlsplit(listing.source_url).path
                    _, postings = self._career_page(site, path, refresh=True)
                    current = next((job for job in postings if job.external_job_id == listing.external_job_id), None)
            if current and current.source_url == listing.source_url and current.external_job_id == listing.external_job_id:
                if application_only and listing.source_key == REMOTE:
                    if current.expires_at <= datetime.now(UTC):
                        return result("unavailable", "The remote platform reports that the vacancy deadline passed.",
                                      application_status="expired", application_source=url)
                    return result("verified_open", "Himalayas confirms this vacancy is open through its job-status API.",
                                  listing=current, application_status="open", application_source=url)
                return result("verified_open", "The source currently publishes this exact posting.", listing=current)
        except httpx.HTTPStatusError as exc:
            if application_only and exc.response.status_code == 410:
                return result("unavailable", "The source explicitly removed this exact posting.",
                              application_status="closed", application_source=listing.source_url)
            if exc.response.status_code in {404, 410}:
                return result("unavailable", "The posting is no longer available at its source.")
        except (SourceError, httpx.HTTPError, ValueError, RecursionError, etree.LxmlError):
            pass
        return result("uncertain", "The source did not confirm the current posting.")
