"""Three-stage, candidate-scoped persistence of resume extraction results."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Callable
from uuid import UUID, uuid4

from docx import __version__ as docx_version
from pypdf import __version__ as pypdf_version
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models import CandidateDocument, CandidateFact, CandidateProfile, FactEvidence, ResumeParseRun
from app.schemas.candidate_facts import CandidateFactExtractionResult
from app.services.candidate_fact_extraction import CandidateFactExtractionService
from app.services.external_execution import Blocker, ExecutionDenied, ExecutionScope, ExternalExecutionAdmission
from app.services.resume_parsing import ResumeParsingService


class ProcessingAdmissionError(RuntimeError):
    """Safe admission failure without resume or provider details."""


class ProcessingAlreadyActiveError(ProcessingAdmissionError):
    pass


class RecoveryFactHistoryError(ProcessingAdmissionError):
    pass


DEFAULT_STALE_AFTER = timedelta(minutes=15)


@dataclass(frozen=True)
class PersistedFact:
    fact_id: UUID
    fact_type: str
    fact_value: object
    verification_status: str


@dataclass(frozen=True)
class ProcessingResult:
    parse_run_id: UUID
    status: str
    reused: bool
    facts: tuple[PersistedFact, ...]


class CandidateFactPersistenceService:
    """Persist one attempt without holding a transaction across the model call.

    A started attempt older than ``stale_after`` is interrupted during the next
    admission. This is a local recovery bound, not a candidate-facing timeout.
    """

    def __init__(
        self,
        extractor: CandidateFactExtractionService,
        *,
        parser: ResumeParsingService | None = None,
        session_factory: Callable[[], Session] = SessionLocal,
        stale_after: timedelta = DEFAULT_STALE_AFTER,
        admission: ExternalExecutionAdmission | None = None,
    ) -> None:
        if stale_after <= timedelta(0):
            raise ValueError("stale_after must be positive")
        self._extractor = extractor
        self._parser = parser or ResumeParsingService()
        self._sessions = session_factory
        self._stale_after = stale_after
        self._admission = admission if admission is not None else ExternalExecutionAdmission()

    def process(
        self,
        *,
        candidate_id: UUID,
        document_id: UUID,
        external_processing_authorized: bool = False,
        retry_empty_run_id: UUID | None = None,
    ) -> ProcessingResult:
        with ExitStack() as execution:
            return self._process(
                execution, candidate_id=candidate_id, document_id=document_id,
                external_processing_authorized=external_processing_authorized, retry_empty_run_id=retry_empty_run_id,
            )

    def _process(
        self, execution: ExitStack, *, candidate_id: UUID, document_id: UUID,
        external_processing_authorized: bool, retry_empty_run_id: UUID | None,
    ) -> ProcessingResult:
        with self._sessions() as session, session.begin():
            profile = self._lock_candidate(session, candidate_id)
            _, completed, _ = self._inspect_attempt(session, candidate_id, document_id, retry_empty_run_id)
            if retry_empty_run_id is None and completed is not None:
                return self._result(session, completed, reused=True)
            user_id = profile.user_id

        admitted_model = execution.enter_context(self._admission.admit(
            ExecutionScope(user_id, candidate_id, document_id,
                           "resume_recovery" if retry_empty_run_id is not None else "resume_extraction"),
            authorized=external_processing_authorized,
        ))
        with self._sessions() as session, session.begin():
            self._lock_candidate(session, candidate_id)
            document, completed, stale = self._inspect_attempt(session, candidate_id, document_id, retry_empty_run_id)
            if retry_empty_run_id is None and completed is not None:
                return self._result(session, completed, reused=True)
            for attempt in stale:
                attempt.status = "interrupted"
                attempt.completed_at = func.clock_timestamp()
                attempt.error_code = "stale_attempt"
            run = ResumeParseRun(
                parse_run_id=uuid4(),
                document_id=document_id,
                parser_version=self._parser_version(document.mime_type),
                status="started",
            )
            session.add(run)
            session.flush()
            run_id = run.parse_run_id

        try:
            # Parsing may read database metadata; its session closes before the LLM call.
            with self._sessions() as session:
                parsed = self._parser.parse_document(
                    session, candidate_id=candidate_id, document_id=document_id
                )
            with self._sessions() as session, session.begin():
                self._lock_candidate(session, candidate_id)
                attempt = session.get(ResumeParseRun, run_id)
                if attempt is None or attempt.status != "started":
                    raise ProcessingAdmissionError("Processing attempt is no longer active")
                try:
                    self._current_document(session, candidate_id, document_id)
                except ProcessingAdmissionError:
                    attempt.status = "interrupted"
                    attempt.completed_at = func.clock_timestamp()
                    attempt.error_code = "source_changed"
                    return self._result(session, attempt, reused=False)
            extraction = self._extractor.extract(
                parsed, external_processing_authorized=external_processing_authorized, admitted_model=admitted_model,
            )
            extraction = CandidateFactExtractionResult.model_validate(extraction)
            self._validate_result(extraction, document_id, parsed.source_file_hash, parsed.document_format)
            with self._sessions() as session, session.begin():
                admitted_model.authorize(session)
                self._lock_candidate(session, candidate_id)
                current = session.get(CandidateDocument, document_id)
                attempt = session.get(ResumeParseRun, run_id)
                if attempt is None or attempt.status != "started":
                    raise ProcessingAdmissionError("Processing attempt is no longer active")
                if (
                    current is None
                    or current.candidate_id != candidate_id
                    or not current.is_current_master
                    or current.file_hash != extraction.source_file_hash
                ):
                    attempt.status = "interrupted"
                    attempt.completed_at = func.clock_timestamp()
                    attempt.error_code = "source_changed"
                    return self._result(session, attempt, reused=False)
                if attempt.parser_version != extraction.parser_id:
                    raise ValueError("Parser version changed during processing")
                for proposal in extraction.facts:
                    fact = CandidateFact(
                        fact_id=uuid4(), candidate_id=candidate_id, parse_run_id=run_id,
                        supersedes_fact_id=None, fact_type=proposal.fact_type,
                        fact_value=proposal.fact_value, verification_status="pending",
                    )
                    session.add(fact)
                    session.flush()
                    for citation in proposal.evidence:
                        session.add(FactEvidence(
                            evidence_id=uuid4(), fact_id=fact.fact_id,
                            document_id=document_id, evidence_type="resume_excerpt",
                            page_number=citation.source_location.get("page_number"),
                            excerpt=citation.quote,
                        ))
                session.flush()
                attempt.status = "completed"
                attempt.completed_at = func.clock_timestamp()
                session.flush()
                return self._result(session, attempt, reused=False)
        except ExecutionDenied as error:
            self._mark_failed_if_active(run_id, candidate_id, stale=Blocker.EXECUTION_STALE in error.blockers)
            raise
        except Exception:
            self._mark_failed_if_active(run_id, candidate_id)
            raise

    def _inspect_attempt(
        self, session: Session, candidate_id: UUID, document_id: UUID, retry_empty_run_id: UUID | None,
    ) -> tuple[CandidateDocument, ResumeParseRun | None, list[ResumeParseRun]]:
        document = self._current_document(session, candidate_id, document_id)
        completed = self.latest_completed(session, document_id)
        if retry_empty_run_id is None and completed is not None:
            return document, completed, []
        if retry_empty_run_id is not None:
            if self.has_fact_history(session, document_id):
                raise RecoveryFactHistoryError("Resume already has fact history")
            if completed is None or completed.parse_run_id != retry_empty_run_id:
                raise ProcessingAdmissionError("No matching completed zero-fact run")
        active = list(session.scalars(
            select(ResumeParseRun)
            .join(CandidateDocument, CandidateDocument.document_id == ResumeParseRun.document_id)
            .where(CandidateDocument.candidate_id == candidate_id, ResumeParseRun.status == "started")
        ))
        cutoff = datetime.now(UTC) - self._stale_after
        if any(run.started_at > cutoff for run in active):
            raise ProcessingAlreadyActiveError("Resume processing is already active")
        return document, completed, active

    @staticmethod
    def latest_completed(session: Session, document_id: UUID) -> ResumeParseRun | None:
        return session.scalar(
            select(ResumeParseRun)
            .where(ResumeParseRun.document_id == document_id, ResumeParseRun.status == "completed")
            .order_by(ResumeParseRun.started_at.desc(), ResumeParseRun.parse_run_id.desc())
            .limit(1)
        )

    @staticmethod
    def has_fact_history(session: Session, document_id: UUID) -> bool:
        # Review history cannot outlive its fact because the FK restricts deletion.
        return bool(session.scalar(select(
            select(CandidateFact.fact_id)
            .join(ResumeParseRun, ResumeParseRun.parse_run_id == CandidateFact.parse_run_id)
            .where(ResumeParseRun.document_id == document_id)
            .exists()
        )))

    @staticmethod
    def _lock_candidate(session: Session, candidate_id: UUID) -> CandidateProfile:
        profile = session.scalar(
            select(CandidateProfile)
            .where(CandidateProfile.candidate_id == candidate_id)
            .with_for_update()
        )
        if profile is None:
            raise ProcessingAdmissionError("Candidate profile was not found")
        return profile

    @staticmethod
    def _current_document(session: Session, candidate_id: UUID, document_id: UUID) -> CandidateDocument:
        document = session.scalar(
            select(CandidateDocument).where(
                CandidateDocument.candidate_id == candidate_id,
                CandidateDocument.document_id == document_id,
                CandidateDocument.is_current_master.is_(True),
                CandidateDocument.document_type == "master_resume",
            )
        )
        if document is None:
            raise ProcessingAdmissionError("Current master resume was not found")
        return document

    @staticmethod
    def _parser_version(mime_type: str | None) -> str:
        if mime_type == "application/pdf":
            return f"pypdf/{pypdf_version}"
        if mime_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            return f"python-docx/{docx_version}"
        raise ProcessingAdmissionError("Current master resume format is unsupported")

    @staticmethod
    def _validate_result(
        result: CandidateFactExtractionResult,
        document_id: UUID,
        source_file_hash: str,
        document_format: str,
    ) -> None:
        if result.document_id != document_id or result.source_file_hash != source_file_hash:
            raise ValueError("Extraction result source does not match the request")
        for fact in result.facts:
            if fact.verification_status != "pending":
                raise ValueError("Extraction result has invalid verification state")
            if fact.fact_type in {"technical_skill", "language", "professional_link"}:
                if not isinstance(fact.fact_value, str) or not fact.fact_value.strip():
                    raise ValueError("Extraction result has an invalid scalar fact")
            elif fact.fact_type in {"education", "employment_experience", "project", "certification"}:
                value = fact.fact_value
                if (
                    not isinstance(value, dict)
                    or set(value) != {"summary", "details"}
                    or not isinstance(value["summary"], str)
                    or not value["summary"].strip()
                    or not isinstance(value["details"], list)
                    or any(not isinstance(detail, str) for detail in value["details"])
                ):
                    raise ValueError("Extraction result has an invalid record fact")
            else:
                raise ValueError("Extraction result has an unsupported fact category")
            for citation in fact.evidence:
                if (
                    citation.document_id != document_id
                    or citation.source_file_hash != result.source_file_hash
                    or not citation.quote.strip()
                ):
                    raise ValueError("Extraction result has invalid evidence provenance")
                page = citation.source_location.get("page_number")
                if page is not None and (not isinstance(page, int) or isinstance(page, bool) or page < 1):
                    raise ValueError("Extraction result has invalid PDF page")
                if document_format == "docx" and page is not None:
                    raise ValueError("DOCX evidence cannot have a page number")
                if document_format == "pdf" and page is None:
                    raise ValueError("PDF evidence must identify a source page")

    @staticmethod
    def _result(session: Session, run: ResumeParseRun, *, reused: bool) -> ProcessingResult:
        facts = session.scalars(
            select(CandidateFact).where(CandidateFact.parse_run_id == run.parse_run_id)
            .order_by(CandidateFact.created_at, CandidateFact.fact_id)
        ).all()
        return ProcessingResult(
            parse_run_id=run.parse_run_id, status=run.status, reused=reused,
            facts=tuple(PersistedFact(f.fact_id, f.fact_type, f.fact_value, f.verification_status) for f in facts),
        )

    def _mark_failed_if_active(self, run_id: UUID, candidate_id: UUID, *, stale: bool = False) -> None:
        try:
            with self._sessions() as session, session.begin():
                self._lock_candidate(session, candidate_id)
                run = session.get(ResumeParseRun, run_id)
                if run is not None and run.status == "started":
                    run.status = "interrupted" if stale else "failed"
                    run.completed_at = func.clock_timestamp()
                    run.error_code = "source_changed" if stale else "processing_failed"
        except Exception:
            # Database outage leaves the started attempt for bounded recovery.
            pass
