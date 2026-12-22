"""Resolve a local job-board lead to a supported, exact employer vacancy."""
from datetime import UTC, datetime
import re

from app.integrations.application_availability import application_stop
from app.integrations.hunt_search_providers import SearchTask, TAVILY
from app.integrations.job_boards import Listing
from app.integrations.job_verification import discovered_ats_posting
from app.integrations.workday_verification import workday_posting
from app.services.hunt_eligibility import locality_matches, work_mode_for
from app.services.hunt_freshness import freshness
from app.services.hunt_query_builder import search_label


def _words(value):
    return re.findall(r"[^\W_]+", value.casefold())


def _company(value):
    words = _words(value)
    while words and words[-1] in {"pvt", "private", "ltd", "limited", "inc", "llc", "llp"}:
        words.pop()
    return "".join(words)


def _city(job):
    return (job.location_text or "").split(",", 1)[0].strip()


def _role(job):
    city = _city(job)
    title = job.job_title.strip()
    if city and title.casefold().endswith(f"({city.casefold()})"):
        title = title[:-(len(city) + 2)].strip()
    return title


LOOKUP_LIMIT = 3
LOOKUP_OUTCOMES = frozenset({"official_match_not_found", "official_match_uncertain",
                             "official_lookup_unavailable"})


def reserve_employer_slots(first, reserve):
    """Move redundant broad queries, not portal searches or a city's only query."""
    first, reserve = list(first), list(reserve)
    local_tavily = lambda task: task.provider == TAVILY and task.track == "local"
    remaining = LOOKUP_LIMIT - sum(local_tavily(task) for task in reserve)
    for task in reversed(first[:]):
        if remaining <= 0:
            break
        if not local_tavily(task) or task.site:
            continue
        if not any(other != task and other.track == "local"
                   and other.place.casefold() == task.place.casefold() for other in first):
            continue
        first.remove(task)
        reserve.append(task)
        remaining -= 1
    return first, reserve


def employer_lookup_tasks(rows, audit, *, early, country="", limit=LOOKUP_LIMIT, prior=()):
    now = datetime.now(UTC)
    ranked = []
    for key, row in rows.items():
        if audit.get(key, ("",))[0] != "unsupported":
            continue
        job = Listing.model_validate(row["listing"])
        city, role, company = _city(job), _role(job), job.company_name
        query = f"{role} {company}"
        if (job.search_track == "remote" or work_mode_for(job.location_text or "", job.source_work_mode) == "remote"
                or application_stop(job, now) or job.posted_at is None
                or not search_label(city) or not search_label(query) or len(_company(company)) < 3):
            continue
        priority, _ = freshness(job, row.get("check") or {}, now)
        if not priority:
            continue
        entry = bool(set(_words(role)) & {"junior", "intern", "internship", "graduate", "trainee"})
        senior = bool(set(_words(role)) & {"senior", "principal", "staff", "director", "lead"})
        rank = (not (early and senior), key not in prior, entry if early else not entry, priority, job.posted_at)
        ranked.append((rank, key, job, SearchTask(TAVILY, "local", query, city, country,
                                                window="month", intent="employer_ats")))
    unique = {}
    for _, key, job, task in sorted(ranked, key=lambda entry: entry[0], reverse=True):
        unique.setdefault(task.key, (key, job, task))
    return list(unique.values())[:max(0, min(limit, LOOKUP_LIMIT))]


def exact_employer_opening(job, candidates, verifier, *, limit):
    """Do not attach availability from a different company, role, city or vacancy."""
    eligible = {}
    for candidate in candidates:
        if workday := workday_posting(candidate):
            tenant, detail, identity = workday.tenant, workday.detail, workday.key
        elif parsed := discovered_ats_posting(candidate):
            board, detail, identifier = parsed
            tenant, identity = board.site, (board.key, identifier)
        else:
            continue
        # The official adapter may use our display name; bind it to the tenant instead.
        if _company(tenant) == _company(job.company_name):
            eligible[identity] = candidate.model_copy(update={
                "source_url": detail, "apply_url": None, "alternate_apply_urls": (), "search_track": "local",
                "company_name": job.company_name,
            })
    if not eligible:
        return None, 0, "official_match_not_found"
    if len(eligible) > min(2, limit):
        return None, 0, "official_match_uncertain"
    matches, attempts = [], 0
    for candidate in eligible.values():
        check = verifier.check(candidate)
        attempts += 1
        current = check.listing
        if (check.application_status == "open" and check.attempted and current and check.application_source
                and not check.identity_issue and not check.destination_issue
                and _words(_role(job)) == _words(_role(current))
                and current.location_text and locality_matches(_city(job), current.location_text)
                and work_mode_for(current.location_text, current.source_work_mode) != "remote"):
            matches.append(check)
    if len(matches) != 1:
        return None, attempts, "official_match_uncertain"
    return matches[0], attempts, "open"
