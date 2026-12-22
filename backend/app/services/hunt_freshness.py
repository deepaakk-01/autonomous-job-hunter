"""Classify vacancies by recorded publication and verified recruitment evidence."""

from datetime import datetime, timedelta
import re

from app.integrations.job_boards import Listing
from app.integrations.hunt_sources import REMOTE, himalayas_posting_url
from app.integrations.indexed_job_evidence import vacancy_expiry

RECENT_DAYS = 7
MAX_AGE_DAYS = 30
ATS_EMPLOYER_SOURCES = ("greenhouse:", "lever:", "ashby:", "smartrecruiters:", "workday:")
EMPLOYER_SOURCES = ("career:", *ATS_EMPLOYER_SOURCES)
_OLDER_INDEXED_AGE = re.compile(r"\b(?:[2-9]\d* months?|1\d+ months?|\d+ years?|a year) ago\b", re.I)


def publication_date(job: Listing, check: dict, now: datetime) -> datetime | None:
    # Older observations used a page date for Tavily and a bump date for Himalayas.
    original = job.posted_at
    if job.source_key.startswith(("tavily:", "himalayas:")) and not job.publication_source:
        original = None
    if (job.discovery_only and original and job.retrieved_at - original <= timedelta(days=MAX_AGE_DAYS)
            and _OLDER_INDEXED_AGE.search(job.job_title)):
        original = None
    refreshed = check.get("listing")
    if refreshed:
        current = Listing.model_validate(refreshed)
        if current.source_key.startswith(EMPLOYER_SOURCES) and current.posted_at:
            original = current.posted_at
    return original if original and original.tzinfo and original <= now else None


def freshness(job: Listing, check: dict, now: datetime) -> tuple[int, datetime | None]:
    """Return descending freshness priority and the actual posting date, if known."""
    posted = publication_date(job, check, now)
    if posted:
        age = now - posted
        for priority, days in ((5, 1), (4, 3), (3, RECENT_DAYS), (2, MAX_AGE_DAYS)):
            if age <= timedelta(days=days):
                return priority, posted
    if check.get("application_status") == "open" and check.get("listing") and check.get("at"):
        if datetime.fromisoformat(check["at"]) >= now - timedelta(minutes=15):
            current = Listing.model_validate(check["listing"])
            deadline = current.expires_at or vacancy_expiry(current.description)
            platform_open = (posted is None and current.source_key == REMOTE
                             and check.get("source") == current.source_url
                             and himalayas_posting_url(current.source_url) and current.apply_url)
            directory_open = (posted is None and current.source_key.startswith("career:")
                              and current.source_current_openings and current.apply_url == current.source_url
                              and check.get("source") == current.source_url and (not deadline or deadline > now))
            local_ats_open = (
                posted is None and job.search_track == "local" and current.source_key.startswith(ATS_EMPLOYER_SOURCES)
                and current.source_current_openings and bool(check.get("source")) and (not deadline or deadline > now)
            )
            if local_ats_open or directory_open or ((current.source_key.startswith(EMPLOYER_SOURCES) or platform_open)
                                  and deadline and deadline > now):
                return 1, posted
    return 0, posted
