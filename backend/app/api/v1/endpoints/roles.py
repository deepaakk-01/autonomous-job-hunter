"""Authenticated advisory role inference and current-role retrieval."""
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.role_inference import Outcome
from app.api.ai_admission import candidate_admission
from app.api.dependencies import AuthenticatedIdentity, require_authenticated_identity
from app.db.session import get_db
from app.services.role_suggestions import PersistentRoleInference, StoredRole, current_roles
from app.services.external_execution import Blocker, ExecutionDenied, ExternalExecutionAdmission

router = APIRouter(prefix="/roles", tags=["roles"])


class InferRolesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_processing_authorized: StrictBool = False


class EvidenceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    fact_id: UUID
    evidence_reason: str


class RoleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    role_id: UUID
    based_on_profile_version: int
    role_title: str
    suggested_search_terms: tuple[str, ...]
    reasoning: str
    confidence: float
    status: str
    created_at: datetime
    updated_at: datetime
    evidence: tuple[EvidenceResponse, ...]


class RolesResponse(BaseModel):
    roles: tuple[RoleResponse, ...]


class InferRolesResponse(RolesResponse):
    outcome: str


def _responses(roles: tuple[StoredRole, ...]) -> tuple[RoleResponse, ...]:
    return tuple(RoleResponse.model_validate(role) for role in roles)


@router.get("", response_model=RolesResponse)
def list_roles(
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db),
) -> RolesResponse:
    try:
        roles = current_roles(session, user_id=identity.user.user_id,
                              candidate_id=identity.candidate_profile.candidate_id)
    except SQLAlchemyError:
        raise HTTPException(503, detail={"code": "role_storage_unavailable"}) from None
    return RolesResponse(roles=_responses(roles))


@router.post("/infer", response_model=InferRolesResponse)
def infer_roles(
    payload: InferRolesRequest,
    identity: AuthenticatedIdentity = Depends(require_authenticated_identity),
    session: Session = Depends(get_db),
    admission: ExternalExecutionAdmission = Depends(candidate_admission),
) -> InferRolesResponse:
    user_id = identity.user.user_id
    candidate_id = identity.candidate_profile.candidate_id
    engine = session.get_bind()
    session.rollback()
    if not isinstance(engine, Engine):
        raise HTTPException(503, detail={"code": "role_storage_unavailable"})
    try:
        result = PersistentRoleInference(engine, admission=admission).run(
            user_id=user_id, candidate_id=candidate_id,
            authorize_external_processing=payload.external_processing_authorized,
        )
    except ExecutionDenied as exc:
        if exc.blockers == (Blocker.UNAUTHORIZED,):
            raise HTTPException(403, detail={"code": str(Blocker.UNAUTHORIZED)}) from None
        if exc.blockers == (Blocker.ROLES_AVAILABLE,):
            roles = current_roles(session, user_id=user_id, candidate_id=candidate_id)
            if roles:
                return InferRolesResponse(outcome="reused", roles=_responses(roles))
        if any(code in exc.blockers for code in (Blocker.ROLES_AVAILABLE, Blocker.ACTIVE_INFERENCE, Blocker.EXECUTION_STALE)):
            raise HTTPException(409, detail={"code": str(exc.blockers[0])}) from None
        raise HTTPException(503, detail={
            "code": str(Outcome.GOVERNANCE_REQUIRED),
            "blockers": list(exc.blockers),
        }) from None
    except SQLAlchemyError:
        raise HTTPException(503, detail={"code": "role_storage_unavailable"}) from None
    if result.outcome in (Outcome.COMPLETED, Outcome.NO_SUGGESTIONS, "reused"):
        return InferRolesResponse(outcome=result.outcome, roles=_responses(result.roles))
    if result.outcome == Outcome.GOVERNANCE_REQUIRED:
        raise HTTPException(503, detail={
            "code": str(result.outcome),
            "blockers": ["recorded_consent_unavailable", "budget_admission_unavailable", "unverifiable_provider_cost"],
        })
    status_code = {
        "candidate_unavailable": 404,
        "active_inference": 409,
        Outcome.STALE_CONTEXT: 409,
        Outcome.INSUFFICIENT_FACTS: 422,
        Outcome.INPUT_LIMIT: 422,
        Outcome.UNAUTHORIZED: 403,
        Outcome.INVALID_OUTPUT: 502,
    }.get(result.outcome, 503)
    raise HTTPException(status_code, detail={"code": str(result.outcome)})
