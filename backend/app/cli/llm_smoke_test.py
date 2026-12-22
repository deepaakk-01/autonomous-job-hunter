"""Opt-in live LLM smoke test using an entirely synthetic resume."""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable
from uuid import uuid4

from docx import Document
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.db.base import Base
from app.llm.interface import (
    ModelCallError,
    ProviderAuthenticationError,
    StructuredExtractionModel,
    TransientModelError,
    UnsupportedStructuredOutputError,
)
from app.llm.openai_compatible import OpenAICompatibleStructuredModel
from app.models.candidate_document import CandidateDocument
from app.models.candidate_profile import CandidateProfile
from app.models.user_account import UserAccount
from app.schemas.candidate_facts import CandidateFactExtractionResult
from app.services.candidate_fact_extraction import (
    CandidateFactExtractionError,
    CandidateFactExtractionService,
)
from app.services.document_reading import DocumentReadingService
from app.services.resume_parsing import ResumeParsingService
from app.storage.local_filesystem import LocalFilesystemDocumentStorage


class SmokeTestError(RuntimeError):
    """Safe user-facing smoke-test failure."""

    def __init__(self, message: str, diagnostic: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.diagnostic = diagnostic


@dataclass(frozen=True)
class SmokeTestReport:
    model_id: str
    elapsed_seconds: float
    token_usage: dict[str, int] | None
    extraction: CandidateFactExtractionResult


def run_smoke_test(
    config: Settings = settings,
    *,
    authorize_external_processing: bool = False,
    model_factory: Callable[[Settings], StructuredExtractionModel] = OpenAICompatibleStructuredModel,
    debug_synthetic_response: bool = False,
) -> SmokeTestReport:
    """Run the actual verified-reader/parser/extraction flow on synthetic data."""
    if not authorize_external_processing:
        raise SmokeTestError(
            "Pass --authorize-external-processing to authorize this synthetic external request"
        )
    if not config.llm_external_processing_enabled:
        raise SmokeTestError(
            "Set LLM_EXTERNAL_PROCESSING_ENABLED=true to authorize external model processing"
        )
    if not config.llm_model_id:
        raise SmokeTestError("LLM_MODEL_ID must be configured")
    try:
        model = (
            OpenAICompatibleStructuredModel(config, debug_synthetic_response=True)
            if debug_synthetic_response and model_factory is OpenAICompatibleStructuredModel
            else model_factory(config)
        )
    except ValueError:
        raise SmokeTestError(
            "LLM_PROVIDER, LLM_PROVIDER_BASE_URL, LLM_API_KEY, and LLM_MODEL_ID must be configured"
        ) from None

    with TemporaryDirectory(prefix="ajh-llm-smoke-") as temporary:
        storage = LocalFilesystemDocumentStorage(Path(temporary) / "documents")
        content = _synthetic_resume_docx()
        storage_key = storage.store([content])
        file_hash = hashlib.sha256(content).hexdigest()
        user_id, candidate_id, document_id = uuid4(), uuid4(), uuid4()
        now = datetime.now(UTC)
        engine = create_engine("sqlite://")
        session: Session | None = None
        service: CandidateFactExtractionService | None = None
        try:
            Base.metadata.create_all(engine)
            session = Session(engine)
            session.add(
                UserAccount(
                    user_id=user_id,
                    email="alex.example@smoke.invalid",
                    password_hash="smoke-test-only-unused",
                    account_status="active",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                CandidateProfile(
                    candidate_id=candidate_id,
                    user_id=user_id,
                    profile_version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                CandidateDocument(
                    document_id=document_id,
                    candidate_id=candidate_id,
                    document_type="master_resume",
                    storage_key=storage_key,
                    file_hash=file_hash,
                    mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    document_status="uploaded",
                    is_current_master=True,
                    is_immutable=True,
                    created_at=now,
                )
            )
            session.commit()

            reader = DocumentReadingService(storage, max_bytes=config.resume_upload_max_bytes)
            parser = ResumeParsingService(
                reader,
                max_pages=config.resume_parse_max_pages,
                max_uncompressed_bytes=config.resume_parse_max_uncompressed_bytes,
                max_package_entries=config.resume_parse_max_package_entries,
                max_text_chars=config.resume_parse_max_text_chars,
            )
            service = CandidateFactExtractionService(
                model, config=config, resume_parser=parser,
                debug_synthetic_response=debug_synthetic_response,
            )
            started = time.perf_counter()
            result = service.extract_document(
                session,
                candidate_id=candidate_id,
                document_id=document_id,
                external_processing_authorized=True,
            )
            elapsed = time.perf_counter() - started
            if not result.facts:
                raise SmokeTestError(
                    "Provider returned no evidence-validated synthetic facts"
                )
            if any(fact.verification_status != "pending" for fact in result.facts):
                raise SmokeTestError("Extraction returned a non-pending fact")
            usage = getattr(model, "last_token_usage", None)
            return SmokeTestReport(
                model_id=config.llm_model_id,
                elapsed_seconds=elapsed,
                token_usage=usage if isinstance(usage, dict) else None,
                extraction=result,
            )
        except SmokeTestError:
            raise
        except CandidateFactExtractionError as exc:
            diagnostic = (service.last_synthetic_diagnostic if service is not None else None) or getattr(model, "last_synthetic_diagnostic", None)
            if diagnostic and diagnostic["routed_model"] == "unavailable":
                diagnostic["routed_model"] = getattr(model, "last_routed_model", None) or "unavailable"
            raise SmokeTestError(str(exc), diagnostic) from None
        except UnsupportedStructuredOutputError:
            raise SmokeTestError(
                "Configured endpoint/model does not support strict JSON Schema structured output",
                getattr(model, "last_synthetic_diagnostic", None),
            ) from None
        except ProviderAuthenticationError:
            raise SmokeTestError("Provider authentication failed; verify local credentials", getattr(model, "last_synthetic_diagnostic", None)) from None
        except TransientModelError:
            raise SmokeTestError("Provider request timed out or is temporarily unavailable", getattr(model, "last_synthetic_diagnostic", None)) from None
        except ModelCallError:
            raise SmokeTestError("Provider request failed; internal details were withheld", getattr(model, "last_synthetic_diagnostic", None)) from None
        except Exception:
            # Database, storage, and provider internals may contain sensitive
            # details; keep the CLI failure message deliberately generic.
            raise SmokeTestError(
                "Smoke test failed; internal details were withheld"
            ) from None
        finally:
            if session is not None:
                session.close()
            Base.metadata.drop_all(engine)
            engine.dispose()


def _synthetic_resume_docx() -> bytes:
    document = Document()
    document.add_paragraph("Name: Alex Example")
    document.add_paragraph("Education: BSc in Computer Science at Example University")
    document.add_paragraph("Technical skills: Python and PostgreSQL")
    document.add_paragraph("Personal project: Example Planner built with FastAPI")
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _print_report(report: SmokeTestReport) -> None:
    print(f"Validated synthetic extraction with model: {report.model_id}")
    print(f"Elapsed: {report.elapsed_seconds:.2f} seconds")
    if report.token_usage is None:
        print("Token usage: not reported by this endpoint")
    else:
        print(
            "Token usage: "
            f"input={report.token_usage['input_tokens']}, "
            f"output={report.token_usage['output_tokens']}, "
            f"total={report.token_usage['total_tokens']}"
        )
    print(f"Facts: {len(report.extraction.facts)}")
    for index, fact in enumerate(report.extraction.facts, start=1):
        print(
            f"{index}. {fact.fact_type}: {fact.fact_value!r} "
            f"[verification={fact.verification_status}]"
        )
        for evidence in fact.evidence:
            print(
                f"   Evidence ({evidence.segment_id}, {evidence.source_location}): "
                f"{evidence.quote!r}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Opt-in LLM smoke test using a synthetic resume only."
    )
    parser.add_argument(
        "--authorize-external-processing",
        action="store_true",
        help="Authorize this one synthetic resume to be sent to the configured provider.",
    )
    parser.add_argument(
        "--debug-synthetic-response", action="store_true",
        help="Show bounded validation diagnostics for this generated synthetic resume only.",
    )
    arguments = parser.parse_args(argv)
    try:
        report = run_smoke_test(
            settings,
            authorize_external_processing=arguments.authorize_external_processing,
            debug_synthetic_response=arguments.debug_synthetic_response,
        )
    except SmokeTestError as exc:
        print(f"LLM smoke test not completed: {exc}", file=sys.stderr)
        if arguments.debug_synthetic_response and exc.diagnostic:
            for name, value in exc.diagnostic.items():
                print(f"  {name}: {value}", file=sys.stderr)
        return 1
    _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

