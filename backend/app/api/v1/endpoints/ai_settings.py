"""Candidate controls for versioned AI consent, privacy and spending."""
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.ai_admission import candidate_admission
from app.api.dependencies import AuthenticatedIdentity, require_authenticated_identity
from app.core.config import settings
from app.db.session import get_db
from app.models import CandidateDocument
from app.services.external_execution import Blocker, ExecutionDenied, ExecutionScope, ExternalExecutionAdmission
from app.services.postgres_execution import DISCLOSURES, POLICY_VERSION, REVOCATION_NOTICE, SettingsConflict, settings_operation

router = APIRouter(prefix="/ai/settings", tags=["AI settings"])
Identity = Annotated[AuthenticatedIdentity, Depends(require_authenticated_identity)]
Database = Annotated[Session, Depends(get_db)]
Admission = Annotated[ExternalExecutionAdmission, Depends(candidate_admission)]
Purpose = Literal["resume_extraction", "role_inference", "job_requirement_analysis", "application_tailoring",
                  "job_query_planning", "job_external_search"]


class ConsentChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str
    accepted: StrictBool


class PrivacyChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_profile_processing: StrictBool
    retention_days: int | None = Field(default=None, ge=1, le=2147483647)
    allow_document_storage: StrictBool | None = None


class BudgetChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cap: Decimal = Field(ge=0, max_digits=18, decimal_places=6, allow_inf_nan=False)


def _operation(session: Session, identity: AuthenticatedIdentity, action: str, payload: dict) -> dict:
    try:
        result = settings_operation(
            session, identity.user.user_id, identity.candidate_profile.candidate_id, action, payload,
        )
        if action != "read":
            session.commit()
        return result
    except SettingsConflict as exc:
        session.rollback()
        raise HTTPException(409, detail={"code": str(exc)}) from None
    except SQLAlchemyError:
        session.rollback()
        raise HTTPException(503, detail={"code": "ai_settings_unavailable"}) from None


@router.get("")
def read_settings(identity: Identity, session: Database, admission: Admission) -> dict:
    data = _operation(session, identity, "read", {})
    candidate = identity.candidate_profile.candidate_id
    user = identity.user.user_id
    master = session.scalar(select(CandidateDocument.document_id).where(
        CandidateDocument.candidate_id == candidate, CandidateDocument.is_current_master.is_(True),
    ))
    session.rollback()
    purposes = {}
    for purpose, disclosure in DISCLOSURES.items():
        blockers = []
        billing_basis = None
        privacy = data["privacy"] or {}
        if purpose == "job_external_search":
            if not privacy.get("allow_profile_processing"):
                blockers.append(Blocker.PRIVACY_RESTRICTED)
            if purpose not in data["consents"]:
                blockers.append(Blocker.CONSENT_REQUIRED)
            purposes[purpose] = {"text": disclosure, "accepted": purpose in data["consents"], "blockers": blockers,
                                 "route_billing_basis": None}
            continue
        if not settings.llm_external_processing_enabled:
            blockers.append(Blocker.UNAUTHORIZED)
        if not privacy.get("allow_profile_processing") or (
            purpose in {"resume_extraction", "application_tailoring"} and not privacy.get("allow_document_storage")
        ):
            blockers.append(Blocker.PRIVACY_RESTRICTED)
        if purpose not in data["consents"]:
            blockers.append(Blocker.CONSENT_REQUIRED)
        if master is None and purpose != "job_requirement_analysis":
            blockers.append("current_master_required")
        else:
            try:
                source_document = None if purpose == "job_requirement_analysis" else master
                route, ceiling = admission.verified_quote(ExecutionScope(user, candidate, source_document, purpose))
                billing_basis = route.billing_basis
                budget = data["budget"]
                if ceiling and ceiling + Decimal(budget["spent"]) + Decimal(budget["outstanding"]) > Decimal(budget["cap"]):
                    blockers.append(Blocker.BUDGET_EXHAUSTED)
            except ExecutionDenied as exc:
                blockers.extend(exc.blockers)
        if data["route_frozen"] and Blocker.COST_UNVERIFIABLE not in blockers:
            blockers.append(Blocker.COST_UNVERIFIABLE)
        purposes[purpose] = {"text": disclosure, "accepted": purpose in data["consents"], "blockers": blockers,
                             "route_billing_basis": billing_basis}
    return {
        "policy_version": POLICY_VERSION, "revocation_notice": REVOCATION_NOTICE,
        "purposes": purposes, "privacy": data["privacy"], "budget": data["budget"],
    }


@router.put("/consent/{purpose}")
def write_consent(purpose: Purpose, payload: ConsentChange, identity: Identity, session: Database) -> dict:
    return _operation(session, identity, "accept" if payload.accepted else "revoke",
                      {"purpose": purpose, "version": payload.version})


@router.put("/privacy")
def write_privacy(payload: PrivacyChange, identity: Identity, session: Database) -> dict:
    return _operation(session, identity, "privacy", payload.model_dump(exclude_none=True))


@router.put("/budget")
def write_budget(payload: BudgetChange, identity: Identity, session: Database) -> dict:
    return _operation(session, identity, "budget", {"cap": str(payload.cap)})
