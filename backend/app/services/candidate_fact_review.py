"""Candidate-scoped review and confirmed-fact reads."""
from __future__ import annotations

import json
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models import CandidateDocument, CandidateFact, CandidateFactReview, FactEvidence, ResumeParseRun


class FactNotFoundError(RuntimeError):
    pass


class FactReviewConflictError(RuntimeError):
    pass


class InvalidCorrectionValueError(ValueError):
    pass


@dataclass(frozen=True)
class FactRecord:
    fact_id: UUID
    fact_type: str
    fact_value: object
    verification_status: str
    supersedes_fact_id: UUID | None
    parse_run_id: UUID
    document_id: UUID
    evidence: tuple[FactEvidence, ...]


def validate_correction_value(fact_type: str, value: object) -> None:
    if fact_type in {"technical_skill", "language", "professional_link"}:
        if not isinstance(value, str) or not value.strip():
            raise InvalidCorrectionValueError("Expected a nonempty text value")
    elif fact_type in {"education", "employment_experience", "project", "certification"}:
        if (
            not isinstance(value, dict)
            or set(value) != {"summary", "details"}
            or not isinstance(value["summary"], str)
            or not value["summary"].strip()
            or not isinstance(value["details"], list)
            or any(not isinstance(item, str) for item in value["details"])
        ):
            raise InvalidCorrectionValueError("Expected a summary and list of details")
    else:
        raise InvalidCorrectionValueError("Fact category is unsupported")


class CandidateFactReviewService:
    def review(
        self,
        session: Session,
        *,
        candidate_id: UUID,
        user_id: UUID,
        fact_id: UUID,
        action: str,
        new_value: object | None = None,
        review_note: str | None = None,
    ) -> CandidateFactReview:
        fact = session.scalar(select(CandidateFact).where(
            CandidateFact.fact_id == fact_id, CandidateFact.candidate_id == candidate_id,
        ))
        if fact is None:
            raise FactNotFoundError("Fact was not found")
        if action not in {"confirm", "correct", "reject"}:
            raise InvalidCorrectionValueError("Review action is unsupported")
        if action == "correct":
            validate_correction_value(fact.fact_type, new_value)
        elif new_value is not None:
            raise InvalidCorrectionValueError("Only corrections accept a new value")
        try:
            review_id = session.scalar(
                text("SELECT review_candidate_fact(:fact_id, :user_id, :action, CAST(:new_value AS jsonb), :note)"),
                {
                    "fact_id": fact_id, "user_id": user_id, "action": action,
                    "new_value": json.dumps(new_value) if new_value is not None else None,
                    "note": review_note,
                },
            )
            session.commit()
        except DBAPIError as exc:
            session.rollback()
            if getattr(exc.orig, "sqlstate", None) == "P0001":
                raise FactReviewConflictError("Fact is no longer eligible for review") from None
            raise
        review = session.get(CandidateFactReview, review_id)
        assert review is not None
        return review

    @staticmethod
    def latest_run(session: Session, *, candidate_id: UUID) -> ResumeParseRun | None:
        return session.scalar(
            select(ResumeParseRun)
            .join(CandidateDocument, CandidateDocument.document_id == ResumeParseRun.document_id)
            .where(CandidateDocument.candidate_id == candidate_id,
                   CandidateDocument.is_current_master.is_(True))
            .order_by(ResumeParseRun.started_at.desc(), ResumeParseRun.parse_run_id.desc())
            .limit(1)
        )

    @staticmethod
    def current_facts(
        session: Session, *, candidate_id: UUID, confirmed_only: bool = False
    ) -> tuple[FactRecord, ...]:
        # Use a correlated alias so a corrected root is excluded without changing history.
        from sqlalchemy.orm import aliased
        child = aliased(CandidateFact)
        query = (
            select(CandidateFact, ResumeParseRun.document_id)
            .join(ResumeParseRun, ResumeParseRun.parse_run_id == CandidateFact.parse_run_id)
            .join(CandidateDocument, CandidateDocument.document_id == ResumeParseRun.document_id)
            .where(
                CandidateFact.candidate_id == candidate_id,
                ResumeParseRun.status == "completed",
                CandidateDocument.candidate_id == candidate_id,
                CandidateDocument.is_current_master.is_(True),
                ~select(child.fact_id).where(child.supersedes_fact_id == CandidateFact.fact_id).exists(),
            )
            .order_by(CandidateFact.created_at, CandidateFact.fact_id)
        )
        if confirmed_only:
            query = query.where(CandidateFact.verification_status == "confirmed")
        rows = session.execute(query).all()
        return tuple(
            FactRecord(
                fact_id=fact.fact_id, fact_type=fact.fact_type,
                fact_value=fact.fact_value, verification_status=fact.verification_status,
                supersedes_fact_id=fact.supersedes_fact_id,
                parse_run_id=fact.parse_run_id, document_id=document_id,
                evidence=tuple(session.scalars(
                    select(FactEvidence).where(FactEvidence.fact_id == fact.fact_id)
                    .order_by(FactEvidence.created_at, FactEvidence.evidence_id)
                ).all()),
            ) for fact, document_id in rows
        )

    @staticmethod
    def progress(session: Session, *, candidate_id: UUID) -> dict[str, int]:
        facts = CandidateFactReviewService.current_facts(session, candidate_id=candidate_id)
        return {
            "total": len(facts),
            "pending": sum(item.verification_status == "pending" for item in facts),
            "confirmed": sum(item.verification_status == "confirmed" for item in facts),
            "rejected": sum(item.verification_status == "rejected" for item in facts),
        }
