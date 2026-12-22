"""Verify and prepare selected discoveries using the existing package pipeline."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from itertools import zip_longest
import logging
from time import monotonic

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.job_discovery import Context, DiscoveryResult
from app.agents.job_hunt import HuntPreferences, run_hunt
from app.integrations.hunt_sources import source_name
from app.integrations.application_availability import ApplicationVerifier
from app.integrations.job_boards import BOARDS, Listing
from app.integrations.job_verification import SourceCheck
from app.services.application_documents import TEMPLATE_VERSION
from app.services.application_packages import persist_package, read_packages
from app.services.discovery_persistence import hunt_observation
from app.services.hunt_freshness import freshness
from app.services.hunt_eligibility import assess_location
from app.services.hunt_memory import application_status, availability_evidence, posting_identity, selection

_LOGGER = logging.getLogger("autonomous_job_hunter")
_BOARDS = {board.key: board for board in BOARDS}
_PENDING = "This listing needs source verification or eligibility confirmation before a package can be prepared."


def prepare_selection(bind, user, candidate, snapshot, resume, profile, roles, cards, *,
                      local, eligible_from, work_mode, employment, relocation, limit, manual=False):
    if not cards or not limit:
        return {"automatic_selected": 0, "packages_prepared": 0, "packages_reused": 0,
                "verification_attempts": 0, "verification_confirmed": 0, "preparation_failures": 0,
                "reason": _PENDING, "selection_outcomes": {}}
    origin = "manual" if manual else "automatic"
    approved = prepared = reused = failures = attempted = confirmed = 0
    deadline = monotonic() + 20
    reason = _PENDING
    checked: dict[str, SourceCheck] = {}
    originals = {"local": [], "remote": []}
    outcomes = {}

    def change(action, **data):
        with Session(bind) as session, session.begin():
            return selection(session, user, candidate, action, **data)

    def save(posting, package):
        nonlocal approved, prepared, reused
        key = posting["canonical_key"]
        package["candidate_search_location"] = candidate_profile.location
        try:
            with Session(bind) as writer, writer.begin():
                prior = selection(writer, user, candidate, "get", key=key)
                if (not prior or application_status(prior, datetime.now(UTC)) != "open"
                        or prior.get("selection_origin") == "removed" and not manual):
                    return None
                existed = prior.get("existing_application_id")
                versions = read_packages(writer, user, candidate, application=existed) if existed else []
                previous = versions[0] if versions else None
                compatible = (previous and previous["current_resume"]
                              and previous["package"].get("template_version") == TEMPLATE_VERSION
                              and previous["package"].get("basis") == package["basis"])
                if previous and not compatible and (
                    previous["submitted_at"] or previous["preparation_status"] == "manual_handoff"
                ):
                    outcomes[key] = "An existing application is already approved for handoff or submitted."
                    return None
                application_id = existed if compatible else persist_package(
                    writer, user, candidate, snapshot.master_id, posting, package)
                if application_id is None:
                    return None
                selection(writer, user, candidate, "set", key=key, origin=origin, reason=None)
            approved += 1
            prepared += int(not compatible)
            reused += int(bool(compatible))
            outcomes[key] = "Existing package reused." if compatible else "Selected and application package prepared."
            return application_id
        except SQLAlchemyError as error:
            _LOGGER.warning("Search application package persistence failed (SQLSTATE %s)",
                            getattr(getattr(error, "orig", None), "sqlstate", "unknown"))
            outcomes[key] = "Application package could not be saved."
            return None

    with httpx.Client(timeout=httpx.Timeout(5, connect=3), trust_env=False, follow_redirects=False) as client:
        source_verifier = ApplicationVerifier(client, deadline=deadline)

        def verify_source(key, row, listing):
            nonlocal attempted, confirmed
            check = source_verifier.check(listing)
            attempted += int(check.attempted)
            if result := availability_evidence(row, check):
                confirmed += int(check.application_status == "open")
                change("check", key=key, check=result)
            return check

        for card in cards:
            row = change("get", key=card["key"])
            if not row:
                continue
            key = card["key"]
            job = Listing.model_validate(row["listing"])
            _, listing = posting_identity(job)
            if listing.source_key not in _BOARDS and not source_name(listing.source_key):
                outcomes[key] = ("Verified source is outside the package preparation registry."
                                 if card.get("status") == "verified_open" else _PENDING)
                continue
            originals[card["track"]].append((key, listing, row))

        verification_order = (item for pair in zip_longest(originals["local"], originals["remote"])
                              for item in pair if item is not None)
        for key, listing, row in verification_order:
            previous = row.get("check") or {}
            now = datetime.now(UTC)
            if not manual and application_status(row, now) == "open" and previous.get("listing"):
                checked[key] = SourceCheck(availability="verified_open", checked_at=datetime.fromisoformat(previous["at"]),
                                           evidence="Recent application confirmation for the same observation.",
                                           application_status="open", application_source=previous.get("source"),
                                           listing=Listing.model_validate(previous["listing"]))
            elif attempted < 18 and monotonic() < deadline and not (
                previous.get("status") == "unavailable" and previous.get("at")
                and datetime.fromisoformat(previous["at"]) >= now - timedelta(minutes=15)
            ):
                if manual and (check := verify_source(key, row, listing)):
                    checked[key] = check

        def verify(found):
            key, _ = posting_identity(found)
            return checked.get(key) or SourceCheck(availability="uncertain", checked_at=datetime.now(UTC),
                                                   evidence=_PENDING, attempted=False)

        for track in ("local", "remote"):
            candidates = []
            if track == "local" and (not local or not local.includes(profile.location)) and relocation != "yes":
                if any(card["track"] == "local" for card in cards):
                    reason = "Confirm relocation preferences before preparing an application outside your current area."
                    outcomes.update((key, reason) for key, _, _ in originals[track])
                continue
            for key, listing, row in originals[track]:
                check = checked.get(key)
                if not check or check.application_status != "open" or not check.listing:
                    outcomes[key] = _PENDING
                    continue
                geographic = assess_location(advertised=check.listing.location_text,
                                             work_mode=check.listing.source_work_mode,
                                             description=check.listing.description, preferred="",
                                             residence=profile.location, relocation=relocation)
                if geographic.restriction_evidence:
                    outcomes[key] = geographic.gaps[0]
                    reason = "The employer restricts applicants to a different country of residence."
                    continue
                evidence = availability_evidence({}, check)
                if not freshness(Listing.model_validate(row["listing"]), evidence or {}, datetime.now(UTC))[0]:
                    outcomes[key] = "The posting is outside the freshness window or lacks current recruitment evidence."
                    continue
                if not manual and row.get("selection_origin") in {"removed", "manual", "automatic"}:
                    outcomes[key] = ("Removed from automatic selection." if row["selection_origin"] == "removed"
                                     else "Already selected. An existing package has not been reused.")
                    if row.get("selection_origin") in {"manual", "automatic"} and row.get("existing_application_id"):
                        with Session(bind) as reader:
                            versions = read_packages(reader, user, candidate, application=row["existing_application_id"])
                        if versions:
                            latest = versions[0]
                            package = latest["package"]
                            verified = check.listing
                            source = hunt_observation(verified, _BOARDS.get(verified.source_key))
                            if latest["submitted_at"] or latest["preparation_status"] == "manual_handoff":
                                outcomes[key] = "Already submitted or approved for handoff."
                            elif (latest["current_resume"] and package.get("template_version") == TEMPLATE_VERSION
                                  and package.get("source_hash") == source["content_hash"]
                                  and package.get("profile_version") == snapshot.profile_version):
                                reused += 1
                                outcomes[key] = "Already selected. Existing package reused."
                            else:
                                outcomes[key] = "Already selected. The existing package needs a current resume, profile or posting snapshot."
                    continue
                candidates.append(listing.model_copy(update={
                    "description": check.listing.description, "job_title": check.listing.job_title,
                    "location_text": check.listing.location_text, "source_work_mode": check.listing.source_work_mode,
                    "source_seniority": check.listing.source_seniority,
                }))
                outcomes[key] = "Deferred within the automatic selection limit."
            if not candidates or approved >= limit:
                continue
            candidate_profile = deepcopy(profile)
            if track == "remote":
                candidate_profile.location = eligible_from
            preferences = HuntPreferences(", ".join(local.places) if track == "local" else "",
                                          "remote" if track == "remote" else work_mode, employment, relocation)
            result = run_hunt(snapshot, resume, Context(snapshot.profile_version, roles), preferences,
                discover_jobs=lambda _: DiscoveryResult.model_construct(jobs=candidates), verify=verify, persist=save,
                profile=candidate_profile, specific=candidates[0] if manual else None,
                max_packages=limit-approved, max_validation=18)
            failures += result["failures"]
            candidate_keys = {listing.source_url: posting_identity(listing)[0] for listing in candidates}
            candidate_keys.update((check.listing.source_url, key) for key, check in checked.items()
                                  if check.listing and key in candidate_keys.values())
            for url, explanation in result["selection_reasons"].items():
                if (key := candidate_keys.get(url)) and outcomes.get(key) == "Deferred within the automatic selection limit.":
                    outcomes[key] = explanation
            if result["eligibility_review"]:
                reason = "This opportunity needs additional eligibility information before preparing a package."
    return {"automatic_selected": approved if not manual else 0, "packages_prepared": prepared,
            "packages_reused": reused, "verification_attempts": attempted, "verification_confirmed": confirmed,
            "preparation_failures": failures, "reason": reason, "selection_outcomes": outcomes}
