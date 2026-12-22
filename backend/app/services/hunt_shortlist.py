"""Broad, evidence-aware presentation of candidate discovery observations."""

from dataclasses import asdict
from datetime import UTC, datetime
import re

from app.agents.role_context import CandidateSnapshot
from app.integrations.hunt_search_providers import public_url
from app.integrations.job_boards import Listing
from app.integrations.indexed_job_evidence import experience_lines
from app.services.application_tailoring import candidate_concepts, concepts
from app.services.candidate_resume import CandidateResume
from app.services.hunt_eligibility import assess_location, locality_matches, work_mode_for
from app.services.hunt_freshness import freshness
from app.services.hunt_memory import application_status, merge_indexed_duplicates
from app.services.hunt_query_builder import early_career_evidence, focused_role_matches
from app.services.job_matching import CandidateMatchContext, compare_requirement, discovery_experience
from app.services.job_requirement_analysis import deterministic_requirements
from app.services.job_requirement_preview import risk_warnings

_SENIOR = re.compile(r"\b(?:senior|sr|staff|principal|director|lead|head of)\b", re.I)
_JUNIOR = re.compile(r"\b(?:junior|associate|intern|internship|fresher|graduate|trainee|entry.level)\b", re.I)
_GENERIC = {"python", "sql", "java", "javascript", "typescript"}


def visible(state: dict, snapshot: CandidateSnapshot, profile: CandidateResume, eligible_from: str) -> dict:
    now = datetime.now(UTC)
    context = CandidateMatchContext.from_facts(snapshot.facts, as_of=now.date())
    evidence = candidate_concepts(profile)
    projects = profile.documented_projects()
    summary = state["summary"]
    early = summary["early_career"] if "early_career" in summary else early_career_evidence(
        profile, context.experience, titles=summary.get("roles", ()), employment=summary.get("employment_type", "")
    )
    nearby = state["summary"].get("nearby", ())
    tracks = {}
    for track in ("local", "remote"):
        ranked = []
        rows = {key: state["rows"][key] for key in state["states"].get(track, {}).get("jobs", ()) if key in state["rows"]}
        for key, row in merge_indexed_duplicates(rows, now=now).items():
            job = Listing.model_validate(row["listing"])
            mode = work_mode_for(job.location_text or "", job.source_work_mode)
            if track == "local" and (mode == "remote" or (job.location_text and nearby and not any(
                locality_matches(place, job.location_text) for place in nearby
            ))):
                continue
            if track == "remote" and mode in {"on-site", "hybrid"}:
                continue
            if state["summary"].get("work_mode") == "hybrid" and mode and mode != "hybrid":
                continue
            if state["summary"].get("work_mode") == "on-site" and mode == "hybrid":
                continue
            check = row.get("check") or {}
            availability = application_status(row, now)
            if availability in {"closed", "expired"}:
                continue
            priority, posted = freshness(job, check, now)
            if not priority:
                continue
            verified = None
            if availability == "open" and check.get("listing"):
                verified = Listing.model_validate(check["listing"])
                verified_mode = work_mode_for(verified.location_text or "", verified.source_work_mode)
                if verified_mode and ((track == "remote") != (verified_mode == "remote")):
                    continue
                if track == "local" and verified.location_text and nearby and not any(
                    locality_matches(place, verified.location_text) for place in nearby
                ):
                    continue
                if track == "remote":
                    checked_geo = assess_location(advertised=verified.location_text, work_mode="remote",
                                                  description=verified.description, residence=eligible_from,
                                                  preferred="", relocation="")
                    if checked_geo.incompatible:
                        continue
                if job.discovery_only:
                    job = job.model_copy(update={
                        field: getattr(verified, field) or getattr(job, field)
                        for field in ("job_title", "company_name", "location_text", "source_work_mode", "description",
                                      "experience_requirements", "source_employment_type", "source_seniority")
                    })
                    mode = work_mode_for(job.location_text or "", job.source_work_mode)
            if summary.get("role_preference") and not focused_role_matches(summary["role_preference"], job.job_title):
                continue
            if not public_url(job.source_url) or risk_warnings(job.description):
                continue
            if assess_location(advertised=job.location_text, work_mode=mode, description=job.description,
                               residence=profile.location, preferred="", relocation="").restriction_evidence:
                continue
            matched = sorted(evidence & concepts(job.description))
            specific_matches = {item.casefold() for item in matched} - _GENERIC
            experience = discovery_experience(job.description, context, early=early, documented_projects=projects)
            handled = {rule.evidence.splitlines()[-1] for rule in experience.requirements}
            mandatory = []
            if not job.discovery_only:
                mandatory = [compare_requirement(group, context) for group in deterministic_requirements(job.description)
                             if group.priority == "mandatory" and not (
                                 group.kind == "professional_experience" and group.evidence.splitlines()[-1] in handled
                             )]
            seniority = " ".join((job.job_title, *job.source_seniority)).replace("_", " ")
            senior = bool(_SENIOR.search(seniority))
            junior = bool(_JUNIOR.search(seniority))
            if experience.status == "unsuitable":
                continue
            match_status = experience.status
            if match_status == "strong" and (
                not specific_matches or early and senior or any(item.satisfied is None for item in mandatory)
            ):
                match_status = "uncertain"
            if any(item.satisfied is False and item.requirement.kind != "professional_experience" for item in mandatory):
                match_status = "unsuitable"
            if match_status == "unsuitable":
                continue
            rank = {"strong": 3, "stretch": 2, "uncertain": 1}[match_status]
            limitations = []
            if availability != "open":
                limitations.append("The employer's current application availability could not be confirmed.")
            if early and senior:
                limitations.append("The listing advertises senior responsibilities. Review the experience requirement.")
            if experience.reason:
                limitations.append(experience.reason)
            if job.discovery_only and not job.location_text:
                limitations.append("The indexed result does not establish a work location.")
                if track == "local":
                    availability = "unverified"
            if track == "remote":
                geography = assess_location(advertised=job.location_text, work_mode="remote", description=job.description,
                                             preferred="", residence=eligible_from, relocation="")
                if geography.incompatible:
                    continue
                limitations.extend(geography.gaps)
                if any(gap.startswith("The listing does not establish that") for gap in geography.gaps) and (
                    verified is None or any(gap.startswith("The listing does not establish that") for gap in checked_geo.gaps)
                ):
                    availability = "unverified"
                    limitations.append("Remote eligibility for your location needs confirmation.")
            if any(item.satisfied is None for item in mandatory):
                limitations.append("Some mandatory qualifications need review.")
            if any(item.satisfied is False for item in mandatory):
                limitations.append("Your confirmed profile does not meet every mandatory qualification.")
            if job.search_track != track and not matched and not job.discovery_only:
                limitations.append("Related occupation. Review the responsibilities for fit.")
            new = key in state["summary"].get("new_keys", ())
            verified_at = check.get("at") if check.get("application_status") == "open" else None
            local_entry_priority = bool(track == "local" and early and junior and not senior)
            quality = (rank, local_entry_priority, priority, junior if early else not junior,
                       len(specific_matches),
                       not job.discovery_only, len(matched), new)
            ranked.append((quality, {
                "key": key, "title": job.job_title, "employer": job.company_name or None,
                "location": job.location_text, "work_mode": mode or None, "employment_type": job.source_employment_type,
                "requirements": tuple(dict.fromkeys((*experience_lines(job.description), *job.experience_requirements)))[:8],
                "salary": job.salary, "description": job.description,
                "publication_date": posted,
                "url": (public_url(check.get("source")) or job.source_url)
                if track == "local" and availability == "open" and verified else job.source_url,
                "publisher": job.publisher,
                "source_updated_at": job.source_updated_at, "freshness_priority": priority,
                "sources": row["sources"], "new": new, "updated": bool(row.get("content_changed")), "track": track,
                "status": "verified_open" if availability == "open" else "unverified",
                "relevance": f"Related to your documented work with {', '.join(matched[:4])}."
                if matched else "Related occupation. Review the duties and qualifications.",
                "limitations": list(dict.fromkeys(limitations)), "selected": row.get("selection_origin"),
                "first_seen": row.get("first_seen"), "last_seen": row.get("last_seen"),
                "last_verified": verified_at, "match_status": match_status,
                "match_rank": rank, "_local_entry_priority": local_entry_priority, "experience_evidence": [asdict(item) for item in experience.requirements][:8],
                "auto_selection": state["summary"].get("selection_outcomes", {}).get(key) or (
                    "Already selected for this job." if row.get("selection_origin") in {"automatic", "manual"}
                    else "Removed from automatic selection." if row.get("selection_origin") == "removed" else None
                ),
                "verification_outcome": state["summary"].get("verification_outcomes", {}).get(key),
                "availability_evidence": check.get("evidence"), "verification_source": check.get("source"),
            }))
        ranked.sort(key=lambda pair: pair[0], reverse=True)
        primary, repeat, employers = [], [], set()
        for _, item in ranked:
            employer = (item["employer"] or item["publisher"] or item["key"]).casefold()
            (repeat if employer in employers else primary).append(item)
            employers.add(employer)
        tracks[track] = sorted(primary + repeat, key=lambda item: (
            -item.pop("match_rank"), -item.pop("_local_entry_priority"), -item.pop("freshness_priority")))
    open_only = {track: [card for card in jobs if card["status"] == "verified_open"] for track, jobs in tracks.items()}
    leads = {track: [card for card in jobs if card["status"] == "unverified"][:50] for track, jobs in tracks.items()}
    local, remote = open_only["local"], open_only["remote"]
    used = {card["key"] for card in local}
    remote = [card for card in remote if card["key"] not in used]
    local = local[:max(25, 50 - len(remote))]
    remote = remote[:50 - len(local)]
    return {"local": local, "remote": remote, "unverified_local": leads["local"], "unverified_remote": leads["remote"]}
