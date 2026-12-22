"""Candidate-scoped match persistence through the PostgreSQL role boundary."""

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.agents.job_matching import JobComparison, MatchInputs, MatchListing, PreliminaryBasis, match_jobs
from app.agents.job_validation import SavedListing, ValidationStale, ValidationUnavailable
from app.agents.role_context import PostgresRoleContext
from app.core.config import settings
from app.services.job_matching import CandidateEvidence
from app.services.job_requirement_analysis import GroundedGroup, configuration
from app.services.job_requirement_review import partial_analysis, preview_groups
from app.services.job_review_store import read_reviews, review_summary
from app.services.job_scoring import POLICY_VERSION, RoleAlignment, normalized
from app.services.job_validation_store import JobValidationStore
from app.services.role_suggestions import StoredRole, current_roles


class JobMatchStore:
    def __init__(self, engine: Engine, user: UUID, candidate: UUID, configuration: dict, digest: str) -> None:
        self.engine = engine
        self.params = {"user_id": user, "candidate": candidate, "configuration": json.dumps(configuration), "digest": digest}

    def basis(self, session: Session) -> dict | None:
        return session.scalar(text("SELECT job_match_profile(:user_id,:candidate)"), self.params)

    def _read(self, session: Session, kind: str, ids: list[UUID], *, offset: int, limit: int) -> dict:
        return session.scalar(text("""SELECT job_match_read(:user_id,:candidate,:kind,CAST(:ids AS uuid[]),
                           CAST(:configuration AS jsonb),:digest,:policy,:offset,:limit)"""),
            {**self.params, "kind": kind, "ids": ids, "policy": POLICY_VERSION, "offset": offset, "limit": limit})

    def read(self, kind: str, *, ids: list[UUID] | None = None, offset: int = 0, limit: int = 25) -> dict:
        with Session(self.engine) as session, session.begin():
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            return self._read(session, kind, ids or [], offset=offset, limit=limit)

    def persist(self, inputs: MatchInputs, results: list[JobComparison]) -> list[JobComparison]:
        scored = [(job, result) for job, result in zip(inputs.jobs, results, strict=True) if result.suitability]
        if not scored:
            return results
        with Session(self.engine) as session, session.begin():
            ids = []
            for job, result in sorted(scored, key=lambda entry: entry[1].job_id):
                chosen = session.scalar(text("""SELECT job_match_write(:user_id,:candidate,:job,:analysis,:review,
                    CAST(:basis AS jsonb),CAST(:configuration AS jsonb),:digest,CAST(:result AS jsonb))"""),
                    {**self.params, "job": result.job_id, "analysis": job.analysis_id, "review": job.review_id,
                     "basis": json.dumps(inputs.basis), "result": result.model_dump_json()})
                if chosen is None:
                    raise ValidationStale
                ids.append(chosen)
            page = self._read(session, "ids", ids, offset=0, limit=len(ids))
            stored = {row.job_id: row for row in map(JobComparison.model_validate, page["jobs"])}
            if len(stored) != len(ids) or any(not row.evidence_fresh for row in stored.values()):
                raise ValidationStale
            return [stored.get(row.job_id, row) for row in results]


def evaluate_saved_jobs(engine: Engine, user: UUID, candidate: UUID, job_ids: list[UUID], *,
                        review_id: UUID | None = None,
                        expected_profile: str | None = None,
                        expected_roles: tuple[StoredRole, ...] | None = None,
                        expected_listings: dict[UUID, SavedListing] | None = None) -> list[JobComparison]:
    store = JobValidationStore(engine, user, candidate)
    config, digest = configuration(settings)
    matches = JobMatchStore(engine, user, candidate, config, digest)

    def load() -> MatchInputs:
        if configuration(settings) != (config, digest):
            raise ValidationStale
        key = {"configuration": config, "configuration_hash": digest, "history": True}
        with Session(engine) as reader, reader.begin():
            reader.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            profile = PostgresRoleContext.read(reader, candidate)
            if profile is None:
                raise ValidationUnavailable
            if expected_profile is not None and profile.fingerprint != expected_profile:
                raise ValidationStale
            basis = matches.basis(reader)
            roles = current_roles(reader, user_id=user, candidate_id=candidate)
            if expected_roles is not None and roles != expected_roles:
                raise ValidationStale
            facts = {fact.fact_id: fact for fact in profile.facts}
            jobs = []
            for job_id in job_ids:
                listing = store.context(reader, job_id, history=True)
                if listing is None:
                    raise ValidationUnavailable
                if expected_listings is not None and listing != expected_listings[job_id]:
                    raise ValidationStale
                saved = store.read_saved(reader, listing, key)
                row = saved["analysis"]
                selected = None
                if review_id is not None:
                    versions = read_reviews(reader, user, candidate, job_id, review=review_id, limit=1)["reviews"]
                    if not versions:
                        raise ValidationUnavailable
                    selected = versions[0]
                    if (selected["review_status"] != "validated" or review_summary(selected, listing, digest).stale
                            or selected["review_evidence"]["validation_configuration"] != config):
                        raise ValidationStale
                if selected or (row and row["analysis_status"] == "completed"
                                and row["job_id"] == str(job_id) and row["listing_snapshot_id"] == str(listing.listing_snapshot_id)):
                    role = RoleAlignment(job_title=listing.job_title)
                    for suggestion in roles:
                        if normalized(suggestion.role_title) != normalized(listing.job_title):
                            continue
                        evidence = [CandidateEvidence(fact_id=link.fact_id, category=facts[link.fact_id].category,
                                                      text=link.evidence_reason)
                                    for link in suggestion.evidence if link.fact_id in facts]
                        if evidence:
                            role = RoleAlignment(job_title=listing.job_title, role_title=suggestion.role_title,
                                                 candidate_evidence=evidence)
                            break
                    requirements = selected["review_evidence"]["validated_groups"] if selected else row["requirements"]
                    jobs.append(MatchListing(listing, "current", None if selected else UUID(row["analysis_id"]),
                                             tuple(GroundedGroup.model_validate(group) for group in requirements), role,
                                             review_id=review_id if selected else None,
                                             review_version=selected["review_version"] if selected else None))
                else:
                    analysis_state = "stale" if saved["has_previous_analysis"] else "missing"
                    if listing.is_current and listing.listing_snapshot_id is not None:
                        partial = partial_analysis(user, candidate, listing, digest)
                        provenance = "automatic_partial" if partial and partial.groups else "deterministic"
                        jobs.append(MatchListing(listing, analysis_state, groups=preview_groups(listing, partial),
                                                 preview_basis=PreliminaryBasis(listing_snapshot_id=listing.listing_snapshot_id,
                                                                                configuration_hash=digest, provenance=provenance)))
                    else:
                        jobs.append(MatchListing(listing, analysis_state))
            return MatchInputs(profile, tuple(jobs), basis)

    return match_jobs(load, matches.persist)
