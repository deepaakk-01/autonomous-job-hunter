"""Read-only snapshots of facts eligible for role inference."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.models import CandidateDocument, CandidateProfile
from app.services.candidate_fact_review import CandidateFactReviewService, FactRecord


@dataclass(frozen=True)
class EligibleFact:
    fact_id: UUID
    category: str
    value_json: str


@dataclass(frozen=True)
class CandidateSnapshot:
    candidate_id: UUID
    master_id: UUID
    profile_version: int
    facts: tuple[EligibleFact, ...]

    @property
    def fingerprint(self) -> str:
        payload = [
            str(self.candidate_id), str(self.master_id), self.profile_version,
            [[str(fact.fact_id), fact.category, fact.value_json] for fact in self.facts],
        ]
        return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()

    @classmethod
    def from_current_facts(
        cls, candidate_id: UUID, master_id: UUID, profile_version: int,
        records: Iterable[FactRecord],
    ) -> CandidateSnapshot:
        """The repository supplies candidate-scoped leaf facts from completed runs."""
        facts = (
            EligibleFact(
                item.fact_id,
                item.fact_type,
                json.dumps(item.fact_value, sort_keys=True, separators=(",", ":"), allow_nan=False),
            )
            for item in records
            if item.verification_status == "confirmed" and item.document_id == master_id
        )
        return cls(candidate_id, master_id, profile_version, tuple(sorted(facts, key=lambda item: item.fact_id)))


class PostgresRoleContext:
    """Use the caller's runtime session factory; dispose of each read before model I/O."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def __call__(self, candidate_id: UUID) -> CandidateSnapshot | None:
        with self._sessions() as session, session.begin():
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            return self.read(session, candidate_id)

    @staticmethod
    def read(session: Session, candidate_id: UUID) -> CandidateSnapshot | None:
        row = session.execute(
            select(CandidateDocument.document_id, CandidateProfile.profile_version)
            .join(CandidateProfile, CandidateProfile.candidate_id == CandidateDocument.candidate_id)
            .where(
                CandidateProfile.candidate_id == candidate_id,
                CandidateDocument.is_current_master.is_(True),
                CandidateDocument.document_type == "master_resume",
            )
        ).one_or_none()
        if row is None:
            return None
        records = CandidateFactReviewService.current_facts(
            session, candidate_id=candidate_id, confirmed_only=True,
        )
        return CandidateSnapshot.from_current_facts(
            candidate_id, row.document_id, row.profile_version, records,
        )
