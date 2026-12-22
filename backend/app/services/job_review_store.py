"""Read and write snapshot-bound reviews through the scoped PostgreSQL functions."""

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.agents.job_validation import SavedListing, ValidationStale, ValidationUnavailable
from app.services.job_requirement_analysis import GroundedGroup, ModelGroup, _ground, source_passages
from app.services.job_requirement_review import PartialAnalysis, ReviewPreview, ReviewRequest, ReviewSummary

_READ = text("""SELECT job_review_read(:user,:candidate,:job,:review,:snapshot,:digest,:offset,:limit)""")
_WRITE = text("""SELECT job_review_write(:user,:candidate,:job,:action,:review,:edit,:snapshot,:digest,CAST(:evidence AS jsonb))""")


def read_reviews(session: Session, user: UUID, candidate: UUID, job: UUID, *, review: UUID | None = None,
                 snapshot: UUID | None = None, digest: str | None = None, offset: int = 0, limit: int = 25) -> dict:
    result = session.scalar(_READ, dict(user=user, candidate=candidate, job=job, review=review, snapshot=snapshot,
                                       digest=digest, offset=offset, limit=limit))
    if result is None:
        raise ValidationUnavailable
    return result


def review_summary(row: dict, listing: SavedListing, digest: str) -> ReviewSummary:
    current = (listing.is_current and listing.listing_status != "unavailable"
               and listing.source_status not in {"invalid", "expired", "fake"}
               and row["listing_snapshot_id"] == str(listing.listing_snapshot_id) and row["configuration_hash"] == digest)
    return ReviewSummary.model_validate({**row, "stale": not current})


def stored_request(row: dict) -> ReviewRequest:
    data = row["review_evidence"]
    return ReviewRequest(listing_snapshot_id=row["listing_snapshot_id"], configuration_hash=row["configuration_hash"],
                         reviewed_full_listing=data["reviewed_full_listing"], decisions=data["decisions"])


def stored_baseline(row: dict, listing: SavedListing, config: dict) -> PartialAnalysis:
    evidence = row["review_evidence"]
    if evidence["validation_configuration"] != config:
        raise ValidationStale
    passages, _ = source_passages(listing.description)
    groups = []
    for raw in evidence["baseline_groups"]:
        group = GroundedGroup.model_validate(raw)
        passage = passages.get(group.evidence_id)
        grounded = _ground(ModelGroup.model_validate(group.model_dump(exclude={"priority", "evidence"})), passage) if passage else None
        if grounded != group:
            raise ValidationStale
        groups.append(group)
    return PartialAnalysis(evidence.get("automatic_status", "not_retained"), tuple(groups),
                           tuple(evidence.get("automatic_findings", ())))


def write_review(session: Session, user: UUID, candidate: UUID, listing: SavedListing, config: dict,
                 preview: ReviewPreview, baseline: PartialAnalysis | None, *, action: str,
                 review: UUID | None = None, edit: int | None = None) -> dict:
    evidence = {"validation_configuration": config,
                "decisions": [decision.model_dump(mode="json") for decision in preview.decisions],
                "baseline_groups": [group.model_dump() for group in baseline.groups] if baseline else [],
                "automatic_status": preview.automatic_status, "automatic_findings": preview.automatic_findings,
                "validated_groups": [group.model_dump() for passage in preview.passages for group in passage.groups],
                "coverage": {"reviewed": preview.reviewed_passages, "relevant": preview.relevant_passages,
                             "inventory_complete": preview.source_inventory_complete, "checks_passed": preview.review_checks_passed},
                "unresolved_evidence_ids": [passage.evidence_id for passage in preview.passages if passage.unresolved],
                "reviewed_full_listing": preview.reviewed_full_listing}
    row = session.scalar(_WRITE, dict(user=user, candidate=candidate, job=listing.job_id, action=action, review=review,
                                      edit=edit, snapshot=listing.listing_snapshot_id, digest=preview.configuration_hash,
                                      evidence=json.dumps(evidence, allow_nan=False)))
    if row is None:
        raise ValidationStale
    return row
