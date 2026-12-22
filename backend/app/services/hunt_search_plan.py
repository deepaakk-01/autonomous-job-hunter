"""Build bounded public search queries from job preferences, never raw resume text."""

from dataclasses import dataclass
import re
from typing import Sequence

from app.agents.job_discovery import DiscoveryRole
from app.services.hunt_eligibility import country_for

_PRIVATE = re.compile(r"https?://|www\.|@|(?:\+?\d[\d ().-]{6,}\d)", re.I)
_LEVEL = re.compile(r"\b(?:junior|senior|staff|principal|lead|intern|graduate|trainee|associate)\b", re.I)


@dataclass(frozen=True)
class SearchQuery:
    keywords: str
    location: str
    country: str
    remote: bool
    experience: str
    employment: str = ""


def plan_search(roles: Sequence[DiscoveryRole], *, current_location: str, preferred: str,
                work_mode: str, early_career: bool, employment: str = "",
                skills: Sequence[str] = (), relocation: str = "") -> tuple[SearchQuery, ...]:
    # Only short labels may leave the server. Project names and freeform resume
    # excerpts are never used. Work authorization is never inferred.
    def label(value: str) -> str:
        value = " ".join(value.split())
        return value if 1 < len(value) <= 80 and not _PRIVATE.search(value) and re.fullmatch(
            r"[\w +#./'-]+", value
        ) else ""

    home = country_for(current_location)
    regions = tuple(dict.fromkeys(filter(None, (label(part) for part in re.split(r"[,;|]", preferred)))) )
    current_city = label(current_location.split(",")[0])
    if not regions:
        regions = tuple(dict.fromkeys(filter(None, (current_city, home.title()))))
    elif relocation == "no" and current_city:
        # Keep explicit preferences intact. Prefer a current-city lookup first.
        regions = tuple(sorted(regions, key=lambda item: item.casefold() != current_city.casefold()))
    experience = "entry-level" if early_career else ""
    tasks = []
    for index, role in enumerate(roles[:4]):
        name = label(role.role_title)
        if not name:
            continue
        alias = next((label(item) for item in role.suggested_search_terms if label(item) and label(item) != name), "")
        if work_mode != "remote":
            level_name = f"Junior {name}" if early_career and not _LEVEL.search(name) else name
            for region in regions[:4]:
                tasks.append(SearchQuery(level_name, region, country_for(region) or home, False, experience, employment))
            if alias and index == 0 and regions:
                tasks.append(SearchQuery(alias, regions[0], country_for(regions[0]) or home, False, experience, employment))
        if work_mode in {"", "remote"}:
            tasks.append(SearchQuery(name, "", home, True, experience, employment))
            if alias:
                tasks.append(SearchQuery(alias, "", home, True, experience, employment))
    if skills and work_mode in {"", "remote"} and roles and (primary := label(roles[0].role_title)):
        skill = next((part for item in skills if (part := label(item)) and part.casefold() not in primary.casefold()), "")
        if skill:
            tasks.append(SearchQuery(f"{primary} {skill}"[:80], "", home, True, experience, employment))
    local = list(dict.fromkeys(item for item in tasks if not item.remote))
    remote = list(dict.fromkeys(item for item in tasks if item.remote))
    # Give distinct roles a chance before using alias or skill variants.
    titles = {role.role_title for role in roles}
    remote.sort(key=lambda task: task.keywords not in titles)
    return tuple(local[:8] + remote[:6])
