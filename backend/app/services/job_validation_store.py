"""Scoped persistence and admitted execution for public job validation."""

import json
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.job_validation import (
    AnalysisResult, Inputs, SavedListing, ValidationResult, ValidationStale, VerificationEvidence,
)
from app.core.config import settings
from app.integrations.job_boards import BOARDS
from app.integrations.job_verification import SourceCheck
from app.llm.interface import (
    ModelCallError, ProviderCooldownActive, ProviderInputLimitError, ProviderRateLimitError,
    StructuredOutputLimitError, UnsupportedStructuredOutputError, provider_failure_code,
)
from app.services.discovery_persistence import observation_payload
from app.services.external_execution import ExecutionDenied, ExecutionScope, ExternalExecutionAdmission
from app.services.job_requirement_analysis import GroundedGroup, InvalidExtraction, compare, configuration, extract, source_units
from app.services.job_requirement_review import partial_analysis, remember_partial

_CONTEXT = text("SELECT job_validation_context(:user_id,:candidate,:job,:history)")
_STORE = text("SELECT job_validation_store(:user_id,:candidate,:job,:action,CAST(:data AS jsonb))")
_ADVISORY = "hashtextextended('ajh:public-job-analysis:' || :key,0)"


def _deferred(error: ProviderCooldownActive) -> AnalysisResult:
    return AnalysisResult(status="deferred", diagnostics=[provider_failure_code(error)],
                          retry_after_seconds=error.retry_after_seconds)


def _bounded(value: str, size: int) -> str:
    return " ".join(value.replace("\x00", "").split()).encode("utf-8")[:size].decode("utf-8", "ignore")


@contextmanager
def _analysis_lock(engine: Engine, snapshot: UUID, digest: str):
    # Keep the session lock, but release the transaction before provider I/O.
    with engine.connect() as connection:
        params = {"key": f"{snapshot}:{digest}"}
        locked = connection.scalar(text(f"SELECT pg_try_advisory_lock({_ADVISORY})"), params)
        try:
            connection.commit()
            yield locked
        finally:
            if locked:
                try:
                    connection.rollback()
                    unlocked = connection.scalar(text(f"SELECT pg_advisory_unlock({_ADVISORY})"), params)
                    connection.commit()
                    if not unlocked:
                        connection.invalidate()
                except SQLAlchemyError:
                    connection.invalidate()
                    raise


@dataclass(frozen=True)
class JobValidationStore:
    engine: Engine
    user_id: UUID
    candidate: UUID

    def _identity(self, job: UUID) -> dict:
        return {"user_id": self.user_id, "candidate": self.candidate, "job": job}

    def context(self, session: Session, job: UUID, *, history: bool = False) -> SavedListing | None:
        data = session.scalar(_CONTEXT, {**self._identity(job), "history": history})
        return SavedListing.model_validate(data) if data else None

    def _operation(self, session: Session, job: UUID, action: str, data: dict) -> dict | None:
        return session.scalar(_STORE, {**self._identity(job), "action": action,
                                       "data": json.dumps(data, allow_nan=False, default=str)})

    def record(self, inputs: Inputs, checks: tuple[SourceCheck, ...], results: list[ValidationResult]) -> None:
        entries = sorted(zip(inputs.jobs, checks, results, strict=True), key=lambda entry: entry[0].job_id)
        with Session(self.engine) as session, session.begin():
            for job, check, result in entries:
                if not check.attempted:
                    continue
                board = next((board for board in BOARDS if board.key == job.source_key), None)
                live = observation_payload(board, check.listing) if board and check.listing else None
                outcome = self._operation(session, job.job_id, "verify", {
                    "listing_id": job.listing_id, "listing_snapshot_id": job.listing_snapshot_id,
                    "basis_hash": job.listing_revision, "checked_at": check.checked_at.isoformat(),
                    "outcome": check.availability, "reopen": check.reopen, "live": live,
                    "evidence": {"summary": _bounded(check.evidence, 600), "warnings": [
                        {"message": _bounded(warning.message, 180), "evidence": _bounded(warning.evidence, 600)}
                        for warning in result.warnings[:6]
                    ]},
                })
                if outcome is None:
                    raise ValidationStale

    def _read(self, job: SavedListing, key: dict) -> dict:
        with Session(self.engine) as session, session.begin():
            return self.read_saved(session, job, key)

    def read_saved(self, session: Session, job: SavedListing, key: dict) -> dict:
        saved = self._operation(session, job.job_id, "read", key)
        if saved is None:
            raise ValidationStale
        return saved

    @staticmethod
    def _evidence(saved: dict) -> list[VerificationEvidence]:
        return [VerificationEvidence.model_validate({**item, "evidence": item["evidence"]["summary"],
                                                      "warnings": item["evidence"]["warnings"]})
                for item in saved["history"]]

    @staticmethod
    def _cached(saved: dict, inputs: Inputs, status: str) -> AnalysisResult:
        row = saved["analysis"]
        if not row:
            return AnalysisResult(status="stale" if saved["has_previous_analysis"] else "missing")
        return AnalysisResult(status=status, analyzed_at=row["analyzed_at"], listing_snapshot_id=row["listing_snapshot_id"],
                              configuration_hash=row["configuration_hash"], provenance="automatic",
                              groups=[compare(GroundedGroup.model_validate(item), inputs.profile.facts)
                                      for item in row["requirements"]])

    def _analyze(self, job: SavedListing, inputs: Inputs, key: dict, admission: ExternalExecutionAdmission,
                 authorized: bool) -> AnalysisResult:
        snapshot = job.listing_snapshot_id
        if snapshot is None or job.listing_status == "unavailable" or job.source_status in {"invalid", "expired", "fake"}:
            return AnalysisResult(status="unavailable")
        scope = ExecutionScope(self.user_id, self.candidate, None, "job_requirement_analysis", job.job_id, snapshot)
        model = None

        def diagnostics(*codes: str) -> list[str]:
            return [*codes, *(["usage_receipt_unavailable"] if model and model.missing_billing_receipt else [])]

        try:
            with _analysis_lock(self.engine, snapshot, key["configuration_hash"]) as locked:
                cached = self._cached(self._read(job, key), inputs, "reused")
                if cached.status == "reused":
                    return cached
                if not locked:
                    return AnalysisResult(status="blocked", blockers=["analysis_in_progress"])
                if not source_units(job.description)[0]:
                    return AnalysisResult(status="incomplete", issues=["no_source_passages"])
                limits = admission.limits()
                with admission.admit(scope, authorized=authorized) as model:
                    extracted = extract(model, job.description, max_input=limits.input_chars,
                                        max_output=key["configuration"]["output_tokens"],
                                        allow_repair=limits.attempts > 1)
                    groups = extracted.groups
                    if extracted.issues:
                        rate_limit = model.last_rate_limit
                        return AnalysisResult(status="incomplete", issues=list(extracted.issues),
                                              diagnostics=diagnostics(*extracted.diagnostics),
                                              provider_http_status=rate_limit.http_status if rate_limit else None,
                                              retry_after_seconds=rate_limit.retry_after_seconds if rate_limit else None,
                                              groups=[compare(group, inputs.profile.facts) for group in groups])
                    with Session(self.engine) as session, session.begin():
                        model.authorize(session)
                        receipt = model.last_receipt
                        row = self._operation(session, job.job_id, "analysis", {
                            **key, "listing_snapshot_id": snapshot, "reservation_id": model.reservation_id,
                            "requirements": [group.model_dump() for group in groups],
                            "eligibility": {"mandatory_evidence_ids": sorted({group.evidence_id for group in groups
                                                                                 if group.priority == "mandatory"})},
                            "model_provider": receipt.provider, "model_name": receipt.model,
                        })
                        if row is None:
                            raise ValidationStale
                return self._cached({"analysis": row}, inputs, "generated").model_copy(update={"diagnostics": diagnostics()})
        except ExecutionDenied as error:
            return AnalysisResult(status="blocked", blockers=list(error.blockers), diagnostics=diagnostics())
        except StructuredOutputLimitError:
            return AnalysisResult(status="incomplete", issues=["output_limit"], diagnostics=diagnostics())
        except ProviderInputLimitError:
            return AnalysisResult(status="incomplete", issues=["input_limit"], diagnostics=diagnostics("provider_input_limit"))
        except InvalidExtraction:
            return AnalysisResult(status="incomplete", issues=["invalid_structured_output"], diagnostics=diagnostics())
        except UnsupportedStructuredOutputError as error:
            return AnalysisResult(status="incomplete", issues=["invalid_structured_output"],
                                  diagnostics=diagnostics(provider_failure_code(error)))
        except ProviderCooldownActive as error:
            return _deferred(error)
        except ProviderRateLimitError as error:
            return AnalysisResult(status="failed", blockers=[provider_failure_code(error)], diagnostics=diagnostics(),
                                  provider_http_status=error.http_status, retry_after_seconds=error.retry_after_seconds)
        except ModelCallError as error:
            return AnalysisResult(status="failed", blockers=[provider_failure_code(error)], diagnostics=diagnostics())
        except SQLAlchemyError:
            return AnalysisResult(status="failed", blockers=["analysis_storage_unavailable"], diagnostics=diagnostics())

    def enrich(self, inputs: Inputs, checks: tuple[SourceCheck, ...], results: list[ValidationResult], *,
               admission: ExternalExecutionAdmission | None = None, authorized: bool = False,
               before_analysis: Callable[[ValidationResult], str | None] | None = None) -> list[ValidationResult]:
        config, digest = configuration(settings)
        key = {"configuration": config, "configuration_hash": digest}
        enriched = []
        for job, check, result in zip(inputs.jobs, checks, results, strict=True):
            saved = self._read(job, key)
            if admission is not None and (check.identity_issue or check.availability == "unavailable"):
                analysis = AnalysisResult(status="unavailable")
            elif saved["analysis"]:
                analysis = self._cached(saved, inputs, "reused" if admission is not None else "current")
            elif admission is not None:
                try:
                    blocker = before_analysis(result) if before_analysis is not None else None
                except ProviderCooldownActive as error:
                    analysis = _deferred(error)
                else:
                    if blocker:
                        skipped = blocker in {"search_analysis_limit", "search_time_limit", "source_validation_required",
                                              "listing_manual_review_required"}
                        analysis = AnalysisResult(status="skipped" if skipped else "blocked", blockers=[blocker])
                    else:
                        analysis = self._analyze(job, inputs, key, admission, authorized)
                if analysis.status in {"incomplete", "failed"}:
                    analysis = analysis.model_copy(update={"listing_snapshot_id": job.listing_snapshot_id,
                                                          "configuration_hash": digest, "provenance": "automatic_partial"})
                    remember_partial(self.user_id, self.candidate, job, digest, analysis)
            else:
                analysis = self._cached(saved, inputs, "current")
            enriched.append(result.model_copy(update={"saved_availability": job.listing_status,
                                                        "verification_history": self._evidence(saved), "analysis": analysis}))
        return enriched

    def saved(self, inputs: Inputs) -> list[ValidationResult]:
        config, digest = configuration(settings)
        rows = []
        for job in inputs.jobs:
            saved = self._read(job, {"configuration": config, "configuration_hash": digest, "history": True})
            evidence = self._evidence(saved)
            latest = evidence[0] if evidence else None
            if latest is None and not saved["has_previous_analysis"]:
                if partial_analysis(self.user_id, self.candidate, job, digest) is None:
                    continue
            analysis = self._cached(saved, inputs, "current")
            if not saved["analysis"] and (partial := partial_analysis(self.user_id, self.candidate, job, digest)):
                analysis = AnalysisResult(status=partial.status, listing_snapshot_id=job.listing_snapshot_id,
                                          configuration_hash=digest, provenance="automatic_partial", diagnostics=list(partial.codes),
                                          groups=[compare(group, inputs.profile.facts) for group in partial.groups])
            rows.append(ValidationResult(
                job_id=job.job_id, title=job.job_title, source_key=job.source_key, saved_availability=job.listing_status,
                source_availability=latest.outcome if latest else "uncertain", source_evidence=latest.evidence if latest else "No saved source check.",
                checked_at=latest.checked_at if latest else job.retrieved_at, warnings=latest.warnings if latest else [],
                verification_history=evidence, analysis=analysis,
                used_live_content=False, content_changed=None, requirements=[],
            ))
        return rows
