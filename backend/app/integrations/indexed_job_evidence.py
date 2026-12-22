"""Extract bounded facts from indexed vacancy text without fetching arbitrary URLs."""

from datetime import UTC, datetime, timedelta
from itertools import pairwise
import re
from urllib.parse import urlsplit

from app.integrations.job_boards import Listing
from app.integrations.job_verification import discovered_ats_posting
from app.services.hunt_eligibility import normalize_place

_RELATED = re.compile(r"(?im)^\s*(?:#{1,6}\s*)?(?:similar jobs|related jobs|recommended jobs|other open positions|frequently asked questions)\b")
_CLOSED = re.compile(
    r"\b(?:position closed|(?:this |the )?(?:job|position|vacancy|posting|listing) (?:is |has been )?(?:closed|expired|filled)"
    r"|(?:no longer|not currently) accepting applications|applications (?:are |have )?closed"
    r"|(?:job|position|vacancy|posting) (?:is )?no longer available|no [^\n.!?]{0,85}openings\s*(?:are\s*)?posted"
    r"|there are currently no (?:openings|vacancies|open positions))\b", re.I
)
_BODY_SIGNAL = re.compile(
    r"\b(?:job description|key responsibilities|qualifications|requirements|role overview|seniority level|"
    r"employment type|apply for|we are (?:hiring|seeking|looking)|what you(?:'ll| will) do|"
    r"you (?:will|must|have)|(?:\d|\bone\b|\btwo\b)\s*(?:[+–—-]\s*\d*\s*)?years?\b)", re.I
)
_DATE = r"\d{4}-\d{2}-\d{2}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}"
_DEADLINE = re.compile(r"\b(?:apply by|last date to apply|application deadline|(?:posting|job) expires)(?:\s+on)?\s*[:–-]?\s*(" + _DATE + ")", re.I)
_POSTED = re.compile(r"\b(?:date posted|posted(?: on)?|published(?: on)?)\s*[:–-]?\s*(" + _DATE + r")\b", re.I)
_PUBLISHER = re.compile(r"\s*[|\u00b7–-]\s*(?:LinkedIn|Foundit|Shine\.com|Remotive|Glassdoor|Indeed|BeBee)\s*$", re.I)
_TITLE_PATTERNS = (
    r"(?P<employer>.+?) hiring (?P<title>.+?) in (?P<location>[^|\n]+)$",
    r"(?P<title>.+?) Job in (?P<employer>.+?) at (?P<location>[^|\n]+)$",
    r"(?P<title>.+?)(?: with \d+\s*[-–]\s*\d+\s+Years? of Experience)? at (?P<employer>.+?) in (?P<location>[^|\n]+)$",
    r"(?P<title>.+?) at (?P<employer>[^|\n]+)$",
    r"(?P<title>.+?) @\s*(?P<employer>[^|\n]+)$",
    r"(?P<title>.+?)\s+-\s+(?P<employer>[^()|\n]+?)\s+\((?P<location>[^()]+)\)$",
)
_EXPERIENCE = re.compile(r"(?<!\d)(\d{1,2})\s*(?:[-–—�]\s*(\d{1,2})|\+)?\s*(?:years?|yrs\.?)\b", re.I)
_REQUIREMENT = re.compile(r"\b(?:experience|professional|industry|backend|development|worked|minimum|required)\b", re.I)
_REQUISITION = re.compile(r"\b(?:requisition|req\.?)\s*(?:id\s*)?[:#]?\s*([a-z]{0,4}-?\d{3,})\b", re.I)


def primary_text(value: str) -> str:
    return _RELATED.split(value, maxsplit=1)[0].strip()


def vacancy_expiry(description: str) -> datetime | None:
    parsed = _listing_date(_DEADLINE, description)
    return parsed + timedelta(days=1) if parsed else None


def vacancy_publication(description: str) -> datetime | None:
    return _listing_date(_POSTED, description)


def _listing_date(pattern: re.Pattern, description: str) -> datetime | None:
    if match := pattern.search(primary_text(description)):
        date = match[1].replace(",", "")
        for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
            try:
                return datetime.strptime(date, fmt).replace(tzinfo=UTC)
            except ValueError:
                continue
    return None


def closed_listing(title: str, description: str, now: datetime) -> bool:
    body = primary_text(description)
    expiry = vacancy_expiry(body)
    return bool(_CLOSED.search(f"{title}\n{body}") or expiry and expiry <= now)


def experience_lines(description: str) -> tuple[str, ...]:
    lines = []
    for part in re.split(r"\n+|(?<=[.!?])\s+", primary_text(description)):
        if _EXPERIENCE.search(part) and _REQUIREMENT.search(part):
            lines.append(part.strip(" -*#")[:240])
    return tuple(dict.fromkeys(lines))[:8]


def experience_minimum(description: str, advertised: tuple[str, ...] = ()) -> int | None:
    for line in (*experience_lines(description), *advertised):
        if re.search(r"\b(?:preferred|desirable|a plus|equivalent|project experience (?:accepted|counts))\b", line, re.I):
            continue
        if match := _EXPERIENCE.search(line):
            number = int(match[1])
            if number <= 20:
                return number
    return None


def _indexed_fields(title: str, body: str) -> dict:
    unbranded = _PUBLISHER.sub("", title).removeprefix("[Hiring] ").strip()
    fields = {}
    for pattern in _TITLE_PATTERNS:
        if match := re.fullmatch(pattern, unbranded, re.I):
            fields = match.groupdict()
            break
    heading = re.match(r"^\s*#\s+([^#\n]{3,120})", body)
    if heading and not re.search(r"\b(?:jobs|openings|careers)\b", heading[1], re.I):
        primary_title = heading[1].strip().removeprefix("[Hiring] ")
        fields["title"] = primary_title if not fields.get("employer") else re.sub(
            rf"\s+(?:@|at\s+)\s*{re.escape(fields['employer'])}\s*$", "", primary_title, flags=re.I
        )
    elif not fields.get("title"):
        fields["title"] = unbranded
    if apply := re.search(r"(?im)^Apply for .{3,110}? at (.{2,90}?) in (.{2,140}?)(?:\.\s|\.$|\n|$)", body):
        fields["employer"], fields["location"] = apply[1], apply[2]
    if location := re.search(
        r"(?im)^(?:[-*]\s*)?(?:(?:#*\s*)?(?:job location|location|work location):\s*([^\n]{2,100})"
        r"|((?:all india|worldwide|anywhere in (?:the world|india)|remote (?:within|in) [^\n]{2,80}))\s*$)", body
    ):
        fields["location"] = location[1] or location[2]
    elif re.search(r"\b(?:location:\s*worldwide|remote location worldwide)\b", body, re.I):
        fields["location"] = "Worldwide"
    return {key: value.strip(" .") for key, value in fields.items() if value and len(value) <= 150}


def enrich_indexed(job: Listing, now: datetime, *, keep_unavailable: bool = False) -> Listing | None:
    closed = closed_listing(job.job_title, job.description, now)
    if not keep_unavailable and (closed or job.source_closed or job.source_expired):
        return None
    if not job.discovery_only or not job.source_key.startswith(("tavily:", "jsearch:", "indeed:")):
        return job
    body = primary_text(job.description)
    fields = _indexed_fields(job.job_title, body)
    if job.source_key.startswith("tavily:") and (not _BODY_SIGNAL.search(body) or not body) and not discovered_ats_posting(job):
        return None
    indexed_date = vacancy_publication(body) if job.search_track == "local" and job.source_key.startswith("tavily:") else None
    location = (fields.get("location") or job.location_text) if job.source_key.startswith("tavily:") else job.location_text
    title = (fields.get("title") or job.job_title) if job.source_key.startswith("tavily:") else job.job_title
    mode = job.source_work_mode
    if re.search(r"\b(?:on[- ]?site|on-site only)\b", location or "", re.I):
        mode = "on-site"
    if re.search(r"\bhybrid\b", f"{location or ''} {title}", re.I):
        mode = "hybrid"
    if not mode and re.search(r"\b(?:remote|worldwide|work from (?:home|anywhere))\b", f"{location or ''} {title}", re.I):
        mode = "remote"
    if mode == "remote" and location and normalize_place(location) == "all india":
        location = "Remote within India"
    seniority = re.search(r"(?im)seniority level\s*:?\s*\n?\s*(internship|entry level|associate|mid[- ]senior level|director|executive)", body)
    employment = re.search(r"(?im)employment type\s*:?\s*\n?\s*(full[- ]time|part[- ]time|contract|temporary|internship)", body)
    kind = job.source_employment_type or (employment[1] if employment else None)
    if not kind and re.search(r"\bintern(?:ship)?\b", title or "", re.I):
        kind = "Internship"
    requirements = job.experience_requirements or experience_lines(body)
    title_experience = re.search(r"\bwith\s+(\d{1,2}\s*[-–]\s*\d{1,2}\s+years? of experience)\b", job.job_title, re.I)
    if title_experience and experience_minimum(body, requirements) is None:
        requirements = (title_experience[1], *requirements)[:8]
    return job.model_copy(update={
        "job_title": title, "company_name": job.company_name or fields.get("employer", ""),
        "location_text": location, "source_work_mode": mode, "source_employment_type": kind,
        "source_seniority": (seniority[1],) if seniority else job.source_seniority,
        "experience_requirements": requirements,
        "description": body, "expires_at": job.expires_at or vacancy_expiry(body),
        "source_closed": job.source_closed or closed,
        **({"posted_at": indexed_date, "publication_source": "indexed_explicit_posting_date"}
           if indexed_date and indexed_date <= now else {}),
    })


def content_identity(first: Listing, second: Listing) -> bool:
    if not (first.discovery_only or second.discovery_only):
        return False
    if (urlsplit(first.source_url).hostname or "").removeprefix("www.") == (
        urlsplit(second.source_url).hostname or ""
    ).removeprefix("www."):
        return False
    def company(value):
        return re.sub(r"\b(?:pvt|private|limited|ltd|inc|llc)\b|\W+", "", value.casefold())

    def role(value):
        value = re.sub(r"\bgen[ -]+ai\b", "generative ai", value.casefold())
        return re.sub(r"\W+", " ", value).strip()

    def place(value):
        return tuple(dict.fromkeys(re.sub(r"\W+", " ", normalize_place(part)).strip()
                                  for part in (value or "").split(",") if part.strip()))

    if (not company(first.company_name) or company(first.company_name) != company(second.company_name)
            or role(first.job_title) != role(second.job_title)
            or not place(first.location_text) or place(first.location_text) != place(second.location_text)):
        return False
    a, b = (_REQUISITION.search(job.description) for job in (first, second))
    if a and b:
        return a[1].casefold() == b[1].casefold()
    if first.source_work_mode and second.source_work_mode and first.source_work_mode != second.source_work_mode:
        return False
    if first.posted_at and second.posted_at and abs(first.posted_at - second.posted_at) > timedelta(days=35):
        return False
    words = [list(pairwise(re.findall(r"[a-z]{2,}", primary_text(job.description).casefold())))
             for job in (first, second)]
    left, right = map(set, words)
    common = len(left & right)
    return common >= 35 and common / min(len(left), len(right)) >= 0.86 and common / max(len(left), len(right)) >= 0.55
