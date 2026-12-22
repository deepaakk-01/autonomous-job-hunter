"""Read-only, exact requisition checks for public Workday career sites."""
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import re
from time import monotonic
from urllib.parse import urlsplit

import httpx

from app.integrations.job_boards import Listing, _plain_html
from app.integrations.job_verification import SourceCheck

_HOST = re.compile(r"(?P<tenant>[a-z0-9][a-z0-9-]{0,62})\.wd[0-9]{1,3}\.myworkdayjobs\.com")
_PATH = re.compile(
    r"/(?:[a-z]{2}(?:-[A-Z]{2})?/)?(?P<site>[A-Za-z0-9_-]{1,90})"
    r"(?P<job>/job/(?:[A-Za-z0-9_.~-]{1,160}/){0,3}"
    r"[A-Za-z0-9_~-]{1,200}_(?P<req>[A-Za-z0-9][A-Za-z0-9-]{2,45}))"
    r"(?:/apply(?:/autofillWithResume|/applyManually)?)?/?"
)


@dataclass(frozen=True)
class WorkdayPosting:
    tenant: str
    host: str
    site: str
    job: str
    requisition: str

    @property
    def key(self):
        return (self.host, self.site, self.requisition.casefold())

    @property
    def detail(self):
        return f"https://{self.host}/{self.site}{self.job}"

    @property
    def api(self):
        return f"https://{self.host}/wday/cxs/{self.tenant}/{self.site}{self.job}"


def parse_workday_posting(url: str) -> WorkdayPosting | None:
    if not isinstance(url, str) or len(url) > 1500 or re.search(r"[\x00-\x20\x7f\\]", url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = _HOST.fullmatch(parts.netloc)
    path = _PATH.fullmatch(parts.path)
    if parts.scheme != "https" or not host or not path or any(
        segment in {".", ".."} for segment in parts.path.split("/")
    ):
        return None
    return WorkdayPosting(host["tenant"], parts.netloc, path["site"], path["job"], path["req"])


def workday_posting(listing: Listing) -> WorkdayPosting | None:
    posts = {}
    for url in (listing.source_url, listing.apply_url, *listing.alternate_apply_urls):
        if url and (item := parse_workday_posting(url)):
            posts.setdefault(item.key, item)
    return next(iter(posts.values())) if len(posts) == 1 else None


def check_workday(client, deadline, allowed, source: WorkdayPosting, lead: Listing) -> SourceCheck:
    now = datetime.now(UTC)

    def result(reason, *, state="unverified", current=None, attempted=True, identity=False):
        return SourceCheck(application_status=state, checked_at=now, evidence=reason, listing=current,
                           availability={"open": "verified_open", "closed": "unavailable",
                                         "unverified": "uncertain"}[state],
                           attempted=attempted, identity_issue=identity, application_source=source.detail)

    if monotonic() >= deadline:
        return result("The search reached its verification limit.", attempted=False)
    try:
        if not allowed(source.host, source.detail) or not allowed(source.host, source.api):
            return result("Workday does not allow automated reading of this vacancy.", attempted=False)
        remaining = deadline - monotonic()
        if remaining <= 0:
            return result("The search reached its verification limit.", attempted=False)
        with client.stream("GET", source.api, follow_redirects=False,
                           timeout=min(5, remaining), headers={"User-Agent": "AutonomousJobHunter",
                                                               "Accept": "application/json"}) as reply:
            if reply.status_code == 410:
                return result("The exact Workday requisition has been removed.", state="closed")
            if reply.status_code != 200 or "application/json" not in reply.headers.get("content-type", "").lower():
                return result("The public Workday response did not confirm application availability.")
            body = bytearray()
            for chunk in reply.iter_bytes(16384):
                body.extend(chunk)
                if len(body) > 512_000 or monotonic() >= deadline:
                    return result("The Workday response exceeded its verification limit.")
        payload = json.loads(body)
        info = payload.get("jobPostingInfo") if isinstance(payload, dict) else None
        if not isinstance(info, dict):
            return result("Workday did not return the exact vacancy details.")
        official = parse_workday_posting(info.get("externalUrl", ""))
        req = info.get("jobReqId")
        if (not isinstance(req, str) or req.casefold() != source.requisition.casefold()
                or not official or official.key != source.key):
            return result("Workday returned a different requisition or employer site.", identity=True)
        title = info.get("title")
        main_location = info.get("location")
        if not isinstance(title, str) or not title.strip() or not isinstance(main_location, str) or not main_location.strip():
            return result("The Workday vacancy did not establish its title and work location.")
        if info.get("canApply") is not True:
            return result("Workday did not confirm that this exact vacancy is accepting applications.")
        extra = info.get("additionalLocations")
        extra = extra[:8] if isinstance(extra, list) else []
        locations = [value.strip()[:150] for value in [main_location, *extra] if isinstance(value, str) and value.strip()]
        remote = info.get("remoteType")
        modes = {"remote": "remote", "hybrid": "hybrid", "onsite": "on-site", "on-site": "on-site"}
        current = lead.model_copy(update={
            "source_key": f"workday:{source.tenant}", "external_job_id": source.requisition,
            "company_name": lead.company_name or source.tenant,
            "job_title": title.strip()[:255], "location_text": "; ".join(dict.fromkeys(locations)),
            "source_work_mode": modes.get(remote.strip().casefold()) if isinstance(remote, str) else None,
            "description": _plain_html(info.get("jobDescription")) or lead.description,
            "source_url": official.detail, "apply_url": official.detail,
            "source_current_openings": True, "search_track": "local", "discovery_only": False,
        })
        return result("The official Workday requisition confirms that it is accepting applications.",
                      state="open", current=current)
    except (httpx.HTTPError, ValueError, UnicodeError):
        return result("The public Workday vacancy could not be checked.")
