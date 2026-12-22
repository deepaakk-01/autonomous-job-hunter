"""Track compatible searches and candidate-owned observation history."""

from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import re
from typing import Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.agents.discovery_terms import compact_internship_titles, short_occupation_aliases
from app.integrations.hunt_search_providers import INDEXED_PORTALS, INDEED, JSEARCH, TAVILY, SearchBatch, SearchTask, canonical_url
from app.integrations.hunt_sources import REMOTE, himalayas_posting_url, public_identity, reviewed_career_posting
from app.integrations.job_boards import BOARDS, Listing, _listing_url
from app.integrations.job_verification import _posting_id
from app.integrations.job_verification import SourceCheck
from app.integrations.application_availability import application_stop
from app.integrations.indexed_job_evidence import content_identity
from app.services.discovery_persistence import hunt_observation
from app.services.hunt_freshness import publication_date
from app.services.hunt_locations import Region
from app.services.hunt_query_builder import PLAN_VERSION, search_label

Track = Literal["local", "remote"]
_SITES = ("job-boards.greenhouse.io", "jobs.lever.co", "linkedin.com", "indeed.com", "naukri.com", "glassdoor.com", "foundit.in",
          "wellfound.com", "instahyre.com", "cutshort.io", "internshala.com")
_CALL = text("SELECT hunt_memory(:user,:candidate,:action,CAST(:data AS jsonb))")
_SELECTION = text("SELECT hunt_selection(:user,:candidate,:action,CAST(:data AS jsonb))")


def memory(database: Session, user: UUID, candidate: UUID, action: str, **data):
    return database.scalar(_CALL, {"user": user, "candidate": candidate, "action": action,
                                   "data": json.dumps(data, ensure_ascii=True, allow_nan=False).replace("\\u0000", "")})


def selection(session: Session, user: UUID, candidate: UUID, action: str, **data):
    return session.scalar(_SELECTION, {"user": user, "candidate": candidate, "action": action,
                                       "data": json.dumps(data, ensure_ascii=True, allow_nan=False)})


def scope_key(track: Track, *, version: int, master: UUID, roles: tuple[str, ...], region: Region, work_mode: str,
              employment: str, relocation: str, authorized: tuple[bool, bool], remote_override: str = "",
              residence: str = "") -> str:
    parts = (PLAN_VERSION, track, version, str(master), [role.casefold() for role in roles],
             ([region.label.casefold(), region.places, work_mode, relocation] if track == "local" else [
                 region.country, remote_override.casefold()]),
             employment, authorized)
    if track == "local" and residence:
        parts += (residence.casefold(),)
    return sha256(json.dumps(parts).encode()).hexdigest()


def is_fresh(state: dict, *, now: datetime, seconds: int) -> bool:
    last = state.get("last_searched")
    return bool(last and datetime.fromisoformat(last) + timedelta(seconds=seconds) > now)


def application_status(row: dict, now: datetime) -> str:
    listing = Listing.model_validate(row["listing"])
    check = row.get("check") or {}
    if state := application_stop(listing, now):
        return state
    state = check.get("application_status")
    if state in {"closed", "expired"}:
        return state
    if state == "open" and check.get("listing") and (
        stopped := application_stop(Listing.model_validate(check["listing"]), now)
    ):
        return stopped
    if state == "open" and check.get("at") and datetime.fromisoformat(check["at"]) >= now - timedelta(minutes=15):
        return "open"
    return "unverified"


def availability_evidence(row: dict, check: SourceCheck) -> dict | None:
    prior = row.get("check") or {}
    if check.application_status == "unverified" and prior.get("application_status") in {"closed", "expired"}:
        return None
    if prior.get("at") and datetime.fromisoformat(prior["at"]) > check.checked_at:
        return None
    result = {"status": check.availability, "at": check.checked_at.isoformat(),
              "application_status": check.application_status or "unverified",
              "source": check.application_source, "evidence": check.evidence}
    if check.listing is not None and check.application_status == "open":
        result["listing"] = check.listing.model_dump(mode="json")
    return result


_LOCAL_CITY_FIRST_WAVE = 3
_ENTRY_TITLE = re.compile(r"\b(?:junior|associate|intern(?:ship)?|graduate|trainee|entry.level|fresher)\b", re.I)
_SENIOR_TITLE = re.compile(r"\b(?:senior|sr|staff|principal|lead|director|head of|chief|ceo|cfo|coo|cto)\b", re.I)


def local_search_hubs(region: Region) -> tuple[str, ...]:
    """Prioritize the selected city plus a bounded sample of offline-resolved neighbors."""
    if not region.label:
        return ()
    chosen = [region.label]
    seen = {region.label.split(",", 1)[0].strip().casefold()}
    if region.resolved:
        for place in region.places:
            key = place.split(",", 1)[0].strip().casefold()
            if key and key not in seen:
                chosen.append(place)
                seen.add(key)
            if len(chosen) == _LOCAL_CITY_FIRST_WAVE:
                break
    return tuple(chosen)


def _local_priority_terms(roles, employment: str, *, early: bool) -> tuple[str, ...]:
    """Use the candidate's own occupations for every market and profession."""
    titles, entry = [], []
    for role in roles:
        if not (title := search_label(role.role_title)):
            continue
        titles.append(title)
        level = getattr(role, "level", "")
        if _ENTRY_TITLE.search(title):
            entry.append(title)
            continue
        if _SENIOR_TITLE.search(title) or level in {"mid-level", "senior"}:
            continue
        if employment == "internship" or early or level in {"intern", "entry-level"}:
            if employment in {"", "internship"} and (employment == "internship" or early or level == "intern"):
                entry.append(f"{title} Intern")
            if employment != "internship" and level != "intern":
                entry.append(f"Junior {title}")
    aliases = [alias.title() for title in titles[:3] for alias in short_occupation_aliases(title)]
    ordered = [*titles[:1], *aliases, *entry, *titles[1:]]
    normalized = [label for name in ordered if (label := search_label(name))]
    return tuple(dict.fromkeys(normalized))


def _local_index_mix(broad, titles, hubs, history, *, now, freshness, rotation):
    """Interleave portals while advancing each through distinct title and city pairs."""
    if not broad or not hubs:
        return []
    pair_roles = tuple(dict.fromkeys(titles or [task.role for task in broad]))[:16]
    pairs = [replace(broad[0], role=role, place=hubs[(column + wave + rotation) % len(hubs)])
             for wave in range(len(hubs)) for column, role in enumerate(pair_roles)]
    by_sectors = tuple(domain for domain in INDEXED_PORTALS
                       if domain not in {"wellfound.com", "naukri.com", "linkedin.com", "indeed.com"})
    main = ("naukri.com", "wellfound.com")
    domains = (*main, ("linkedin.com", "indeed.com")[rotation % 2], by_sectors[rotation % len(by_sectors)])
    seen = set()
    scheduled = []
    for slot, (domain, turns) in enumerate(zip(domains, (2, 2, 1, 1))):
        offset = (rotation + slot) % len(pairs)
        ordered = pairs[offset:] + pairs[:offset]
        used_roles, used_places = set(), set()
        for _ in range(turns):
            options = [replace(task, site=domain) for task in ordered]
            options = [task for task in options if task.key not in seen and (
                task.key not in history or datetime.fromisoformat(history[task.key]["at"])
                + timedelta(seconds=freshness) <= now)]
            if not options:
                break
            chosen = min(options, key=lambda item: (
                item.key in history, item.role in used_roles, item.place in used_places))
            used_roles.add(chosen.role)
            used_places.add(chosen.place)
            scheduled.append(chosen)
            seen.add(chosen.key)
    # Always give each main portal a first attempt before its second.
    channels = [[item for item in scheduled if item.site == domain] for domain in domains]
    portals = [items[index] for index in range(2) for items in channels[:2] if len(items) > index]
    portals.extend(item for items in channels[2:] for item in items)
    employer = [replace(task, intent="employer_careers") for task in pairs]
    careers = next((task for task in employer if task.key not in history), employer[0])
    # ATS pages have a supported independent apply check. Spend one existing
    # local slot here rather than on another overlapping broad query.
    ats_pairs = [replace(task, intent="employer_ats", window="month") for task in pairs]
    ats = min(ats_pairs, key=lambda task: (task.key in history, task.role == careers.role,
                                             task.place == careers.place))
    return [careers, ats, *portals, *employer, *ats_pairs]


def choose_tasks(track: Track, region: Region, roles, history: dict, *, now: datetime, freshness: int,
                 incremental: bool, jsearch: int, tavily: int, indeed: int = 0, early: bool = False,
                 rotation: int = 0, employment: str = "", preferred_role: str = "", local_focus: bool = False) -> list[SearchTask]:
    valid = [role for role in roles if getattr(role, "track", "both") in {track, "both"}
             and search_label(role.role_title)]
    if not valid or (track == "local" and not region.places):
        return []
    families = {kind: [] for kind in ("primary", "alternative", "skill", "adjacent", "early")}
    early_variations = []
    seen_titles = set()
    for role in valid[:16]:
        title = search_label(role.role_title)
        level = getattr(role, "level", "")
        junior = bool(re.search(r"\b(?:junior|associate|intern(?:ship)?|graduate|trainee)\b", title, re.I))
        family = "early" if junior or level == "intern" else getattr(role, "category", "primary")
        normalized = " ".join(re.findall(r"[\w+#]+", title.casefold()))
        if normalized not in seen_titles:
            families[family].append(title)
            seen_titles.add(normalized)
        if not junior and (level in {"intern", "entry-level"} or early and level not in {"mid-level", "senior"}):
            variations = [f"Junior {title}", f"Associate {title}"] if level != "intern" else []
            if (early or level == "intern") and employment in {"", "internship"}:
                variations.append(f"{title} Intern")
            if employment == "internship":
                variations.reverse()
            for draft in variations:
                if variation := search_label(draft):
                    early_variations.append(variation)
    families["early"].extend(early_variations)
    hubs = local_search_hubs(region) if track == "local" else ()
    local_priority = _local_priority_terms(valid, employment, early=early) if len(hubs) > 1 else ()
    concise = []
    if track == "local" and local_focus and employment in {"", "internship"}:
        for role in valid[:5]:
            title = search_label(role.role_title)
            if not _SENIOR_TITLE.search(title) and getattr(role, "level", "") not in {"mid-level", "senior"}:
                concise.extend(compact_internship_titles(title))
        concise = list(dict.fromkeys(label for term in concise if (label := search_label(term))))
    geo = list(hubs) if track == "local" else [region.label, "worldwide"]
    if track == "local":
        geo.extend(place for place in region.places if place.casefold() != region.label.split(",")[0].casefold())
    else:
        geo = list(dict.fromkeys(part for part in geo if part)) or ["worldwide"]
    order_by_provider = {
        JSEARCH: ("primary", "alternative", "early", "skill", "adjacent"),
        INDEED: ("early", "adjacent", "skill", "primary", "alternative"),
        TAVILY: ("skill", "adjacent", "alternative", "early", "primary"),
    }
    chosen = []
    for offset, (provider, limit) in enumerate(((JSEARCH, jsearch), (INDEED, indeed), (TAVILY, tavily))):
        if not limit:
            continue
        groups = [families[kind] for kind in order_by_provider[provider]]
        entry = families["early"]
        if entry and provider != INDEED:
            offset_entry = (1 if provider == JSEARCH else 2) % len(entry)
            groups = [entry[offset_entry:] + entry[:offset_entry] if group is entry else group for group in groups]
        roles_out = list(dict.fromkeys(
            title for rank in range(max(map(len, groups))) for group in groups for title in group[rank:rank+1]
        ))
        places = geo[:8]
        if track == "local":
            shift = (offset + rotation) % len(places)
            places = places[shift:] + places[:shift]
        available = []
        for wave in range(len(places)):
            for index, role in enumerate(roles_out):
                place = places[(index + wave) % len(places)]
                available.append(SearchTask(provider, track, role, place, region.country))
        if local_priority:
            # Start each provider in a different hub; rotate candidate-specific search titles
            # between cities across runs. Keep ordinary role variants as fallback.
            front = [
                SearchTask(provider, track, local_priority[(index + offset + rotation) % len(local_priority)],
                           hubs[(index + offset) % len(hubs)], region.country)
                for index in range(len(hubs))
            ]
            alternate = [
                SearchTask(provider, track, local_priority[(offset + rotation + 1) % len(local_priority)],
                           place, region.country)
                for place in hubs
            ]
            home_alias = next((alias.title() for alias in short_occupation_aliases(local_priority[0])
                               if alias != local_priority[0].casefold()), None)
            home_slot = [SearchTask(provider, track, home_alias, hubs[0], region.country)] if (
                provider == JSEARCH and home_alias and limit >= 3
            ) else []
            available = list({task.key: task for task in (*front[:1], *home_slot, *front[1:], *alternate, *available)}.values())
        if track == "local" and local_focus and concise and hubs:
            # Spend bounded early slots on everyday occupational titles across
            # the resolved home city and nearby markets, not only long variants.
            focus = [SearchTask(provider, track,
                                concise[(i % len(hubs) + i // len(hubs) + offset + rotation) % len(concise)],
                                hubs[(i + offset) % len(hubs)], region.country)
                     for i in range(min(limit + 2, len(hubs) * len(concise)))]
            primary = next((item for item in available if item.place == hubs[0]), None)
            ordered_focus = ([primary] if primary and provider == JSEARCH else []) + focus
            available = list({task.key: task for task in (*ordered_focus, *available)}.values())
        if provider == TAVILY:
            broad = tuple(available)
            site_targeted = [replace(task, site=_SITES[(index + rotation) % 2])
                             for index, task in enumerate(broad)]
            if track == "local":
                # Shops and local employers may not use these applicant tracking systems.
                first_count = 2 if incremental else 3
                if local_focus:
                    indexed_titles = concise or [search_label(role.role_title) for role in valid[:8]]
                    mixed = _local_index_mix(broad, indexed_titles, hubs, history, now=now,
                                             freshness=freshness, rotation=rotation)
                    available = [*mixed[:8], *broad[:1], *mixed[8:], *site_targeted[:3],
                                 *broad[1:], *site_targeted[3:]]
                else:
                    available = [*broad[:first_count], *site_targeted[:3],
                                 *broad[first_count:], *site_targeted[3:]]
            else:
                available = [site_targeted[index] if index % 2 else task for index, task in enumerate(broad)]
                available.extend(task if index % 2 else site_targeted[index] for index, task in enumerate(broad))
        if provider == TAVILY and track == "local" and local_focus:
            available = list({task.key: task for task in available}.values())
        fresh_untried = [task for task in available if task.key not in history]
        followups = []
        if provider in {JSEARCH, INDEED} and incremental:
            for task in available:
                for window in ("week", "month"):
                    page = replace(task, window=window)
                    seen = {page.key}
                    while cursor := history.get(page.key, {}).get("cursor"):
                        page = replace(page, cursor=cursor)
                        if page.key in seen:
                            break
                        if page.key not in history:
                            followups.append(page)
                            break
                        seen.add(page.key)
        stale = [task for task in available if task.key in history and
                 datetime.fromisoformat(history[task.key]["at"]) + timedelta(seconds=freshness) <= now]
        if incremental:
            seen_pairs = {(item.get("role", "").casefold(), item.get("place", "").casefold())
                          for item in history.values() if item.get("provider") == provider}
            if not (provider == TAVILY and track == "local" and local_focus):
                fresh_untried.sort(key=lambda task: (task.role.casefold(), task.place.casefold()) in seen_pairs)
            order = fresh_untried[:1] + followups[:1] + fresh_untried[1:] + followups[1:] + stale
        else:
            order = fresh_untried + stale
        if preferred_role:
            pinned = next((task for task in order
                           if task.role.casefold() == preferred_role.casefold()), None)
            if pinned is not None:
                order = [pinned, *(task for task in order if task.key != pinned.key)]
        chosen.extend(order[:limit])
    return chosen


def _board_posting(board, url: str) -> tuple[str, str] | None:
    if identifier := _posting_id(board, url):
        return identifier, url
    suffix = {"lever": "/apply", "ashby": "/application"}.get(board.provider)
    if not suffix:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if not parts.path.rstrip("/").endswith(suffix):
        return None
    detail = urlunsplit(parts._replace(path=parts.path.rstrip("/").removesuffix(suffix)))
    if (identifier := _posting_id(board, detail)) and _listing_url(url, board, identifier, apply=True):
        return identifier, detail
    return None


def posting_identity(listing: Listing) -> tuple[str, Listing]:
    if url := himalayas_posting_url(listing.source_url):
        normalized = listing.model_copy(update={"source_key": REMOTE, "external_job_id": public_identity(url), "source_url": url})
        return hunt_observation(normalized, None)["canonical_key"], normalized
    matches = {(board.key, match[0]): (board, match[1]) for url in (listing.source_url, *listing.alternate_apply_urls)
               for board in BOARDS if (match := _board_posting(board, url))}
    if len(matches) == 1:
        (source, identifier), (board, url) = next(iter(matches.items()))
        normalized = listing.model_copy(update={"source_key": source, "external_job_id": identifier, "source_url": url})
        return hunt_observation(normalized, board)["canonical_key"], normalized
    if not matches and listing.discovery_only and (career := reviewed_career_posting(listing)):
        site, url = career
        normalized = listing.model_copy(update={"source_key": site.key, "external_job_id": public_identity(url),
                                                "source_url": url})
        return hunt_observation(normalized, None)["canonical_key"], normalized
    try:
        key = hunt_observation(listing, None)["canonical_key"]
    except ValueError:
        key = "url-v1:" + sha256(canonical_url(listing.source_url).encode()).hexdigest()
    return key, listing


def collect_observations(listings: Iterable[Listing]) -> dict[str, dict]:
    result = {}
    now = datetime.now(UTC)
    for original in listings:
        key, _ = posting_identity(original)
        snapshot = original.model_dump(mode="json", exclude={"retrieved_at", "search_track"})
        snapshot["source_url"] = canonical_url(original.source_url)
        digest = sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
        quality = (0 if original.discovery_only else 3) + bool(original.company_name) + bool(original.location_text)
        evidence = {"provider": original.source_key, "publisher": original.publisher, "url": original.source_url}
        entry = result.setdefault(key, {"listing": original.model_dump(mode="json"), "quality": quality,
                                       "content_hash": digest, "sources": [], "aliases": []})
        if entry["content_hash"] != digest:
            prior = Listing.model_validate(entry["listing"])
            preferred = original if quality > entry["quality"] else prior
            # A second source can establish publication for the same explicit posting identity.
            dates = [(date, job.publication_source or job.source_key) for job in (prior, original)
                     if (date := publication_date(job, {}, now))]
            if dates and not publication_date(preferred, {}, now):
                date, source = min(dates)
                preferred = preferred.model_copy(update={"posted_at": date, "publication_source": source})
            if preferred != prior:
                stored = preferred.model_dump(mode="json")
                canonical = {key: value for key, value in stored.items() if key not in {"retrieved_at", "search_track"}}
                canonical["source_url"] = canonical_url(preferred.source_url)
                entry.update(listing=stored, quality=max(quality, entry["quality"]),
                             content_hash=sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest())
        if evidence not in entry["sources"] and len(entry["sources"]) < 10:
            entry["sources"].append(evidence)
        alias = f"{original.source_key}:{original.external_job_id}"
        if alias not in entry["aliases"] and len(entry["aliases"]) < 10:
            entry["aliases"].append(alias)
    return merge_indexed_duplicates(result)


def merge_indexed_duplicates(rows: dict[str, dict], *, now: datetime | None = None) -> dict[str, dict]:
    from app.integrations.indexed_job_evidence import enrich_indexed

    merged: dict[str, dict] = {}
    representatives: dict[str, Listing] = {}
    for key, item in rows.items():
        listing = enrich_indexed(Listing.model_validate(item["listing"]), now or datetime.now(UTC), keep_unavailable=True)
        if listing is None:
            continue
        item = {**item, "listing": listing.model_dump(mode="json")}
        old = next((prior for prior, existing in representatives.items() if content_identity(listing, existing)), None)
        if old is None:
            merged[key], representatives[key] = item, listing
            continue
        prior = merged[old]
        rank = lambda k, value: (bool(value.get("selection_origin")), k.startswith("posting-v1:"),
                                 bool(value.get("check")), value.get("quality", 0))
        if prior.get("selection_origin") and item.get("selection_origin"):
            merged[key], representatives[key] = item, listing
            continue
        winner, primary, other = (key, item, prior) if rank(key, item) > rank(old, prior) else (old, prior, item)
        merged.pop(old)
        previous = representatives.pop(old)
        representatives[winner] = listing if winner == key else previous
        newer = other.get("check") or {}
        current = primary.get("check") or {}
        if (newer.get("application_status") in {"closed", "expired"}
                and newer.get("at", "") >= current.get("at", "")):
            primary = {**primary, "check": newer}
        merged[winner] = {**primary,
            "sources": list({(s["provider"], s["url"]): s for s in [*primary["sources"], *other["sources"]]}.values())[:10],
            "aliases": list(dict.fromkeys([*primary.get("aliases", []), *other.get("aliases", [])]))[:10],
        }
    return merged


def remembered_identities(observations: dict[str, dict], aliases: dict[str, str]) -> dict[str, dict]:
    result = {}
    for key, data in observations.items():
        if key.startswith("url-v1:"):
            saved = {aliases[alias] for alias in data["aliases"] if alias in aliases}
            if len(saved) == 1:
                key = next(iter(saved))
        prior = result.get(key)
        if not prior:
            result[key] = data
            continue
        preferred = data if data["quality"] > prior["quality"] else prior
        result[key] = {
            **preferred,
            "sources": (prior["sources"] + [item for item in data["sources"] if item not in prior["sources"]])[-10:],
            "aliases": list(dict.fromkeys([*prior["aliases"], *data["aliases"]]))[-10:],
        }
    return result


def update_coverage(batches: list[SearchBatch], history: dict, now: datetime) -> list[dict]:
    for batch in batches:
        if batch.task and batch.report.attempted:
            history[batch.task.key] = {"at": now.isoformat(), "cursor": batch.cursor,
                                       "provider": batch.report.source_key, "query": batch.task.query,
                                       "role": batch.task.role, "place": batch.task.place,
                                       "error": batch.report.error, "credits": batch.credits}
    return [batch.report.model_dump() for batch in batches]
