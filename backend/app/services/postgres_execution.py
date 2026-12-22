"""PostgreSQL transactions for authenticated AI settings and accounting."""
from __future__ import annotations

import json
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.services.external_execution import Blocker, ExecutionDenied, ExecutionScope, UsageReceipt

POLICY_VERSION = "2026-12-03-v1"
DISCLOSURES = {
    "job_query_planning": "The configured AI provider receives short occupation and skill labels, available confirmed work or internship durations, and whether your profile contains projects or education. Contact details and resume text stay local.",
    "job_external_search": "Configured job search providers receive short occupation terms and a search city or country. Your resume, name, and contact details stay local.",
    "resume_extraction": "The configured AI provider receives text from your current master resume to propose facts for your review. This purpose includes an explicitly requested retry of an empty extraction.",
    "role_inference": "The configured AI provider receives eligible confirmed candidate facts to suggest potential roles and search terms.",
    "job_requirement_analysis": "The configured AI provider receives public job posting text to extract requirements. Candidate facts are compared locally and are never sent for this purpose.",
    "application_tailoring": "The configured AI provider receives selected experience and project excerpts from your current master resume, your optional target role and public posting text to tailor application documents. Structured contact details and links are assembled locally.",
}
REVOCATION_NOTICE = "Revocation blocks future requests and cannot recall information already sent to a provider."


class SettingsConflict(RuntimeError):
    pass


def _call(session: Session, category: str, user: UUID, candidate: UUID, action: str, data: dict) -> dict:
    statements = {
        "settings": "SELECT ai_settings(:usr, :candidate, :action, CAST(:data AS jsonb))",
        "execution": "SELECT ai_execution(:usr, :candidate, :action, CAST(:data AS jsonb))",
    }
    try:
        return session.scalar(text(statements[category]), {
            "usr": user, "candidate": candidate, "action": action,
            "data": json.dumps(data, allow_nan=False),
        })
    except DBAPIError as error:
        code = getattr(getattr(error.orig, "diag", None), "message_primary", None)
        if getattr(error.orig, "sqlstate", None) == "P0001":
            if code in {item.value for item in Blocker}:
                raise ExecutionDenied(Blocker(code)) from None
            if code in {"ai_source_changed", "ai_reservation_inactive", "ai_attempt_inactive"}:
                raise ExecutionDenied(Blocker.EXECUTION_STALE) from None
            if code in {"ai_disclosure_changed", "ai_privacy_choices_required", "ai_budget_has_obligations", "ai_invalid_budget"}:
                raise SettingsConflict(code) from None
        raise


def settings_operation(session: Session, user: UUID, candidate: UUID, action: str, data: dict) -> dict:
    return _call(session, "settings", user, candidate, action, data)


def _receipt_payload(receipt: UsageReceipt) -> dict:
    return {
        "provider": receipt.provider, "model": receipt.model,
        "input_tokens": receipt.input_tokens, "output_tokens": receipt.output_tokens,
        "cost": str(receipt.cost) if receipt.cost is not None and receipt.cost.is_finite() else None,
        "ceiling_breached": receipt.ceiling_breached,
    }


def _source_payload(scope: ExecutionScope) -> dict:
    return {field: str(value) for field in ("document_id", "job_id", "listing_snapshot_id")
            if (value := getattr(scope, field)) is not None}


class PostgresExecutionLedger:
    def __init__(self, sessions: sessionmaker[Session]):
        self._sessions = sessions

    def reserve(self, scope: ExecutionScope, *, currency: str, maximum_cost: Decimal) -> PostgresReservation:
        with self._sessions.begin() as session:
            result = _call(session, "execution", scope.user_id, scope.candidate_id, "reserve", {
                "currency": currency, "ceiling": str(maximum_cost),
                "operation": scope.operation, **_source_payload(scope),
            })
        return PostgresReservation(self, scope, result["reservation_id"], result["consent_id"])

    def transition(self, scope: ExecutionScope, reservation_id: UUID, action: str, **data) -> dict:
        with self._sessions.begin() as session:
            return _call(session, "execution", scope.user_id, scope.candidate_id, action, {
                "reservation_id": str(reservation_id), **_source_payload(scope), **data,
            })

    def reconcile(self, scope: ExecutionScope, reservation_id: UUID, attempt_id: UUID, receipt: UsageReceipt) -> None:
        """Append a trusted receipt using an operator-only database connection."""
        self.transition(scope, reservation_id, "reconcile", attempt_id=str(attempt_id), **_receipt_payload(receipt))

    def interrupt(self, scope: ExecutionScope, reservation_id: UUID) -> None:
        """Operator recovery after confirming the application process has stopped."""
        self.transition(scope, reservation_id, "interrupt")

    def settle(self, scope: ExecutionScope, reservation_id: UUID) -> None:
        self.transition(scope, reservation_id, "close")


class PostgresReservation:
    def __init__(self, ledger: PostgresExecutionLedger, scope: ExecutionScope, reservation_id: str, consent_id: str):
        self._ledger = ledger
        self._scope = scope
        self.reservation_id = UUID(reservation_id)
        self._consent = consent_id
        self._active_attempt: str | None = None

    def _transition(self, action: str, **data) -> dict:
        return self._ledger.transition(self._scope, self.reservation_id, action, consent_id=self._consent, **data)

    def authorize(self) -> None:
        self._transition("authorize")

    def authorize_in(self, session: Session) -> None:
        _call(session, "execution", self._scope.user_id, self._scope.candidate_id, "authorize", {
            "reservation_id": str(self.reservation_id), "consent_id": self._consent,
            **_source_payload(self._scope),
        })

    def start_attempt(self) -> None:
        self._active_attempt = self._transition("start")["attempt_id"]

    def finish_attempt(self, receipt: UsageReceipt) -> None:
        self._transition("finish", attempt_id=self._active_attempt, **_receipt_payload(receipt))
        self._active_attempt = None

    def close(self) -> None:
        self._transition("close")
