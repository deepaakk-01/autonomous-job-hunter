"""Read and persist validated role batches within one candidate profile version."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, joinedload, sessionmaker

from app.agents.role_context import PostgresRoleContext
from app.agents.role_inference import Outcome, RoleEvidence, RoleInferenceResult, RoleInferenceService
from app.core.config import Settings, settings
from app.llm.interface import StructuredExtractionModel
from app.models import CandidateDocument, CandidateProfile, RoleSuggestion
from app.services.external_execution import AdmittedStructuredModel, ExecutionScope, ExternalExecutionAdmission


@dataclass(frozen=True)
class StoredRole:
    role_id: UUID
    based_on_profile_version: int
    role_title: str
    suggested_search_terms: tuple[str, ...]
    reasoning: str
    confidence: Decimal
    status: str
    created_at: datetime
    updated_at: datetime
    evidence: tuple[RoleEvidence, ...]


@dataclass(frozen=True)
class RoleBatch:
    outcome: str
    roles: tuple[StoredRole, ...] = ()


def current_roles(session: Session, *, user_id: UUID, candidate_id: UUID) -> tuple[StoredRole, ...]:
    query = (
        select(RoleSuggestion)
        .join(CandidateProfile, CandidateProfile.candidate_id == RoleSuggestion.candidate_id)
        .where(
            CandidateProfile.user_id == user_id,
            RoleSuggestion.candidate_id == candidate_id,
            RoleSuggestion.based_on_profile_version == CandidateProfile.profile_version,
            RoleSuggestion.status == "suggested",
            select(CandidateDocument.document_id).where(
                CandidateDocument.candidate_id == CandidateProfile.candidate_id,
                CandidateDocument.is_current_master.is_(True),
            ).exists(),
        )
        .options(joinedload(RoleSuggestion.evidence))
        .order_by(RoleSuggestion.created_at, RoleSuggestion.role_title, RoleSuggestion.role_id)
    )
    return tuple(
        StoredRole(
            row.role_id, row.based_on_profile_version, row.role_title,
            tuple(row.suggested_search_terms), row.reasoning, row.confidence, row.status,
            row.created_at, row.updated_at,
            tuple(RoleEvidence(item.fact_id, item.evidence_reason)
                  for item in sorted(row.evidence, key=lambda item: item.fact_id)),
        )
        for row in session.execute(query).unique().scalars()
    )


@contextmanager
def _candidate_admission(engine: Engine, candidate_id: UUID) -> Iterator[Connection | None]:
    # Session-level, database-wide across app processes. Commit the acquisition
    # transaction immediately and reuse this one connection for subsequent reads.
    lock_key = int.from_bytes(
        hashlib.sha256(b"ajh:role-inference:" + candidate_id.bytes).digest()[:8],
        byteorder="big", signed=True,
    )
    with engine.connect() as connection:
        acquired = False
        try:
            acquired = connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key})
            connection.commit()
            yield connection if acquired else None
        finally:
            if acquired:
                try:
                    connection.rollback()
                    unlocked = connection.scalar(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key})
                    connection.commit()
                    if not unlocked:
                        connection.invalidate()
                except BaseException:
                    # Never return a possibly locked connection to the pool.
                    connection.invalidate()
                    raise


class PersistentRoleInference:
    def __init__(
        self, engine: Engine, *, config: Settings = settings, admission: ExternalExecutionAdmission | None = None,
    ) -> None:
        self._engine = engine
        self._config = config
        self._admission = admission if admission is not None else ExternalExecutionAdmission(config=config)

    def run(
        self, *, user_id: UUID, candidate_id: UUID, authorize_external_processing: bool,
        local_model: StructuredExtractionModel | None = None,
    ) -> RoleBatch:
        external = local_model is None or local_model.requires_external_processing
        guard = nullcontext(self._engine) if external else _candidate_admission(self._engine, candidate_id)
        with guard as connection:
            if connection is None:
                return RoleBatch("active_inference")
            sessions = sessionmaker(bind=connection)
            with sessions() as session:
                owned = session.scalar(select(CandidateProfile.candidate_id).where(
                    CandidateProfile.user_id == user_id, CandidateProfile.candidate_id == candidate_id,
                ))
                if owned is None:
                    return RoleBatch("candidate_unavailable")
                existing = current_roles(session, user_id=user_id, candidate_id=candidate_id)
            if existing:
                return RoleBatch("reused", existing)

            load = PostgresRoleContext(sessions)
            snapshot = load(candidate_id)
            if snapshot is None or not any(fact.category not in {"professional_link", "language"} for fact in snapshot.facts):
                return RoleBatch(Outcome.INSUFFICIENT_FACTS)
            if external:
                admission = self._admission.admit(
                    ExecutionScope(user_id, candidate_id, snapshot.master_id, "role_inference"),
                    authorized=authorize_external_processing,
                )
            else:
                admission = nullcontext(local_model)

            with admission as model:
                def load_admitted_master(profile_id: UUID):
                    current = load(profile_id)
                    return current if current is not None and current.master_id == snapshot.master_id else None

                result = RoleInferenceService(model, load_admitted_master, config=self._config).infer_candidate(
                    candidate_id, authorize_external_processing=authorize_external_processing,
                )
                if result.outcome != Outcome.COMPLETED:
                    return RoleBatch(result.outcome)
                with sessions.begin() as session:
                    if isinstance(model, AdmittedStructuredModel):
                        model.authorize(session)
                    return self._store(session, user_id, result)

    @staticmethod
    def _store(
        session: Session, user_id: UUID, result: RoleInferenceResult,
    ) -> RoleBatch:
        owner = session.scalar(select(CandidateProfile.candidate_id).where(
            CandidateProfile.user_id == user_id, CandidateProfile.candidate_id == result.candidate_id,
        ).with_for_update())
        if owner is None:
            return RoleBatch("candidate_unavailable")
        snapshot = PostgresRoleContext.read(session, result.candidate_id)
        if (
            snapshot is None or snapshot.master_id != result.master_id
            or snapshot.profile_version != result.based_on_profile_version
            or snapshot.fingerprint != result.snapshot_fingerprint
        ):
            return RoleBatch(Outcome.STALE_CONTEXT)
        existing = current_roles(session, user_id=user_id, candidate_id=result.candidate_id)
        if existing:
            return RoleBatch("reused", existing)
        roles = [{
            "role_title": role.role_title,
            "search_terms": role.suggested_search_terms,
            "reasoning": role.reasoning,
            "confidence": float(role.confidence),
            "evidence": [
                {"fact_id": str(item.fact_id), "evidence_reason": item.evidence_reason} for item in role.evidence
            ],
        } for role in result.roles]
        session.execute(
            text("SELECT persist_role_suggestions(:user, :candidate, :master, :version, CAST(:roles AS jsonb))"),
            {"user": user_id, "candidate": result.candidate_id, "master": snapshot.master_id,
             "version": snapshot.profile_version, "roles": json.dumps(roles, allow_nan=False)},
        )
        return RoleBatch("completed", current_roles(session, user_id=user_id, candidate_id=result.candidate_id))
